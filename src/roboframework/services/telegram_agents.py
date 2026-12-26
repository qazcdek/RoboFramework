"""봇의 에이전트 창구(켤 때만): 연구 에이전트의 주 1회 요약을 보내고 그 글의 버튼과 명령을 엔진에 넘긴다.

봇 프로세스는 에이전트 폴더의 파일을 읽지 않는다. 에이전트의 코드와 파일은 토큰과 키의 변수를 뺀 환경의 자식 프로세스
(`python -m roboframework.services.telegram_agents`)만 다루고, 봇은 그 한 줄 답과 텔레그램 폴더의 `agents/` 아래
파일만 본다. 자식은 따로 도는 스레드가 부르므로 느리거나 죽어도 받기와 매매의 보낼 함은 그대로 돈다.

@doc: knowledge/semantic/design/Deploy.md#147-에이전트-창구켤-때만
"""

import argparse
import json
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from roboframework.isolation.limits import DATA_DIR_ENV, TRADING_DIR_ENV
from roboframework.market import Market, require_aware
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import TELEGRAM_DIR_ENV, _write_private

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
# 켜는 값. `on`일 때만 켠다. 비었거나 `off`면 끄고, 그 밖의 값은 오류 로그를 남기고 끈다(봇은 그대로 뜬다).
AGENTS_ENV = "ROBOFRAMEWORK_TELEGRAM_AGENTS"
# 에이전트 폴더(엔진의 `roboframework.agents.paths.AGENTS_DIR_ENV`와 같은 이름). 봇 프로세스가 에이전트 패키지를
# 싣지 않게 여기 따로 적는다.
AGENTS_DIR_ENV = "ROBOFRAMEWORK_AGENTS_DIR"
# 1층 확인 장부의 폴더(엔진의 `roboframework.agents.model_round.CONFIRMATION_NAMES_ENV`와 같은 이름). 주간 요약이
# 확인을 돌린 횟수를 세는 데 쓴다. 없어도 된다.
# @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
CONFIRMATIONS_ENV = "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"
# 자식 프로세스에 넘기는 변수. 텔레그램 토큰과 대화방, 증권사 키, 키 저장소의 자리는 없다. 데이터 폴더와 계좌
# 폴더의 자리는 에이전트 폴더가 그것들과 겹치지 않는지 보는 데만 쓴다.
# @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
CHILD_ENV = (
    "PATH", "HOME", "LANG", "LC_ALL", "TZ", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "XDG_CONFIG_HOME",
    "XDG_DATA_HOME", AGENTS_DIR_ENV, TELEGRAM_DIR_ENV, DATA_DIR_ENV, TRADING_DIR_ENV,
    CONFIRMATIONS_ENV,
)
# 버튼과 명령 하나, 주간 요약 하나를 만드는 자식의 시간 한도(초).
ACTION_TIMEOUT = 20.0
WEEKLY_TIMEOUT = 120.0
# 처리를 기다리는 버튼과 명령의 수. 넘으면 받지 않고 그렇게 답한다.
QUEUE_LIMIT = 20
# 일이 없을 때 주간 요약의 때를 다시 보는 간격(초).
WORK_WAIT = 30.0
# 보낸 지(누른 지) 이보다 오래된 다시 돎은 듣지 않고 다시 보내 달라고 답한다. 멈춤은 늦어도 듣는다.
# @doc: knowledge/semantic/design/Deploy.md#1472-받기
RESUME_WITHIN = timedelta(minutes=10)
# 주간 요약은 월요일 이 시각(KST)부터 만든다.
WEEKLY_FROM_HOUR = 6
# 승인 요청이 오가는 아침(KST). 이 사이에는 주간 요약을 만들지도 보내지도 않는다.
QUIET_FROM = (7, 0)
QUIET_UNTIL = (9, 10)
# 주간 요약을 만들지 못했을 때와 보낸 기록이 깨졌을 때 다시 해 보는 간격(초).
WEEKLY_RETRY = 1800.0
WEEKLY_BROKEN_RETRY = 6 * 3600.0
# 창구의 글 하나를 보내는 시간 한도(초). 한 고리에 하나만 보낸다.
SEND_TIMEOUT = 5.0
# 텔레그램이 받지 않았을 때 다시 보내기 전의 기다림(초): 처음과 가장 긴 것.
FIRST_WAIT = 30.0
MAX_WAIT = 600.0
# 보내지 못한 답과 주간 요약을 두는 가장 긴 때. 지나면 `agents/failed/`로 옮긴다.
REPLY_KEEP = timedelta(hours=1)
WEEKLY_KEEP = timedelta(days=3)
# 실패로 끝난 회차의 알림이 돌아보는 가장 긴 때. 처음 켰거나 봇이 오래 꺼져 있었어도 이보다 오래된 것은 알리지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
FAILURES_BACK = timedelta(days=7)
# 자식의 답과 창구 파일 하나의 크기 한도(바이트), 글의 길이 한도(UTF-16 단위), 버튼 줄의 수와 버튼 글의 길이.
MAX_BYTES = 64 * 1024
TEXT_LIMIT = 3500
MAX_BUTTON_ROWS = 8
BUTTON_TEXT_LIMIT = 40
# 창구를 켠 봇의 도움말 끝에 붙는 줄.
# @doc: knowledge/semantic/design/Deploy.md#144-명령
HELP_LINES = (
    "/agents stop, /agents resume 연구 에이전트를 모두 멈추고 다시 돌린다\n"
    "/card reject <카드 ID> 전략 카드를 거절한다\n"
    "에이전트 명령은 매매의 긴급 정지(/halt)와 자동 투자(/auto)를 바꾸지 않는다."
)
BUSY_TEXT = "[에이전트] 밀린 일이 많아 받지 못했습니다. 잠시 뒤 다시 해 주세요."
LATE_RESUME_TEXT = (
    "[에이전트] 보낸 지 10분이 넘었거나 언제 눌렀는지 알 수 없는 '다시 돌림'이라 듣지 않았습니다. "
    "다시 돌리려면 /agents resume을 다시 보내 주세요."
)
_OUTBOX, _SENT, _FAILED = "outbox", "sent", "failed"
_REMEMBERED = 1000
_ID = re.compile(r"agents-weekly-[0-9]{4}-W[0-9]{2}(-record-broken)?")
_FAILURES_ID = re.compile(r"agents-failures-([0-9]{4}-[0-9]{2}-[0-9]{2})")
_DATA = re.compile(r"ag:(stop|resume):[0-9]{4}-W[0-9]{2}|ag:reject:[0-9]{4}-W[0-9]{2}:c-[0-9a-f]{16}")
_WORD = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_NAMES = ("agents", "card")
_ERROR_NAME = re.compile(r"[A-Za-z]{1,40}")
_WEEKLY_RESULTS = ("sent", "already_sent", "notify_none", "record_broken")
_counter_lock = threading.Lock()
_counter = 0

