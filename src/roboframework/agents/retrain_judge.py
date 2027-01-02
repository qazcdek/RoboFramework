"""한 달의 판정(5.3): 더해진 모델과 이전 모델, 후보와 이긴 쪽의 같은 날 순수익을 견줘 무엇을 할지 정하고 보고에 남긴다. 바꾸지는
않는다. 순수익의 셈은 `compare-returns` 명령이고, 매매한 날은 묶음의 한 달과 같은 함수로 센다.

에이전트 패키지에서 이 둘을 부르는 곳은 이 모듈뿐이고, 다시 학습의 모듈만 이 모듈을 가져온다.

@doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
"""

import datetime as dt
import json
import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.agents.compute import is_market_day
from roboframework.agents.errors import AgentFileError
from roboframework.agents.execute import ChildResult
from roboframework.agents.files import read_json, read_lines, write_json
from roboframework.agents.retrain_pointer import Pointer
from roboframework.agents.retrain_state import MonthState, RetrainPlaces

# 판정의 단계. `asking`은 아직 답을 얻지 못함, `judged`는 다음 살핌에 바꿈, 나머지는 끝난 것이다.
# @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
REPORT_STAGES = ("asking", "judged", "applied", "blocked", "held", "dropped")
# 할 일: 그대로 둠, 더해진 모델을 굳힘, 이전 모델로 돌아감, 후보를 더함.
# @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
ACTIONS = ("keep", "settle", "rollback", "add")
# 다음 살핌에 다시 물어볼 까닭. 그 밖의 거절은 기다려도 달라지지 않는다.
# @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
RETRY_REASONS = frozenset({
    "not_final", "missing_data", "failed", "crashed", "stopped", "overrun", "child_running", "no_compute_lock",
    "homework_lock_missing", "homework_lock_unusable", "ledgers_missing", "low_memory",
})
_FORMAT = "roboframework.retrain-report"
_VERSION = 1
_MAX_BYTES = 16 * 1024 * 1024
_JOURNAL_MAX_BYTES = 512 * 1024 * 1024
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_SHADOW = ("roboframework.retrain-shadow", 1)


@dataclass(frozen=True, kw_only=True)
class Report:
    """달의 판정(`reports/<달>.json`). 수익률이 있어 사람에게만 보인다. used는 판정한 때 쓰던 모델의 지문, used_stage는 그
    단계, next는 판정 뒤에 쓸 모델의 지문, slot은 판정한 살핌이다. trial과 candidate는 두 견줌의 답(없으면 견주지 않음)이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """

    month: str
    stage: str
    slot: str
    at: str
    used: str
    used_stage: str
    trial_count: int
    attempts: int = 1
    action: str = "keep"
    next: str | None = None
    reason: str | None = None
    trial: Mapping[str, Any] | None = None
    candidate: Mapping[str, Any] | None = None
    notes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        texts = (self.month, self.slot, self.at, self.used, self.used_stage)
        if not all(isinstance(item, str) for item in texts) or not _MONTH.fullmatch(self.month) or \
                self.stage not in REPORT_STAGES or self.action not in ACTIONS:
            raise ValueError("wrong text")
        if type(self.trial_count) is not int or type(self.attempts) is not int or self.trial_count < 0 or self.attempts < 1:
            raise ValueError("wrong number")
        for verdict in (self.trial, self.candidate):
            if verdict is not None and type(verdict["won"]) is not bool:
                raise ValueError("wrong verdict")
        if self.action != "keep" and not isinstance(self.next, str):
            raise ValueError("a change needs the next policy")

    @property
    def ended(self) -> bool:
        """더 바꿀 것이 없는가."""
        return self.stage not in ("asking", "judged")


def read_report(places: RetrainPlaces, month: str) -> Report | None:
    """그달의 판정. 없으면 None, 깨졌으면 AgentFileError(다시 판정하지 않는다).

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    found = read_json(places.root / "reports" / f"{month}.json", _MAX_BYTES)
    if found is None:
        return None
    try:
        if (found.pop("format"), found.pop("format_version")) != (_FORMAT, _VERSION) or \
                set(found) != {item.name for item in fields(Report)}:
            raise ValueError("unknown format")
        report = Report(**found)
        if report.month != month:
            raise ValueError("another month")
    except (AttributeError, KeyError, TypeError, ValueError):
        raise AgentFileError(f"the retrain report of {month} is broken") from None
    return report


def write_report(places: RetrainPlaces, report: Report) -> None:
    """그달의 판정을 바꿔치기로 쓴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    write_json(places.root / "reports" / f"{report.month}.json",
               {"format": _FORMAT, "format_version": _VERSION, **asdict(report)})


