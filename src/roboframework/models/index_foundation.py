"""공개된 시계열 예측 모델(Chronos-2, Chronos-3, Kronos)을 지수 예측 인터페이스로 잇는다.

무거운 패키지는 선택 의존성이고 부를 때 가져온다. 판을 고정하고 safetensors만 읽으며 원격 코드를 실행하지 않는다.

@doc: knowledge/semantic/design/Models.md#162-공개-모델
"""

import datetime
import hashlib
import importlib
import json
import math
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .index_forecast import IndexForecast, IndexForecaster

_Z90 = 1.2815515655446004
_QUANTILES = (0.1, 0.5, 0.9)
_CHRONOS_CONTEXT = 2048
_KRONOS_CONTEXT = 512
_WEIGHT_FILES = ("config.json", "model.safetensors")
_PICKLE_SUFFIXES = (".bin", ".pt", ".pth", ".pkl", ".ckpt")


class MissingPackageError(ImportError):
    """공개 모델에 필요한 패키지가 없다. 무엇을 깔아야 하는지 밝힌다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class FoundationSpec:
    """공개 모델 하나의 고정한 판과 출처.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """

    name: str
    family: str
    repo: str
    revision: str
    license: str
    training_end: datetime.date | None
    source: str
    tokenizer_repo: str | None = None
    tokenizer_revision: str | None = None
    code_repo: str | None = None
    code_revision: str | None = None

    def to_json(self) -> dict[str, Any]:
        """JSON에 쓸 값."""
        return {
            "repo": self.repo,
            "revision": self.revision,
            "license": self.license,
            "training_end": None if self.training_end is None else self.training_end.isoformat(),
            "source": self.source,
            "tokenizer_repo": self.tokenizer_repo,
            "tokenizer_revision": self.tokenizer_revision,
            "code_repo": self.code_repo,
            "code_revision": self.code_revision,
        }


# 모델 카드와 논문에서 확인한 판(2026-12-25). 바꾸면 Models.md 16.2의 표도 바꾼다.
# @doc: knowledge/semantic/design/Models.md#162-공개-모델
FOUNDATION_MODELS: Mapping[str, FoundationSpec] = {
    "chronos-2": FoundationSpec(
        name="chronos-2",
        family="chronos2",
        repo="amazon/chronos-2",
        revision="915ec4364a8c2ad819c5cbfaf17fb092943969b0",
        license="Apache-2.0",
        training_end=None,
        source="https://huggingface.co/amazon/chronos-2, https://arxiv.org/abs/2510.15821",
    ),
    "chronos-3-base": FoundationSpec(
        name="chronos-3-base",
        family="chronos3",
        repo="amazon/chronos-3-base",
        revision="b65dbfd2bd25406babf520e5da5a13a5e94beca2",
        license="Apache-2.0",
        training_end=datetime.date(2025, 1, 15),
        source="https://huggingface.co/amazon/chronos-3-base (TRAINING_DATA.md)",
    ),
    "kronos-small": FoundationSpec(
        name="kronos-small",
        family="kronos",
        repo="NeoQuasar/Kronos-small",
        revision="901c26c1332695a2a8f243eb2f37243a37bea320",
        license="MIT",
        # 논문은 "2024년 6월까지"라고만 적었다. 그달의 끝으로 둔다.
        training_end=datetime.date(2024, 6, 30),
        source="https://github.com/shiyu-coder/Kronos, https://arxiv.org/abs/2508.02739",
        tokenizer_repo="NeoQuasar/Kronos-Tokenizer-base",
        tokenizer_revision="0e0117387f39004a9016484a186a908917e22426",
        code_repo="https://github.com/shiyu-coder/Kronos",
        code_revision="67b630e67f6a18c9e9be918d9b4337c960db1e9a",
    ),
}


def _import(module: str, install: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as error:
        raise MissingPackageError(f"{module} is needed: install {install} ({error})") from error


def check_weights_folder(folder: Path) -> Path:
    """config.json과 model.safetensors가 있고, 파이썬 파일과 pickle 가중치와 auto_map이 없는지 본다.

    어기면 ValueError.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    folder = Path(folder)
    for name in _WEIGHT_FILES:
        if not (folder / name).is_file():
            raise ValueError(f"{folder} has no {name}")
    for path in folder.rglob("*"):
        if path.suffix == ".py" or path.suffix in _PICKLE_SUFFIXES:
            raise ValueError(f"{folder} holds {path.name}; only config.json and safetensors are read")
    config = json.loads((folder / "config.json").read_text())
    if isinstance(config, dict) and "auto_map" in config:
        raise ValueError(f"{folder}/config.json asks for remote code (auto_map)")
    return folder


