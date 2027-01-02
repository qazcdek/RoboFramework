"""공개된 시계열 예측 모델(Chronos-2, Chronos-3, Kronos)을 지수 예측 인터페이스로 잇는다.

무거운 패키지는 선택 의존성이고 부를 때 가져온다. 판을 고정하고 safetensors만 읽으며 원격 코드를 실행하지 않는다.

@doc: knowledge/semantic/design/Models.md#162-공개-모델
"""

import bisect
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
_WEIGHT_FILES = ("config.json", "model.safetensors")
# 공식 저장소의 일봉 추가학습 설정(finetune/config.py의 lookback_window). 결과를 보고 고르지 않는다(E1090).
# @doc: knowledge/semantic/design/Models.md#162-공개-모델
KRONOS_CONTEXT = 90
# 공식 KronosPredictor의 기본 max_context. 예측 끝에 마지막 이만큼의 토큰만 되살리므로, 넣은 길이와 예측 길이의
# 합이 이것을 넘으면 되살린 마지막 종가가 reconstruct_last_close와 달라진다(E1090).
# @doc: knowledge/semantic/design/Models.md#162-공개-모델
KRONOS_MAX_CONTEXT = 512
_KRONOS_PRICES = ("open", "high", "low", "close")
_KRONOS_COLUMNS = (*_KRONOS_PRICES, "volume", "amount")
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
    "kronos-small-anchored": FoundationSpec(
        name="kronos-small-anchored",
        family="kronos",
        repo="NeoQuasar/Kronos-small",
        revision="901c26c1332695a2a8f243eb2f37243a37bea320",
        license="MIT",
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


_BAR_PRICES = ("open", "high", "low", "close")


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyBars:
    """한 종목의 원주가 일봉(날짜 순). amount는 없으면 None이다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """

    days: tuple[datetime.date, ...]
    open: tuple[float, ...]
    high: tuple[float, ...]
    low: tuple[float, ...]
    close: tuple[float, ...]
    volume: tuple[float, ...]
    amount: tuple[float, ...] | None = None

    def __post_init__(self) -> None:
        count = len(self.days)
        if count == 0:
            raise ValueError("bars must not be empty")
        columns = [self.open, self.high, self.low, self.close, self.volume]
        if self.amount is not None:
            columns.append(self.amount)
        if any(len(column) != count for column in columns):
            raise ValueError("every bar column must have one value per day")
        if any(later <= earlier for earlier, later in zip(self.days, self.days[1:], strict=False)):
            raise ValueError("bar days must be strictly increasing")
        for number in range(count):
            prices = (self.open[number], self.high[number], self.low[number], self.close[number])
            if not all(math.isfinite(value) and value > 0 for value in prices):
                raise ValueError(f"bar prices on {self.days[number]} must be positive")
            if self.high[number] < max(prices) or self.low[number] > min(prices):
                raise ValueError(f"bar on {self.days[number]} has high or low outside its prices")
            if not (math.isfinite(self.volume[number]) and self.volume[number] >= 0):
                raise ValueError(f"volume on {self.days[number]} must not be negative")

    def until(self, day: datetime.date) -> int:
        """day의 봉의 자리. 그날의 봉이 없으면 ValueError(앞의 봉으로 대신하지 않는다)."""
        place = bisect.bisect_right(self.days, day) - 1
        if place < 0 or self.days[place] != day:
            raise ValueError(f"there is no bar on {day}; bars are needed for every forecast day")
        return place

    def scaled_after(self, day: datetime.date, factor: float) -> "DailyBars":
        """day 뒤의 봉의 모든 열에 factor를 곱한 사본(엿보기 검사용)."""

        def scale(column: tuple[float, ...]) -> tuple[float, ...]:
            return tuple(v * factor if d > day else v for d, v in zip(self.days, column, strict=True))

        return DailyBars(
            days=self.days,
            open=scale(self.open),
            high=scale(self.high),
            low=scale(self.low),
            close=scale(self.close),
            volume=scale(self.volume),
            amount=None if self.amount is None else scale(self.amount),
        )


def read_bars(path: Path) -> DailyBars:
    """열이 day, open, high, low, close, volume(있으면 amount)인 원주가 일봉 Parquet을 읽는다.

    adjusted 열에 참인 줄이 있으면(수정주가) ValueError.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    names = set(table.column_names)
    missing = {"day", *_BAR_PRICES, "volume"} - names
    if missing:
        raise ValueError(f"{path} lacks bar columns {sorted(missing)}")
    if "adjusted" in names and any(table.column("adjusted").to_pylist()):
        raise ValueError(f"{path} holds adjusted prices; use the raw prices traded on each day")
    rows = sorted(
        zip(
            table.column("day").to_pylist(),
            *(table.column(name).to_pylist() for name in (*_BAR_PRICES, "volume")),
            table.column("amount").to_pylist() if "amount" in names else [None] * table.num_rows,
            strict=True,
        )
    )
    days = [row[0].date() if isinstance(row[0], datetime.datetime) else row[0] for row in rows]
    has_amount = "amount" in names
    return DailyBars(
        days=tuple(days),
        open=tuple(float(row[1]) for row in rows),
        high=tuple(float(row[2]) for row in rows),
        low=tuple(float(row[3]) for row in rows),
        close=tuple(float(row[4]) for row in rows),
        volume=tuple(float(row[5]) for row in rows),
        amount=tuple(float(row[6]) for row in rows) if has_amount else None,
    )


def read_holidays(path: Path) -> frozenset[datetime.date]:
    """줄마다 YYYY-MM-DD인 휴장일 목록. 빈 줄과 #으로 시작하는 줄은 건너뛴다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    days = set()
    for line in Path(path).read_text().splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            days.add(datetime.date.fromisoformat(text))
    return frozenset(days)


def future_trading_days(
    last: datetime.date, count: int, holidays: frozenset[datetime.date] = frozenset()
) -> list[datetime.date]:
    """last 다음의 평일 가운데 휴장일이 아닌 날 count개. 그날 알 수 있는 달력만 쓴다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    days = []
    day = last
    while len(days) < count:
        day += datetime.timedelta(days=1)
        if day.weekday() < 5 and day not in holidays:
            days.append(day)
    return days


def reconstruct_last_close(predictor: Any, frame: Any) -> float:
    """토크나이저가 되살린 마지막 날 종가. 예측에 넣는 것과 같은 봉으로 predictor와 같은 정규화를 한다.

    열은 시가·고가·저가·종가·거래량·거래대금이고, 거래대금이 없으면 predictor처럼 거래량 × 네 가격의 평균이다.
    단정밀도로 열마다 (x − 평균) ÷ (표준편차 + 1e-5)로 바꾸고 ±clip에서 자른 뒤, tokenizer.encode(half=True)와
    tokenizer.decode(half=True)로 되살리고 정규화를 되돌린다. 토크나이저는 앞만 보므로(인과) predictor가
    예측 끝에 입력과 생성 토큰을 함께 되살린 값의 입력 부분과 같다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    numpy = _import("numpy", "the Kronos requirements")
    torch = _import("torch", "torch")
    frame = frame.copy()
    if "amount" not in frame.columns:
        frame["amount"] = frame["volume"] * frame[list(_KRONOS_PRICES)].mean(axis=1)
    values = frame[list(_KRONOS_COLUMNS)].values.astype(numpy.float32)
    mean, std = numpy.mean(values, axis=0), numpy.std(values, axis=0)
    clip = float(getattr(predictor, "clip", 5))
    normal = numpy.clip((values - mean) / (std + 1e-5), -clip, clip)
    tokenizer = predictor.tokenizer
    with torch.no_grad():
        tensor = torch.from_numpy(numpy.asarray(normal[numpy.newaxis, :], dtype=numpy.float32))
        tensor = tensor.to(getattr(predictor, "device", "cpu"))
        tokens = tokenizer.encode(tensor, half=True)
        decoded = tokenizer.decode(tokens, half=True)
    restored = decoded.detach().cpu().numpy()[0] * (std + 1e-5) + mean
    close = float(restored[-1, _KRONOS_COLUMNS.index("close")])
    if not math.isfinite(close) or close <= 0:
        raise ValueError(f"the tokenizer restored a last close of {close}")
    return close


class KronosForecaster(IndexForecaster):
    """Kronos. 그날까지의 ETF 원주가 봉 최근 context개와 진짜 날짜를 넣어 같은 날을 samples번 뽑는다.

    history의 길이로 그날(index_days의 자리)을 찾는다. 그날까지의 봉이 context개보다 모자라면 멈춘다.
    평균은 경로마다 ln(ETF 예측 종가_h ÷ 기준 가격)의 평균, 표준편차는 경로들의 표준편차다. 기준 가격은
    anchored가 거짓이면 그날 진짜 ETF 종가, 참이면 reconstruct가 준 토크나이저가 되살린 종가다.
    predictor는 공식 저장소의 KronosPredictor처럼 predict_batch(df_list, x_timestamp_list, y_timestamp_list,
    pred_len=, T=, top_p=, sample_count=, verbose=)를 가진 것이다. runs(사전)를 함께 주면 같은 날과 같은
    입력의 경로와 되살린 종가를 나눠 써 두 방식을 재도 뽑기는 한 번이다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """

    def __init__(
        self,
        name: str,
        predictor: Any,
        *,
        bars: DailyBars,
        index_days: Sequence[datetime.date],
        holidays: frozenset[datetime.date] = frozenset(),
        samples: int = 100,
        seed: int = 0,
        context: int = KRONOS_CONTEXT,
        anchored: bool = False,
        reconstruct: Any = None,
        runs: dict[Any, Any] | None = None,
        remember: bool = True,
    ) -> None:
        if not isinstance(bars, DailyBars):
            raise ValueError("Kronos needs the daily bars; closes are not filled in for them")
        if isinstance(samples, bool) or not isinstance(samples, int) or samples < 2:
            raise ValueError(f"samples must be an int of at least 2, got {samples!r}")
        if isinstance(context, bool) or not isinstance(context, int) or context < 2:
            raise ValueError(f"context must be an int of at least 2, got {context!r}")
        self.name = name
        self.predictor = predictor
        self.bars = bars
        self.index_days = tuple(index_days)
        self.holidays = frozenset(holidays)
        self.samples = samples
        self.seed = seed
        self.context = context
        self.anchored = anchored
        self.reconstruct = reconstruct if reconstruct is not None else (
            lambda frame: reconstruct_last_close(predictor, frame)
        )
        self.runs: dict[Any, Any] = {} if runs is None else runs
        self.remember = remember

    def without_memory(self) -> "KronosForecaster":
        """경로와 되살린 종가를 기억하지 않는 사본. 엿보기 검사가 써서 앞 호출의 상태가 섞이는 잘못을 잡는다."""
        return self._copy(self.bars, runs={}, remember=False)

    def future_changed(self, origin: int, factor: float) -> "KronosForecaster":
        """그날(origin 자리의 날) 뒤의 봉의 모든 열을 factor배로 바꾼 사본. 엿보기 검사가 쓴다."""
        return self._copy(self.bars.scaled_after(self.index_days[origin], factor), runs=self.runs, remember=self.remember)

    def _copy(self, bars: DailyBars, *, runs: dict[Any, Any], remember: bool) -> "KronosForecaster":
        copy = type(self)(
            self.name,
            self.predictor,
            bars=bars,
            index_days=self.index_days,
            holidays=self.holidays,
            samples=self.samples,
            seed=self.seed,
            context=self.context,
            anchored=self.anchored,
            reconstruct=self.reconstruct,
            runs=runs,
            remember=remember,
        )
        return copy

    def _frame(self, day: datetime.date) -> tuple[Any, Any, float, int]:
        pandas = _import("pandas", "the Kronos requirements")
        place = self.bars.until(day)
        if place + 1 < self.context:
            first = self.bars.days[self.context - 1] if len(self.bars.days) >= self.context else None
            raise ValueError(
                f"{self.name} needs {self.context} bars up to {day}, has {place + 1}; "
                f"start at {first} or later (--skip or --start)"
            )
        window = slice(place + 1 - self.context, place + 1)
        columns = {
            "open": self.bars.open[window],
            "high": self.bars.high[window],
            "low": self.bars.low[window],
            "close": self.bars.close[window],
            "volume": self.bars.volume[window],
        }
        if self.bars.amount is not None:
            columns["amount"] = self.bars.amount[window]
        frame = pandas.DataFrame(columns)
        stamps = pandas.Series(pandas.to_datetime(list(self.bars.days[window])))
        return frame, stamps, self.bars.close[place], place

    def _run(self, day: datetime.date, longest: int) -> tuple[Any, list[tuple[float, ...]], float, Any]:
        """그날의 경로(종가들). 같은 입력이면 runs에서 꺼낸다. (frame, 경로들, 진짜 마지막 종가, 열쇠)."""
        pandas = _import("pandas", "the Kronos requirements")
        limit = getattr(self.predictor, "max_context", None)
        if isinstance(limit, int) and self.context + longest > limit:
            raise ValueError(
                f"{self.name}: input {self.context} + forecast {longest} bars exceed max_context {limit}; "
                "the predictor would restore only the last tokens and the restored last close would differ"
            )
        frame, stamps, last, _ = self._frame(day)
        future_days = future_trading_days(day, longest, self.holidays)
        digest = hashlib.sha256()
        digest.update(frame.to_numpy(dtype="float64").tobytes())
        digest.update(",".join(map(str, frame.columns)).encode())
        digest.update(",".join(str(t.date()) for t in stamps).encode())
        key = (day, longest, self.samples, self.seed, tuple(future_days), digest.hexdigest())
        if not self.remember:
            self.runs.clear()
        if ("paths", key) not in self.runs:
            torch = sys.modules.get("torch")
            if torch is not None:
                torch.manual_seed(self.seed)
            future = pandas.Series(pandas.to_datetime(future_days))
            paths = self.predictor.predict_batch(
                [frame] * self.samples,
                [stamps] * self.samples,
                [future] * self.samples,
                pred_len=longest,
                T=1.0,
                top_p=0.9,
                sample_count=1,
                verbose=False,
            )
            if len(paths) != self.samples:
                raise ValueError(f"{self.name} returned {len(paths)} paths, need {self.samples}")
            self.runs[("paths", key)] = [tuple(float(v) for v in path["close"].iloc[:longest]) for path in paths]
        return frame, self.runs[("paths", key)], last, key

    def _base(self, frame: Any, last: float, key: Any) -> float:
        if not self.anchored:
            return last
        if ("restored", key) not in self.runs:
            self.runs[("restored", key)] = float(self.reconstruct(frame))
        return self.runs[("restored", key)]

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        longest = max(horizons)
        results = []
        for history in histories:
            origin = len(history) - 1
            if origin >= len(self.index_days):
                raise ValueError("index_days must cover every forecast day")
            frame, paths, last, key = self._run(self.index_days[origin], longest)
            base = self._base(frame, last, key)
            result = {}
            for horizon in horizons:
                values = [math.log(path[horizon - 1] / base) for path in paths]
                mean = math.fsum(values) / len(values)
                spread = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (len(values) - 1))
                result[horizon] = IndexForecast(mean=mean, std=max(spread, 1e-9))
            results.append(result)
        return results


