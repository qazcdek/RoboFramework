"""수집 서비스의 분기 재무 날마다 수집(8.10). 켜는 값이 있을 때만 만든다.

받는 일은 roboframework.collector.financials의 run_daily_financials가 하고, 이 모듈은 언제 부를지, 불러도 되는
저장소인지, 결과를 어떻게 남기고 알릴지만 정한다.

@doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
"""

import logging
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market
from roboframework.services.collection import CollectionInterrupted
from roboframework.services.collection_flows import (
    ALERT_AFTER,
    ALERT_NOT_BEFORE,
    DailyFlows,
    FlowsState,
    moment_text,
    read_flows_state,
    waiting_for_evening,
)
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState

_LOG = logging.getLogger("roboframework.services")
_MARKET = Market.KR
# 날마다의 수집이 다 본 날을 적는 표시의 이름(Data.md 20.7).
_DAILY_THROUGH = "daily_through"
FINANCIALS_ENV = "ROBOFRAMEWORK_DAILY_FINANCIALS"
FINANCIALS_LABEL = "분기 재무"
FINANCIALS_FILE = "financials.json"
# 결과(`results`)에 쓰는 이름.
_RESULT = "dart"
_FILLED = "filled"
_TRIES = "tries"
_STALLED = "stalled"
_REFUSAL = "refusal"
# 예정 시각마다 시작하는 수의 한도. 도중에 죽은 것만 세어 되풀이되고, 끝난 것은 성패와 상관없이 다시 하지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
TRIES_PER_SLOT = 3
# 거절된 요청이 남은 날은 실패로 세지 않는다. 그 탓에 다 본 날(`daily_through`)이 이보다 오래 그대로면 실패다.
# @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
STALL_LIMIT = timedelta(days=3)
# 거절된 요청이 남은 채 마지막 성공이 이보다 오래 그대로면 알리고, 이어지면 이만큼마다 다시 알린다.
# @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
REFUSAL_ALERT_DAYS = timedelta(days=7)
# 거절된 요청의 이름(Data.md 20.7의 `refused_requests`)의 첫 낱말과 알림에 쓰는 단계의 이름.
_REFUSED_STAGES = {"accounts": "주요계정", "xbrl": "XBRL 원본", "company": "기업개황", "disclosures": "정기공시 목록"}
# 같은 키로 DART를 부르는 수집 단계들. 하나가 멈춰 쉬는 동안에는 다른 단계도 부르지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
DART_STAGES = (
    "dart_disclosure", "dart_corp_code", "dart_disclosure_backfill", "dart_financial", "dart_company", "dart_xbrl",
)
# 채운 뒤 새로 상장되어 한 번도 묻지 않은 회사는 덜 채운 것으로 보지 않는다. 채우기는 100곳씩 물으므로, 첫 기간에서
# 묻지 않은 회사가 이만큼이면 첫 기간도 마치지 못한 것이다.
_NEW_COMPANIES = 100


