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
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.llm.client import (
    _FREE_PASS,
    CallOptions,
    Completion,
    LLMBudgetError,
    LLMCause,
    LLMClient,
    LLMError,
    LLMFailure,
    LLMLimit,
    Message,
    Usage,
    cause_label,
)
from roboframework.llm.settings import (
    LLMSettings,
    LLMTier,
    ModelPrice,
    load_settings,
    require_group_prefix,
    require_model_name,
    require_tier,
)

KST = ZoneInfo("Asia/Seoul")
# 무료 등급의 하루 호출 수는 공급자처럼 태평양 시각의 자정에 새로 센다.
_PACIFIC = ZoneInfo("America/Los_Angeles")
_MINUTE = dt.timedelta(seconds=60)

# 무료 등급을 쓸 수 있는 caller. 코드에만 두고 설정으로 늘리지 않는다.
# 계좌, 주문, 보유 종목, 사용자가 쓴 글, 키, 이메일을 다루는 caller는 넣지 않는다.
# 연결 시험과, 공개 글만 읽는 에이전트의 이름 다섯(S69: 공개 글은 무료 LLM으로 읽음)이다.
# @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
FREE_TIER_CALLERS: frozenset[str] = frozenset(
    {
        "llm.connection-test",
        "agent.collect.read",
        "agent.convert.formula",
        "agent.convert.repair",
        "agent.convert.code",
        "agent.convert.code_repair",
    }
)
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
    caller_today: dict[str, int]
    # caller마다 오늘(KST) 무료 reserve 수(보냈든 못 보냈든). 무료로 부르는 쪽의 하루 횟수 한도에 쓴다.
    free_caller_today: dict[str, int]
    # 무료 모델마다 오늘(태평양 날짜)의 reserve 수와, 하루 한도의 429를 받은 모델.
    free_model_today: dict[str, int]
    free_model_minute: dict[str, int]
    free_exhausted: frozenset[str]
    # 무료 모델마다 지난 60초 안의 가장 이른 reserve 시각과 센 때.
    free_model_minute_oldest: dict[str, dt.datetime]
    now: dt.datetime
    # caller마다 오늘(KST) 토큰이 셈된 무료 호출 수와 모든 유료 reserve 수(무료 한도에서 유료로 잇기, 4.8.1).
    free_answered_today: dict[str, int]
    paid_today: dict[str, int]


