"""LLM 비용 한도: 부르기 전에 최악의 비용을 잡아 두고, 부른 뒤 실제 사용량으로 바꾸는 겉싸개와 그 기록.

기록은 여러 프로세스가 함께 쓰므로 잠근 채 읽고 셈하고 쓴다. 메시지 글, 응답 글, 키는 기록에 두지 않는다.

@doc: knowledge/semantic/design/Connectors.md#43-비용-한도
"""

import contextlib
import datetime as dt
import fcntl
import json
import os
import random
import re
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.llm.client import (
    Completion,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    Message,
    Usage,
)
from roboframework.llm.settings import (
    LLMSettings,
    ModelPrice,
    load_settings,
    require_model_name,
)

KST = ZoneInfo("Asia/Seoul")
_CALLER = re.compile(r"[A-Za-z0-9._-]{1,64}")
_MILLION = Decimal(1_000_000)
# 메시지마다 더하는 입력 토큰의 여유(역할 표시 등).
_PER_MESSAGE_TOKENS = 16
_COUNTS = ("input_tokens", "cached_input_tokens", "output_tokens", "thought_tokens")


def estimate_input_tokens(messages: tuple[Message, ...]) -> int:
    """입력 토큰의 넉넉한 어림. 토큰 수가 UTF-8 바이트 수를 넘지 않는다고 본다(추정).

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    return sum(len(message.content.encode("utf-8")) + _PER_MESSAGE_TOKENS for message in messages)


def cost_krw(usage: Usage, price: ModelPrice, krw_per_usd: Decimal) -> Decimal:
    """사용량의 원화 비용. 캐시에서 읽은 입력만 캐시 값으로 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    fresh = usage.input_tokens - usage.cached_input_tokens
    usd = (
        fresh * price.input
        + usage.cached_input_tokens * price.cached_input
        + usage.output_tokens * price.output
    ) / _MILLION
    return usd * krw_per_usd


@dataclass(frozen=True, slots=True, kw_only=True)
class Spent:
    """오늘과 이번 달(KST)에 쓴 원화. 잡아 둔 것을 포함한다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """

    day_krw: Decimal
    month_krw: Decimal


def _ledger_error(message: str) -> LLMBudgetError:
    return LLMBudgetError(message, kind=LLMFailure.LEDGER)


