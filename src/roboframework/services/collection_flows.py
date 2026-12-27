"""수집 서비스의 시세 밖 자료 넷의 날마다 갱신(8.8). 켜는 값이 있을 때만 만든다.

받는 일은 roboframework.collector.flows의 run_daily_flows가 하고, 이 모듈은 언제 부를지와 결과를 남기고 알리는 일만 한다.

@doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
"""

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware
from roboframework.services.collection import RETRY_INTERVAL, latest_slot
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState, service_folder
from roboframework.services.runner import LOGGER_NAME
from roboframework.storage.files import StorageError, read_json, write_json

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
_VERSION = 1
FLOWS_ENV = "ROBOFRAMEWORK_DAILY_FLOWS"
# 저녁 일봉의 아침 다시 하기(06:30~08:30)와 목표 만들기(07:30, 마지막 다시 만들기 08:30)를 비켜 간다.
FLOWS_QUIET_START = time(6, 30)
FLOWS_QUIET_END = time(9)
# 이만큼 이어서 끝나지 못하면 하루에 한 번 알린다.
ALERT_AFTER = 2
# 새벽의 알림은 이 시각까지 미뤄 사람이 깨어 있을 때 보낸다.
ALERT_NOT_BEFORE = time(7)
# 실패한 종목이 자료마다 이 몫을 넘으면 끝나지 못한 것으로 본다.
FAILED_SHARE_LIMIT = 0.05
FLOWS_LABEL = "시세 밖 자료"
_DATASET_LABELS = {"investor": "투자자별 매매", "short_sale": "공매도", "credit": "신용 잔고", "loan": "대차 거래"}


def flows_from_env(environ: Mapping[str, str]) -> tuple[str, ...]:
    """켤 자료의 이름들(`FLOW_ORDER` 차례). 비었으면 빈 튜플이고 수집 코드를 가져오지도 않는다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    raw = environ.get(FLOWS_ENV, "")
    if not raw.strip():
        return ()
    from roboframework.collector.flows import flow_datasets_setting

    try:
        chosen = flow_datasets_setting(raw)
    except ValueError as error:
        raise ValueError(f"{FLOWS_ENV}={raw!r}: {error}") from None
    return tuple(item.value for item in chosen)


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowsState:
    """날마다 갱신의 마지막 시도와 결과(`flows.json`).

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """

    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    completed_slot: datetime | None = None
    problem: str | None = None
    retry_at: datetime | None = None
    failures: int = 0
    alerted_on: date | None = None
    results: Mapping[str, Any] = field(default_factory=dict)
    # 새벽이라 미뤄 둔 알림의 글.
    pending_alert: str | None = None


def flows_state_file(data_dir: Path, name: str = "flows.json") -> Path:
    """`services/collection/flows.json`. name을 주면 같은 모양의 다른 상태 파일이다(8.10).

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    return service_folder(data_dir) / name


