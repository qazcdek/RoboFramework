"""격리에서 계산한 열을 읽는 실험이 본래 부품의 실험과 같은 결과를 내는지 본다.

@doc: knowledge/semantic/design/Features.md#133-시험
"""

import hashlib
import json
import random
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    DailySeries,
    PartChoice,
    PartKind,
    StockHistory,
    ToolColumnDay,
    ToolColumnError,
    ToolColumnInfo,
    find_part,
    read_tool_columns,
    universe_candidates,
    write_tool_column,
)
from roboframework.features.history import StockTrack
from roboframework.features.series import Calendar, align_all
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Experiment,
    ExperimentError,
    Observation,
    compute_experiment_features,
    experiment_from_json,
    experiment_to_json,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
)

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(300)]
RATES = {day: Decimal("3.5") for day in DAYS}


@pytest.fixture(scope="module")
def series() -> dict[Instrument, DailySeries]:
    """분할과 거래정지가 섞인 종목 30개.

    @doc: knowledge/semantic/design/Features.md#133-시험
    """
    rng = random.Random(11)
    made = {}
    for number in range(30):
        price, closes, volumes = 100_000.0, [], []
        for position in range(len(DAYS)):
            price *= 1 + rng.gauss(0.0005, 0.02)
            halted = number % 6 == 0 and 160 <= position < 170
            closes.append(None if halted else Decimal(round(price)))
            volumes.append(None if halted else Decimal(rng.randrange(100, 9_000)))
        stock = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        made[stock] = DailySeries(
            days=DAYS,
            closes=closes,
            volumes=volumes,
            share_factors=[
                Fraction(2) if number % 7 == 0 and position == 200 else Fraction(1)
                for position in range(len(DAYS))
            ],
        )
    return made


@pytest.fixture
def original(experiment_document: dict[str, Any]) -> Experiment:
    """기본 설정에서 종목군을 20개로 줄인 실험.

    @doc: knowledge/semantic/design/Features.md#133-시험
    """
    experiment_document["universe"]["params"]["size"] = 20
    return experiment_from_json(json.dumps(experiment_document))


def _store(
    folder: Path,
    series: Mapping[Instrument, DailySeries],
    universe: PartChoice,
    choice: PartChoice,
    number: int,
) -> PartChoice:
    part = find_part(PartKind.FEATURE, choice.name)
    info = ToolColumnInfo(
        # 열의 차례(이름순)가 본래 실험과 같도록 툴 ID를 차례로 준다.
        tool=f"{number:064x}",
        params=choice.params,
        calculation="3" * 64,
        universe=universe,
        universe_revision=find_part(PartKind.UNIVERSE, universe.name).revision,
        market=Market.KR,
        window=part.window(choice.params),
    )
    calendar = Calendar(DAYS)
    tracks = {stock: StockTrack(aligned) for stock, aligned in align_all(calendar, series).items()}
    days = DAYS[146:290]
    candidates = universe_candidates(DAYS, series, days, universe=universe, limit=30)
    made = [
        ToolColumnDay(
            day=day,
            fingerprint=hashlib.sha256(str(day).encode()).hexdigest(),
            values={
                stock: part.compute(
                    StockHistory(tracks[stock], calendar.position(day), info.window), choice.params
                )
                for stock in candidates[day]
            },
        )
        for day in days
    ]
    return info.choice(write_tool_column(folder, info, made, expected_days=days))


def _with_columns(
    experiment: Experiment, folder: Path, series: Mapping[Instrument, DailySeries]
) -> tuple[Experiment, dict[str, str]]:
    """통계량을 모두 열 파일에서 읽는 같은 실험과, 본래 열 이름마다의 새 이름."""
    document = json.loads(experiment_to_json(experiment))
    names, features = {}, []
    for number, choice in enumerate(experiment.features):
        # 통계량은 실험 안에서 이름과 설정값(key가 먼저)의 차례로 놓이므로 아래에서 이름으로 견준다.
        stored = _store(folder, series, experiment.universe, choice, number)
        features.append({"name": stored.name, "params": dict(stored.params)})
        names[_column(choice)] = _column(stored)
    document["features"] = features
    return experiment_from_json(json.dumps(document)), names


def _column(choice: PartChoice) -> str:
    return find_part(PartKind.FEATURE, choice.name).column(choice.params)