def verify_revision(folder: Path, revision: str) -> Path:
    """받아 둔 두 파일이 고정한 판의 것인지 snapshot_download가 남긴 기록으로 본다. 아니면 ValueError.

    기록(.cache/huggingface/download/<파일>.metadata)의 첫 줄 커밋 해시가 판과 같아야 하고,
    model.safetensors의 SHA-256이 둘째 줄 etag와 같아야 한다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    folder = Path(folder)
    again = f"delete {folder} and download it again"
    for name in _WEIGHT_FILES:
        record = folder / ".cache" / "huggingface" / "download" / f"{name}.metadata"
        if not record.is_file():
            raise ValueError(f"{folder} has no download record for {name}; {again}")
        lines = record.read_text().splitlines()
        if not lines or lines[0].strip() != revision:
            raise ValueError(f"{folder}/{name} is not from revision {revision}; {again}")
        if name == "model.safetensors":
            etag = lines[1].strip().strip('"') if len(lines) > 1 else ""
            digest = hashlib.sha256()
            with (folder / name).open("rb") as stream:
                for block in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(block)
            if digest.hexdigest() != etag:
                raise ValueError(f"{folder}/{name} does not match its recorded SHA-256; {again}")
    return folder


def fetch_weights(repo: str, revision: str, models_dir: Path) -> Path:
    """고정한 판의 config.json과 model.safetensors만 받는다. 이미 있으면 받지 않고 판을 확인한다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    folder = Path(models_dir) / repo.replace("/", "--") / revision
    if not all((folder / name).is_file() for name in _WEIGHT_FILES):
        hub = _import("huggingface_hub", "huggingface_hub")
        hub.snapshot_download(
            repo_id=repo, revision=revision, allow_patterns=list(_WEIGHT_FILES), local_dir=str(folder)
        )
    return verify_revision(check_weights_folder(folder), revision)


def _device(requested: str) -> str:
    from .devices import Library, choose_device

    return str(choose_device(Library.TORCH, None if requested == "auto" else requested).device)


class ChronosForecaster(IndexForecaster):
    """Chronos-2나 Chronos-3. 종가의 로그를 넣어 분위 0.1, 0.5, 0.9를 받는다.

    pipeline은 predict_df(df, prediction_length=, quantile_levels=, id_column=, timestamp_column=, target=)를
    가진 것이다. 평균은 predictions − 오늘의 로그 종가, 표준편차는 (분위 0.9 − 분위 0.1) ÷ (2 × 1.2816).
    서로 다른 날은 기본으로 한 번에 넣지 않는다(batch_size 1). Chronos-3은 함께 넣은 다른 날을 본다(E1048).

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """

    def __init__(self, name: str, pipeline: Any, *, batch_size: int = 1, context: int = _CHRONOS_CONTEXT) -> None:
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError(f"batch_size must be a positive int, got {batch_size!r}")
        self.name = name
        self.pipeline = pipeline
        self.batch_size = batch_size
        self.context = context

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        pandas = _import("pandas", "chronos-forecasting>=3.0")
        longest = max(horizons)
        results: list[dict[int, IndexForecast]] = []
        for first in range(0, len(histories), self.batch_size):
            batch = histories[first : first + self.batch_size]
            rows = []
            for item, history in enumerate(batch):
                logs = [math.log(value) for value in history[-self.context :]]
                # 거래일 간격과 상관없이 하루 간격의 가짜 날짜를 붙인다.
                stamps = pandas.date_range(end="2000-01-01", periods=len(logs), freq="D")
                rows.append(pandas.DataFrame({"item_id": item, "timestamp": stamps, "target": logs}))
            frame = pandas.concat(rows, ignore_index=True)
            predicted = self.pipeline.predict_df(
                frame,
                prediction_length=longest,
                quantile_levels=list(_QUANTILES),
                id_column="item_id",
                timestamp_column="timestamp",
                target="target",
            )
            for item, history in enumerate(batch):
                part = predicted[predicted["item_id"] == item].sort_values("timestamp")
                if len(part) < longest:
                    raise ValueError(f"{self.name} returned {len(part)} steps, need {longest}")
                last = math.log(history[-1])
                means = [float(value) for value in part["predictions"]]
                lows = [float(value) for value in part[_column(part, 0.1)]]
                highs = [float(value) for value in part[_column(part, 0.9)]]
                result = {}
                for horizon in horizons:
                    spread = (highs[horizon - 1] - lows[horizon - 1]) / (2 * _Z90)
                    result[horizon] = IndexForecast(
                        mean=means[horizon - 1] - last, std=max(spread, 1e-9)
                    )
                results.append(result)
        return results


def _column(frame: Any, level: float) -> Any:
    for column in frame.columns:
        try:
            if math.isclose(float(column), level):
                return column
        except (TypeError, ValueError):
            continue
    raise ValueError(f"the forecast has no {level} quantile column")


