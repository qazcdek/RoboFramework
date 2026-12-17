"""PyTorch를 가져오는 테스트. 이름이 test_로 시작하지 않아 test_small_cnn이 새 프로세스에서만 돌린다.

@doc: knowledge/semantic/design/Models.md#124-작은-cnn
"""

import json
import math
import random
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import torch

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    ExampleDay,
    FeatureDay,
    FloatSequence,
    PartKind,
    TrainingExamples,
    find_part,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Device,
    Library,
    Observation,
    SmallCnn,
    SmallCnnFit,
    check_part,
    choose_device,
    compute_experiment_features,
    experiment_from_json,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
)

PARAMS: dict[str, int | float] = {
    "dropout": 0.2,
    "filters": 4,
    "learning_rate": 0.02,
    "max_epochs": 8,
    "weight_decay": 0.01,
    "width": 3,
}
LENGTH = 12
needs_mac_gpu = pytest.mark.skipif(
    not torch.backends.mps.is_available(), reason="this computer has no Mac GPU"
)


def _examples(day_count: int = 40, *, channels: int = 2) -> TrainingExamples:
    """첫 흐름의 어딘가가 솟은 줄만 정답이 큰, 날마다 30종목의 자료."""
    rng = random.Random(7)
    columns = tuple(Column(f"path_{n}", ColumnScope.SEQUENCE, LENGTH) for n in range(channels))
    days = []
    for _ in range(day_count):
        sequences, targets = [], []
        for _ in range(30):
            paths = [[rng.random() * 0.3 for _ in range(LENGTH)] for _ in columns]
            has_peak = rng.random() < 0.5
            if has_peak:
                place = rng.randrange(1, LENGTH - 2)
                paths[0][place] = paths[0][place + 1] = 1.0
            sequences.append(tuple(FloatSequence(path) for path in paths))
            targets.append(0.01 + (0.03 if has_peak else -0.03) + rng.gauss(0, 0.01))
        day = FeatureDay(
            columns=columns,
            stock_rows=((),) * 30,
            universe_values=(),
            sequences=tuple(sequences),
        )
        days.append(ExampleDay(features=day, targets=tuple(targets)))
    return TrainingExamples(columns=columns, horizon_days=5, days=tuple(days))


def _fit(
    examples: TrainingExamples, *, seed: int = 0, device: Device = Device.CPU, **changes: float
) -> SmallCnnFit:
    part = SmallCnn()
    fitted = part.fit_on(examples, part.normalize(PARAMS | changes), seed, device)
    assert isinstance(fitted, SmallCnnFit)
    return fitted


@pytest.mark.parametrize("channels", [1, 2, 6])
def test_learns_a_shape_wherever_it_is(channels: int) -> None:
    """채널이 몇 개든 흐름의 모양을 자리와 관계없이 배운다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    examples = _examples(channels=channels)
    fitted = _fit(examples, max_epochs=80)
    day = examples.days[0]
    pairs = list(zip(day.targets, fitted.predict(day.features), strict=True))
    low, high = [p for t, p in pairs if t < 0.01], [p for t, p in pairs if t > 0.01]
    assert sum(high) / len(high) - sum(low) / len(low) > 0.03
    assert all(1 <= epoch <= 80 for epoch in fitted.epochs)


def test_stops_early_without_anything_to_learn() -> None:
    """빼 둔 토막의 오차가 줄지 않으면 멈춘다.

    @doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
    """
    examples = _examples()
    rng = random.Random(1)
    noise = TrainingExamples(
        columns=examples.columns,
        horizon_days=5,
        days=tuple(
            ExampleDay(features=day.features, targets=tuple(rng.gauss(0, 1) for _ in day.targets))
            for day in examples.days
        ),
    )
    assert max(_fit(noise, max_epochs=100).epochs) < 50


def test_matches_a_plain_convolution() -> None:
    """빠르게 바꿔 쓴 계산이 PyTorch의 합성곱과 같다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    functional = torch.nn.functional
    examples = _examples(channels=3)
    fitted = _fit(examples, max_epochs=1)
    day = examples.days[3].features
    inputs = torch.tensor(
        [[list(path) for path in row] for row in day.sequences], dtype=torch.float64
    )
    answers = []
    for network in fitted.networks:
        w = {name: tensor.double() for name, tensor in network.weights.items()}
        first = torch.relu(functional.conv1d(inputs, w["first.weight"], w["first.bias"]))
        half = functional.max_pool1d(first, 2)
        second = torch.relu(functional.conv1d(half, w["second.weight"], w["second.bias"]))
        answers.append(functional.linear(second.mean(dim=2), w["last.weight"], w["last.bias"]))
    expected = fitted.average_return + fitted.scale * torch.stack(answers).mean(dim=0)[:, 0]
    assert fitted.predict(day) == pytest.approx(expected.tolist(), rel=1e-12)


