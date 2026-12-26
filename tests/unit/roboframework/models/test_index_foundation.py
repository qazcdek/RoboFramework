"""공개 모델 잇기 테스트. 패키지와 모델은 가짜로 대신하고 아무것도 내려받지 않는다.

같은 프로세스에서 XGBoost와 PyTorch를 함께 쓰면 죽으므로 torch도 가짜로 둔다.

@doc: knowledge/semantic/design/Models.md#164-테스트
"""

import dataclasses
import datetime
import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from roboframework.models import index_foundation
from roboframework.models.index_forecast import IndexForecast, PeekingError, check_no_peeking
from roboframework.models.index_foundation import (
    FOUNDATION_MODELS,
    ChronosForecaster,
    KRONOS_CONTEXT,
    DailyBars,
    KronosForecaster,
    MissingPackageError,
    build,
    check_kronos_source,
    check_weights_folder,
    fetch_weights,
    future_trading_days,
    read_bars,
    read_holidays,
    verify_revision,
)

pandas = pytest.importorskip("pandas")

HISTORY = (100.0, 101.0, 102.5, 101.5, 103.0)


def write_snapshot(folder: Path, revision: str, config: dict[str, Any] | None = None) -> Path:
    """snapshot_download처럼 두 파일과 받은 기록(커밋 해시, etag)을 둔다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps(config or {"model_type": "t5"}))
    weights = b"\x00weights"
    (folder / "model.safetensors").write_bytes(weights)
    records = folder / ".cache" / "huggingface" / "download"
    records.mkdir(parents=True, exist_ok=True)
    (records / "config.json.metadata").write_text(f"{revision}\nabc\n1.0\n")
    (records / "model.safetensors.metadata").write_text(f"{revision}\n{hashlib.sha256(weights).hexdigest()}\n1.0\n")
    return folder


def weights_folder(models_dir: Path, repo: str, revision: str, config: dict[str, Any] | None = None) -> Path:
    """고정한 판으로 받아 둔 것처럼 폴더를 만든다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    return write_snapshot(models_dir / repo.replace("/", "--") / revision, revision, config)


def git_checkout(folder: Path, body: str) -> str:
    """model 모듈 하나를 커밋한 git 저장소를 만들고 HEAD를 돌려준다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    (folder / "model").mkdir(parents=True)
    (folder / "model" / "__init__.py").write_text(body)
    git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class FakeChronosPipeline:
    """predict_df를 가진 가짜. h번째 날의 로그 종가 = 오늘 + 0.001·h, 표준편차 0.01·√h.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    loaded: list[tuple[str, str]] = []

    @classmethod
    def from_pretrained(cls, path: str, device_map: str) -> "FakeChronosPipeline":
        cls.loaded.append((path, device_map))
        return cls()

    def predict_df(self, df, prediction_length, quantile_levels, id_column, timestamp_column, target):  # type: ignore[no-untyped-def]
        assert list(quantile_levels) == [0.1, 0.5, 0.9]
        rows = []
        for item, part in df.groupby(id_column):
            last = float(part[target].iloc[-1])
            for step in range(1, prediction_length + 1):
                centre = last + 0.001 * step
                half = 0.01 * math.sqrt(step) * 1.2815515655446004
                rows.append(
                    {
                        "item_id": item,
                        "timestamp": part[timestamp_column].iloc[-1] + pandas.Timedelta(days=step),
                        "target_name": "target",
                        "predictions": centre,
                        "0.1": centre - half,
                        "0.5": centre,
                        "0.9": centre + half,
                    }
                )
        return pandas.DataFrame(rows)