class _ModelSkipped(LLMBudgetError):
    """그 무료 모델만 오늘 부를 수 없다(하루 수가 참, 하루 한도를 받음). 다음 무료 모델로 넘어간다."""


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
        used_tokens: set[str] = set()
        for row in rows:
            ident = str(row["id"])
            cost = Decimal(str(row["cost_krw"]))
            shadow = Decimal(str(row.get("shadow_cost_krw", "0")))
            if row["kind"] == "reserve":
                at = dt.datetime.fromisoformat(str(row["at"])).astimezone(KST)
                reserved[ident] = (at, str(row.get("tier", LLMTier.PAID)), cost, shadow)
            else:
                settled[ident] = (cost, shadow)
                tokens = int(row.get("input_tokens", 0) or 0) + int(row.get("output_tokens", 0) or 0)
                # 답을 받아 쓴 양을 안다는 표시(answered)가 있는 줄만 센다. 표시가 없는 옛 줄과
                # 연결 거절, 이름을 찾지 못함, 시간 초과, 503 같은 실패는 세지 않는다(넘지 않는 쪽).
                if row.get("answered") is True and tokens > 0:
                    used_tokens.add(ident)
        day = month = free_shadow = Decimal(0)
        answered: dict[str, int] = {}
        paid: dict[str, int] = {}
        free_callers: dict[str, int] = {}
        callers: dict[str, int] = {}
        caller_of = {str(row["id"]): str(row["caller"]) for row in rows if row["kind"] == "reserve"}
        model_of = {str(row["id"]): str(row["model"]) for row in rows if row["kind"] == "reserve"}
        today = now.astimezone(KST).date()
        pacific_today = now.astimezone(_PACIFIC).date()
        models: dict[str, int] = {}
        per_minute: dict[str, int] = {}
        oldest: dict[str, dt.datetime] = {}
        # 하루 한도 표시는 그 시도의 reserve 시각(보낸 때)의 태평양 날짜로 본다.
        reserve_at = {
            str(row["id"]): dt.datetime.fromisoformat(str(row["at"]))
            for row in rows
            if row["kind"] == "reserve"
        }
        exhausted = set()
        for row in rows:
            if row["kind"] != "settle" or row.get("cause") != "daily_quota":
                continue
            sent = reserve_at.get(str(row["id"]), dt.datetime.fromisoformat(str(row["at"])))
            if sent.astimezone(_PACIFIC).date() == pacific_today:
                exhausted.add(str(row["model"]))
        for ident, (at, tier, cost, shadow) in reserved.items():
            actual, actual_shadow = settled.get(ident, (cost, shadow))
            if at.date() == today:
                callers[caller_of[ident]] = callers.get(caller_of[ident], 0) + 1
                who = caller_of[ident]
                if tier == LLMTier.FREE:
                    free_callers[who] = free_callers.get(who, 0) + 1
                if tier == LLMTier.FREE and ident in used_tokens:
                    answered[who] = answered.get(who, 0) + 1
                elif tier != LLMTier.FREE:
                    paid[who] = paid.get(who, 0) + 1
            if (at.year, at.month) == (today.year, today.month):
                month += actual
                if at.date() == today:
                    day += actual
            if tier == LLMTier.FREE:
                if at.date() == today:
                    free_shadow += actual_shadow
                if now - _MINUTE < at <= now:
                    per_minute[model_of[ident]] = per_minute.get(model_of[ident], 0) + 1
                    first = oldest.get(model_of[ident])
                    oldest[model_of[ident]] = at if first is None or at < first else first
                if at.astimezone(_PACIFIC).date() == pacific_today:
                    models[model_of[ident]] = models.get(model_of[ident], 0) + 1
        spent = Spent(day_krw=day, month_krw=month, free_shadow_day_krw=free_shadow)
        return _Tally(
            spent=spent,
            caller_today=callers,
            free_caller_today=free_callers,
            free_model_today=models,
            free_model_minute=per_minute,
            free_exhausted=frozenset(exhausted),
            free_model_minute_oldest=oldest,
            now=now,
            free_answered_today=answered,
            paid_today=paid,
        )

    def spent(self, now: dt.datetime) -> Spent:
        """오늘과 이번 달(KST)에 쓴 원화. 기록을 읽지 못하면 LLMBudgetError(kind=ledger)."""
        with self._locked():
            return self._tally(self._read_lines(), now).spent

    def spent_by_prefix(self, now: dt.datetime, prefix: str) -> Spent:
        """caller가 그 앞부분('.'로 끝남)으로 시작하는 호출만 더한 원화.

        @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
        """
        require_group_prefix(prefix)
        with self._locked():
            return _group_spent(self._read_lines(), now, prefix)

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
        backup: bool = False,
    ) -> str:
        """한도 안이면 잡아 두고 id를 돌려준다. 넘으면 LLMBudgetError(kind=budget).

        backup이면 무료 한도에서 잇는 유료다: 오늘 그 caller의 유료 수가 무료 수를 넘지 않을 때만 잡는다.

        유료는 하루·한 달 한도를, 무료는 그림자 값의 하루 한도와 분·하루의 호출 수 한도를 본다.
        """
        # 글("free")로 주어도 등급으로 바꿔 센다.
        tier = require_tier(tier)
        with self._locked():
            rows = self._read_lines()
            tally = self._tally(rows, now)
            spent = tally.spent
            limit = settings.caller_daily_limits.get(caller)
            # 무료로 부르는 쪽은 무료 호출만 센다. 그 쪽의 유료(잇기)는 S73의 셈과 돈의 한도가 막는다.
            if caller in FREE_TIER_CALLERS:
                made = tally.free_caller_today.get(caller, 0)
                counted = tier is LLMTier.FREE
            else:
                made = tally.caller_today.get(caller, 0)
                counted = True
            if limit is not None and counted and made >= limit and caller in FREE_TIER_CALLERS:
                # 무료 몫이 찼다: 무료 한도이므로 켠 쪽은 같은 모델의 유료로 잇는다(S73).
                raise _ModelSkipped(
                    f"caller {caller} already made {limit} free LLM calls today (KST limit {limit})",
                    kind=LLMFailure.BUDGET,
                    cause=LLMCause.DAILY_QUOTA,
                )
            if limit is not None and counted and made >= limit:
                raise LLMBudgetError(
                    f"caller {caller} already made {limit} LLM calls today (KST limit {limit})",
                    kind=LLMFailure.BUDGET,
                    limit=LLMLimit.DAY,
                )
            if backup:
                answered = tally.free_answered_today.get(caller, 0)
                used = tally.paid_today.get(caller, 0)
                if tier is LLMTier.FREE or used >= answered:
                    raise LLMBudgetError(
                        f"paid backup for caller {caller} would exceed its free calls today "
                        f"(paid {used}, free {answered}, KST)",
                        kind=LLMFailure.BUDGET,
                        limit=LLMLimit.DAY,
                    )
            _check_groups(rows, now, caller, tier, cost, shadow_cost, settings)
            if tier is LLMTier.FREE:
                # 무료는 유료 한도가 찼는지 보지 않는다(비용 0). 무료 한도만 본다.
                _check_free(tally, shadow_cost, settings)
                _check_free_model(tally, model, settings)
            elif spent.day_krw + cost > settings.daily_limit_krw:
                raise LLMBudgetError(
                    f"LLM daily limit {settings.daily_limit_krw} KRW would be exceeded "
                    f"(spent {spent.day_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                    limit=LLMLimit.MONEY,
                )
            if tier is not LLMTier.FREE and spent.month_krw + cost > settings.monthly_limit_krw:
                raise LLMBudgetError(
                    f"LLM monthly limit {settings.monthly_limit_krw} KRW would be exceeded "
                    f"(spent {spent.month_krw:.2f}, this call up to {cost:.2f})",
                    kind=LLMFailure.BUDGET,
                    limit=LLMLimit.MONEY,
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
        cause: LLMCause | None = None,
        answered: bool = False,
    ) -> None:
        """잡아 둔 것을 실제 비용으로 바꾼다. 무료의 하루 한도면 cause를, 답을 받아 쓴 양을 알면 answered를 남긴다."""
        tier = require_tier(tier)
        row = _row(
            "settle", ident, now, caller, model, usage, cost,
            over=over_reserve, tier=tier, shadow=shadow_cost,
        )
        if cause is LLMCause.DAILY_QUOTA:
            row["cause"] = str(cause)
        if answered:
            row["answered"] = True
        with self._locked():
            self._read_lines()
            self._append(row)