def financials_from_env(environ: Mapping[str, str], jobs: Collection[CollectionJob]) -> bool:
    """켰는지. 비었으면 거짓이고 수집 코드를 가져오지도 않는다. 글이 틀렸거나, 켰는데 공시 수집이 꺼져 있으면(jobs) ValueError.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    raw = environ.get(FINANCIALS_ENV, "")
    if not raw.strip():
        return False
    from roboframework.collector.financials import financials_setting

    try:
        enabled = financials_setting(raw)
    except ValueError:
        raise ValueError(f"{FINANCIALS_ENV}={raw!r} must be on or off") from None
    if enabled and CollectionJob.DISCLOSURES not in jobs:
        # 새로 접수된 보고서를 공시 목록에서 찾으므로, 공시를 받지 않으면 물을 것을 알 수 없다.
        raise ValueError(f"{FINANCIALS_ENV} needs the disclosures collection and DART_API_KEY")
    return enabled


class DailyFinancials(DailyFlows):
    """저녁 일봉 뒤에 예정 시각마다 한 번 분기 재무를 받는다. 실패해도 그날 다시 하지 않고 다음 예정 시각으로 넘긴다.

    때를 고르고 상태를 남기고 알리는 방법은 시세 밖 자료(DailyFlows)와 같다. collect는 run_daily_financials를 부르는
    함수다. DART를 부르는 단계가 쉬는 중이거나 채우기가 끝나지 않은 저장소면 부르지 않고 까닭을 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """

    label = FINANCIALS_LABEL
    file_name = FINANCIALS_FILE

    def __init__(
        self,
        data_dir: Path,
        collect: Callable[[], Mapping[str, Any]],
        state: CollectionState,
        enabled_jobs: Collection[CollectionJob],
        *,
        telegram_dir: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(
            data_dir, (_RESULT,), self._fetch, state, enabled_jobs, telegram_dir=telegram_dir, clock=clock,
        )
        self._collect = collect
        self._over = False
        # 이번 실행이 거절된 요청만 남기고 끝났는지. 알림의 때와 글이 다르다.
        self._is_refused_only = False

    def run(self, slot: datetime) -> None:
        """시작한 수를 먼저 적고 한 번 받는다. 자리를 내주거나 종료 신호로 끊긴 것은 따로 세어 시도에서 뺀다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        self._is_refused_only = False
        tries = self._tries(slot)
        # 저장소를 보기 전에 센다. 보다가 죽어도, DART를 부르다가 죽어도 되풀이해 켜는 동안 한도를 넘지 않는다.
        self._over = tries["started"] - tries["yielded"] >= TRIES_PER_SLOT
        if not self._over:
            tries["started"] += 1
            self._keep(**{_TRIES: tries})
        try:
            super().run(slot)
        except CollectionInterrupted:
            tries["yielded"] += 1
            self._keep(**{_TRIES: tries})
            raise

    def _tries(self, slot: datetime) -> dict[str, Any]:
        """그 예정 시각에 시작한 수와 스스로 끊은 수. 다른 예정 시각의 것이거나 모양이 틀리면 0부터다."""
        kept = self.state.results.get(_TRIES)
        found = {"slot": slot.isoformat(), "started": 0, "yielded": 0}
        if isinstance(kept, Mapping) and kept.get("slot") == found["slot"]:
            started, yielded = kept.get("started"), kept.get("yielded")
            if type(started) is int and type(yielded) is int and 0 <= yielded <= started:
                found |= {"started": started, "yielded": yielded}
        return found

    def _keep(self, **values: Any) -> None:
        """결과에 더해 적는다. None이면 지운다."""
        kept = {**self.state.results, **values}
        self._put(replace(self.state, results={name: value for name, value in kept.items() if value is not None}))

    def _fetch(self) -> dict[str, Any]:
        from roboframework.collector.failures import DART_ERROR_PAGE

        if self._over:
            return {"error": f"이 예정 시각에 {TRIES_PER_SLOT}번 시작했으나 도중에 죽어 끝내지 못함"}
        if read_flows_state(self._data_dir, self.file_name).results.get(_TRIES) != self.state.results.get(_TRIES):
            # 시작한 수를 적지 못하면(디스크가 가득 참) 다시 켤 때마다 처음인 줄 알고 부르게 된다.
            return {"error": "시작한 수를 상태 파일에 적지 못해 하지 않음"}
        resting = dart_rest(self._data_dir, self._clock())
        if resting is not None:
            return {"error": resting}
        problem = fill_gap(self._data_dir, confirmed=self.state.results.get(_FILLED))
        if problem is not None:
            # 다 채웠다는 앞의 확인은 이 저장소의 것이 아니다. 지워서 다시 채운 뒤에 처음부터 다 보게 한다.
            self._keep(**{_FILLED: None})
            return {"error": problem}
        # 부르기 앞에 적는다. 날마다의 수집이 정정판을 저장하고 앞 판을 받기 전에 멈추거나 끊기면 저장소가 덜 채운
        # 것처럼 보이고, 그것을 채우기가 끝나지 않았다고 읽으면 다시는 하지 않게 된다.
        self._keep(**{_FILLED: _accounts_since(self._data_dir)})
        report = self._collect()
        result = report.get("result")
        if isinstance(result, Mapping):
            is_refused = bool(result.get("refused"))
            self._is_refused_only = is_refused and not result.get("out_of_budget")
            stalled = None
            if is_refused or (not result.get("finished") and _STALLED in self.state.results):
                stalled = self._stalled()
            # 다 받아야 거절이 끝난 것이다. 호출 한도로 멈춘 날은 거절된 것을 다시 묻지 못했을 수 있다.
            refusal = None if result.get("finished") else self._refusal() if is_refused else self.state.results.get(_REFUSAL)
            results = {**self.state.results, _RESULT: dict(result), _STALLED: stalled, _REFUSAL: refusal}
            found = {"results": {name: value for name, value in results.items() if value is not None}}
            problem = _unfinished(result, stalled, self._today())
            return found if problem is None else {**found, "error": problem}
        if report.get("stopped"):
            found = {"error": f"DART 멈춤 {report['stopped']}"}
            if DART_ERROR_PAGE in str(report["stopped"]):
                # 잇따른 거절로 멈춘 날부터 센다. 다음 날에는 이미 거절된 것이라 멈추지 않고 거절만 남는다.
                found["results"] = {**self.state.results, _STALLED: self._stalled(), _REFUSAL: self._refusal()}
            return found
        return {"error": str(report.get("error") or "결과가 없음")}

    def _today(self) -> date:
        return self._clock().astimezone(_MARKET.timezone).date()

    def _stalled(self) -> dict[str, Any]:
        """다 본 날과, 거절이 남은 채 그날에 처음 머문 날. 다 본 날이 나아갔으면 오늘부터 센다."""
        from roboframework.storage.financials import FinancialStateLog

        through = FinancialStateLog(self._data_dir).read(_MARKET).get(_DAILY_THROUGH)
        found = {"through": None if through is None else through.isoformat(), "since": self._today().isoformat()}
        kept = self.state.results.get(_STALLED)
        if isinstance(kept, Mapping) and kept.get("through") == found["through"] and _day(kept.get("since")) is not None:
            return dict(kept)
        return found

    def _refusal(self) -> dict[str, Any]:
        """다 받은 뒤 처음 거절된 날과 그것을 알린 날. 처음이거나 모양이 틀리면 오늘부터다."""
        kept = self.state.results.get(_REFUSAL)
        if isinstance(kept, Mapping) and _day(kept.get("since")) is not None:
            return dict(kept)
        return {"since": self._today().isoformat()}

    def _succeed(self, state: FlowsState, now: datetime) -> FlowsState:
        refused = state.results[_RESULT].get("refused")
        if not refused:
            return super()._succeed(state, now)
        # 거절은 수집기가 알리지 않는다. 다 받은 것은 아니므로 마지막 성공과 이어진 실패 수는 그대로 둔다.
        _LOG.warning("DART가 %s 요청 %s개를 거절했다. 다음 실행이 다시 묻는다.", self.label, refused)
        return self._alert(replace(state, failures=self.state.failures), now)

    def _alert(self, state: FlowsState, now: datetime) -> FlowsState:
        """거절만 남은 날은 마지막 성공이나 다 본 날이 오래 그대로일 때 알리고 이레마다 되풀이한다. 그 밖은 DailyFlows와 같다."""
        if not self._is_refused_only:
            return super()._alert(state, now)
        local = now.astimezone(_MARKET.timezone)
        today = local.date()
        refusal = state.results[_REFUSAL]
        last = None if state.last_success_at is None else state.last_success_at.astimezone(_MARKET.timezone).date()
        is_late = today - (last or date.fromisoformat(refusal["since"])) > REFUSAL_ALERT_DAYS
        # problem이 있으면 다 본 날이 멈춘 것이다. 앞의 알림에 없던 멈춤은 이레를 기다리지 않는다.
        stalled_since = None
        if state.problem is not None and state.failures >= ALERT_AFTER:
            stalled_since = state.results[_STALLED]["since"]
        is_new_stall = stalled_since is not None and refusal.get("stalled_since") != stalled_since
        alerted = _day(refusal.get("alerted_on"))
        is_recent = alerted is not None and alerted <= today < alerted + REFUSAL_ALERT_DAYS
        if not is_new_stall and (is_recent or not (is_late or stalled_since)):
            if (pending := refusal.get("pending")) is not None:
                kept = {key: value for key, value in refusal.items() if key != "pending"}
                notice = state.pending_alert
                if isinstance(pending, dict) and pending.get("text") == notice:
                    notice = None
                return replace(state, pending_alert=notice, results={**state.results, _REFUSAL: kept})
            return state
        text = _refusal_text(self.label, state.results[_RESULT], refusal["since"], last, stalled_since)
        pending = {"text": text, "stalled_since": stalled_since}
        queued = replace(state, pending_alert=text,
                         results={**state.results, _REFUSAL: {**refusal, "pending": pending}})
        return queued if local.time() < ALERT_NOT_BEFORE else self._post_alert(queued, text, today)

    def _post_alert(self, state: FlowsState, text: str, today: date) -> FlowsState:
        told = super()._post_alert(state, text, today)
        refusal = state.results.get(_REFUSAL)
        pending = refusal.get("pending") if isinstance(refusal, dict) else None
        if told is state or not isinstance(pending, dict) or pending.get("text") != text:
            return told
        marked = {**refusal, "alerted_on": today.isoformat(), "stalled_since": pending.get("stalled_since")}
        del marked["pending"]
        return replace(told, results={**told.results, _REFUSAL: marked})

    def _postpone(self, state: FlowsState, slot: datetime, now: datetime) -> FlowsState:
        # 거절된 요청은 곧바로 다시 보내도 같은 답이었고, 하루 한도는 그날 풀리지 않는다. 다시 켜도 그날은 하지 않게 파일에 적는다.
        return replace(state, completed_slot=slot, retry_at=None)

    def _describe(self, results: Mapping[str, Any]) -> str:
        return _one(results.get(_RESULT))