@pytest.fixture
def fake_torch(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """가짜 torch와 장치(cpu).

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    module = types.ModuleType("torch")
    module.seeds = []  # type: ignore[attr-defined]
    module.manual_seed = module.seeds.append  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", module)
    monkeypatch.setattr(index_foundation, "_device", lambda requested: "cpu")
    return module


class TestSpecs:
    """고정한 판과 출처.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_revisions_are_pinned(self) -> None:
        assert set(FOUNDATION_MODELS) == {"chronos-2", "chronos-3-base", "kronos-small", "kronos-small-anchored"}
        for spec in FOUNDATION_MODELS.values():
            assert re.fullmatch(r"[0-9a-f]{40}", spec.revision)
            assert spec.license in ("Apache-2.0", "MIT")
            assert spec.to_json()["revision"] == spec.revision
        kronos = FOUNDATION_MODELS["kronos-small"]
        assert re.fullmatch(r"[0-9a-f]{40}", str(kronos.tokenizer_revision))
        assert re.fullmatch(r"[0-9a-f]{40}", str(kronos.code_revision))
        # 두 방식은 같은 가중치, 토크나이저, 코드다. 길이는 공식 일봉 추가학습 설정의 90이다.
        anchored = FOUNDATION_MODELS["kronos-small-anchored"]
        assert dataclasses.replace(anchored, name="kronos-small") == kronos
        assert KRONOS_CONTEXT == 90


class TestMissingPackages:
    """패키지가 없으면 무엇을 깔지 밝히며 멈춘다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_chronos_missing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setitem(sys.modules, "chronos", None)
        with pytest.raises(MissingPackageError, match="chronos-forecasting"):
            build("chronos-2", models_dir=tmp_path)

    def test_hub_missing_when_downloading(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)
        with pytest.raises(MissingPackageError, match="huggingface_hub"):
            fetch_weights("amazon/chronos-2", "a" * 40, tmp_path)

    def test_arguments_are_needed(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="models-dir"):
            build("chronos-2", models_dir=None)
        with pytest.raises(ValueError, match="--bars"):
            build("kronos-small", models_dir=tmp_path)
        with pytest.raises(ValueError, match="kronos-source"):
            build("kronos-small", models_dir=tmp_path, bars=make_bars(weekdays(30)))
        with pytest.raises(ValueError):
            build("nonsense", models_dir=tmp_path)


class TestWeights:
    """고정한 판으로 받기와, 원격 코드나 pickle이 든 폴더의 거부.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_download_uses_the_pinned_revision(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        calls = []

        def snapshot_download(**arguments: Any) -> str:
            calls.append(arguments)
            return str(write_snapshot(Path(arguments["local_dir"]), arguments["revision"]))

        hub = types.ModuleType("huggingface_hub")
        hub.snapshot_download = snapshot_download  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
        folder = fetch_weights("amazon/chronos-2", "b" * 40, tmp_path)
        assert calls == [
            {
                "repo_id": "amazon/chronos-2",
                "revision": "b" * 40,
                "allow_patterns": ["config.json", "model.safetensors"],
                "local_dir": str(folder),
            }
        ]
        # 이미 있으면 다시 받지 않는다.
        fetch_weights("amazon/chronos-2", "b" * 40, tmp_path)
        assert len(calls) == 1

    def test_saved_weights_must_match_the_revision(self, tmp_path: Path) -> None:
        folder = weights_folder(tmp_path, "a/b", "c" * 40)
        assert verify_revision(folder, "c" * 40) == folder
        with pytest.raises(ValueError, match="not from revision"):
            verify_revision(folder, "d" * 40)
        (folder / "model.safetensors").write_bytes(b"changed")
        with pytest.raises(ValueError, match="SHA-256"):
            verify_revision(folder, "c" * 40)
        bare = tmp_path / "bare"
        bare.mkdir()
        (bare / "config.json").write_text("{}")
        (bare / "model.safetensors").write_bytes(b"\x00")
        with pytest.raises(ValueError, match="download record"):
            verify_revision(bare, "c" * 40)
        # 받아 둔 폴더가 다른 판이면 fetch_weights도 거부한다.
        other = tmp_path / "models"
        write_snapshot(other / "a--b" / ("e" * 40), "f" * 40)
        with pytest.raises(ValueError):
            fetch_weights("a/b", "e" * 40, other)

    def test_rejects_remote_code_and_pickles(self, tmp_path: Path) -> None:
        good = weights_folder(tmp_path, "a/good", "1")
        assert check_weights_folder(good) == good
        remote = weights_folder(tmp_path, "a/remote", "1", {"auto_map": {"AutoModel": "x.Model"}})
        with pytest.raises(ValueError, match="auto_map"):
            check_weights_folder(remote)
        code = weights_folder(tmp_path, "a/code", "1")
        (code / "modeling.py").write_text("print('hi')")
        with pytest.raises(ValueError):
            check_weights_folder(code)
        pickle = weights_folder(tmp_path, "a/pickle", "1")
        (pickle / "pytorch_model.bin").write_bytes(b"\x00")
        with pytest.raises(ValueError):
            check_weights_folder(pickle)
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(ValueError):
            check_weights_folder(empty)


class TestChronos:
    """가짜 chronos로 평균과 표준편차의 계산.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_one_day_per_call_by_default(self) -> None:
        calls = []

        class Counting(FakeChronosPipeline):
            def predict_df(self, df, **options):  # type: ignore[no-untyped-def]
                calls.append(df["item_id"].nunique())
                return super().predict_df(df, **options)

        forecaster = ChronosForecaster("chronos-3-base", Counting())
        assert forecaster.batch_size == 1
        forecaster.forecast_many([HISTORY, HISTORY[:3], HISTORY[:4]], (1,))
        assert calls == [1, 1, 1]
        with pytest.raises(ValueError):
            ChronosForecaster("chronos-3-base", Counting(), batch_size=0)

    def test_peeking_pipeline_is_caught_only_when_batched(self) -> None:
        class Peeking(FakeChronosPipeline):
            def predict_df(self, df, **options):  # type: ignore[no-untyped-def]
                frame = super().predict_df(df, **options)
                # 함께 넣은 모든 날의 마지막 값을 본다.
                shift = float(df.groupby("item_id")["target"].last().max()) - float(df["target"].iloc[-1])
                for column in ("predictions", "0.1", "0.5", "0.9"):
                    frame[column] = frame[column] + shift
                return frame

        closes = [100 * math.exp(0.01 * math.sin(i)) for i in range(60)]
        chosen = list(range(30, 60))
        with pytest.raises(PeekingError):
            check_no_peeking(ChronosForecaster("chronos-3-base", Peeking(), batch_size=64), closes, chosen)
        assert check_no_peeking(ChronosForecaster("chronos-3-base", Peeking()), closes, chosen)

    def test_mean_and_spread(self) -> None:
        forecaster = ChronosForecaster("chronos-2", FakeChronosPipeline(), batch_size=2)
        results = forecaster.forecast_many([HISTORY, HISTORY[:3], HISTORY[:4]])
        assert len(results) == 3
        for horizon in (1, 5, 20):
            assert results[0][horizon].mean == pytest.approx(0.001 * horizon)
            assert results[0][horizon].std == pytest.approx(0.01 * math.sqrt(horizon))

    def test_build_reads_the_pinned_folder(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        chronos = types.ModuleType("chronos")
        chronos.Chronos2Pipeline = FakeChronosPipeline  # type: ignore[attr-defined]
        chronos.Chronos3Pipeline = FakeChronosPipeline  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "chronos", chronos)
        FakeChronosPipeline.loaded.clear()
        spec = FOUNDATION_MODELS["chronos-3-base"]
        folder = weights_folder(tmp_path, spec.repo, spec.revision)
        forecaster = build("chronos-3-base", models_dir=tmp_path)
        assert FakeChronosPipeline.loaded == [(str(folder), "cpu")]
        assert forecaster.name == "chronos-3-base"
        assert isinstance(forecaster, ChronosForecaster) and forecaster.batch_size == 1
        assert build("chronos-3-base", models_dir=tmp_path, batch_size=8).batch_size == 8  # type: ignore[attr-defined]
        assert isinstance(forecaster.forecast_many([HISTORY], (1,))[0][1], IndexForecast)


def weekdays(count: int, first: datetime.date = datetime.date(2024, 1, 1)) -> list[datetime.date]:
    """first부터 평일 count개.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    days, day = [], first
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += datetime.timedelta(days=1)
    return days


def make_bars(days: list[datetime.date], amount: bool = True) -> DailyBars:
    """날마다 다른 시가·고가·저가·종가·거래량의 봉.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    closes = [30000 * math.exp(0.002 * i + 0.01 * math.sin(i)) for i in range(len(days))]
    return DailyBars(
        days=tuple(days),
        open=tuple(c * 0.998 for c in closes),
        high=tuple(c * 1.01 for c in closes),
        low=tuple(c * 0.99 for c in closes),
        close=tuple(closes),
        volume=tuple(1e6 + i for i in range(len(days))),
        amount=tuple(c * (1e6 + i) for i, c in enumerate(closes)) if amount else None,
    )


KRONOS_MODULE = '''
import math
import pandas


class KronosTokenizer:
    @classmethod
    def from_pretrained(cls, path):
        cls.path = path
        return cls()


class Kronos:
    @classmethod
    def from_pretrained(cls, path):
        cls.path = path
        return cls()


class KronosPredictor:
    seen = []

    def __init__(self, model, tokenizer, device, max_context):
        self.device = device
        self.max_context = max_context

    def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count, verbose):
        KronosPredictor.seen.append((df_list[0], x_timestamp_list[0], y_timestamp_list[0], len(df_list)))
        paths = []
        for number, frame in enumerate(df_list):
            last = float(frame["close"].iloc[-1])
            wobble = 0.01 if number % 2 else -0.01
            closes = [last * math.exp(0.001 * step + wobble) for step in range(1, pred_len + 1)]
            paths.append(pandas.DataFrame({"close": closes}))
        return paths
'''


class TestBars:
    """봉과 달력: 읽기, 거부, 앞날.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_future_days_skip_weekends_and_announced_holidays(self, tmp_path: Path) -> None:
        friday = datetime.date(2024, 5, 3)
        holidays_file = tmp_path / "holidays.txt"
        holidays_file.write_text("# 어린이날 대체\n2024-05-06\n\n")
        holidays = read_holidays(holidays_file)
        assert future_trading_days(friday, 3, holidays) == [
            datetime.date(2024, 5, 7), datetime.date(2024, 5, 8), datetime.date(2024, 5, 9)
        ]
        assert future_trading_days(friday, 1) == [datetime.date(2024, 5, 6)]

    def test_reading_and_refusing(self, tmp_path: Path) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        days = weekdays(5)
        bars = make_bars(days)
        columns = {
            "day": pa.array(list(reversed(days)), pa.date32()),
            "open": list(reversed(bars.open)), "high": list(reversed(bars.high)), "low": list(reversed(bars.low)),
            "close": list(reversed(bars.close)), "volume": list(reversed(bars.volume)),
        }
        pq.write_table(pa.table(columns), tmp_path / "b.parquet")
        read = read_bars(tmp_path / "b.parquet")
        assert read.days == tuple(days) and read.close == pytest.approx(bars.close) and read.amount is None
        pq.write_table(pa.table({**columns, "adjusted": [False, False, True, False, False]}), tmp_path / "a.parquet")
        with pytest.raises(ValueError, match="adjusted"):
            read_bars(tmp_path / "a.parquet")
        pq.write_table(pa.table({"day": columns["day"], "close": columns["close"]}), tmp_path / "c.parquet")
        with pytest.raises(ValueError, match="lacks"):
            read_bars(tmp_path / "c.parquet")
        with pytest.raises(ValueError):
            DailyBars(days=(days[0],), open=(1.0,), high=(0.5,), low=(0.4,), close=(1.0,), volume=(0.0,))
        with pytest.raises(ValueError, match="no bar"):
            bars.until(datetime.date(2023, 1, 2))


class TestKronos:
    """가짜 Kronos 모듈로 진짜 봉과 날짜를 넣은 예측.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    @staticmethod
    def _prepare(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str = KRONOS_MODULE) -> tuple[Path, Path]:
        source = tmp_path / "Kronos"
        head = git_checkout(source, body)
        for name in ("kronos-small", "kronos-small-anchored"):
            spec = dataclasses.replace(FOUNDATION_MODELS[name], code_revision=head)
            monkeypatch.setitem(FOUNDATION_MODELS, name, spec)  # type: ignore[arg-type]
        for package in ("einops", "tqdm", "huggingface_hub", "safetensors"):
            if importlib.util.find_spec(package) is None:
                monkeypatch.setitem(sys.modules, package, types.ModuleType(package))
        monkeypatch.delitem(sys.modules, "model", raising=False)
        models = tmp_path / "models"
        weights_folder(models, spec.repo, spec.revision)
        weights_folder(models, str(spec.tokenizer_repo), str(spec.tokenizer_revision))
        return source, models

    def test_build_and_forecast_with_real_bars(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        source, models = self._prepare(monkeypatch, tmp_path)
        days = weekdays(140)
        bars = make_bars(days)
        index = [300 * math.exp(0.01 * math.sin(i)) for i in range(140)]
        holidays = frozenset({datetime.date(2024, 5, 27)})
        try:
            forecaster = build(
                "kronos-small", models_dir=models, kronos_source=source, bars=bars, index_days=days,
                holidays=holidays, samples=10,
            )
            assert isinstance(forecaster, KronosForecaster) and forecaster.samples == 10
            assert forecaster.predictor.max_context == 512 and not forecaster.anchored
            (result,) = forecaster.forecast_many([index[:101]])
            seen = sys.modules["model"].KronosPredictor.seen
            frame, stamps, future, count = seen[-1]
            # 그날까지의 봉 최근 90개가 진짜 거래일과 함께 들어가고 앞날은 평일에서 휴장일을 뺀 날이다.
            assert count == 10 and len(frame) == 90
            assert list(frame.columns) == ["open", "high", "low", "close", "volume", "amount"]
            assert frame["high"].iloc[-1] == pytest.approx(bars.high[100])
            assert [t.date() for t in stamps] == days[11:101]
            assert [t.date() for t in future] == future_trading_days(days[100], 20, holidays)
            assert datetime.date(2024, 5, 27) not in [t.date() for t in future]
            # 기준 가격만 다른 두 번째 방식은 같은 predictor와 경로를 쓴다: 뽑기를 다시 하지 않는다.
            anchored = build(
                "kronos-small-anchored", models_dir=models, kronos_source=source, bars=bars, index_days=days,
                holidays=holidays, samples=10,
            )
            assert anchored.anchored and anchored.predictor is forecaster.predictor
            anchored.reconstruct = lambda frame: float(frame["close"].iloc[-1]) * math.exp(0.004)
            calls = len(seen)
            (moved,) = anchored.forecast_many([index[:101]])
            assert len(seen) == calls
            # Kronos도 엿보기 검사를 받는다: 함께 넣기와, 그날 뒤 봉의 모든 열을 바꾼 사본.
            assert check_no_peeking(forecaster, index, list(range(95, 140)))
            assert check_no_peeking(anchored, index, list(range(95, 140)))
        finally:
            sys.modules.pop("model", None)
        assert str(source) not in sys.path
        for horizon in (1, 5, 20):
            # 평균은 ETF 종가 기준: 절반은 +0.01, 절반은 −0.01이라 0.001·h이다.
            assert result[horizon].mean == pytest.approx(0.001 * horizon)
            assert result[horizon].std == pytest.approx(0.01 * math.sqrt(10 / 9))
            # 되살린 종가가 진짜보다 0.4% 높으면 등락은 그만큼 낮고 퍼짐은 같다.
            assert moved[horizon].mean == pytest.approx(0.001 * horizon - 0.004)
            assert moved[horizon].std == pytest.approx(result[horizon].std)
        assert fake_torch.seeds[0] == 0  # type: ignore[attr-defined]

    def test_missing_bar_day_stops(self, fake_torch: types.ModuleType) -> None:
        days = weekdays(140)
        bars = make_bars(days[:100] + days[101:])
        forecaster = KronosForecaster("kronos-small", object(), bars=bars, index_days=days, samples=4)
        with pytest.raises(ValueError, match="no bar"):
            forecaster.forecast_many([[1.0] * 101])
        with pytest.raises(ValueError, match="daily bars"):
            KronosForecaster("kronos-small", object(), bars=None, index_days=days)  # type: ignore[arg-type]

    def test_reading_future_bars_is_caught(self, fake_torch: types.ModuleType) -> None:
        class Predictor:
            def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count, verbose):  # type: ignore[no-untyped-def]
                last = float(df_list[0]["close"].iloc[-1])
                return [
                    pandas.DataFrame({"close": [last * math.exp(0.001 * s + 0.01 * (n % 2)) for s in range(1, pred_len + 1)]})
                    for n in range(len(df_list))
                ]

        class OffByOne(KronosForecaster):
            """그날 다음 날의 봉까지 넣는 잘못."""

            def _frame(self, day):  # type: ignore[no-untyped-def]
                frame, stamps, last, place = super()._frame(day)
                nxt = self.bars.days[min(place + 1, len(self.bars.days) - 1)]
                more, _, _, _ = super()._frame(nxt)
                return more, stamps, last, place

            def future_changed(self, origin, factor):  # type: ignore[no-untyped-def]
                copy = super().future_changed(origin, factor)
                copy.__class__ = OffByOne
                return copy

        days = weekdays(130)
        index = [300 * math.exp(0.01 * math.sin(i)) for i in range(130)]
        honest = KronosForecaster("kronos-small", Predictor(), bars=make_bars(days), index_days=days, samples=4)
        assert check_no_peeking(honest, index, list(range(95, 129)))
        leaky = OffByOne("kronos-small", Predictor(), bars=make_bars(days), index_days=days, samples=4)
        with pytest.raises(PeekingError):
            check_no_peeking(leaky, index, list(range(95, 129)))

    def test_days_with_fewer_than_90_bars_are_not_predicted(self, fake_torch: types.ModuleType) -> None:
        days = weekdays(120)
        forecaster = KronosForecaster("kronos-small", object(), bars=make_bars(days), index_days=days, samples=4)
        # 그날까지 봉이 89개면 짧은 입력으로 예측하지 않고 멈춘다. 90번째 봉의 날부터 시작하라고 알린다.
        with pytest.raises(ValueError, match=f"needs 90 bars up to {days[88]}, has 89; start at {days[89]}"):
            forecaster.forecast_many([[1.0] * 89])
        with pytest.raises(ValueError, match="context"):
            KronosForecaster("kronos-small", object(), bars=make_bars(days), index_days=days, context=1)

    def test_input_and_forecast_must_fit_in_max_context(self, fake_torch: types.ModuleType) -> None:
        class Short:
            max_context = 100

        days = weekdays(120)
        forecaster = KronosForecaster("kronos-small", Short(), bars=make_bars(days), index_days=days, samples=4)
        # 90 + 20 > 100이면 predictor가 마지막 100개만 되살려 되살린 종가가 달라지므로 멈춘다.
        with pytest.raises(ValueError, match="exceed max_context 100"):
            forecaster.forecast_many([[1.0] * 100])

    def test_state_from_earlier_calls_is_caught(self, fake_torch: types.ModuleType) -> None:
        class Stateful:
            """앞 호출의 마지막 종가가 다음 예측에 섞인다."""

            max_context = 512

            def __init__(self) -> None:
                self.previous = 0.0

            def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count, verbose):  # type: ignore[no-untyped-def]
                last = float(df_list[0]["close"].iloc[-1])
                drift = 0.001 + 1e-7 * self.previous
                self.previous = last
                return [
                    pandas.DataFrame({"close": [last * math.exp(drift * s + 0.01 * (n % 2)) for s in range(1, pred_len + 1)]})
                    for n in range(len(df_list))
                ]

        days = weekdays(130)
        index = [300 * math.exp(0.01 * math.sin(i)) for i in range(130)]
        forecaster = KronosForecaster("kronos-small", Stateful(), bars=make_bars(days), index_days=days, samples=4)
        # 기억이 미리 차 있어도 엿보기 검사는 기억을 끈 사본으로 보므로 잡는다.
        forecaster.forecast_many([index[: i + 1] for i in range(95, 129)])
        with pytest.raises(PeekingError):
            check_no_peeking(forecaster, index, list(range(95, 129)))
        assert forecaster.without_memory().remember is False and forecaster.remember

    @pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="torch가 없다(CI의 기본 설치)")
    def test_restored_close_matches_the_one_inside_the_forecast(self) -> None:
        # 공식 predictor처럼 예측 끝에 입력과 생성 토큰 가운데 마지막 max_context개만 되살리는 가짜로,
        # 그 안의 마지막 입력 날 종가가 reconstruct_last_close와 같은지(512) 다른지(90) 본다. 진짜 torch는 따로 돌린다.
        code = """
import numpy, pandas, torch
from roboframework.models.index_foundation import reconstruct_last_close

class Tokenizer:
    # 앞만 보고(인과) 창 안의 자리에 따라 값이 조금 바뀌는 토크나이저.
    def encode(self, x, half):
        return [torch.round(x * 4), torch.zeros_like(x)]
    def decode(self, tokens, half):
        place = torch.arange(tokens[0].size(1), dtype=torch.float32).reshape(1, -1, 1)
        return tokens[0] / 4 + 0.001 * place

class Predictor:
    tokenizer = Tokenizer()
    device = "cpu"
    clip = 5

    def __init__(self, max_context):
        self.max_context = max_context

    def restored_inside(self, frame, pred_len):
        # 공식 predict_batch와 auto_regressive_inference의 정규화와 마지막 되살리기만 흉내 낸다.
        frame = frame.copy()
        frame["amount"] = frame["volume"] * frame[["open", "high", "low", "close"]].mean(axis=1)
        x = frame[["open", "high", "low", "close", "volume", "amount"]].values.astype(numpy.float32)
        mean, std = numpy.mean(x, axis=0), numpy.std(x, axis=0)
        x = numpy.clip((x - mean) / (std + 1e-5), -self.clip, self.clip)
        tensor = torch.clip(torch.from_numpy(x[numpy.newaxis, :].astype(numpy.float32)), -self.clip, self.clip)
        tokens = self.tokenizer.encode(tensor, half=True)
        made = [t[:, -1:].repeat(1, pred_len, 1) for t in tokens]
        full = [torch.cat([t, m], dim=1) for t, m in zip(tokens, made)]
        total = x.shape[0] + pred_len
        start = max(0, total - self.max_context)
        z = self.tokenizer.decode([f[:, start:total] for f in full], half=True)
        restored = z.numpy()[0] * (std + 1e-5) + mean
        return float(restored[x.shape[0] - 1 - start, 3])

n = numpy.arange(90, dtype=numpy.float64)
close = 30000 * numpy.exp(0.002 * n + 0.01 * numpy.sin(n))
frame = pandas.DataFrame({"open": close * 0.998, "high": close * 1.01, "low": close * 0.99, "close": close,
                          "volume": 1e6 + n})
for size, same in ((512, True), (90, False)):
    predictor = Predictor(size)
    inside = predictor.restored_inside(frame, 20)
    mine = reconstruct_last_close(predictor, frame)
    assert (abs(inside - mine) <= 1e-6 * inside) is same, (size, inside, mine)
print("ok")
"""
        run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stderr
        assert run.stdout.strip() == "ok"

    def test_anchored_restores_once_per_day_from_the_same_input(self, fake_torch: types.ModuleType) -> None:
        class Predictor:
            calls = 0

            def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count, verbose):  # type: ignore[no-untyped-def]
                Predictor.calls += 1
                assert verbose is False
                last = float(df_list[0]["close"].iloc[-1])
                return [pandas.DataFrame({"close": [last * math.exp(0.002 * s) for s in range(1, pred_len + 1)]})] * len(df_list)

        restored: list[Any] = []

        def reconstruct(frame: Any) -> float:
            restored.append(frame)
            return float(frame["close"].iloc[-1]) * 0.995

        days = weekdays(130)
        bars = make_bars(days)
        index = [300.0] * 130
        runs: dict[Any, Any] = {}
        plain = KronosForecaster("kronos-small", Predictor(), bars=bars, index_days=days, samples=3, runs=runs)
        anchored = KronosForecaster(
            "kronos-small-anchored", plain.predictor, bars=bars, index_days=days, samples=3,
            anchored=True, reconstruct=reconstruct, runs=runs,
        )
        first = plain.forecast_many([index[:100], index[:101]])
        second = anchored.forecast_many([index[:100], index[:101]])
        again = anchored.forecast_many([index[:101]])
        # 뽑기는 날마다 한 번, 되살리기도 날마다 한 번이고 예측에 넣은 바로 그 봉을 받는다.
        assert Predictor.calls == 2 and len(restored) == 2
        assert len(restored[1]) == 90 and restored[1]["close"].iloc[-1] == pytest.approx(bars.close[100])
        assert again[0][1].mean == second[1][1].mean
        for plain_day, anchored_day in zip(first, second):
            assert plain_day[1].mean == pytest.approx(0.002)
            assert anchored_day[1].mean == pytest.approx(0.002 - math.log(0.995))

    @pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="torch가 없다(CI의 기본 설치)")
    def test_restoring_uses_the_predictor_normalization(self) -> None:
        # 진짜 torch는 XGBoost와 한 프로세스에 두면 죽으므로 따로 돌린다. 토크나이저는 1/4 눈금으로 반올림한다.
        code = """
import math, sys
import numpy, pandas, torch
from roboframework.models.index_foundation import reconstruct_last_close

class Tokenizer:
    def encode(self, x, half):
        assert half is True and x.dtype == torch.float32 and x.shape == (1, 90, 6)
        return [torch.round(x * 4), torch.zeros_like(x)]
    def decode(self, tokens, half):
        assert half is True
        return tokens[0] / 4

class Predictor:
    tokenizer = Tokenizer()
    device = "cpu"
    clip = 5

n = numpy.arange(90, dtype=numpy.float64)
close = 30000 * numpy.exp(0.002 * n + 0.01 * numpy.sin(n))
close[40] = close[40] * 3  # 잘리는 값이 하나 있게
frame = pandas.DataFrame({"open": close * 0.998, "high": close * 1.01, "low": close * 0.99, "close": close,
                          "volume": 1e6 + n})
got = reconstruct_last_close(Predictor(), frame)
full = frame.copy()
full["amount"] = full["volume"] * full[["open", "high", "low", "close"]].mean(axis=1)
x = full[["open", "high", "low", "close", "volume", "amount"]].values.astype(numpy.float32)
mean, std = x.mean(axis=0), x.std(axis=0)
z = numpy.clip((x - mean) / (std + 1e-5), -5, 5)
want = float((numpy.round(z * 4) / 4 * (std + 1e-5) + mean)[-1, 3])
assert abs(got - want) <= 1e-6 * want, (got, want)
assert got != close[-1]
print("ok")
"""
        run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stderr
        assert run.stdout.strip() == "ok"

    def test_source_must_be_the_clean_pinned_checkout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        source, models = self._prepare(monkeypatch, tmp_path)
        head = FOUNDATION_MODELS["kronos-small"].code_revision
        assert check_kronos_source(source, str(head)) == source
        with pytest.raises(ValueError, match="not the pinned"):
            check_kronos_source(source, "0" * 40)
        (source / "model" / "__init__.py").write_text(KRONOS_MODULE + "\n# changed\n")
        with pytest.raises(ValueError, match="local changes"):
            build("kronos-small", models_dir=models, kronos_source=source, bars=make_bars(weekdays(5)))

    def test_another_model_module_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        source, models = self._prepare(monkeypatch, tmp_path)
        monkeypatch.setitem(sys.modules, "model", types.ModuleType("model"))
        with pytest.raises(ValueError, match="another module named model"):
            build("kronos-small", models_dir=models, kronos_source=source, bars=make_bars(weekdays(5)))

    def test_not_a_checkout(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType) -> None:
        spec = FOUNDATION_MODELS["kronos-small"]
        weights_folder(tmp_path, spec.repo, spec.revision)
        weights_folder(tmp_path, str(spec.tokenizer_repo), str(spec.tokenizer_revision))
        with pytest.raises(ValueError, match="Kronos checkout"):
            build("kronos-small", models_dir=tmp_path, kronos_source=tmp_path / "nothing", bars=make_bars(weekdays(5)))