def read_flows_state(data_dir: Path, name: str = "flows.json") -> FlowsState:
    """읽지 못하면 경고를 남기고 빈 상태다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    try:
        return read_json(flows_state_file(data_dir, name), _VERSION, _parse, FlowsState())
    except StorageError as error:
        _LOG.warning("starting the daily flows with an empty state: %s", error)
        return FlowsState()


class DailyFlows:
    """할 때가 되면 시세 밖 자료를 한 번 받고 결과를 남긴다. CollectionLoop가 할 수집이 없을 때만 부른다.

    run_flows는 run_daily_flows를 부르는 함수다(시험에서 바꾼다). 끊으라는 CollectionInterrupted는 그대로 낸다.
    분기 재무(8.10)가 이 클래스를 이어받아 이름, 상태 파일, 실패 뒤에 할 일만 바꾼다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """

    label = FLOWS_LABEL
    file_name = "flows.json"

    def __init__(
        self,
        data_dir: Path,
        datasets: Sequence[str],
        run_flows: Callable[[], Mapping[str, Any]],
        state: CollectionState,
        enabled_jobs: Collection[CollectionJob],
        *,
        telegram_dir: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self.datasets = tuple(datasets)
        self._run_flows = run_flows
        self._collection = state
        self._needs_evening = CollectionJob.DAILY_RAW_KIS in enabled_jobs
        self._telegram_dir = telegram_dir
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self.state = read_flows_state(self._data_dir, self.file_name)
        # 다시 켜면 바로 해 보도록 기다림은 기억만 한다(8.4와 같다).
        self._waiting: tuple[datetime, datetime] | None = None

    def due(self) -> datetime | None:
        """지금 받을 예정 시각. 할 때가 아니면 None이다.

        @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
        """
        now = require_aware(self._clock(), "clock()")
        self._send_pending(now)
        slot = latest_slot(CollectionJob.DAILY_RAW_KIS, now)
        if slot is None or self.quiet(now):
            return None
        completed = self.state.completed_slot
        if completed is not None and slot <= completed <= now:
            return None
        if self._needs_evening:
            evening = self._collection.job(CollectionJob.DAILY_RAW_KIS).completed_slot
            if evening is None or evening < slot or evening > now:
                return None
        if self._waiting is not None:
            tried, retry_at = self._waiting
            if tried == slot and now < retry_at <= now + RETRY_INTERVAL:
                return None
        return slot

    @staticmethod
    def quiet(now: datetime) -> bool:
        """평일 06:30~09:00(목표 만들기의 때)인지.

        @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
        """
        local = require_aware(now, "now").astimezone(_KST)
        return local.weekday() < 5 and FLOWS_QUIET_START <= local.time() < FLOWS_QUIET_END

    def run(self, slot: datetime) -> None:
        """한 번 받고 결과를 남긴다. 끊기면(CollectionInterrupted) 시도한 때만 남는다.

        @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
        """
        self._put(replace(self.state, last_attempt_at=self._clock()))
        _LOG.info("%s 수집을 시작한다(%s).", self.label, ", ".join(self.datasets))
        try:
            report = dict(self._run_flows())
        except Exception as error:  # noqa: BLE001 - 이 자료의 실패가 다른 수집을 막지 않는다.
            report = {"error": type(error).__name__}
        now = self._clock()
        results = report.get("results") if isinstance(report.get("results"), dict) else {}
        problem = _problem(report, results)
        if problem is None:
            self._waiting = None
            done = replace(self.state, completed_slot=slot, problem=None, retry_at=None, failures=0, results=results,
                           pending_alert=None)
            self._put(self._succeed(done, now))
            _LOG.info("%s 수집을 마쳤다: %s", self.label, self._describe(results))
            return
        state = replace(self.state, problem=problem, failures=self.state.failures + 1,
                        results=results or self.state.results)
        state = self._postpone(state, slot, now)
        when = "다음 예정 시각에" if state.retry_at is None else (
            state.retry_at.astimezone(_KST).strftime("%Y-%m-%d %H:%M") + " 뒤에")
        _LOG.warning("%s 수집을 끝내지 못했다: %s. %s 다시 한다.", self.label, problem, when)
        self._put(self._alert(state, now))

    def _succeed(self, state: FlowsState, now: datetime) -> FlowsState:
        """실패 없이 끝난 때를 적는다."""
        return replace(state, last_success_at=now)

    def _postpone(self, state: FlowsState, slot: datetime, now: datetime) -> FlowsState:
        """끝내지 못한 예정 시각을 언제 다시 할지 적는다. 여기서는 RETRY_INTERVAL 뒤다."""
        retry_at = now + RETRY_INTERVAL
        self._waiting = (slot, retry_at)
        return replace(state, retry_at=retry_at)

    def _describe(self, results: Mapping[str, Any]) -> str:
        return _summary(results)

    def _alert(self, state: FlowsState, now: datetime) -> FlowsState:
        """이어서 ALERT_AFTER번 이상 끝나지 못했으면 하루에 한 번 보낼 함에 둔다. 07시 앞이면 07시까지 미룬다."""
        local = now.astimezone(_KST)
        today = local.date()
        if state.failures < ALERT_AFTER or state.alerted_on == today:
            return state
        text = f"[수집] {self.label}를 {state.failures}번 이어서 받지 못했다: {state.problem}"
        if local.time() < ALERT_NOT_BEFORE:
            # 같은 날 안에서는 마지막 글로 바꿔 한 번만 보낸다.
            return replace(state, pending_alert=text)
        return self._post_alert(state, text, today)

    def _send_pending(self, now: datetime) -> None:
        """미뤄 둔 알림을 07시가 지나면 보낸다. 그사이 마쳤으면 보내지 않는다."""
        text = self.state.pending_alert
        if text is None:
            return
        local = now.astimezone(_KST)
        if self.state.problem is None:
            self._put(replace(self.state, pending_alert=None))
            return
        if self.state.alerted_on == local.date():
            # 그날 이미 알렸다(07시 뒤의 실패가 먼저 알림). 두 번 보내지 않는다.
            self._put(replace(self.state, pending_alert=None))
            return
        if local.time() < ALERT_NOT_BEFORE:
            return
        self._put(self._post_alert(self.state, text, local.date()))

    def _post_alert(self, state: FlowsState, text: str, today: date) -> FlowsState:
        if self._telegram_dir is None:
            _LOG.warning("%s. No telegram folder is set, so only this log tells it.", text)
            return replace(state, alerted_on=today, pending_alert=None)
        from roboframework.services.telegram_folder import TelegramFolder

        try:
            TelegramFolder(self._telegram_dir).post_text(text)
        except OSError as error:
            _LOG.error("cannot leave the daily flows notice: %s", type(error).__name__)
            return state
        _LOG.warning("%s", text)
        # 알렸으면 미뤄 둔 글도 비운다. 남기면 다음 _send_pending이 같은 날 또 보낸다.
        return replace(state, alerted_on=today, pending_alert=None)

    def _put(self, state: FlowsState) -> None:
        self.state = state
        content = {item.name: _to_json(getattr(state, item.name)) for item in fields(state)}
        try:
            write_json(flows_state_file(self._data_dir, self.file_name), _VERSION, content)
        except OSError as error:
            # 상태는 잃어도 그날 한 번 더 받을 뿐이다. 디스크가 가득 찼다고 서비스가 죽으면 안 된다.
            _LOG.error("cannot write the daily flows state: %s", type(error).__name__)


def flows_status_lines(
    data_dir: Path,
    datasets: Sequence[str],
    *,
    enabled_jobs: Collection[CollectionJob] = (),
    now: datetime | None = None,
    problem: str | None = None,
) -> list[str]:
    """`status`의 끝에 더할 줄. 켰거나 설정이 틀렸을 때(problem)만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    if problem is not None:
        return ["", f"[{FLOWS_LABEL}] 설정이 틀려 꺼짐: {problem}"]
    state = read_flows_state(Path(data_dir))
    names = ", ".join(_DATASET_LABELS.get(name, name) for name in datasets)
    lines = ["", f"[{FLOWS_LABEL}] 켬 ({names})", f"  마지막 성공: {moment_text(state.last_success_at)}"]
    waiting = waiting_for_evening(Path(data_dir), state, enabled_jobs, now)
    if waiting is not None:
        lines.append(f"  저녁 일봉을 기다림({moment_text(waiting)} 예정분)")
    if state.problem is not None:
        lines.append(f"  마지막 시도: {moment_text(state.last_attempt_at)}, {state.problem} ({state.failures}번 이어서)")
        lines.append(f"  다시 할 시각: {moment_text(state.retry_at)}")
    for name, result in state.results.items():
        if isinstance(result, dict):
            lines.append(f"  {_DATASET_LABELS.get(name, name)}: {_one(result)}")
    return lines