def _group_spent(rows: list[dict[str, object]], now: dt.datetime, prefix: str) -> Spent:
    return CostLedger._tally([row for row in rows if str(row["caller"]).startswith(prefix)], now).spent


def _check_groups(
    rows: list[dict[str, object]],
    now: dt.datetime,
    caller: str,
    tier: LLMTier,
    cost: Decimal,
    shadow_cost: Decimal,
    settings: LLMSettings,
) -> None:
    # caller가 든 모든 무리의 한도를 지킨다. 잠금 안에서 불린다.
    for prefix, limit in settings.caller_group_limits.items():
        if not caller.startswith(prefix):
            continue
        spent = _group_spent(rows, now, prefix)
        checks = (
            [("free shadow daily", limit.free_shadow_daily_limit_krw, spent.free_shadow_day_krw, shadow_cost)]
            if tier is LLMTier.FREE
            else [
                ("daily", limit.daily_limit_krw, spent.day_krw, cost),
                ("monthly", limit.monthly_limit_krw, spent.month_krw, cost),
            ]
        )
        for name, ceiling, used, this in checks:
            if ceiling is not None and used + this > ceiling:
                raise LLMBudgetError(
                    f"caller group {prefix} {name} limit {ceiling} KRW would be exceeded "
                    f"(spent {used:.2f}, this call up to {this:.2f})",
                    kind=LLMFailure.BUDGET,
                    limit=LLMLimit.MONEY,
                )


def _check_free_model(tally: _Tally, model: str, settings: LLMSettings) -> None:
    if model in tally.free_exhausted:
        raise _ModelSkipped(
            f"free tier model {model} hit its {cause_label(LLMCause.DAILY_QUOTA)} today (Pacific time)",
            kind=LLMFailure.BUDGET,
            cause=LLMCause.DAILY_QUOTA,
        )
    day = settings.free_model_requests_per_day.get(model, settings.free_default_requests_per_day)
    if tally.free_model_today.get(model, 0) >= day:
        raise _ModelSkipped(
            f"free tier model {model} allows {day} requests per day "
            f"({cause_label(LLMCause.DAILY_QUOTA)}, Pacific time); not falling back to the paid tier",
            kind=LLMFailure.BUDGET,
            cause=LLMCause.DAILY_QUOTA,
        )
    minute = settings.free_model_requests_per_minute.get(model, settings.free_default_requests_per_minute)
    if tally.free_model_minute.get(model, 0) >= minute:
        # 지난 60초의 가장 이른 줄이 60초를 넘길 때까지와 1초를 기다리면 한 자리가 빈다.
        oldest = tally.free_model_minute_oldest.get(model)
        free_in = None if oldest is None else max((oldest + _MINUTE - tally.now).total_seconds(), 0.0) + 1.0
        raise _ModelSkipped(
            f"free tier model {model} allows {minute} requests per minute "
            f"({cause_label(LLMCause.MINUTE_QUOTA)}); not falling back to the paid tier",
            kind=LLMFailure.BUDGET,
            cause=LLMCause.MINUTE_QUOTA,
            retry_after_seconds=free_in,
        )


# 무료가 한 번에 기다리는 최대 초. 더 길면 뒤의 무료 모델로 간다(뒤에 모델이 없으면 남은 시간 안에서 기다린다).
_FREE_MAX_WAIT_SECONDS = 30.0
# 이보다 늦게 온 503은 시간 초과처럼 한 모델에서 1번만 다시 부른다.
_LATE_BUSY_SECONDS = 10.0