# (인자, 시간 한도 초) -> (종료 코드 또는 None(시간 한도), 표준 출력)
RunChild = Callable[[Sequence[str], float], tuple[int | None, str]]


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentButton:
    """허락한 1:1 대화의 사용자가 누른 `ag:` 버튼 하나.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """

    data: str
    update_id: int
    # 누른 지 RESUME_WITHIN이 넘었을 수 있다(텔레그램은 누른 때를 주지 않는다).
    late: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentCommand:
    """허락한 1:1 대화의 사용자가 보낸 `/agents`나 `/card` 명령 하나.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """

    name: str
    args: tuple[str, ...]
    update_id: int
    # 보낸 때. 모르면 None이고 늦은 것으로 본다.
    sent_at: datetime | None = None


class ButtonSender(Protocol):
    """창구가 쓰는 연결의 부분. 시험에서는 가짜를 준다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """

    def send_text(self, text: str, *, quick: bool = ..., timeout_seconds: float | None = ...) -> object: ...

    def send_buttons(
        self,
        text: str,
        buttons: Sequence[Sequence[tuple[str, str]]],
        *,
        plain: bool = ...,
        link_preview: bool = ...,
        quick: bool = ...,
        timeout_seconds: float | None = ...,
    ) -> object: ...


def agents_dir(environ: Mapping[str, str]) -> Path | None:
    """창구를 켤 에이전트 폴더. 끈 때(처음 값)와 폴더가 없을 때는 None이고 봇은 이 기능 전과 같다.

    `ROBOFRAMEWORK_TELEGRAM_AGENTS=on`이고 `ROBOFRAMEWORK_AGENTS_DIR`이 이미 있는 절대 경로의 폴더(링크 아님)일 때만
    그 폴더를 준다. 설정이 틀려도 예외를 내지 않는다(봇의 승인과 정지는 이 기능의 설정에 걸리지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    raw = environ.get(AGENTS_ENV, "").strip().lower()
    if raw in ("", "off"):
        return None
    if raw != "on":
        _LOG.error("%s must be on or off; the agents desk stays off", AGENTS_ENV)
        return None
    value = environ.get(AGENTS_DIR_ENV, "").strip()
    path = Path(value) if value else None
    try:
        usable = path is not None and path.is_absolute() and not path.is_symlink() and path.is_dir()
    except OSError:
        usable = False
    if path is None or not usable:
        _LOG.error("%s is not an existing absolute folder; the agents desk stays off", AGENTS_DIR_ENV)
        return None
    return path


class ChildRunner:
    """`python -m roboframework.services.telegram_agents <인자>`를 CHILD_ENV의 변수만 넘겨 새 프로세스로 돌린다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = {name: environ[name] for name in CHILD_ENV if name in environ}

    def __call__(self, args: Sequence[str], timeout: float) -> tuple[int | None, str]:
        """돌려서 (종료 코드, 표준 출력의 끝 MAX_BYTES)를 준다. 한도를 넘으면 무리째 끝내고 코드는 None이다."""
        with tempfile.TemporaryFile() as out:
            process = subprocess.Popen(
                [sys.executable, "-m", "roboframework.services.telegram_agents", *args],
                stdout=out,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=self._environ,
                # 새 세션의 무리로 띄워, 끝낼 때 자식이 띄운 것까지 함께 끝낸다.
                start_new_session=True,
            )
            code: int | None
            try:
                code = process.wait(max(timeout, 0.0))
            except subprocess.TimeoutExpired:
                # 아직 거두지 않은 자식이라 그 번호의 무리는 이 자식의 것이다.
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                code = None
            # 답은 마지막 줄이다. 앞에 다른 글이 길게 나와도 끝쪽을 읽는다.
            out.seek(max(0, out.seek(0, os.SEEK_END) - MAX_BYTES))
            return code, out.read(MAX_BYTES).decode("utf-8", errors="replace")