def month_days(month: str, holidays: Mapping[int, frozenset[dt.date]]) -> list[dt.date] | None:
    """그달의 거래일. 그해의 휴장일을 모르면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    day = dt.date.fromisoformat(f"{month}-01")
    if day.year not in holidays:
        return None
    found = []
    while f"{day:%Y-%m}" == month:
        if is_market_day(day, holidays):
            found.append(day)
        day += dt.timedelta(days=1)
    return found


@dataclass(frozen=True, kw_only=True)
class AccountMonth:
    """모의 계좌의 한 달: 거래일마다 그날 쓴 목표의 정책의 지문(매매하지 않았거나 모르면 None)과, 견줌에 묶음을 알려 줄 목표
    파일의 사본(가리키는 파일로 만든 그달의 마지막 것)과 그 내용. actual은 실제 수익, 그 두 끝의 날, 그 사이 입출금이
    있었는지다(모르면 None).

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """

    traded: Mapping[dt.date, str | None]
    targets: Path | None = None
    file: Mapping[str, Any] | None = None
    actual: tuple[float, str, str, bool] | None = None


def day_targets(places: RetrainPlaces, day: dt.date) -> Mapping[str, Any] | None:
    """매매 서비스가 계좌 폴더에 남긴 그날 목표의 사본. 계좌 폴더를 모르거나 없거나 읽을 수 없으면 None. 아침의 목표 폴더는 읽지
    않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    if places.trading_dir is None:
        return None
    try:
        found = read_json(_account_paths(places.trading_dir).service_targets_dir / f"{day.isoformat()}.json", _MAX_BYTES)
    except AgentFileError:
        return None
    return found if isinstance(found, dict) and found.get("day") == day.isoformat() else None


def _account_paths(folder: Path) -> Any:
    from roboframework.trading.accounts import AccountPaths

    return AccountPaths(folder)