class _OutOfTime(LLMError):
    """전체 시간 한도가 다 되어 다시 부르지 않았다."""


def _out_of_time(total: float | None) -> LLMError:
    return _OutOfTime(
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
            limit=LLMLimit.MONEY,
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
        if "cause" in row and row["cause"] != "daily_quota":
            raise ValueError("bad cause")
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
        fallbacks: Sequence[LLMClient] = (),
        minute_wait_seconds: float | None = None,
        paid_backup: LLMClient | None = None,
        paid_backup_missing: str | None = None,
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
        others = tuple(fallbacks)
        if others and self._tier is not LLMTier.FREE:
            # 유료는 모델을 넘기지 않는다(Connectors.md 4.8.1).
            raise ValueError("only the free tier may have fallback models")
        for client in (inner, *others):
            if not isinstance(client, LLMClient):
                raise TypeError(f"fallbacks must hold LLMClient, got {type(client).__name__}")
            if require_tier(client.tier) is not self._tier:
                raise LLMError(
                    f"inner client tier {client.tier} does not match {self._tier}; not calling the LLM",
                    kind=LLMFailure.NOT_ALLOWED,
                )
            if self._tier is LLMTier.FREE:
                check_free_tier(caller, require_model_name(client.model), settings)
        self._clients = (inner, *others)
        self._settings = settings
        self._ledger = ledger
        self._caller = caller
        self._sleep = sleep
        self._clock = clock or (lambda: dt.datetime.now(KST))
        self._jitter = jitter
        self._monotonic = monotonic
        # 무료의 분 한도에서 기다릴 합의 최대(초). None이면 기다리지 않는다(지금과 같다).
        if minute_wait_seconds is not None and (
            isinstance(minute_wait_seconds, bool)
            or not isinstance(minute_wait_seconds, (int, float))
            or not 0 < minute_wait_seconds <= 3600
        ):
            raise ValueError("minute_wait_seconds must be more than 0 and at most 3600 seconds")
        self._minute_wait = None if minute_wait_seconds is None else float(minute_wait_seconds)
        # 무료 한도에서 잇는 같은 모델의 유료 클라이언트(4.8.1). 무료 등급에만, 다른 무료 모델로 넘기기와 함께 쓰지 않는다.
        if paid_backup is not None:
            if self._tier is not LLMTier.FREE or others:
                raise ValueError("paid_backup is only for the free tier without fallback models")
            if not isinstance(paid_backup, LLMClient) or require_tier(paid_backup.tier) is not LLMTier.PAID:
                raise LLMError("paid_backup must be a paid LLMClient", kind=LLMFailure.NOT_ALLOWED)
            if require_model_name(paid_backup.model) != self.model:
                raise ValueError("paid_backup must use the same model")
        self._paid_backup = paid_backup
        # 유료로 잇기를 켰지만 유료 클라이언트를 만들지 못한 까닭(키 없음 등). 무료 한도에 걸릴 때 적는다.
        self._paid_backup_missing = paid_backup_missing
        # 넘어갈 모델은 값이 없으면 부를 때 건너뛴다(4.8.1). 고른 모델은 값이 있어야 한다.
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

    def _price(self, now: dt.datetime, model: str | None = None) -> ModelPrice:
        name = self.model if model is None else model
        price = self._settings.price_on(name, now.date())
        if price is None:
            raise LLMBudgetError(
                f"model {name} has no price for {now.date()}; not calling it",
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
        # 이 호출이 쓴 비용 기록 줄의 ID를 모아 답이나 오류에 붙인다(카드마다 비용을 보이기 위해).
        rows = _CallRows()
        try:
            if self._tier is LLMTier.FREE:
                result = self._complete_free(messages, max_output_tokens, options, rows)
            else:
                result = self._complete_paid(messages, max_output_tokens, options, rows)
        except LLMError as error:
            if not error.ledger_ids:
                error.ledger_ids = tuple(rows.ids)
                error.ledger_id = rows.ids[-1] if rows.ids else None
                error.total_cost_krw = rows.total()
            raise
        # 이미 있는 값은 그대로 둔다.
        filled: dict[str, object] = {}
        if not result.ledger_ids:
            filled["ledger_ids"] = tuple(rows.ids)
        if result.total_cost_krw is None:
            filled["total_cost_krw"] = rows.total()
        return replace(result, **filled) if filled else result

    def _complete_paid(
        self,
        messages: tuple[Message, ...],
        max_output_tokens: int,
        options: CallOptions,
        rows: "_CallRows",
    ) -> Completion:
        total = options.total_timeout_seconds
        deadline = None if total is None else self._monotonic() + total
        attempt = 0
        while True:
            try:
                return self._attempt(self._inner, messages, max_output_tokens, options, deadline, total, rows)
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

    def _complete_free(
        self,
        messages: tuple[Message, ...],
        max_output_tokens: int,
        options: CallOptions,
        rows: "_CallRows",
    ) -> Completion:
        # 무료: 붐빔·시간 초과·분 한도는 다시 부르고, 안 되거나 하루 한도면 다음 무료 모델로 넘어간다.
        settings = self._settings
        per = options.timeout_seconds or settings.free_attempt_timeout_seconds
        total = options.total_timeout_seconds or settings.free_total_timeout_seconds
        deadline = self._monotonic() + total
        notes: list[str] = []
        last: LLMError | None = None
        timed_out = False
        # 분 한도에서 이 호출이 기다린 합.
        waited = 0.0
        # 끝의 실패가 모두 한도(분·하루) 때문인지. 그러면 연결 실패가 아니라 budget이다.
        only_limits = True

        def minute_wait(error: LLMError) -> float | None:
            # 분 한도면 기다릴 초. 기다리지 않을 때는 None.
            if self._minute_wait is None or error.cause is not LLMCause.MINUTE_QUOTA:
                return None
            wait = error.retry_after_seconds
            if wait is None:
                wait = float(settings.retry_base_seconds) * (1 + self._jitter())
            # 가장 짧은 기다림은 1초다(0초로 곧바로 되풀이하지 않는다).
            wait = max(float(wait), 1.0)
            return wait if waited + wait <= self._minute_wait else None

        paid_notes: list[str] = []

        def try_paid(attempt_options: CallOptions) -> Completion | None:
            # 무료 한도에 걸렸다: 같은 모델의 유료를 한 번 부른다(4.8.1). 안 되면 None이고 까닭을 적는다.
            paid = self._paid_backup
            if paid is None:
                if self._paid_backup_missing is not None:
                    paid_notes.append(f"{self.model} (paid) skipped: {self._paid_backup_missing}")
                return None
            try:
                return self._attempt(
                    paid, messages, max_output_tokens, attempt_options, deadline, total, rows, tier=LLMTier.PAID
                )
            except _OutOfTime:
                paid_notes.append(f"{paid.model} (paid) no time left")
            except LLMBudgetError as refused:
                paid_notes.append(f"{paid.model} (paid) refused: {refused}")
            except LLMError as failed:
                word = cause_label(failed.cause) or str(failed.kind)
                paid_notes.append(f"{paid.model} (paid) {word}")
            return None
        for index, client in enumerate(self._clients):
            if index == 0:
                client.check_options(options)
            elif not self._usable(client, options):
                notes.append(f"{client.model} 건너뜀(skipped)")
                continue
            later = index + 1 < len(self._clients)
            failures: list[LLMCause | None] = []
            retries = 0
            timeouts = 0
            max_retries = settings.free_model_max_retries.get(client.model, settings.free_max_retries)
            next_model = False
            while True:
                left = deadline - self._monotonic()
                if left <= 0:
                    timed_out = True
                    break
                # 뒤에 부를 모델이 있으면 한 시도가 남은 시간의 절반을 넘지 않게 해 다음 모델의 시간을 남긴다.
                cap = min(per, left / 2) if later else per
                attempt_options = replace(options, timeout_seconds=cap, total_timeout_seconds=None)
                started = self._monotonic()
                try:
                    return self._attempt(
                        client, messages, max_output_tokens, attempt_options, deadline, total, rows
                    )
                except _ModelSkipped as error:
                    answer = try_paid(attempt_options)
                    if answer is not None:
                        return answer
                    wait = minute_wait(error)
                    if wait is not None:
                        # 잠금은 잡기를 거절할 때 이미 놓았다. 기다린 만큼 전체 시간을 늘린다.
                        self._sleep(wait)
                        waited += wait
                        deadline += wait
                        continue
                    last = error
                    failures.append(error.cause)
                    break
                except LLMBudgetError as error:
                    # 그림자 값의 하루 한도는 모든 모델에 같아 넘어가지 않는다. 앞의 까닭을 함께 알린다.
                    earlier = [*notes, _free_note(client.model, failures)] if failures else notes
                    if not earlier:
                        raise
                    raise LLMBudgetError(
                        f"{error}; before that: {'; '.join(earlier)}",
                        kind=error.kind,
                        cause=error.cause,
                        limit=error.limit,
                    ) from None
                except _OutOfTime:
                    timed_out = True
                    break
                except LLMError as error:
                    transient = error.retryable or error.cause is LLMCause.TIMEOUT
                    if not transient and error.cause is not LLMCause.DAILY_QUOTA:
                        raise
                    if error.cause in (LLMCause.MINUTE_QUOTA, LLMCause.DAILY_QUOTA):
                        answer = try_paid(attempt_options)
                        if answer is not None:
                            return answer
                    wait = minute_wait(error)
                    if wait is not None:
                        # 공급자의 분 한도: 다시 부르기에 세지 않고 기다렸다 같은 모델을 부른다.
                        self._sleep(wait)
                        waited += wait
                        deadline += wait
                        continue
                    if error.cause not in (LLMCause.MINUTE_QUOTA, LLMCause.DAILY_QUOTA):
                        only_limits = False
                    last = error
                    failures.append(error.cause)
                    # 늦은 503(10초를 넘겨 온 붐빔)도 시간 초과처럼 센다.
                    late_busy = error.cause is LLMCause.BUSY and self._monotonic() - started > _LATE_BUSY_SECONDS
                    if error.cause is LLMCause.TIMEOUT or late_busy:
                        timeouts += 1
                    # 시간 초과는 한 모델에서 많아야 1번 다시 부른다.
                    if error.cause is LLMCause.DAILY_QUOTA or retries >= max_retries or timeouts > 1:
                        break
                    retries += 1
                    wait = float(settings.retry_base_seconds) * 2 ** (retries - 1) * (1 + self._jitter())
                    if error.retry_after_seconds is not None:
                        wait = max(wait, error.retry_after_seconds)
                    # 기다릴 시간이 없거나, 뒤에 모델이 있는데 기다림이 30초를 넘으면 기다리지 않고 다음 모델로 간다.
                    if deadline - self._monotonic() <= wait or (later and wait > _FREE_MAX_WAIT_SECONDS):
                        next_model = True
                        break
                    self._sleep(wait)
            if failures:
                backup_on = self._paid_backup is not None or self._paid_backup_missing is not None
                note = _free_note(f"{client.model} (free)" if backup_on else client.model, failures)
                notes.append(f"{note} (no time left to wait)" if next_model else note)
            notes.extend(dict.fromkeys(paid_notes))
            paid_notes.clear()
            if timed_out:
                break
        if last is None:
            raise _out_of_time(total)
        summary = "; ".join(notes)
        if timed_out:
            summary += f"; total time limit {total:g} s reached"
        if only_limits and not timed_out and last.limit is not None:
            # 모든 모델이 한도(분·하루)로 넘어갔다. 연결 실패가 아니라 한도이므로 budget으로 낸다.
            raise LLMBudgetError(
                f"free tier gave no answer: {summary}",
                kind=LLMFailure.BUDGET,
                cause=last.cause,
                retry_after_seconds=last.retry_after_seconds,
                limit=last.limit,
            )
        raise LLMError(
            f"free tier gave no answer: {summary}",
            kind=last.kind,
            cause=last.cause,
            retry_after_seconds=last.retry_after_seconds,
        )

    def _usable(self, client: LLMClient, options: CallOptions) -> bool:
        # 넘어갈 모델이 인자를 받지 않거나 오늘의 값이 없으면 건너뛴다.
        try:
            client.check_options(options)
            self._price(self._now(), client.model)
        except LLMError:
            return False
        return True

    def _attempt(
        self,
        client: LLMClient,
        messages: tuple[Message, ...],
        max_output_tokens: int,
        options: CallOptions,
        deadline: float | None,
        total: float | None,
        rows: "_CallRows",
        tier: LLMTier | None = None,
    ) -> Completion:
        # tier를 주면 그 등급으로 잡고 센다(무료 한도에서 잇는 유료). 주지 않으면 이 겉싸개의 등급이다.
        backup = tier is not None and tier is not self._tier
        tier = self._tier if tier is None else tier
        # 기록에 잡기 전에 알 수 있는 틀린 인자는 거절한다(잡을 것도 셀 것도 없다).
        client.check_options(options)
        default_level = self._settings.thinking_level
        if (
            options.thinking_level is None
            and default_level is not None
            and client.accepts_thinking_level(default_level)
        ):
            # 부르는 쪽이 준 값이 이긴다. 주지 않았고 모델이 받으면 설정의 기본을 쓴다(S66).
            options = replace(options, thinking_level=default_level)
        now = self._now()
        price = self._price(now, client.model)
        worst = Usage(
            input_tokens=estimate_input_tokens(messages),
            output_tokens=max_output_tokens + price.thinking_reserve_tokens,
        )
        reserved = cost_krw(worst, price, self._settings.krw_per_usd)
        free = tier is LLMTier.FREE
        if deadline is not None and deadline - self._monotonic() <= 0:
            raise _out_of_time(total)
        ident = self._ledger.reserve(
            now=now,
            caller=self._caller,
            model=client.model,
            usage=worst,
            cost=Decimal(0) if free else reserved,
            settings=self._settings,
            tier=tier,
            shadow_cost=reserved if free else Decimal(0),
            backup=backup,
        )
        # 확정하기 전에는 잡아 둔 원화로 센다(무료는 0).
        rows.add(ident, Decimal(0) if free else reserved)
        attempt_options = options
        if deadline is not None:
            # 잠금을 기다리느라 시간이 갔을 수 있어 잡은 뒤에 남은 시간을 다시 본다.
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                rows.costs[ident] = self._settle(ident, client.model, Usage(input_tokens=0, output_tokens=0), price, reserved, tier=tier)
                raise _out_of_time(total)
            per = options.timeout_seconds or client.default_timeout_seconds
            limit = remaining if per is None else min(per, remaining)
            attempt_options = replace(options, timeout_seconds=limit, total_timeout_seconds=None)
        # 무료면 이 시도 동안만 안 클라이언트에 보내도 된다는 표시를 켠다.
        token = _FREE_PASS.set(client if free else None)
        try:
            result = client.complete(
                messages,
                max_output_tokens=max_output_tokens,
                timeout_seconds=attempt_options.timeout_seconds,
                total_timeout_seconds=attempt_options.total_timeout_seconds,
                response_schema=attempt_options.response_schema,  # type: ignore[arg-type]
                thinking_level=attempt_options.thinking_level,
            )
        except LLMError as error:
            cause = error.cause if free else None
            if error.usage is not None:
                # 공급자가 쓴 양을 알려 준 실패(막힘, 잘림 등)는 답을 받은 것이다.
                rows.costs[ident] = self._settle(
                    ident, client.model, error.usage, price, reserved, cause=cause, tier=tier, answered=True
                )
            elif error.lost:
                rows.costs[ident] = self._settle(ident, client.model, worst, price, reserved, keep=True, cause=cause, tier=tier)
            else:
                zero = Usage(input_tokens=0, output_tokens=0)
                rows.costs[ident] = self._settle(ident, client.model, zero, price, reserved, cause=cause, tier=tier)
            raise
        except BaseException:
            # 구현의 버그 등: 쓴 것을 모르므로 잡아 둔 만큼 남긴다.
            rows.costs[ident] = self._settle(ident, client.model, worst, price, reserved, keep=True, tier=tier)
            raise
        finally:
            _FREE_PASS.reset(token)
        settled = self._settle(ident, client.model, result.usage, price, reserved, tier=tier, answered=True)
        rows.costs[ident] = settled
        if result.ledger_id is not None:
            # 안 클라이언트가 이미 채운 값이 있으면 그것을 쓴다.
            return result
        return replace(result, ledger_id=ident, cost_krw=settled)

    def _settle(
        self,
        ident: str,
        model: str,
        usage: Usage,
        price: ModelPrice,
        reserved: Decimal,
        *,
        keep: bool = False,
        cause: LLMCause | None = None,
        tier: LLMTier | None = None,
        answered: bool = False,
    ) -> Decimal:
        """그 줄을 확정하고 기록에 남은 원화(무료는 0)를 돌려준다."""
        tier = self._tier if tier is None else tier
        cost = reserved if keep else cost_krw(usage, price, self._settings.krw_per_usd)
        free = tier is LLMTier.FREE
        # 결과를 쓰지 못하면 잡아 둔 것이 쓴 것으로 남는다. 부른 결과는 그대로 돌려준다.
        # 무료는 비용 0이고, 유료였다면 들었을 값을 그림자 값으로 적는다.
        try:
            self._ledger.settle(
                ident,
                now=self._now(),
                caller=self._caller,
                model=model,
                usage=usage,
                cost=Decimal(0) if free else cost,
                over_reserve=cost > reserved,
                tier=tier,
                shadow_cost=cost if free else Decimal(0),
                cause=cause,
                # 표시는 무료 줄에만 둔다(무료 수를 세는 데만 쓴다. 유료 줄은 전과 같다).
                answered=answered and free,
            )
        except LLMBudgetError:
            return Decimal(0) if free else reserved
        return Decimal(0) if free else cost


class _CallRows:
    # 한 호출이 쓴 비용 기록 줄의 ID(쓴 차례)와 줄마다 기록에 남은 원화.
    __slots__ = ("costs", "ids")

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.costs: dict[str, Decimal] = {}

    def add(self, ident: str, cost: Decimal) -> None:
        self.ids.append(ident)
        self.costs[ident] = cost

    def total(self) -> Decimal:
        return sum(self.costs.values(), Decimal(0))


def _free_note(model: str, failures: list[LLMCause | None]) -> str:
    counts: dict[str, int] = {}
    for cause in failures:
        word = cause_label(cause) or "failure"
        counts[word] = counts.get(word, 0) + 1
    parts = [word if count == 1 else f"{word} x{count}" for word, count in counts.items()]
    return f"{model} {', '.join(parts)}"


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


class SpendReader:
    """비용 기록을 읽기만 하는 것. 무리의 쓴 원화(spent_by_prefix)만 줄 수 있다.

    파일과 폴더를 만들지 않고 고치지도 않는다. 비용 기록이 없으면 0으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """

    __slots__ = ("_lock_path", "_path")

    def __init__(self, path: Path) -> None:
        if not isinstance(path, Path):
            raise TypeError(f"path must be Path, got {type(path).__name__}")
        self._path = path
        self._lock_path = path.with_name(path.name + ".lock")

    def __repr__(self) -> str:
        return f"SpendReader({str(self._path)!r})"

    def spent_by_prefix(self, now: dt.datetime, prefix: str) -> Spent:
        """caller가 그 앞부분('.'로 끝남)으로 시작하는 호출만 더한 오늘과 이번 달의 원화.

        @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
        """
        require_group_prefix(prefix)
        return _group_spent(self._read_rows(), now, prefix)

    def _read_rows(self) -> list[dict[str, object]]:
        # 쓰는 쪽이 잠금 파일을 만들었으면 함께 읽는 잠금을 쥔다. 없으면 아직 쓴 적이 없다.
        try:
            descriptor = os.open(self._lock_path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            descriptor = None
        except OSError as error:
            raise _ledger_error(f"cannot open LLM cost ledger lock: {type(error).__name__}") from None
        try:
            if descriptor is not None:
                fcntl.flock(descriptor, fcntl.LOCK_SH)
            with open(self._path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return []
        except OSError as error:
            raise _ledger_error(f"cannot read LLM cost ledger: {type(error).__name__}") from None
        finally:
            if descriptor is not None:
                os.close(descriptor)
        lines = raw.split(b"\n")
        # 줄바꿈 없이 끝난 마지막 줄은 온전하면 세고, 쓰다 끊긴 것이면 뺀다(쓰는 쪽이 고친다).
        tail = lines.pop()
        rows = []
        for number, line in enumerate(lines, start=1):
            try:
                rows.append(_check_row(json.loads(line)))
            except (ValueError, TypeError, UnicodeDecodeError, KeyError):
                raise _ledger_error(f"LLM cost ledger line {number} is unreadable") from None
        if tail:
            try:
                rows.append(_check_row(json.loads(tail)))
            except (ValueError, TypeError, UnicodeDecodeError, KeyError):
                pass
        return rows


def open_spend_source(environ: Mapping[str, str] | None = None) -> SpendReader:
    """create_llm과 같은 경로 규칙(llm_paths)으로 비용 기록을 읽기만 하는 SpendReader를 연다.

    폴더가 없거나 상대 경로면 LLMBudgetError(kind=ledger). 비용 기록 파일이 없으면 0으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    _, ledger_path = llm_paths(environ)
    return SpendReader(ledger_path)


def create_llm(
    caller: str,
    *,
    tier: LLMTier | str = LLMTier.PAID,
    model: str | None = None,
    fallback: bool = True,
    environ: Mapping[str, str] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    http: "Callable[..., object] | None" = None,
    clock: Callable[[], dt.datetime] | None = None,
    wait_for_minute_limit: bool = False,
    paid_backup: bool = False,
) -> BudgetedLLM:
    """에이전트가 LLM을 얻는 단 하나의 길. 경로, 설정, 키를 한곳에서 정해 Gemini를 비용 한도로 감싼다.

    기본은 유료다. 무료는 tier를 명시하고 허락 목록의 caller일 때만 쓰며, 실패해도 유료로 넘어가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    from roboframework.llm.gemini import GeminiClient

    if not isinstance(wait_for_minute_limit, bool) or not isinstance(paid_backup, bool):
        raise TypeError("wait_for_minute_limit and paid_backup must be bool")
    chosen = require_tier(tier)
    if paid_backup and chosen is not LLMTier.FREE:
        raise ValueError("paid_backup is only for the free tier")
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
    fallbacks: tuple[GeminiClient, ...] = ()
    backup: GeminiClient | None = None
    missing: str | None = None
    if paid_backup:
        # 무료 한도에서 같은 모델의 유료로 잇는다(S73). 다른 무료 모델로 넘기기는 끈다. 유료 키가 없으면 잇지 않고 적는다.
        try:
            backup = GeminiClient.from_env(name, tier=LLMTier.PAID, lookup=lookup, **options)
        except LLMError as error:
            missing = str(error)
    elif chosen is LLMTier.FREE and fallback:
        # 같은 무료 키로 무료 모델 표의 나머지를 차례대로 둔다. 유료로는 넘어가지 않는다.
        fallbacks = tuple(inner.with_model(other) for other in settings.free_models if other != name)
    return BudgetedLLM(
        inner,
        settings=settings,
        ledger=CostLedger(ledger_path),
        caller=caller,
        clock=clock,
        tier=chosen,
        fallbacks=fallbacks,
        minute_wait_seconds=settings.free_minute_wait_seconds if wait_for_minute_limit else None,
        paid_backup=backup,
        paid_backup_missing=missing,
    )