class AgentsDesk:
    """에이전트 창구. 봇의 고리는 받은 사건을 넘기고(take) 글 하나를 보내게 할(send_one) 뿐이다.

    @doc: knowledge/semantic/design/Deploy.md#147-에이전트-창구켤-때만
    """

    def __init__(
        self,
        telegram_dir: Path,
        run_child: RunChild,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self._folder = telegram_dir / "agents"
        self._run_child = run_child
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self._jobs: queue.Queue[tuple[str, ...]] = queue.Queue(maxsize=QUEUE_LIMIT)
        self._seen: deque[int] = deque(maxlen=_REMEMBERED)
        # 받지 않은 사건에 할 답. 받는 동안에는 디스크에 쓰지 않고, 보낼 차례에 한 번씩만 보낼 함에 둔다.
        self._refusals: list[str] = []
        # 주간 요약: 마친 주(그 주를 여는 월요일의 날짜)와 다시 해 볼 시각.
        self._weekly_done: object = None
        self._weekly_retry_at = 0.0
        # 실패로 끝난 회차의 알림: 본 날과 다시 해 볼 시각.
        self._failures_done: object = None
        self._failures_retry_at = 0.0
        # 보내기: 텔레그램이 받지 않은 뒤의 기다림.
        self._send_after = 0.0
        self._send_wait = FIRST_WAIT

    def start(self) -> threading.Thread:
        """자식을 부르는 스레드를 띄운다. 서비스가 끝나면 함께 끝난다."""
        thread = threading.Thread(target=self._work, name="agents-desk", daemon=True)
        thread.start()
        return thread

    def take(self, event: object) -> bool:
        """받은 사건이 창구의 것이면 줄에 넣고 참을 준다. 기다리지 않고 예외를 내지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1472-받기
        """
        if isinstance(event, AgentButton):
            # 모양이 틀린 것은 엔진이 모르는 버튼으로 답하게 한다(봇은 엔진의 글을 흉내 내지 않는다).
            job: tuple[str, ...] = ("button", "--data", event.data if _DATA.fullmatch(event.data) else "ag:unknown")
        elif isinstance(event, AgentCommand):
            ok = event.name in _NAMES and len(event.args) <= 4 and all(_WORD.fullmatch(arg) for arg in event.args)
            name = event.name if event.name in _NAMES else _NAMES[0]
            # 인자가 틀리면 인자 없이 넘겨 엔진이 쓰는 법을 답하게 한다.
            job = ("command", "--name", name, "--", *(event.args if ok else ()))
        else:
            return False
        if event.update_id in self._seen:
            return True
        self._seen.append(event.update_id)
        if self._late_resume(event):
            _LOG.warning("a late resume of the agents was not run (update %s)", event.update_id)
            self._refuse(LATE_RESUME_TEXT)
            return True
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            self._refuse(BUSY_TEXT)
        return True

    def _late_resume(self, event: AgentButton | AgentCommand) -> bool:
        """늦은 다시 돎인가. 봇이 꺼져 있던 동안 온 것이 그 뒤의 멈춤을 거슬러 다시 돌리지 않게 한다."""
        if isinstance(event, AgentButton):
            return event.late and event.data.startswith("ag:resume")
        if event.name != "agents" or event.args != ("resume",):
            return False
        return event.sent_at is None or require_aware(self._clock(), "clock()") - event.sent_at > RESUME_WITHIN

    def _refuse(self, text: str) -> None:
        if text not in self._refusals:
            self._refusals.append(text)

    def work_once(self, job: tuple[str, ...] | None = None) -> None:
        """자식을 부르는 스레드의 한 바퀴: 버튼이나 명령 하나를 하고 주간 요약과 실패 알림의 때를 본다.

        @doc: knowledge/semantic/design/Deploy.md#1472-받기
        """
        if job is not None:
            self._post_reply(self._answer(job))
        self._weekly_if_due()
        self._failures_if_due()

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=WORK_WAIT)
            except queue.Empty:
                job = None
            try:
                self.work_once(job)
            except Exception as error:  # noqa: BLE001 - 창구의 어떤 실패도 스레드를 끝내지 않는다.
                _LOG.error("the agents desk failed: %s", type(error).__name__)

    def _answer(self, job: tuple[str, ...]) -> str:
        try:
            code, out = self._run_child(job, ACTION_TIMEOUT)
        except OSError as error:
            _LOG.error("cannot start the agents command: %s", type(error).__name__)
            return "[에이전트] 처리하지 못했습니다(시작하지 못함). 잠시 뒤 다시 해 주세요."
        if code is None:
            _LOG.error("the agents command %s did not end in %.0fs", job[0], ACTION_TIMEOUT)
            return "[에이전트] 처리하지 못했습니다(시간 안에 끝나지 않음). 되었는지 앱에서 확인해 주세요."
        reply = _child_answer(out).get("reply")
        if code != 0 or not isinstance(reply, str) or not reply.strip():
            _LOG.error("the agents command %s failed (exit code %s)", job[0], code)
            return f"[에이전트] 처리하지 못했습니다(종료 코드 {code}). 잠시 뒤 다시 해 주세요."
        return reply

    def _weekly_if_due(self) -> None:
        now = require_aware(self._clock(), "clock()").astimezone(_KST)
        if in_quiet_hours(now) or (now.weekday() == 0 and now.hour < WEEKLY_FROM_HOUR):
            return
        week = (now - timedelta(days=now.weekday())).date()
        if self._weekly_done == week or self._monotonic() < self._weekly_retry_at:
            return
        try:
            code, out = self._run_child(("weekly",), WEEKLY_TIMEOUT)
        except OSError as error:
            code, out = -1, ""
            _LOG.error("cannot start the weekly agents summary: %s", type(error).__name__)
        answer = _child_answer(out)
        result = answer.get("result")
        if answer.get("confirmations") == "no_folder":
            _LOG.warning("%s is not an existing absolute folder; the weekly summary cannot count confirmations",
                         CONFIRMATIONS_ENV)
        if code == 0 and result in _WEEKLY_RESULTS and result != "record_broken":
            self._weekly_done = week
            _LOG.info("weekly agents summary: %s", result)
            return
        broken = code == 0 and result == "record_broken"
        self._weekly_retry_at = self._monotonic() + (WEEKLY_BROKEN_RETRY if broken else WEEKLY_RETRY)
        _LOG.error("the weekly agents summary was not made (%s, exit code %s); trying again later", result, code)
        if not broken:  # 보낸 기록이 깨진 것은 엔진이 경고 한 통을 따로 넘긴다.
            self._tell_weekly_failed(week.isoformat(), _failure_reason(code, answer))

    def _tell_weekly_failed(self, monday: str, reason: str) -> None:
        """그 주의 요약을 만들지 못했다고 주에 한 번만 알린다. 다시 켜도 한 번이게 표시를 먼저 쓴다."""
        mark = self._folder / _SENT / f"weekly-failed-{monday}.json"
        if mark.exists():
            return
        try:
            _write_private(mark, {"week_of": monday, "reason": reason})
        except OSError as error:
            _LOG.error("cannot mark the weekly failure notice: %s; not sent", type(error).__name__)
            return
        self._post_reply(
            f"[에이전트] 주간 요약을 만들지 못했습니다(까닭: {reason}). 이번 주 안에 30분마다 다시 해 봅니다. "
            "이 알림은 이번 주에 다시 보내지 않습니다. 에이전트를 멈추려면 /agents stop을 보내세요."
        )

    def _failures_if_due(self) -> None:
        """하루에 한 번(09:10 뒤 처음), 앞에 알린 것 뒤로 실패로 끝난 회차를 묶어 보낼 함에 둔다.

        실패도 읽지 못한 기록도 없으면 두지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
        """
        now = require_aware(self._clock(), "clock()").astimezone(_KST)
        today = now.date()
        if (now.hour, now.minute) < QUIET_UNTIL or self._failures_done == today:
            return
        if self._monotonic() < self._failures_retry_at:
            return
        identifier = f"agents-failures-{today.isoformat()}"
        if os.path.lexists(self._folder / _SENT / f"{identifier}.json"):
            self._failures_done = today
            return
        from roboframework.services.agent_failures import failure_lines

        self._failures_retry_at = self._monotonic() + WEEKLY_RETRY
        since = self._failures_told_until(now)
        try:
            code, out = self._run_child(("failures", "--since", since.isoformat()), ACTION_TIMEOUT)
        except OSError as error:
            _LOG.error("cannot start the reading of failed agent units: %s", type(error).__name__)
            return
        answer = _child_answer(out)
        failures, unreadable = answer.get("failures"), answer.get("unreadable", [])
        lines = failure_lines(failures, unreadable)
        # 읽지 못한 기록뿐이면 알린 실패가 없으므로 앞에 알린 데를 그대로 둔다.
        until = answer.get("until") if failures else since.isoformat()
        if code != 0 or lines is None or _moment(until) is None:
            _LOG.error("the failed agent units were not read (exit code %s); trying again later", code)
            return
        if unreadable:
            _LOG.warning("some records of failed agent units cannot be read")
        if lines:
            text = (
                f"[에이전트] {'실패로 끝난 회차가 있습니다' if failures else '실패 기록을 읽지 못했습니다'}.\n" + "\n".join(lines) + "\n"
                "까닭은 에이전트를 돌리는 컴퓨터에서 journalctl --user -u 'roboframework-agent-*' 로 봅니다. "
                "이 알림은 하루에 한 번만 보냅니다."
            )
            try:
                post(self._folder, {"kind": "failures", "id": identifier, "until": until, "text": text, "buttons": []})
            except OSError as error:
                _LOG.error("cannot keep the notice of failed agent units: %s", type(error).__name__)
                return
        self._failures_done = today

    def _failures_told_until(self, now: datetime) -> datetime:
        """앞의 알림이 어디까지 알렸는가. 보낸 표시에서 읽고, 없거나 FAILURES_BACK보다 오래되었거나 앞날이면 그만큼 앞."""
        oldest = now - FAILURES_BACK
        try:
            names = os.listdir(self._folder / _SENT)
        except OSError:
            names = []
        told = [
            moment for name in names if _FAILURES_ID.fullmatch(name.removesuffix(".json"))
            and (moment := _moment((_read(self._folder / _SENT / name) or {}).get("until"))) is not None
            and oldest < moment <= now
        ]
        return max(told, default=oldest)

    def _post_reply(self, text: str) -> None:
        try:
            post(self._folder, {"kind": "reply", "text": text})
        except OSError as error:
            _LOG.error("cannot keep the agents reply: %s", type(error).__name__)

    def send_one(self, bot: ButtonSender) -> BaseException | None:
        """창구의 보낼 함에서 글 하나를 보낸다. 보내기가 실패했으면 그 오류를 준다(봇이 `429`의 멈춤을 적게).

        답은 꾸밈 없는 글로 한 번 보낸다. 주간 요약은 보내기 전에 `agents/sent/<id>.json`을 쓰고, 그 표시가 있는 id는
        다시 보내지 않는다. 텔레그램이 받지 않은 것이 분명할 때만 표시를 지우고 뒤에 다시 보낸다. 닿았는지 모르는
        실패는 다시 보내지 않는다(한 번만 보냄).

        @doc: knowledge/semantic/design/Deploy.md#1473-보내기
        """
        if self._monotonic() < self._send_after:
            return None
        now = require_aware(self._clock(), "clock()")
        refusals, self._refusals = self._refusals, []
        for text in refusals:
            self._post_reply(text)
        for path in self._waiting():
            content = _read(path)
            kind = content.get("kind") if content is not None else None
            if content is not None and kind == "reply" and isinstance(content.get("text"), str):
                if _too_old(path, now, REPLY_KEEP):
                    self._fail(path, "too old")
                    continue
                return self._send(path, lambda: bot.send_text(
                    _cut(content["text"]), quick=True, timeout_seconds=SEND_TIMEOUT), None)
            failures = kind == "failures"
            if content is None or kind not in ("weekly", "failures") or not _weekly_ok(content, failures=failures):
                self._fail(path, "malformed")
                continue
            if in_quiet_hours(now.astimezone(_KST)):
                continue
            mark = self._folder / _SENT / f"{content['id']}.json"
            if mark.exists():
                # 같은 id는 한 번만 보낸다. 보낸 것이 분명할 때만 조용히 지운다.
                if (_read(mark) or {}).get("step") == "sent":
                    path.unlink(missing_ok=True)
                else:
                    self._fail(path, "stopped while sending it; it may not have been sent")
                continue
            # 그날 보내지 못한 실패 알림은 버린다. 표시가 없으므로 다음 날의 알림이 같은 실패를 다시 묶는다.
            other_day = failures and not content["id"].endswith(now.astimezone(_KST).date().isoformat())
            if other_day or _too_old(path, now, WEEKLY_KEEP):
                self._fail(path, "too old")
                continue
            marked = {"id": content["id"], "at": now.isoformat(), **({"until": content["until"]} if failures else {})}
            try:
                _write_private(mark, {**marked, "step": "sending"})
            except OSError as error:
                _LOG.error("cannot mark %s as being sent: %s; not sent", content["id"], type(error).__name__)
                continue
            rows = [[(button["text"], button["data"]) for button in row] for row in content["buttons"]]
            text = _cut(content["text"])
            # 연결의 send_buttons는 버튼이 없으면 받지 않는다(기록이 깨졌다는 경고).
            error = self._send(path, lambda: bot.send_buttons(
                text, rows, plain=True, link_preview=False, quick=True, timeout_seconds=SEND_TIMEOUT)
                if rows else bot.send_text(text, quick=True, timeout_seconds=SEND_TIMEOUT), mark)
            if error is None:
                try:
                    _write_private(mark, {**marked, "step": "sent"})
                except OSError:
                    pass
                _LOG.info("sent the agents notice %s", content["id"])
            return error
        return None

    def _send(self, path: Path, send: Callable[[], object], mark: Path | None) -> BaseException | None:
        from roboframework.notify.telegram import TelegramNotSent

        try:
            send()
        except TelegramNotSent as error:
            if error.code == 400:  # noqa: PLR2004 - 텔레그램이 글을 거절했다. 다시 보내도 같다.
                self._fail(path, "refused (400)")
                return error
            # 텔레그램이 받지 않았다. 표시를 지워 뒤에 다시 보낸다. 지우지 못하면 다시 보내지 않는다.
            if mark is not None:
                try:
                    mark.unlink(missing_ok=True)
                except OSError:
                    self._fail(path, "cannot clear its mark")
                    return error
            self._send_after = self._monotonic() + self._send_wait
            self._send_wait = min(self._send_wait * 2, MAX_WAIT)
            _LOG.warning("the agents desk cannot send %s (code %s); trying again later", path.name, error.code)
            return error
        except Exception as error:  # noqa: BLE001 - 닿았는지 모른다. 두 번 보내지 않게 그만둔다.
            self._fail(path, f"may have been sent ({type(error).__name__})")
            return error
        path.unlink(missing_ok=True)
        self._send_wait = FIRST_WAIT
        return None

    def _waiting(self) -> list[Path]:
        folder = self._folder / _OUTBOX
        try:
            return [folder / name for name in sorted(os.listdir(folder)) if name.endswith(".json")]
        except OSError:
            return []

    def _fail(self, path: Path, why: str) -> None:
        _LOG.error("the agents desk gave up %s: %s; moved to agents/failed", path.name, why)
        target = self._folder / _FAILED
        try:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.replace(path, target / path.name)
        except OSError:
            path.unlink(missing_ok=True)


