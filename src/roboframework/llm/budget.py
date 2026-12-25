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
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.llm.client import (
    _FREE_PASS,
    CallOptions,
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
    LLMTier,
    ModelPrice,
    load_settings,
    require_model_name,
    require_tier,
)

KST = ZoneInfo("Asia/Seoul")
# 무료 등급의 하루 호출 수는 공급자처럼 태평양 시각의 자정에 새로 센다.
_PACIFIC = ZoneInfo("America/Los_Angeles")
_MINUTE = dt.timedelta(seconds=60)

# 무료 등급을 쓸 수 있는 caller. 코드에만 두고 설정으로 늘리지 않는다.
# 계좌, 주문, 보유 종목, 사용자가 쓴 글, 키, 이메일을 다루는 caller는 넣지 않는다.
# @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
FREE_TIER_CALLERS: frozenset[str] = frozenset({"llm.connection-test"})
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
    # 무료 호출이 유료였다면 들었을 원화의 오늘(KST) 합.
    free_shadow_day_krw: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class _Tally:
    spent: Spent
    free_last_minute: int
    free_today_pacific: int
    caller_today: dict[str, int]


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
    def _tally(rows: list[dict[str, object]], now: dt.datetime) -> _Tally:
        reserved: dict[str, tuple[dt.datetime, str, Decimal, Decimal]] = {}
        settled: dict[str, tuple[Decimal, Decimal]] = {}
        for row in rows:
            ident = str(row["id"])
            cost = Decimal(str(row["cost_krw"]))
            shadow = Decimal(str(row.get("shadow_cost_krw", "0")))
            if row["kind"] == "reserve":
                at = dt.datetime.fromisoformat(str(row["at"])).astimezone(KST)
                reserved[ident] = (at, str(row.get("tier", LLMTier.PAID)), cost, shadow)
            else:
                settled[ident] = (cost, shadow)
        day = month = free_shadow = Decimal(0)
        minute = pacific = 0
        callers: dict[str, int] = {}
        caller_of = {str(row["id"]): str(row["caller"]) for row in rows if row["kind"] == "reserve"}
        today = now.astimezone(KST).date()
        pacific_today = now.astimezone(_PACIFIC).date()
        for ident, (at, tier, cost, shadow) in reserved.items():
            actual, actual_shadow = settled.get(ident, (cost, shadow))
            if at.date() == today:
                callers[caller_of[ident]] = callers.get(caller_of[ident], 0) + 1
            if (at.year, at.month) == (today.year, today.month):
                month += actual
                if at.date() == today:
                    day += actual
            if tier == LLMTier.FREE:
                if at.date() == today:
                    free_shadow += actual_shadow
                if now - _MINUTE < at <= now:
                    minute += 1
                if at.astimezone(_PACIFIC).date() == pacific_today:
                    pacific += 1
        spent = Spent(day_krw=day, month_krw=month, free_shadow_day_krw=free_shadow)
        return _Tally(
            spent=spent, free_last_minute=minute, free_today_pacific=pacific, caller_today=callers
        )

    def spent(self, now: dt.datetime) -> Spent:
        """오늘과 이번 달(KST)에 쓴 원화. 기록을 읽지 못하면 LLMBudgetError(kind=ledger)."""
        with self._locked():
            return self._tally(self._read_lines(), now).spent

    def reserve(
        self,
        *,
        now: dt.datetime,
        caller: str,
        model: str,
        usage: Usage,
        cost: Decimal,
        settings: LLMSettings,
        tier: LLMTier = LLMTier.PAID,
        shadow_cost: Decimal = Decimal(0),
    ) -> str:
        """한도 안이면 잡아 두고 id를 돌려준다. 넘으면 LLMBudgetError(kind=budget).

        유료는 하루·한 달 한도를, 무료는 그림자 값의 하루 한도와 분·하루의 호출 수 한도를 본다.
        """
        with self._locked():
            tally = self._tally(self._read_lines(), now)
            spent = tally.spent
            limit = settings.caller_daily_limits.get(caller)
            if limit is not None and tally.caller_today.get(caller, 0) >= limit:
                raise LLMBudgetError(
                    f"caller {caller} already made {limit} LLM calls today (KST limit {limit})",
                    kind=LLMFailure.BUDGET,
                )
            if tier is LLMTier.FREE:
                # 무료는 유료 한도가 찼는지 보지 않는다(비용 0). 무료 한도만 본다.
                _check_free(tally, shadow_cost, settings)
            elif spent.day_krw + cost > settings.daily_limit_krw:
                raise LLMBudgetError(
                    f"LLM daily limit {settings.daily_limit_krw} KRW would be exceeded "
                    f"(spent {spent.day_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                )
            if tier is not LLMTier.FREE and spent.month_krw + cost > settings.monthly_limit_krw:
                raise LLMBudgetError(
                    f"LLM monthly limit {settings.monthly_limit_krw} KRW would be exceeded "
                    f"(spent {spent.month_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                )
            ident = uuid.uuid4().hex
            self._append(
                _row("reserve", ident, now, caller, model, usage, cost, over=False, tier=tier, shadow=shadow_cost)
            )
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
        tier: LLMTier = LLMTier.PAID,
        shadow_cost: Decimal = Decimal(0),
    ) -> None:
        """잡아 둔 것을 실제 비용으로 바꾼다."""
        with self._locked():
            self._read_lines()
            self._append(
                _row(
                    "settle", ident, now, caller, model, usage, cost,
                    over=over_reserve, tier=tier, shadow=shadow_cost,
                )
            )


def _out_of_time(total: float | None) -> LLMError:
    return LLMError(
        f"total time limit {total:g} s reached; not calling the LLM again", kind=LLMFailure.NETWORK
    )


def _check_free(tally: _Tally, shadow_cost: Decimal, settings: LLMSettings) -> None:
    shadow_day = tally.spent.free_shadow_day_krw
    if shadow_day + shadow_cost > settings.free_shadow_daily_limit_krw:
        raise LLMBudgetError(
            f"LLM free tier shadow daily limit {settings.free_shadow_daily_limit_krw} KRW would be "
            f"exceeded (paid-equivalent {shadow_day:.2f}, this call up to {shadow_cost:.2f}); "
            "not falling back to the paid tier",
            kind=LLMFailure.BUDGET,
        )
    if tally.free_last_minute >= settings.free_requests_per_minute:
        raise LLMBudgetError(
            f"LLM free tier allows {settings.free_requests_per_minute} requests per minute; "
            "not falling back to the paid tier",
            kind=LLMFailure.BUDGET,
        )
    if tally.free_today_pacific >= settings.free_requests_per_day:
        raise LLMBudgetError(
            f"LLM free tier allows {settings.free_requests_per_day} requests per day (Pacific time); "
            "not falling back to the paid tier",
            kind=LLMFailure.BUDGET,
        )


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
    tier: LLMTier,
    shadow: Decimal,
) -> dict[str, object]:
    return {
        "v": 2,
        "id": ident,
        "kind": kind,
        "at": now.astimezone(KST).isoformat(),
        "tier": str(tier),
        "shadow_cost_krw": str(shadow),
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
    # 옛 줄(v 1)은 등급과 그림자 값이 없고 유료로 센다.
    if not isinstance(row, dict) or row.get("v") not in (1, 2):
        raise ValueError("unknown ledger row")
    if row["v"] == 2:
        if row["tier"] not in ("paid", "free"):
            raise ValueError("bad tier")
        _check_amount(row["shadow_cost_krw"])
    if row["kind"] not in ("reserve", "settle") or not isinstance(row["id"], str):
        raise ValueError("bad kind or id")
    at = dt.datetime.fromisoformat(row["at"])
    if at.tzinfo is None:
        raise ValueError("naive time")
    _check_amount(row["cost_krw"])
    for name in _COUNTS:
        value = row[name]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("bad count")
    return row


def _check_amount(value: object) -> None:
    try:
        amount = Decimal(value)  # type: ignore[arg-type]
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("bad cost") from None
    if not isinstance(value, str) or not amount.is_finite() or amount < 0:
        raise ValueError("bad cost")


def check_free_tier(caller: str, model: str, settings: LLMSettings) -> None:
    """무료 등급을 써도 되는 caller와 모델인지 본다. 아니면 LLMError(kind=not_allowed).

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    if caller not in FREE_TIER_CALLERS:
        raise LLMError(
            f"caller {caller!r} is not allowed to use the free tier; not calling the LLM",
            kind=LLMFailure.NOT_ALLOWED,
        )
    if model not in settings.free_models:
        raise LLMError(
            f"model {model} is not in the free tier model list; not calling the LLM",
            kind=LLMFailure.NOT_ALLOWED,
        )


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
        tier: LLMTier | str = LLMTier.PAID,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(inner, LLMClient):
            raise TypeError(f"inner must be LLMClient, got {type(inner).__name__}")
        if not isinstance(settings, LLMSettings):
            raise TypeError("settings must be LLMSettings")
        if not isinstance(ledger, CostLedger):
            raise TypeError("ledger must be CostLedger")
        if not isinstance(caller, str) or _CALLER.fullmatch(caller) is None:
            raise ValueError("caller must use letters, digits, '.', '-', '_' (up to 64)")
        self._tier = require_tier(tier)
        self._inner = inner
        self.model = require_model_name(inner.model)
        if require_tier(inner.tier) is not self._tier:
            raise LLMError(
                f"inner client tier {inner.tier} does not match {self._tier}; not calling the LLM",
                kind=LLMFailure.NOT_ALLOWED,
            )
        if self._tier is LLMTier.FREE:
            check_free_tier(caller, self.model, settings)
        self._settings = settings
        self._ledger = ledger
        self._caller = caller
        self._sleep = sleep
        self._clock = clock or (lambda: dt.datetime.now(KST))
        self._jitter = jitter
        self._monotonic = monotonic
        self._price(self._now())

    def __repr__(self) -> str:
        return f"BudgetedLLM({self._inner!r}, caller={self._caller!r}, tier={str(self._tier)!r})"

    @property
    def tier(self) -> LLMTier:
        """이 겉싸개의 등급. 만든 뒤 바뀌지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
        """
        return self._tier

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

    @property
    def default_timeout_seconds(self) -> float | None:
        """안 클라이언트의 기본 한 시도 시간."""
        return self._inner.default_timeout_seconds

    def _complete(
        self, messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions
    ) -> Completion:
        total = options.total_timeout_seconds
        deadline = None if total is None else self._monotonic() + total
        attempt = 0
        while True:
            attempt_options = options
            if deadline is not None:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    raise _out_of_time(total)
                per = options.timeout_seconds or self._inner.default_timeout_seconds
                limit = remaining if per is None else min(per, remaining)
                attempt_options = replace(options, timeout_seconds=limit, total_timeout_seconds=None)
            try:
                return self._attempt(messages, max_output_tokens, attempt_options)
            except LLMBudgetError:
                raise
            except LLMError as error:
                if not error.retryable or attempt >= self._settings.max_retries:
                    raise
                attempt += 1
                base = float(self._settings.retry_base_seconds) * 2 ** (attempt - 1)
                wait = base * (1 + self._jitter())
                # 남은 전체 시간이 기다림보다 짧으면 다시 부르지 않는다.
                if deadline is not None and deadline - self._monotonic() <= wait:
                    raise _out_of_time(total) from None
                self._sleep(wait)

    def _attempt(
        self, messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions
    ) -> Completion:
        now = self._now()
        price = self._price(now)
        worst = Usage(
            input_tokens=estimate_input_tokens(messages),
            output_tokens=max_output_tokens + price.thinking_reserve_tokens,
        )
        reserved = cost_krw(worst, price, self._settings.krw_per_usd)
        free = self._tier is LLMTier.FREE
        ident = self._ledger.reserve(
            now=now,
            caller=self._caller,
            model=self.model,
            usage=worst,
            cost=Decimal(0) if free else reserved,
            settings=self._settings,
            tier=self._tier,
            shadow_cost=reserved if free else Decimal(0),
        )
        # 무료면 이 시도 동안만 안 클라이언트에 보내도 된다는 표시를 켠다.
        token = _FREE_PASS.set(self._inner if free else None)
        try:
            result = self._inner.complete(
                messages,
                max_output_tokens=max_output_tokens,
                timeout_seconds=options.timeout_seconds,
                total_timeout_seconds=options.total_timeout_seconds,
                response_schema=options.response_schema,  # type: ignore[arg-type]
                thinking_level=options.thinking_level,
            )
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
        finally:
            _FREE_PASS.reset(token)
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
        free = self._tier is LLMTier.FREE
        # 결과를 쓰지 못하면 잡아 둔 것이 쓴 것으로 남는다. 부른 결과는 그대로 돌려준다.
        # 무료는 비용 0이고, 유료였다면 들었을 값을 그림자 값으로 적는다.
        with contextlib.suppress(LLMBudgetError):
            self._ledger.settle(
                ident,
                now=self._now(),
                caller=self._caller,
                model=self.model,
                usage=usage,
                cost=Decimal(0) if free else cost,
                over_reserve=cost > reserved,
                tier=self._tier,
                shadow_cost=cost if free else Decimal(0),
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
    tier: LLMTier | str = LLMTier.PAID,
    model: str | None = None,
    environ: Mapping[str, str] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    http: "Callable[..., object] | None" = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> BudgetedLLM:
    """에이전트가 LLM을 얻는 단 하나의 길. 경로, 설정, 키를 한곳에서 정해 Gemini를 비용 한도로 감싼다.

    기본은 유료다. 무료는 tier를 명시하고 허락 목록의 caller일 때만 쓰며, 실패해도 유료로 넘어가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    from roboframework.llm.gemini import GeminiClient

    chosen = require_tier(tier)
    if chosen is LLMTier.FREE and caller not in FREE_TIER_CALLERS:
        # 경로와 키를 보기 전에 막는다.
        raise LLMError(
            f"caller {caller!r} is not allowed to use the free tier; not calling the LLM",
            kind=LLMFailure.NOT_ALLOWED,
        )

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
    if chosen is LLMTier.FREE:
        name = model or settings.free_model
        check_free_tier(caller, name, settings)
    else:
        name = model or settings.model
    inner = GeminiClient.from_env(name, tier=chosen, lookup=lookup, **options)
    return BudgetedLLM(
        inner,
        settings=settings,
        ledger=CostLedger(ledger_path),
        caller=caller,
        clock=clock,
        tier=chosen,
    )