class KronosForecaster(IndexForecaster):
    """Kronos. 같은 날을 samples번 뽑아 ln(예측 종가_h ÷ 종가_t)의 평균과 표준편차를 낸다.

    predictor는 공식 저장소의 KronosPredictor처럼 predict_batch(df_list, x_timestamp_list,
    y_timestamp_list, pred_len=, T=, top_p=, sample_count=)를 가진 것이다. 시가·고가·저가는 종가로 채운다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """

    def __init__(
        self, name: str, predictor: Any, *, samples: int = 20, seed: int = 0, context: int = _KRONOS_CONTEXT
    ) -> None:
        self.name = name
        self.predictor = predictor
        self.samples = samples
        self.seed = seed
        self.context = context

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        pandas = _import("pandas", "the Kronos requirements")
        longest = max(horizons)
        torch = sys.modules.get("torch")
        results = []
        for history in histories:
            recent = list(history[-self.context :])
            stamps = pandas.Series(pandas.date_range(end="2000-01-01", periods=len(recent), freq="D"))
            future = pandas.Series(pandas.date_range(start="2000-01-02", periods=longest, freq="D"))
            frame = pandas.DataFrame({"open": recent, "high": recent, "low": recent, "close": recent})
            if torch is not None:
                torch.manual_seed(self.seed)
            paths = self.predictor.predict_batch(
                [frame] * self.samples,
                [stamps] * self.samples,
                [future] * self.samples,
                pred_len=longest,
                T=1.0,
                top_p=0.9,
                sample_count=1,
            )
            if len(paths) != self.samples:
                raise ValueError(f"{self.name} returned {len(paths)} paths, need {self.samples}")
            last = history[-1]
            result = {}
            for horizon in horizons:
                values = [math.log(float(path["close"].iloc[horizon - 1]) / last) for path in paths]
                mean = math.fsum(values) / len(values)
                spread = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / max(1, len(values) - 1))
                result[horizon] = IndexForecast(mean=mean, std=max(spread, 1e-9))
            results.append(result)
        return results


def build(
    name: str,
    *,
    models_dir: Path | None,
    kronos_source: Path | None = None,
    device: str = "auto",
    batch_size: int = 1,
) -> IndexForecaster:
    """이름의 공개 모델을 고정한 판으로 받아 만든다. 패키지가 없으면 MissingPackageError.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    spec = FOUNDATION_MODELS.get(name)
    if spec is None:
        raise ValueError(f"unknown foundation model {name}")
    if models_dir is None:
        raise ValueError("--models-dir is needed for foundation models")
    if spec.family in ("chronos2", "chronos3"):
        chronos = _import("chronos", "chronos-forecasting>=3.0")
        _import("torch", "torch")
        folder = fetch_weights(spec.repo, spec.revision, models_dir)
        kind = chronos.Chronos2Pipeline if spec.family == "chronos2" else chronos.Chronos3Pipeline
        pipeline = kind.from_pretrained(str(folder), device_map=_device(device))
        return ChronosForecaster(name, pipeline, batch_size=batch_size)
    if kronos_source is None:
        raise ValueError(
            f"--kronos-source is needed: a checkout of {spec.code_repo} at {spec.code_revision}"
        )
    _import("torch", "torch")
    weights = fetch_weights(spec.repo, spec.revision, models_dir)
    tokenizer_weights = fetch_weights(str(spec.tokenizer_repo), str(spec.tokenizer_revision), models_dir)
    module = _kronos_module(Path(kronos_source), str(spec.code_revision))
    tokenizer = module.KronosTokenizer.from_pretrained(str(tokenizer_weights))
    model = module.Kronos.from_pretrained(str(weights))
    predictor = module.KronosPredictor(model, tokenizer, device=_device(device), max_context=_KRONOS_CONTEXT)
    return KronosForecaster(name, predictor)


def _git(source: Path, *arguments: str) -> str:
    try:
        run = subprocess.run(
            ["git", "-C", str(source), *arguments], capture_output=True, text=True, check=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"cannot run git in {source}: {error}") from error
    return run.stdout


def check_kronos_source(source: Path, revision: str) -> Path:
    """Kronos 코드 폴더가 고정한 판(git rev-parse HEAD)이고 작업 트리가 깨끗한지 본다. 아니면 ValueError.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    source = Path(source)
    if not (source / "model" / "__init__.py").is_file():
        raise ValueError(f"{source} is not a Kronos checkout (no model/__init__.py)")
    head = _git(source, "rev-parse", "HEAD").strip()
    if head != revision:
        raise ValueError(f"{source} is at {head}, not the pinned {revision}")
    if _git(source, "status", "--porcelain").strip():
        raise ValueError(f"{source} has local changes; use a clean checkout of {revision}")
    return source


def _kronos_module(source: Path, revision: str) -> Any:
    """고정한 판의 깨끗한 Kronos 코드 폴더에서 model 모듈을 가져온다. 다른 model이 이미 있으면 거부한다."""
    check_kronos_source(source, revision)
    if "model" in sys.modules:
        raise ValueError("another module named model is already imported; run in a fresh process")
    for package in ("numpy", "pandas", "einops", "tqdm", "huggingface_hub", "safetensors"):
        _import(package, "the Kronos requirements (requirements.txt of the pinned revision)")
    sys.path.insert(0, str(source))
    try:
        return importlib.import_module("model")
    finally:
        sys.path.remove(str(source))