def account_return(folder: Path, month: str) -> tuple[float, str, str, bool] | None:
    """계좌 폴더의 기록에서 그달의 실제 수익, 두 끝의 날, 그 사이 입출금이 있었는지. 수익은 앞달의
    마지막 평가액에서 그달의 마지막 평가액까지의 변화에서 그 사이의
    입출금을 뺀 비율. 참고로만 쓴다. 어느 끝이 없거나, 그 사이 계좌를 새로 받아들였거나(계좌가 초기화됐을 수 있음), 기록을 읽을 수 없으면
    None.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    first = dt.date.fromisoformat(f"{month}-01")
    earliest = f"{first - dt.timedelta(days=1):%Y-%m}"
    try:
        records = read_lines(_account_paths(folder).journal_file, _JOURNAL_MAX_BYTES)
        valued = {day: found for day, found in _day_ends(records).items() if earliest <= day[:7] <= month}
        start = max((day for day in valued if day[:7] == earliest), default=None)
        end = max((day for day in valued if day[:7] == month), default=None)
        if start is None or end is None:
            return None
        (base, since), (last, until) = valued[start], valued[end]
        between = [item for item in records if since < dt.datetime.fromisoformat(item["at"]) <= until]
        if base <= 0 or any(item["type"] == "adopted" for item in between):
            return None
        moves = [Decimal(item["amount"]) for item in between if item["type"] == "transfer"]
        return float((last - sum(moves)) / base - 1), start, end, bool(moves)
    except (AgentFileError, ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def _day_ends(records: Sequence[Mapping[str, Any]]) -> dict[str, tuple[Decimal, dt.datetime]]:
    """날마다 마지막으로 끝난 회차의 주문 뒤 평가액(원화 현금과 그 회차의 종가로 센 보유)과 계좌를 읽은 때. 값을 모르는 종목이 있는
    날은 없다."""
    from roboframework.market import Currency
    from roboframework.trading.records import decode_instrument, decode_snapshot

    runs: dict[str, dict[str, Any]] = {}
    ended = {}
    for item in records:
        kind, run = item["type"], item.get("run")
        if kind == "run_started":
            runs[str(run)] = {"day": item["day"]}
        elif run in runs and kind == "account_state":
            runs[run]["prices"] = item["state"].get("last_prices")
        elif run in runs and kind == "snapshot" and item.get("phase") == "after":
            runs[run]["after"] = item["snapshot"]
        elif run in runs and kind == "run_finished":
            ended[runs[run]["day"]] = runs[run]
    found = {}
    for day, run in ended.items():
        if run.get("prices") is None or run.get("after") is None:
            continue
        account = decode_snapshot(run["after"])
        prices = {decode_instrument(item["instrument"]): Decimal(item["value"]) for item in run["prices"]}
        held = [item for item in account.positions if item.instrument.currency is Currency.KRW]
        if all(item.instrument in prices for item in held):
            value = sum((item.cash for item in account.balances if item.currency is Currency.KRW), Decimal(0))
            value += sum(item.quantity * prices[item.instrument] * item.instrument.multiplier for item in held)
            found[day] = (value, account.taken_at)
    return found


def account_month(places: RetrainPlaces, month: str, today: dt.date, holidays: Mapping[int, frozenset[dt.date]]) -> AccountMonth:
    """모의 계좌의 기록을 묶음의 한 달과 같은 함수로 읽는다(읽기만 함). 계좌 폴더를 주지 않았으면 빈 달이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    if places.trading_dir is None:
        return AccountMonth(traded={})
    from roboframework.trading.bundle_month import MonthSources, count_month

    class Calendar:
        def is_trading_day(self, day: dt.date) -> bool:
            found = is_market_day(day, holidays)
            if found is None:
                raise LookupError(day.year)
            return found

    paths = _account_paths(places.trading_dir)
    counted = count_month(MonthSources(paths=paths, calendar=Calendar()), month, today=today)
    traded: dict[dt.date, str | None] = {}
    targets, file = None, None
    for item in counted.days:
        traded[item.day] = item.fingerprint if item.is_traded else None
        if item.file is not None and (item.file.get("allocation") or {}).get("source") == "deployed":
            targets, file = paths.service_targets_dir / f"{item.day.isoformat()}.json", item.file
    return AccountMonth(traded=traded, targets=targets, file=file, actual=account_return(places.trading_dir, month))


def compare_command(places: RetrainPlaces, account: AccountMonth, first: str, second: str, month: str, used_from: dt.date,
                    trial_count: int) -> list[str] | str:
    """부를 명령 `compare-returns`. 두 쪽은 그달의 목표 파일이 말하는 같은 묶음이고 정책만 다르다(first가 이전 것). 부를 수
    없으면 까닭: 그달에 가리키는 파일로 만든 목표가 없음(`no_targets`), 모든 날로 배운 1층인데 장부의 폴더를 모름
    (`ledgers_missing`).

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    if account.targets is None or account.file is None:
        return "no_targets"
    allocation = account.file["allocation"]
    policies = places.live / "policies"
    argv = [
        sys.executable, "-m", "roboframework.experiments", "compare-returns",
        "--first", str(account.targets), "--second", str(account.targets),
        "--first-policy", str(policies / first),
        "--second-policy", second if second.startswith("/") else str(policies / second),
        "--month", month, "--used-from", used_from.isoformat(), "--answers-dir", str(places.root / "answers"),
        "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir), "--settings", str(places.settings_file),
        "--allocation-dir", str(places.allocation_dir), "--trial-count", str(trial_count),
        "--roll-start", str(allocation["roll_start"]), "--retrain-days", str(allocation["retrain_days"]),
        "--market-holidays", str(places.holidays_file),
    ]
    if (account.file.get("full_history") or {}).get("used") == "full":
        if places.confirmation_dir is None or places.holdout_dir is None:
            return "ledgers_missing"
        argv += ["--confirmation-dir", str(places.confirmation_dir), "--holdout-dir", str(places.holdout_dir)]
    return argv


def read_answer(result: ChildResult, first: str, second: str, days: Sequence[dt.date]) -> Mapping[str, Any] | str:
    """`compare-returns`가 낸 답. 물은 두 정책의 지문과 날이 맞아야 한다. 답이 아니면 까닭의 이름이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    if result.killed is not None:
        return result.killed if result.killed in ("stopped", "overrun") else "crashed"
    try:
        found = json.loads(result.output)
        if result.returncode == 4 and found["comparison"] is None:
            return found["reason"] if re.fullmatch(r"[a-z_]{1,40}", found["reason"]) else "failed"
        if result.returncode != 0:
            return "crashed"
        if found["days"] != [day.isoformat() for day in days] or \
                [found[name]["identity"]["policy"]["fingerprint"] for name in ("first", "second")] != [first, second]:
            return "other_answer"
        numbers = {"first_return": found["first"]["net_return"], "second_return": found["second"]["net_return"],
                   "difference": found["difference"], "luck_width": found["luck_width"]}
        if type(found["second_is_larger"]) is not bool or \
                any(type(value) is not float or not math.isfinite(value) for value in numbers.values()):
            return "other_answer"
        return {"is_larger": found["second_is_larger"], **numbers}
    except (KeyError, TypeError, ValueError):
        return "crashed"