def waiting_for_evening(
    data_dir: Path, state: FlowsState, enabled_jobs: Collection[CollectionJob], now: datetime | None
) -> datetime | None:
    """받을 예정 시각이 왔는데 그 저녁 일봉을 아직 마치지 않았으면 그 예정 시각.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    if now is None or CollectionJob.DAILY_RAW_KIS not in enabled_jobs:
        return None
    slot = latest_slot(CollectionJob.DAILY_RAW_KIS, now)
    if slot is None or (state.completed_slot is not None and state.completed_slot >= slot):
        return None
    evening = CollectionState(data_dir).job(CollectionJob.DAILY_RAW_KIS).completed_slot
    return slot if evening is None or evening < slot else None


def _problem(report: Mapping[str, Any], results: Mapping[str, Any]) -> str | None:
    if report.get("error") is not None:
        return str(report["error"])
    problems = []
    for name, result in results.items():
        if not isinstance(result, dict):
            continue
        if result.get("stopped"):
            problems.append(f"{name} {result.get('stopped')}")
            continue
        failed = len(result.get("failed") or [])
        done = result.get("done") if isinstance(result.get("done"), int) else 0
        if failed and failed > FAILED_SHARE_LIMIT * (done + failed):
            problems.append(f"{name} 실패한 종목 {failed}/{done + failed}")
    return "; ".join(problems) if problems else None


def _one(result: Mapping[str, Any]) -> str:
    failed = result.get("failed") or []
    text = f"더한 판 {result.get('added', 0)}, 같은 값 {result.get('confirmed', 0)}, 실패한 종목 {len(failed)}"
    if result.get("stopped"):
        text += f", 멈춤 {result['stopped']}"
    return text


def _summary(results: Mapping[str, Any]) -> str:
    return "; ".join(f"{name} {_one(result)}" for name, result in results.items() if isinstance(result, dict))


def moment_text(value: datetime | None) -> str:
    """`status`에 쓰는 한국 시각. 없으면 `없음`.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    return "없음" if value is None else value.astimezone(_KST).strftime("%Y-%m-%d %H:%M KST")


def _to_json(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return dict(value)
    return value


def _parse(content: dict[str, object]) -> FlowsState:
    def moment(name: str) -> datetime | None:
        raw = content.get(name)
        return None if raw is None else require_aware(datetime.fromisoformat(str(raw)), name)

    try:
        alerted = content.get("alerted_on")
        failures = content.get("failures", 0)
        results = content.get("results", {})
        if isinstance(failures, bool) or not isinstance(failures, int) or failures < 0:
            raise ValueError("failures must be a whole number")
        if not isinstance(results, dict):
            raise ValueError("results must be an object")
        problem = content.get("problem")
        pending = content.get("pending_alert")
        return FlowsState(
            last_attempt_at=moment("last_attempt_at"),
            last_success_at=moment("last_success_at"),
            completed_slot=moment("completed_slot"),
            problem=None if problem is None else str(problem),
            retry_at=moment("retry_at"),
            failures=failures,
            alerted_on=None if alerted is None else date.fromisoformat(str(alerted)),
            results=results,
            pending_alert=None if pending is None else str(pending),
        )
    except (TypeError, ValueError) as error:
        raise StorageError(f"the daily flows state is malformed: {error}") from error