def dart_rest(data_dir: Path, now: datetime) -> str | None:
    """DART의 어느 단계가 하루 한도 같은 멈춤으로 쉬는 중이면 그 까닭.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    from roboframework.storage import StopLog

    stops = StopLog(data_dir)
    for stage in DART_STAGES:
        record = stops.read(_MARKET, stage)
        if record is not None and record.is_open and record.resume_at is not None and now < record.resume_at:
            reason = record.kind if record.code is None else f"{record.kind} {record.code}"
            return f"DART의 앞선 멈춤으로 {moment_text(record.resume_at)}까지 쉼({stage} {reason})"
    return None


def fill_gap(data_dir: Path, *, confirmed: object = None) -> str | None:
    """2015년부터의 채우기(`financials all`)에서 남은 것. 다 마쳤으면 None이다. 읽기만 한다.

    공시 목록의 끝날, 첫 기간에 물은 회사들이 나머지 기간에도 모두 물었는지, 그 회사들의 기업개황, 정정판의 앞 판을
    본다. 물었다가 실패하거나 없다고 온 것은 물은 것으로 본다. 
    confirmed는 앞서 다 채운 것을 확인한 때의 주요계정을 처음 물은 날(`YYYY-MM-DD`)이다. 지금 표시와 같으면 같은 채우기이므로
    표시만 보고, 다르면(지우고 다시 채움) 처음부터 다 본다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    from roboframework.collector.financials import (
        ACCOUNTS_SINCE_MARK,
        DISCLOSURE_BACKFILL_FIRST_DAY,
        FIRST_YEAR,
        REGULAR_DISCLOSURES_LAST_DAY,
        REGULAR_DISCLOSURES_MARK,
        financial_universe,
    )
    from roboframework.marketdata.dart_financials import DartReport
    from roboframework.storage import DisclosureStore, FailureLog
    from roboframework.storage.financials import (
        PERIODIC_REPORT_PATTERN,
        CompanyStore,
        FinancialAskLog,
        FinancialStateLog,
        FinancialStore,
        period_end_of,
        report_editions,
    )

    marks = FinancialStateLog(data_dir).read(_MARKET)
    listed = marks.get(REGULAR_DISCLOSURES_MARK)
    if listed is None or listed < REGULAR_DISCLOSURES_LAST_DAY:
        return _gap("정기공시 목록")
    since: date | None = marks.get(ACCOUNTS_SINCE_MARK)
    if since is None:
        return _gap("주요계정")
    if confirmed == since.isoformat():
        return None

    asks = FinancialAskLog(data_dir)
    first = set(asks.read(_MARKET, FIRST_YEAR, DartReport.Q1.value))
    try:
        universe = set(financial_universe(data_dir))
    except ValueError:
        return _gap("고유번호 목록")
    if len(universe - first) >= _NEW_COMPANIES or not first:
        return _gap("주요계정")
    companies = CompanyStore(data_dir)
    fiscal = {corp: item.fiscal_month for corp, item in companies.read(_MARKET).items()}
    for year in range(FIRST_YEAR, since.year + 1):
        for report in (DartReport.Q1, DartReport.HALF, DartReport.Q3, DartReport.ANNUAL):
            left = first - set(asks.read(_MARKET, year, report.value))
            # 채우기를 돌 때 끝난 기간만 본다. 결산월은 그 뒤에 알았을 수 있어 12월로 본 끝날도 함께 본다.
            if any(
                period_end_of(year, report.value) < since
                and period_end_of(year, report.value, fiscal.get(corp, 12)) < since
                for corp in left
            ):
                return _gap(f"주요계정 {year}년 {report.name}")
    failures = FailureLog(data_dir)
    if first - set(companies.confirmed(_MARKET)) - set(failures.read(_MARKET, "dart_company")):
        return _gap("기업개황")
    store = FinancialStore(data_dir)
    stored = set(store.receipts(_MARKET))
    done = stored | set(store.xbrl_outcomes(_MARKET)) | set(failures.read(_MARKET, "dart_xbrl"))
    index = report_editions(
        DisclosureStore(data_dir).read(
            _MARKET, DISCLOSURE_BACKFILL_FIRST_DAY, date.max, name_pattern=PERIODIC_REPORT_PATTERN
        )
    )
    # 채우기가 받는 것과 같다: 정정판이 저장된 보고서의, 그 앞에 접수된 판 모두(Data.md 20.7).
    groups: dict[object, list[Any]] = {}
    for edition in index.values():
        groups.setdefault(edition.group, []).append(edition)
    for receipt in stored:
        latest = index.get(receipt)
        if latest is not None and latest.amended and any(
            item.sequence < latest.sequence and item.receipt_no not in done for item in groups[latest.group]
        ):
            return _gap("정정 보고서의 앞 판(XBRL)")
    return None