class TestExperimentWithToolColumns:
    """열을 읽는 실험.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """

    def test_old_ids_do_not_change(self, experiment_document: dict[str, Any]) -> None:
        # 이 길이 생기기 전의 코드로 계산한 ID다.
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert experiment.id == "0dfad0245a0359e63d78368f3be5b404f7413f310fce378fa0353e249d2ea4b4"
        assert not experiment.uses_tool_columns
        assert experiment.tool_columns == ()

    def test_same_training_and_predictions(
        self, tmp_path: Path, original: Experiment, series: dict[Instrument, DailySeries]
    ) -> None:
        stored, names = _with_columns(original, tmp_path, series)
        assert stored.uses_tool_columns
        assert len(stored.tool_columns) == 4
        assert stored.window == original.window
        assert stored.data == original.data
        assert stored.id != original.id
        assert experiment_from_json(experiment_to_json(stored)) == stored
        columns = read_tool_columns(tmp_path, stored.features)
        period: dict[str, Any] = {"start": DAYS[146], "end": DAYS[249], "version": "1.0.0"}
        before = train_experiment(original, DAYS, series, **period)
        after = train_experiment(stored, DAYS, series, tool_columns=columns, **period)
        # 열의 차례가 달라 합의 끝자리만 다를 수 있다. 열의 값은 아래에서 꼭 같은지 본다.
        old = before.fitted.coefficients
        new = after.fitted.coefficients
        assert {names.get(name, name) for name in old} == set(new)
        for name, value in old.items():
            assert new[names.get(name, name)] == pytest.approx(value, rel=1e-9)
        # 모델을 저장하고 읽을 때는 열 파일이 필요 없다.
        save_experiment_model(after, tmp_path / "model")
        loaded = load_experiment_model(tmp_path / "model")
        assert loaded.experiment == stored
        days = DAYS[250:280]
        old_rows = compute_experiment_features(original, DAYS, series, days, rates=RATES)
        new_rows = compute_experiment_features(
            stored, DAYS, series, days, rates=RATES, tool_columns=columns
        )
        for day in days:
            assert list(new_rows[day]) == list(old_rows[day])
            assert len(new_rows[day]) == 20
            for stock, row in old_rows[day].items():
                renamed = {names.get(name, name): value for name, value in row.items()}
                assert renamed == new_rows[day][stock]
            as_of = datetime.combine(day, time(20, 30), tzinfo=Market.KR.timezone)
            one = before.predict(Observation(as_of=as_of, features=old_rows[day]))
            two = loaded.predict(Observation(as_of=as_of, features=new_rows[day]))
            assert one.predictions.keys() == two.predictions.keys()
            for stock, prediction in one.predictions.items():
                assert two.predictions[stock].value == pytest.approx(
                    prediction.value, rel=1e-9, abs=1e-12
                )

    def test_refuses_without_the_columns(
        self, tmp_path: Path, original: Experiment, series: dict[Instrument, DailySeries]
    ) -> None:
        stored, _ = _with_columns(original, tmp_path, series)
        with pytest.raises(ToolColumnError, match="was not given"):
            compute_experiment_features(stored, DAYS, series, DAYS[250:251], rates=RATES)
        with pytest.raises(ToolColumnError, match="was not given"):
            train_experiment(
                stored, DAYS, series, start=DAYS[146], end=DAYS[249], version="1.0.0"
            )
        columns = read_tool_columns(tmp_path, stored.features)
        with pytest.raises(ToolColumnError, match="has no day"):
            compute_experiment_features(
                stored, DAYS, series, DAYS[285:295], rates=RATES, tool_columns=columns
            )

    def test_every_param_is_in_the_id(self, original: Experiment) -> None:
        document = json.loads(experiment_to_json(original))
        params: dict[str, Any] = {
            "tool": "1" * 64,
            "key": "2" * 64,
            "sha256": "3" * 64,
            "window": 20,
        }

        def id_with(**changes: Any) -> str:
            document["features"][0] = {"name": "tool_column", "params": params | changes}
            return experiment_from_json(json.dumps(document)).id

        other = "4" * 64
        ids = {id_with(), id_with(sha256=other), id_with(tool=other), id_with(key=other)}
        assert len(ids | {id_with(window=30)}) == 5
        for wrong in ({"sha256": "X" * 64}, {"sha256": 3}, {"window": 0}, {"path": "/x"}):
            with pytest.raises(ExperimentError):
                id_with(**wrong)