@pytest.mark.parametrize("device", [Device.CPU, pytest.param(Device.MPS, marks=needs_mac_gpu)])
def test_seed_and_input_decide_the_files(device: Device) -> None:
    """같은 장치에서 같은 입력과 씨앗이면 파일의 바이트까지 같다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    examples = _examples()
    files = _fit(examples, device=device, max_epochs=2).to_files()
    # 다른 곳에서 무작위 값을 뽑아도 같다.
    torch.rand(5)
    assert _fit(examples, device=device, max_epochs=2).to_files() == files
    assert _fit(examples, device=device, max_epochs=2, seed=1).to_files() != files


def test_round_trip_and_wrong_files() -> None:
    """저장한 파일에서 같은 예측을 내고, 깨진 파일을 거부한다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    examples = _examples()
    fitted = _fit(examples, max_epochs=2)
    files = dict(fitted.to_files())
    assert sorted(files) == ["training.json", "weights.safetensors"]
    loaded = SmallCnn().load(files)
    for day in examples.days[:3]:
        assert loaded.predict(day.features) == fitted.predict(day.features)
    assert loaded.to_files() == files
    document = json.loads(files["training.json"])
    for name, content in [
        ("weights.safetensors", b""),
        ("weights.safetensors", b"{}"),
        ("weights.safetensors", files["weights.safetensors"][:-8]),
        ("training.json", b"{}"),
        ("training.json", json.dumps(document | {"filters": 8}).encode()),
        ("training.json", json.dumps(document | {"width": 0}).encode()),
        ("training.json", json.dumps(document | {"epochs": [1]}).encode()),
        ("training.json", json.dumps(document | {"scale": None}).encode()),
    ]:
        with pytest.raises((TypeError, ValueError)):
            SmallCnn().load(files | {name: content})
    with pytest.raises(ValueError, match="files must be"):
        SmallCnn().load({"training.json": files["training.json"]})
    with pytest.raises(ValueError, match="needs columns"):
        loaded.predict(_examples(1, channels=1).days[0].features)


def test_scales_channels_whose_size_is_not_fixed() -> None:
    """크기가 정해지지 않은 채널은 학습 자료로 맞추고, 같은 값으로 예측하고 저장한다.

    @doc: knowledge/semantic/design/Models.md#129-알파-여러-개의-흐름을-채널로
    """
    plain = _examples()
    columns = (replace(plain.columns[0], needs_scaling=True), plain.columns[1])

    def grown(day: ExampleDay, outlier: bool = False) -> ExampleDay:
        # 첫 채널을 1,000배 하고 500을 더해도, 크기를 맞추면 원래 자료를 맞춘 것과 같다.
        sequences = [
            (FloatSequence(1_000 * v + 500 for v in one), other)
            for one, other in day.features.sequences
        ]
        if outlier:
            sequences[0] = (FloatSequence([1e30] * LENGTH), sequences[0][1])
        features = replace(day.features, columns=columns, sequences=tuple(sequences))
        return replace(day, features=features)

    same = replace(
        plain,
        columns=columns,
        days=tuple(replace(d, features=replace(d.features, columns=columns)) for d in plain.days),
    )
    large = replace(plain, columns=columns, days=tuple(map(grown, plain.days)))
    one, other = _fit(same, max_epochs=3), _fit(large, max_epochs=3)
    middle, spread = one.networks[0].shape.scales[0]
    assert other.networks[0].shape.scales[0] == pytest.approx(
        (1_000 * middle + 500, 1_000 * spread), rel=1e-5
    )
    assert one.networks[0].shape.scales[1] is None
    expected = one.predict(same.days[0].features)
    assert other.predict(large.days[0].features) == pytest.approx(expected, abs=1e-4)
    # 되풀이해 예측해도 받은 값이 바뀌지 않는다.
    assert one.predict(same.days[0].features) == expected
    files = other.to_files()
    loaded = SmallCnn().load(files)
    assert loaded.to_files() == files
    assert loaded.predict(large.days[0].features) == other.predict(large.days[0].features)
    # 극단값은 잘려 예측이 유한하다.
    assert all(map(math.isfinite, other.predict(grown(plain.days[0], outlier=True).features)))
    document = json.loads(files["training.json"])
    for wrong in (None, [None], [[1.0, 0.0], None], [[1.0], None], [["a", 1.0], None]):
        content = json.dumps(document | {"channel_scales": wrong}).encode()
        with pytest.raises((TypeError, ValueError)):
            SmallCnn().load({**files, "training.json": content})
    # 맞출 채널이 없으면 파일에 적지 않는다.
    assert "channel_scales" not in json.loads(
        _fit(plain, max_epochs=1).to_files()["training.json"]
    )


def test_rejects_examples_it_cannot_learn() -> None:
    """날이 모자라거나 정답이 모두 같으면 알아듣기 쉬운 오류다.

    @doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
    """
    with pytest.raises(ValueError, match="at least 20 training days"):
        _fit(_examples(19))
    examples = _examples(20)
    same = TrainingExamples(
        columns=examples.columns,
        horizon_days=5,
        days=tuple(ExampleDay(features=day.features, targets=(0.5,) * 30) for day in examples.days),
    )
    with pytest.raises(ValueError, match="all the same"):
        _fit(same)