def shadow_problem(places: RetrainPlaces, state: MonthState, fingerprint: str, days: Sequence[dt.date]) -> str | None:
    """함께 굴리기의 기록(5.2)에서 후보에 탈이 있었는지. days는 검사 다음 날부터 그달 끝까지의 거래일이다. 까닭: 기록이 없음
    (`not_shadowed`), 5분의 4보다 적게 냄(`shadow_missed`), 후보만 거부된 날이 있음(`only_candidate_refused`), 후보와 다른
    모델이 함께 거부되고 나머지만 낸 날이 있음(`candidate_refused`), 결정 시점을 두 번
    보지 못함(`few_decisions`), 비중의 모양이 틀림(`bad_weights`). 탈이 없으면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    made = decided = read = 0
    for day in days:
        try:
            found = read_json(places.root / "shadow" / state.month / f"{day.isoformat()}.json", _MAX_BYTES)
            if found is None:
                continue
            if (found["format"], found["format_version"]) != _SHADOW or found["day"] != day.isoformat():
                continue
            mine = [item for item in found["models"] if item["fingerprint"] == fingerprint]
            others = [item for item in found["models"] if item["fingerprint"] != fingerprint]
            if len(mine) != 1:
                continue
            read += 1
            if mine[0]["refused"] is not None:
                made_by_others = [item["refused"] is None for item in others]
                if any(made_by_others):
                    return "only_candidate_refused" if all(made_by_others) else "candidate_refused"
                continue
            weights = list(mine[0]["weights"].values())
            if not all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in weights) or \
                    sum(weights) > 1 + 1e-9:
                return "bad_weights"
            made += 1
            decided += mine[0]["decided"] is True
        except (AgentFileError, AttributeError, KeyError, TypeError):
            continue  # 읽을 수 없는 날은 빠진 날이다
    if not read:
        return "not_shadowed"
    if made * 5 < len(days) * 4:
        return "shadow_missed"
    return "few_decisions" if decided < 2 else None


def judge(report: Report, pointer: Pointer, state: MonthState | None, *, places: RetrainPlaces, account: AccountMonth,
          days: Sequence[dt.date], holidays: Mapping[int, frozenset[dt.date]], is_last_try: bool,
          ask: Callable[[Sequence[str]], ChildResult | str], live: Pointer | None = None) -> Report:
    """days(지난달의 거래일)로 두 판정을 차례로 하고 할 일을 정한다. 답을 얻지 못했으면 `asking` 그대로고, is_last_try면
    셈할 수 없는 달이라 새 쪽이 이기지 못한 것이다. live는 실전이 함께 도는 달의 실전의 모델이고, 있으면 그것이 `previous` 대신
    이전 모델이다. 쓰는 모델이 이미 실전에 들었으면 굳은 것이라 돌려 본 달의 판정을 하지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    from roboframework.trading.bundle_month import enough_days

    def verdict(first: Pointer, second: tuple[str, str, str], start: dt.date, problem: str | None, *,
                is_trial: bool) -> dict:
        name, fingerprint, learned_to = second
        after = max(dt.date.fromisoformat(first.training_end), dt.date.fromisoformat(learned_to), start - dt.timedelta(days=1))
        asked = [day for day in days if day > after]
        # 돌려 본 달이면 그 모델의 목표로 매매한 날을 센다. 후보는 매매하지 않는다.
        traded = sum(account.traded.get(day) == fingerprint for day in asked) if is_trial else None
        found: dict[str, Any] = {"won": False, "reason": problem, "first": first.fingerprint, "second": fingerprint,
                                 "days": len(asked), "traded_days": traded, "first_return": None, "second_return": None,
                                 "difference": None, "luck_width": None}
        if not enough_days(len(asked), len(asked)):
            return {**found, "reason": problem or "few_days"}
        if traded is not None and not enough_days(traded, len(asked)):
            found["reason"] = "few_traded_days"  # 이기지 못하지만 사람이 보게 셈은 한다
        argv = compare_command(places, account, first.policy, name, report.month, asked[0], report.trial_count)
        answer = argv if isinstance(argv, str) else ask(argv)
        if isinstance(answer, ChildResult):
            answer = read_answer(answer, first.fingerprint, fingerprint, asked)
        if isinstance(answer, str):
            if answer in RETRY_REASONS and not is_last_try:
                raise _Later(answer)
            return {**found, "reason": found["reason"] or f"uncountable:{answer}"}
        is_larger = answer["is_larger"]
        numbers = {name: answer[name] for name in ("first_return", "second_return", "difference", "luck_width")}
        reason = found["reason"] or (None if is_larger else "not_larger")
        return {**found, **numbers, "won": reason is None, "reason": reason}

    # 바꾼 것은 첫 거래일 저녁이라 둘째 거래일부터 쓰인다(5.3).
    second_day = days[1] if len(days) > 1 else days[0]
    trial = candidate = None
    winner = pointer
    try:
        earlier = pointer.previous if live is None else live
        if pointer.stage == "added" and earlier is not None and earlier.fingerprint != pointer.fingerprint:
            start = max(second_day, dt.date.fromisoformat(pointer.used_from))
            trial = verdict(earlier, (pointer.policy, pointer.fingerprint, pointer.training_end), start, None,
                            is_trial=True)
            winner = pointer if trial["won"] else earlier
        elif live is not None:  # 모의가 다른 굳은 모델을 돌려도 이전 모델은 실전의 것이다.
            winner = live
        if state is not None and state.stage == "checked" and state.check is not None:
            found = state.check
            left = [day for day in days if day.isoformat() > found["on"]]
            problem = "first_month" if is_bundle_month(pointer, days, holidays) else \
                shadow_problem(places, state, found["fingerprint"], left)
            folder = str(places.work(state.month) / "deploy")
            candidate = verdict(winner, (folder, found["fingerprint"], state.training_end), second_day, problem,
                                is_trial=False)
        elif state is not None and state.stage == "trained":
            candidate = {"won": False, "reason": "not_checked"}
    except _Later as later:
        return replace(report, reason=later.args[0])
    if candidate is not None and candidate["won"]:
        action, after = "add", candidate["second"]
    elif trial is not None:
        action, after = ("settle", pointer.fingerprint) if trial["won"] else ("rollback", winner.fingerprint)
    else:
        action, after = "keep", pointer.fingerprint
    notes: dict[str, Any] = {"attempt": pointer.prediction["attempt"], "previous": winner.fingerprint,
                             **dict(zip(("account_return", "account_from", "account_to", "account_transferred"),
                                        account.actual or (None,) * 4, strict=True)),
                             "days_off": sum(account.traded.get(day) is None for day in days)}
    if live is not None:
        notes["live"] = live.fingerprint
    if state is not None and state.check is not None:
        notes |= {name: state.check.get(name) for name in ("max_weight_gap", "mean_difference", "flags")}
    return replace(report, stage="judged", action=action, next=after, trial=trial, candidate=candidate, reason=None, notes=notes)


class _Later(Exception):
    """아직 셈할 수 없다. 다음 살핌에 다시 묻는다."""


def is_bundle_month(pointer: Pointer, days: Sequence[dt.date], holidays: Mapping[int, frozenset[dt.date]]) -> bool:
    """days(한 달의 거래일)가 사람이 등록한 묶음이 온전히 돈 첫 달인가. 그달에는 다시 배운 정책을 더하지 않는다(5.3).

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    since = dt.date.fromisoformat(pointer.registered_from)
    before = month_days(f"{days[0].replace(day=1) - dt.timedelta(days=1):%Y-%m}", holidays)
    # 앞달의 거래일을 모르면 그달 전체가 등록한 뒤인지 알 수 없으므로 앞달의 1일로 본다.
    first_before = before[0] if before else (days[0].replace(day=1) - dt.timedelta(days=1)).replace(day=1)
    return first_before < since <= days[0]