def _accounts_since(data_dir: Path) -> str | None:
    from roboframework.collector.financials import ACCOUNTS_SINCE_MARK
    from roboframework.storage.financials import FinancialStateLog

    since = FinancialStateLog(data_dir).read(_MARKET).get(ACCOUNTS_SINCE_MARK)
    return None if since is None else since.isoformat()


def financials_status_lines(
    data_dir: Path,
    *,
    enabled_jobs: Collection[CollectionJob] = (),
    now: datetime | None = None,
    problem: str | None = None,
) -> list[str]:
    """`status`의 끝에 더할 줄. 켰거나 설정이 틀렸을 때(problem)만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    if problem is not None:
        return ["", f"[{FINANCIALS_LABEL}] 설정이 틀려 꺼짐: {problem}"]
    state = read_flows_state(Path(data_dir), FINANCIALS_FILE)
    lines = ["", f"[{FINANCIALS_LABEL}] 켬", f"  마지막 성공: {moment_text(state.last_success_at)}"]
    waiting = waiting_for_evening(Path(data_dir), state, enabled_jobs, now)
    if waiting is not None:
        lines.append(f"  저녁 일봉을 기다림({moment_text(waiting)} 예정분)")
    if state.problem is not None:
        lines.append(f"  마지막 시도: {moment_text(state.last_attempt_at)}, {state.problem} ({state.failures}번 이어서)")
        lines.append("  다시 할 때: 다음 저녁 일봉 뒤")
    if _RESULT in state.results:
        lines.append(f"  받은 것: {_one(state.results[_RESULT])}")
    return lines


def _unfinished(result: Mapping[str, Any], stalled: Mapping[str, Any] | None, today: date) -> str | None:
    """실패로 셀 까닭. 거절된 요청만 남은 것은 다 본 날이 STALL_LIMIT보다 오래 그대로일 때만 실패다. 없으면 None이다."""
    reasons = []
    since = None if stalled is None else _day(stalled["since"])
    is_stalled = since is not None and today - since > STALL_LIMIT
    if result.get("refused") and (is_stalled or result.get("out_of_budget")):
        reasons.append(f"DART가 거절한 요청 {result['refused']}개(다음 실행이 다시 물음)")
    if is_stalled:
        reasons.append(f"그 탓에 {since}부터 다 본 날이 나아가지 못함")
    if result.get("out_of_budget"):
        reasons.append("하루에 부를 만큼 불러 남음")
    if not result.get("finished") and not result.get("refused") and not reasons:
        reasons.append("까닭을 알 수 없이 끝나지 않음")
    return ", ".join(reasons) or None


def _refusal_text(
    label: str, result: Mapping[str, Any], since: str, last: date | None, stalled_since: str | None
) -> str:
    stages = Counter(
        _REFUSED_STAGES.get(str(name).split(" ", 1)[0], "그 밖") for name in result.get("refused_requests") or ()
    )
    named = ", ".join(f"{stage} {count}" for stage, count in stages.items()) or "단계를 모름"
    success = "마지막 성공은 없다" if last is None else f"마지막 성공은 {last}이다"
    stall = "" if stalled_since is None else f" 그 탓에 {stalled_since}부터 새 보고서를 다 본 날이 나아가지 못한다."
    return (f"[수집] {label}: DART가 요청 {result['refused']}개를 거절해 다 받지 못하고 있다({named}). "
            f"{since}부터 이어졌고 {success}.{stall} 다음 실행이 다시 묻는다. 할 일은 설계 문서 Deploy.md 8.10에 있다.")


def _day(text: object) -> date | None:
    try:
        return date.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None


def _gap(what: str) -> str:
    return f"채우기가 끝나지 않아 하지 않음({what}이 남음)"


def _one(result: object) -> str:
    if not isinstance(result, Mapping):
        return "없음"
    return (f"본 날 {result.get('days', 0)}, 더한 판 {result.get('added', 0)}, 늦은 판을 기다리는 보고서 "
            f"{result.get('behind', 0)}, DART 호출 {result.get('calls', 0)}"
            + (f", 거절된 요청 {result['refused']}(다음 실행이 다시 물음)" if result.get("refused") else ""))