class CostLedger:
    """한 줄에 JSON 하나인 비용 기록. 잠근 채 읽고 셈하고 덧붙인다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """

    def __init__(self, path: Path) -> None:
        if not isinstance(path, Path):
            raise TypeError(f"path must be Path, got {type(path).__name__}")
        self.path = path
        self._lock_path = path.with_name(path.name + ".lock")

    def __repr__(self) -> str:
        return f"CostLedger({str(self.path)!r})"

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            raise _ledger_error(f"cannot open LLM cost ledger lock: {type(error).__name__}") from None
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def _read_lines(self) -> list[dict[str, object]]:
        # 잠근 채 부른다. 줄바꿈 없이 끊긴 마지막 줄(쓰다 꺼짐)은 잘라 낸다.
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return []
        except OSError as error:
            raise _ledger_error(f"cannot read LLM cost ledger: {type(error).__name__}") from None
        if raw and not raw.endswith(b"\n"):
            keep = raw.rfind(b"\n") + 1
            try:
                _check_row(json.loads(raw[keep:]))
            except (ValueError, TypeError, UnicodeDecodeError, KeyError):
                complete = False
            else:
                complete = True
            try:
                if complete:
                    # 줄바꿈만 빠진 온전한 줄은 버리지 않고(잡아 둔 것을 잃지 않게) 줄바꿈을 채운다.
                    with open(self.path, "ab") as handle:
                        handle.write(b"\n")
                        handle.flush()
                        os.fsync(handle.fileno())
                    raw += b"\n"
                else:
                    # 쓰다 끊긴 줄은 쓰지 못한 것이므로 잘라 낸다.
                    os.truncate(self.path, keep)
                    raw = raw[:keep]
            except OSError as error:
                raise _ledger_error(f"cannot repair LLM cost ledger: {type(error).__name__}") from None
        rows = []
        for number, line in enumerate(raw.splitlines(), start=1):
            try:
                rows.append(_check_row(json.loads(line)))
            except (ValueError, TypeError, UnicodeDecodeError, KeyError):
                raise _ledger_error(f"LLM cost ledger line {number} is unreadable") from None
        return rows

    def _append(self, row: dict[str, object]) -> None:
        line = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                written = os.write(descriptor, line)
                if written != len(line):
                    raise OSError("short write")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError as error:
            raise _ledger_error(f"cannot write LLM cost ledger: {type(error).__name__}") from None

    @staticmethod
    def _spent(rows: list[dict[str, object]], now: dt.datetime) -> Spent:
        reserved: dict[str, tuple[dt.datetime, Decimal]] = {}
        settled: dict[str, Decimal] = {}
        for row in rows:
            ident = str(row["id"])
            cost = Decimal(str(row["cost_krw"]))
            if row["kind"] == "reserve":
                reserved[ident] = (dt.datetime.fromisoformat(str(row["at"])).astimezone(KST), cost)
            else:
                settled[ident] = cost
        day = month = Decimal(0)
        today = now.astimezone(KST).date()
        for ident, (at, cost) in reserved.items():
            actual = settled.get(ident, cost)
            if (at.year, at.month) == (today.year, today.month):
                month += actual
                if at.date() == today:
                    day += actual
        return Spent(day_krw=day, month_krw=month)

    def spent(self, now: dt.datetime) -> Spent:
        """오늘과 이번 달(KST)에 쓴 원화. 기록을 읽지 못하면 LLMBudgetError(kind=ledger)."""
        with self._locked():
            return self._spent(self._read_lines(), now)

    def reserve(
        self,
        *,
        now: dt.datetime,
        caller: str,
        model: str,
        usage: Usage,
        cost: Decimal,
        settings: LLMSettings,
    ) -> str:
        """한도 안이면 잡아 두고 id를 돌려준다. 넘으면 LLMBudgetError(kind=budget)."""
        with self._locked():
            spent = self._spent(self._read_lines(), now)
            if spent.day_krw + cost > settings.daily_limit_krw:
                raise LLMBudgetError(
                    f"LLM daily limit {settings.daily_limit_krw} KRW would be exceeded "
                    f"(spent {spent.day_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                )
            if spent.month_krw + cost > settings.monthly_limit_krw:
                raise LLMBudgetError(
                    f"LLM monthly limit {settings.monthly_limit_krw} KRW would be exceeded "
                    f"(spent {spent.month_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                )
            ident = uuid.uuid4().hex
            self._append(_row("reserve", ident, now, caller, model, usage, cost, over=False))
            return ident

    def settle(
        self,
        ident: str,
        *,
        now: dt.datetime,
        caller: str,
        model: str,
        usage: Usage,
        cost: Decimal,
        over_reserve: bool,
    ) -> None:
        """잡아 둔 것을 실제 비용으로 바꾼다."""
        with self._locked():
            self._read_lines()
            self._append(_row("settle", ident, now, caller, model, usage, cost, over=over_reserve))


def _row(
    kind: str,
    ident: str,
    now: dt.datetime,
    caller: str,
    model: str,
    usage: Usage,
    cost: Decimal,
    *,
    over: bool,
) -> dict[str, object]:
    return {
        "v": 1,
        "id": ident,
        "kind": kind,
        "at": now.astimezone(KST).isoformat(),
        "caller": caller,
        "model": model,
        "input_tokens": usage.input_tokens,
        "cached_input_tokens": usage.cached_input_tokens,
        "output_tokens": usage.output_tokens,
        "thought_tokens": usage.thought_tokens,
        "cost_krw": str(cost),
        "over_reserve": over,
    }


def _check_row(row: object) -> dict[str, object]:
    if not isinstance(row, dict) or row.get("v") != 1:
        raise ValueError("unknown ledger row")
    if row["kind"] not in ("reserve", "settle") or not isinstance(row["id"], str):
        raise ValueError("bad kind or id")
    at = dt.datetime.fromisoformat(row["at"])
    if at.tzinfo is None:
        raise ValueError("naive time")
    try:
        cost = Decimal(row["cost_krw"])
    except (InvalidOperation, TypeError):
        raise ValueError("bad cost") from None
    if not cost.is_finite() or cost < 0:
        raise ValueError("bad cost")
    for name in _COUNTS:
        value = row[name]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("bad count")
    return row


class BudgetedLLM(LLMClient):
    """하루와 한 달의 비용 한도를 넘기기 전에 멈추는 LLMClient 겉싸개. 다시 부르기도 여기서 한다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """

    def __init__(
        self,
        inner: LLMClient,
        *,
        settings: LLMSettings,
        ledger: CostLedger,
        caller: str,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], dt.datetime] | None = None,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if not isinstance(inner, LLMClient):
            raise TypeError(f"inner must be LLMClient, got {type(inner).__name__}")
        if not isinstance(settings, LLMSettings):
            raise TypeError("settings must be LLMSettings")
        if not isinstance(ledger, CostLedger):
            raise TypeError("ledger must be CostLedger")
        if not isinstance(caller, str) or _CALLER.fullmatch(caller) is None:
            raise ValueError("caller must use letters, digits, '.', '-', '_' (up to 64)")
        self._inner = inner
        self.model = require_model_name(inner.model)
        self._settings = settings
        self._ledger = ledger
        self._caller = caller
        self._sleep = sleep
        self._clock = clock or (lambda: dt.datetime.now(KST))
        self._jitter = jitter
        self._price(self._now())

    def __repr__(self) -> str:
        return f"BudgetedLLM({self._inner!r}, caller={self._caller!r})"

    def _now(self) -> dt.datetime:
        now = self._clock()
        if not isinstance(now, dt.datetime) or now.tzinfo is None:
            raise ValueError("clock must return an aware datetime")
        return now.astimezone(KST)

    def _price(self, now: dt.datetime) -> ModelPrice:
        price = self._settings.price_on(self.model, now.date())
        if price is None:
            raise LLMBudgetError(
                f"model {self.model} has no price for {now.date()}; not calling it",
                kind=LLMFailure.BUDGET,
            )
        return price

    def spent(self) -> Spent:
        """오늘과 이번 달(KST)에 쓴 원화."""
        return self._ledger.spent(self._now())

    def _complete(self, messages: tuple[Message, ...], max_output_tokens: int) -> Completion:
        attempt = 0
        while True:
            try:
                return self._attempt(messages, max_output_tokens)
            except LLMBudgetError:
                raise
            except LLMError as error:
                if not error.retryable or attempt >= self._settings.max_retries:
                    raise
                attempt += 1
                base = float(self._settings.retry_base_seconds) * 2 ** (attempt - 1)
                self._sleep(base * (1 + self._jitter()))

    def _attempt(self, messages: tuple[Message, ...], max_output_tokens: int) -> Completion:
        now = self._now()
        price = self._price(now)
        worst = Usage(
            input_tokens=estimate_input_tokens(messages),
            output_tokens=max_output_tokens + price.thinking_reserve_tokens,
        )
        reserved = cost_krw(worst, price, self._settings.krw_per_usd)
        ident = self._ledger.reserve(
            now=now,
            caller=self._caller,
            model=self.model,
            usage=worst,
            cost=reserved,
            settings=self._settings,
        )
        try:
            result = self._inner.complete(messages, max_output_tokens=max_output_tokens)
        except LLMError as error:
            if error.usage is not None:
                self._settle(ident, error.usage, price, reserved)
            elif error.lost:
                self._settle(ident, worst, price, reserved, keep=True)
            else:
                self._settle(ident, Usage(input_tokens=0, output_tokens=0), price, reserved)
            raise
        except BaseException:
            # 구현의 버그 등: 쓴 것을 모르므로 잡아 둔 만큼 남긴다.
            self._settle(ident, worst, price, reserved, keep=True)
            raise
        self._settle(ident, result.usage, price, reserved)
        return result

    def _settle(
        self,
        ident: str,
        usage: Usage,
        price: ModelPrice,
        reserved: Decimal,
        *,
        keep: bool = False,
    ) -> None:
        cost = reserved if keep else cost_krw(usage, price, self._settings.krw_per_usd)
        # 결과를 쓰지 못하면 잡아 둔 것이 쓴 것으로 남는다. 부른 결과는 그대로 돌려준다.
        with contextlib.suppress(LLMBudgetError):
            self._ledger.settle(
                ident,
                now=self._now(),
                caller=self._caller,
                model=self.model,
                usage=usage,
                cost=cost,
                over_reserve=cost > reserved,
            )


# LLM 설정과 비용 기록을 두는 폴더의 환경 변수. 모든 에이전트가 같은 폴더를 쓴다.
# @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
LLM_DIR_ENV = "ROBOFRAMEWORK_LLM_DIR"
SETTINGS_FILE_NAME = "llm.toml"
LEDGER_FILE_NAME = "cost-ledger.jsonl"


def llm_paths(environ: Mapping[str, str] | None = None) -> tuple[Path, Path]:
    """설정 파일과 비용 기록의 경로를 한곳에서 정한다. 폴더가 없거나 상대 경로면 LLMBudgetError(kind=ledger).

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    value = (os.environ if environ is None else environ).get(LLM_DIR_ENV, "").strip()
    if not value:
        raise _ledger_error(f"{LLM_DIR_ENV} is not set; not calling the LLM")
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise _ledger_error(f"{LLM_DIR_ENV} must be an absolute path")
    # 폴더를 만들지 않는다. 잘못 적은 경로에 새 기록을 만들면 한도가 따로 세어지기 때문이다.
    if not folder.is_dir():
        raise _ledger_error(f"{LLM_DIR_ENV} folder does not exist; not calling the LLM")
    return folder / SETTINGS_FILE_NAME, folder / LEDGER_FILE_NAME


def create_llm(
    caller: str,
    *,
    model: str | None = None,
    environ: Mapping[str, str] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    http: "Callable[..., object] | None" = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> BudgetedLLM:
    """에이전트가 LLM을 얻는 단 하나의 길. 경로, 설정, 키를 한곳에서 정해 Gemini를 비용 한도로 감싼다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    from roboframework.llm.gemini import GeminiClient

    settings_path, ledger_path = llm_paths(environ)
    try:
        settings = load_settings(settings_path)
    except (ValueError, TypeError, OSError) as error:
        raise LLMBudgetError(
            f"LLM settings are unusable: {type(error).__name__}: {error}", kind=LLMFailure.BUDGET
        ) from None
    options: dict[str, object] = {}
    if http is not None:
        options["http"] = http
    inner = GeminiClient.from_env(model or settings.model, lookup=lookup, **options)
    return BudgetedLLM(
        inner, settings=settings, ledger=CostLedger(ledger_path), caller=caller, clock=clock
    )