@pytest.mark.parametrize(
    ("cuda", "mps", "expected"),
    [(True, True, Device.CUDA), (False, True, Device.MPS), (False, False, Device.CPU)],
)
def test_device_choice(
    monkeypatch: pytest.MonkeyPatch, cuda: bool, mps: bool, expected: Device
) -> None:
    """NVIDIA GPU, Mac GPU, CPU의 순서로 쓸 수 있는 첫 번째를 고른다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    monkeypatch.delenv("ROBOFRAMEWORK_DEVICE", raising=False)
    monkeypatch.setattr(torch.backends.cuda, "is_built", lambda: True)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda)
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: mps)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: mps)
    use = choose_device(Library.TORCH)
    assert use.device is expected
    assert bool(use.note) == (expected is Device.CPU)
    if expected is Device.CPU:
        assert "cuda: PyTorch found no GPU" in use.note
        assert "mps: this PyTorch is built without mps" in use.note


@needs_mac_gpu
@pytest.mark.parametrize("source", [Device.CPU, Device.MPS])
def test_model_moves_between_cpu_and_mac_gpu(source: Device) -> None:
    """어느 장치에서 저장한 모델이든 다른 장치에서 허용 오차 안의 같은 예측을 낸다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    examples = _examples()
    files = _fit(examples, device=source, max_epochs=3).to_files()
    on_cpu = SmallCnn().load_on(files, Device.CPU)
    on_gpu = SmallCnn().load_on(files, Device.MPS)
    for day in examples.days[:5]:
        expected = on_cpu.predict(day.features)
        assert on_gpu.predict(day.features) == pytest.approx(expected, rel=1e-4, abs=1e-7)
    assert on_gpu.to_files() == files


@pytest.mark.parametrize("device", ["cpu", pytest.param("mps", marks=needs_mac_gpu)])
def test_passes_the_part_checks(monkeypatch: pytest.MonkeyPatch, device: str) -> None:
    """본 값을 기억하지 않고, 저장하고 읽어도 같다.

    @doc: knowledge/semantic/design/Models.md#125-여러-날의-흐름을-받는-방법
    """
    monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", device)
    check_part(find_part(PartKind.ARCHITECTURE, "small_cnn"), [PARAMS | {"max_epochs": 2}])


@pytest.mark.parametrize(
    ("target", "horizon", "is_calibrated"),
    [
        ("forward_return", 20, False),
        ("forward_open_return", 1, False),
        ("forward_open_return", 1, True),
        ("forward_open_return", 5, True),
    ],
)
def test_experiment_from_training_to_prediction(
    experiment_document: dict[str, Any],
    tmp_path: Path,
    target: str,
    horizon: int,
    is_calibrated: bool,
) -> None:
    """실험 파일로 고른 CNN의 학습, 저장, 예측.

    @doc: knowledge/semantic/design/Models.md#125-여러-날의-흐름을-받는-방법
    """
    experiment_document["features"] = [
        {"name": "trading_value_path", "params": {"days": LENGTH}},
        {"name": "price_path", "params": {"days": LENGTH}},
    ]
    experiment_document["architecture"] = {"name": "small_cnn", "params": PARAMS}
    experiment_document["target"] = {"name": target, "params": {"horizon_days": horizon}}
    if is_calibrated:
        experiment_document["calibration"] = {"name": "evidence"}
    experiment = experiment_from_json(json.dumps(experiment_document))
    days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(220)]
    rng = random.Random(3)
    series = {}
    for number in range(12):
        price, closes = 100_000.0, []
        for _ in days:
            price *= 1 + rng.gauss(0.001, 0.02)
            closes.append(Decimal(round(price)))
        stock = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        series[stock] = DailySeries(
            days=days,
            closes=closes,
            volumes=[Decimal(rng.randrange(100, 9_000)) for _ in days],
            share_factors=[Fraction(1)] * len(days),
            opens=[close - 10 for close in closes],
            highs=[close + 10 for close in closes],
            lows=[close - 20 for close in closes],
        )
    rates = {day: Decimal("3.5") for day in days}
    period: dict[str, Any] = {"start": days[70], "end": days[199], "rates": rates}
    model = train_experiment(experiment, days, series, version="1.0.0", device="cpu", **period)
    day_count = 130 - experiment.answer_days
    assert model.manifest.evaluations[0].metrics["day_count"] == day_count
    save_experiment_model(model, tmp_path / "model")
    loaded = load_experiment_model(tmp_path / "model", device="cpu")
    rows = compute_experiment_features(experiment, days, series, [days[210]], rates=rates)
    observation = Observation(
        as_of=datetime.combine(days[210], time(20, 30), tzinfo=Market.KR.timezone),
        features=rows[days[210]],
    )
    forecast = model.predict(observation)
    assert loaded.predict(observation) == forecast
    assert loaded.training_device.device is Device.CPU
    assert len(forecast.predictions) == 12
    assert all(math.isfinite(item.value) for item in forecast.predictions.values())