# build가 만든 Kronos predictor와 그 경로 기억. 두 방식(kronos-small, -anchored)이 함께 쓴다.
_KRONOS_SHARED: dict[tuple[str, ...], tuple[Any, dict[Any, Any]]] = {}


def build(
    name: str,
    *,
    models_dir: Path | None,
    kronos_source: Path | None = None,
    device: str = "auto",
    batch_size: int = 1,
    bars: DailyBars | None = None,
    index_days: Sequence[datetime.date] = (),
    holidays: frozenset[datetime.date] = frozenset(),
    samples: int = 100,
) -> IndexForecaster:
    """이름의 공개 모델을 고정한 판으로 받아 만든다. 패키지가 없으면 MissingPackageError.

    Kronos는 bars(ETF 원주가 일봉)와 index_days(지수 종가의 날)가 있어야 한다. kronos-small과
    kronos-small-anchored는 같은 가중치이므로 predictor와 경로 기억을 함께 쓴다.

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
    if bars is None:
        raise ValueError("--bars is needed for Kronos: raw daily bars of ETF 069500; closes are not filled in")
    if kronos_source is None:
        raise ValueError(
            f"--kronos-source is needed: a checkout of {spec.code_repo} at {spec.code_revision}"
        )
    _import("torch", "torch")
    shared_key = (
        str(Path(models_dir).resolve()), str(Path(kronos_source).resolve()), device,
        spec.repo, spec.revision, str(spec.tokenizer_revision), str(spec.code_revision),
    )
    if shared_key not in _KRONOS_SHARED:
        weights = fetch_weights(spec.repo, spec.revision, models_dir)
        tokenizer_weights = fetch_weights(str(spec.tokenizer_repo), str(spec.tokenizer_revision), models_dir)
        module = _kronos_module(Path(kronos_source), str(spec.code_revision))
        tokenizer = module.KronosTokenizer.from_pretrained(str(tokenizer_weights))
        model = module.Kronos.from_pretrained(str(weights))
        predictor = module.KronosPredictor(model, tokenizer, device=_device(device), max_context=KRONOS_MAX_CONTEXT)
        _KRONOS_SHARED[shared_key] = (predictor, {})
    predictor, runs = _KRONOS_SHARED[shared_key]
    return KronosForecaster(
        name, predictor, bars=bars, index_days=index_days, holidays=holidays, samples=samples,
        anchored=name.endswith("-anchored"), runs=runs,
    )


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
