"""공개 모델 잇기 테스트. 패키지와 모델은 가짜로 대신하고 아무것도 내려받지 않는다.

같은 프로세스에서 XGBoost와 PyTorch를 함께 쓰면 죽으므로 torch도 가짜로 둔다.

@doc: knowledge/semantic/design/Models.md#164-테스트
"""

import dataclasses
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
    KronosForecaster,
    MissingPackageError,
    build,
    check_kronos_source,
    check_weights_folder,
    fetch_weights,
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
        assert set(FOUNDATION_MODELS) == {"chronos-2", "chronos-3-base", "kronos-small"}
        for spec in FOUNDATION_MODELS.values():
            assert re.fullmatch(r"[0-9a-f]{40}", spec.revision)
            assert spec.license in ("Apache-2.0", "MIT")
            assert spec.to_json()["revision"] == spec.revision
        kronos = FOUNDATION_MODELS["kronos-small"]
        assert re.fullmatch(r"[0-9a-f]{40}", str(kronos.tokenizer_revision))
        assert re.fullmatch(r"[0-9a-f]{40}", str(kronos.code_revision))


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
        with pytest.raises(ValueError, match="kronos-source"):
            build("kronos-small", models_dir=tmp_path)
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
    def __init__(self, model, tokenizer, device, max_context):
        self.device = device
        self.max_context = max_context

    def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count):
        paths = []
        for number, frame in enumerate(df_list):
            last = float(frame["close"].iloc[-1])
            wobble = 0.01 if number % 2 else -0.01
            closes = [last * math.exp(0.001 * step + wobble) for step in range(1, pred_len + 1)]
            paths.append(pandas.DataFrame({"close": closes}))
        return paths
'''


class TestKronos:
    """가짜 Kronos 모듈로 평균과 표준편차의 계산.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    @staticmethod
    def _prepare(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str = KRONOS_MODULE) -> tuple[Path, Path]:
        source = tmp_path / "Kronos"
        head = git_checkout(source, body)
        spec = dataclasses.replace(FOUNDATION_MODELS["kronos-small"], code_revision=head)
        monkeypatch.setitem(FOUNDATION_MODELS, "kronos-small", spec)  # type: ignore[arg-type]
        for package in ("einops", "tqdm", "huggingface_hub", "safetensors"):
            if importlib.util.find_spec(package) is None:
                monkeypatch.setitem(sys.modules, package, types.ModuleType(package))
        monkeypatch.delitem(sys.modules, "model", raising=False)
        models = tmp_path / "models"
        weights_folder(models, spec.repo, spec.revision)
        weights_folder(models, str(spec.tokenizer_repo), str(spec.tokenizer_revision))
        return source, models

    def test_build_and_forecast(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        source, models = self._prepare(monkeypatch, tmp_path)
        try:
            forecaster = build("kronos-small", models_dir=models, kronos_source=source)
            assert isinstance(forecaster, KronosForecaster)
            (result,) = forecaster.forecast_many([HISTORY])
            # Kronos도 엿보기 검사를 받는다. 한 호출에 한 날만 넣어 통과한다.
            closes = [100 * math.exp(0.01 * math.sin(i)) for i in range(60)]
            assert check_no_peeking(forecaster, closes, list(range(30, 60)))
        finally:
            sys.modules.pop("model", None)
        assert str(source) not in sys.path
        for horizon in (1, 5, 20):
            # 절반은 +0.01, 절반은 −0.01을 더하므로 평균은 0.001·h이다.
            assert result[horizon].mean == pytest.approx(0.001 * horizon)
            assert result[horizon].std == pytest.approx(0.01 * math.sqrt(20 / 19))
        assert fake_torch.seeds[0] == 0  # type: ignore[attr-defined]

    def test_leaking_predictor_is_caught(self, fake_torch: types.ModuleType) -> None:
        class Leaky:
            """앞 호출의 종가를 기억해 다음 예측에 섞는다."""

            remembered = 0.0

            def predict_batch(self, df_list, x_timestamp_list, y_timestamp_list, pred_len, T, top_p, sample_count):  # type: ignore[no-untyped-def]
                last = float(df_list[0]["close"].iloc[-1])
                shift, Leaky.remembered = Leaky.remembered, last / 1000
                return [
                    pandas.DataFrame({"close": [last * math.exp(0.001 * s + shift + 0.01 * (n % 2)) for s in range(1, pred_len + 1)]})
                    for n in range(len(df_list))
                ]

        closes = [100 * math.exp(0.01 * math.sin(i)) for i in range(60)]
        with pytest.raises(PeekingError):
            check_no_peeking(KronosForecaster("kronos-small", Leaky(), samples=4), closes, list(range(30, 60)))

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
            build("kronos-small", models_dir=models, kronos_source=source)

    def test_another_model_module_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType
    ) -> None:
        source, models = self._prepare(monkeypatch, tmp_path)
        monkeypatch.setitem(sys.modules, "model", types.ModuleType("model"))
        with pytest.raises(ValueError, match="another module named model"):
            build("kronos-small", models_dir=models, kronos_source=source)

    def test_not_a_checkout(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_torch: types.ModuleType) -> None:
        spec = FOUNDATION_MODELS["kronos-small"]
        weights_folder(tmp_path, spec.repo, spec.revision)
        weights_folder(tmp_path, str(spec.tokenizer_repo), str(spec.tokenizer_revision))
        with pytest.raises(ValueError, match="Kronos checkout"):
            build("kronos-small", models_dir=tmp_path, kronos_source=tmp_path / "nothing")