def in_quiet_hours(now: datetime) -> bool:
    """now(KST)가 승인 요청이 오가는 아침(QUIET_FROM ~ QUIET_UNTIL)인가.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    return QUIET_FROM <= (now.hour, now.minute) < QUIET_UNTIL


def post(folder: Path, content: dict[str, Any]) -> Path:
    """창구의 보낼 함(`<텔레그램 폴더>/agents/outbox/`)에 파일 하나를 둔다. 매매의 보낼 함과 따로다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    global _counter  # noqa: PLW0603 - 한 프로세스 안에서 이름이 겹치지 않게 세는 수.
    with _counter_lock:
        _counter += 1
        number = _counter
    path = folder / _OUTBOX / f"{time.time_ns():020d}-{os.getpid()}-{number:06d}.json"
    _write_private(path, content)
    return path


def _read(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            return None
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    return content if isinstance(content, dict) else None


def _moment(value: object) -> datetime | None:
    """시간대가 있는 ISO 시각. 아니면 None."""
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def _weekly_ok(content: Mapping[str, Any], *, failures: bool = False) -> bool:
    """주간 요약 파일의 모양: 정한 id, 빈 글이 아닌 글, 줄마다 버튼 하나 이상이고 `data`는 정한 `ag:` 모양.

    failures면 실패 알림의 모양: 그 id, `until` 시각, 버튼 없음."""
    identifier, text, rows = content.get("id"), content.get("text"), content.get("buttons")
    if not isinstance(identifier, str) or not (_FAILURES_ID if failures else _ID).fullmatch(identifier):
        return False
    if failures and (_moment(content.get("until")) is None or content.get("buttons") != []):
        return False
    if not isinstance(text, str) or not text.strip() or not isinstance(rows, list) or len(rows) > MAX_BUTTON_ROWS:
        return False
    for row in rows:
        if not isinstance(row, list) or not row or len(row) > 2:
            return False
        for button in row:
            if not isinstance(button, dict):
                return False
            label, data = button.get("text"), button.get("data")
            if not isinstance(label, str) or not label.strip() or len(label) > BUTTON_TEXT_LIMIT:
                return False
            if not isinstance(data, str) or not _DATA.fullmatch(data):
                return False
    return True


def _cut(text: str) -> str:
    """UTF-16으로 TEXT_LIMIT을 넘는 글은 잘라 `…`를 붙인다."""
    if len(text.encode("utf-16-le")) // 2 <= TEXT_LIMIT:
        return text
    kept = text.encode("utf-16-le")[: (TEXT_LIMIT - 1) * 2].decode("utf-16-le", errors="ignore")
    return kept + "…"


def _too_old(path: Path, now: datetime, keep: timedelta) -> bool:
    head = path.name.split("-", 1)[0]
    if len(head) != 20 or not head.isdigit():  # noqa: PLR2004 - 이름의 앞 20자리가 둔 때(나노초)다.
        return True
    return now - datetime.fromtimestamp(int(head) / 1e9, UTC) > keep


def _child_answer(out: str) -> dict[str, Any]:
    """자식의 표준 출력 마지막 줄(JSON 객체 하나). 읽지 못하면 빈 dict."""
    lines = [line for line in out.splitlines() if line.strip()]
    try:
        answer = json.loads(lines[-1]) if lines else None
    except (ValueError, RecursionError):
        answer = None
    return answer if isinstance(answer, dict) else {}


def _failure_reason(code: int | None, answer: Mapping[str, Any]) -> str:
    """주간 요약을 만들지 못한 까닭의 종류. 오류의 글은 쓰지 않고 이름만 쓴다."""
    if code is None:
        return "시간 안에 끝나지 않음"
    if code < 0:
        return "시작하지 못했거나 도중에 끊김"
    if code == 0:
        return "답을 읽을 수 없음"
    name = answer.get("error")
    return f"오류 {name}" if isinstance(name, str) and _ERROR_NAME.fullmatch(name) else f"종료 코드 {code}"


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """자식 프로세스의 명령: `weekly`, `button --data <data>`, `command --name <이름> -- <인자…>`, `failures --since <시각>`.

    에이전트 폴더를 엔진의 `check_agents_root`로 검사한 뒤 `roboframework.agents.weekly`의 함수를 부르고 표준 출력에
    JSON 한 줄을 쓴다. 주간 요약은 엔진의 `weekly_round`가 넘기는 한 통을 창구의 보낼 함에 둔다. 에이전트 설정의
    `notify`가 `none`이면 만들지 않는다. 설정이 틀렸거나 읽지 못하면 만든다(엔진의 `weekly_wanted`가 정함). 쓴 돈은 넣지 않는다(봇 컨테이너에는 LLM의 비용 기록이 없다).

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="python -m roboframework.services.telegram_agents")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("weekly")
    verbs.add_parser("button").add_argument("--data", required=True)
    verbs.add_parser("failures").add_argument("--since", required=True, type=datetime.fromisoformat)
    command = verbs.add_parser("command")
    command.add_argument("--name", required=True, choices=_NAMES)
    command.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    try:
        answer = _run(args, env)
    except Exception as error:  # noqa: BLE001 - 까닭의 이름만 알린다(글에 파일의 내용이 있을 수 있다).
        print(json.dumps({"ok": False, "error": type(error).__name__}))
        return 1
    print(json.dumps({"ok": True, **answer}, ensure_ascii=False))
    return 0


def _run(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    from roboframework.agents.paths import AgentPaths, agents_root
    from roboframework.agents.weekly import answer_button, answer_command, weekly_round, weekly_wanted

    paths = AgentPaths(agents_root(environ))
    now = datetime.now(UTC)
    if args.verb == "button":
        return {"reply": answer_button(paths, args.data, now=now)}
    if args.verb == "command":
        return {"reply": answer_command(paths, args.name, tuple(args.args), now=now)}
    if args.verb == "failures":
        if not weekly_wanted(paths):
            return {"failures": [], "until": None}
        from roboframework.services.agent_failures import failures_since
        from roboframework.services.agent_schedule import JOBS

        return failures_since(paths.root, (job.name for job in JOBS), since=args.since, now=now)
    if not weekly_wanted(paths):
        return {"result": "notify_none"}
    telegram = Path(environ.get(TELEGRAM_DIR_ENV, "").strip() or "/nonexistent")
    if not telegram.is_absolute() or not telegram.is_dir():
        raise ValueError(f"{TELEGRAM_DIR_ENV} must be an existing absolute folder")
    named = environ.get(CONFIRMATIONS_ENV, "").strip()
    # 상대 경로는 어디를 가리키는지 알 수 없어 쓰지 않는다. 읽지 못하는 폴더는 엔진이 요약에 읽지 못했다고 적는다.
    confirmations = Path(named) if os.path.isabs(named) else None
    result = weekly_round(
        paths, now=now, deliver=lambda message: post(telegram / "agents", {"kind": "weekly", **message}),
        confirmation_dir=confirmations,
    )
    skipped = result.get("skipped")
    answer = {"week": result.get("week"), "result": skipped if isinstance(skipped, str) else "sent"}
    # 폴더가 없으면 엔진은 아무 말도 하지 않는다. 자리를 잘못 적어 알림이 영영 오지 않는 것을 봇의 로그로 알게 한다.
    if named and (confirmations is None or not os.path.isdir(confirmations)):
        answer["confirmations"] = "no_folder"
    return answer


if __name__ == "__main__":
    raise SystemExit(main())
