"""매매 서비스: 거래일 아침에 목표 서비스가 만든 목표를 받아, 처음 며칠은 승인을 받고, 모의투자 계좌로 하루 한 회 주문한다.

목표는 목표 서비스의 결과 파일로 받고, 주문은 주문 명령을 새 프로세스로 부르기만 한다. 알림과 확인 요청은 텔레그램 폴더에 둔다.

@doc: knowledge/semantic/design/Deploy.md#13-매매-서비스
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.order_preview import (
    PreviewError,
    order_list_messages,
    read_names,
    read_preview,
    read_previous_day,
    summary_message,
    target_method,
)
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.session_check import (
    BEFORE_SYNC,
    MORNING,
    STOPPED,
    SessionCheck,
    morning_due,
)
from roboframework.services.session_check import HUMAN as SESSION_HUMAN
from roboframework.services.targets import TARGETS_DIR_ENV, WAITING, existing_path, read_result
from roboframework.services.telegram_folder import TELEGRAM_DIR_ENV, TelegramFolder

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
RISK_SETTINGS_ENV = "ROBOFRAMEWORK_RISK_SETTINGS"
APPROVAL_DAYS_ENV = "ROBOFRAMEWORK_APPROVAL_DAYS"
DEFAULT_APPROVAL_DAYS = 3

TARGETS_TIME = time(7, 30)
# 목표 서비스가 새 종가를 기다린다고 알린 것(상태 파일의 notices, 13.3).
WAITING_NOTICE = "waiting_close"
CONFIRM_TIME = time(8, 0)
# 승인 만료는 개장 시각(보통 09:00), 주문은 개장 1분 뒤다. 늦게 여는 날은 휴장일 파일이 개장 시각을 준다.
ORDER_DELAY = timedelta(minutes=1)
# 개장 뒤 이만큼 지나면 그날은 더 하지 않는다. 장중에 늦게 낸 주문이 아침의 목표와 멀어지지 않게 한다.
DEADLINE_AFTER_OPEN = timedelta(minutes=30)
ORDER_TIMEOUT = 600.0
CHECK_INTERVAL = timedelta(seconds=30)
DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
SYNC_ALIAS_ENV = "ROBOFRAMEWORK_SYNC_ALIAS"
# 승인한 사본(13.3)이 생기기 전의 판이 쓴 상태 파일.
OLD_STATE_REASON = "목표의 사본이 없는 옛 상태 파일"
# 장 마감 뒤 체결 적기와 투자 이력 올리기(13.8).
AFTER_CLOSE_DELAY = timedelta(hours=7)
AFTER_CLOSE_RETRY = timedelta(minutes=30)
AFTER_CLOSE_ATTEMPTS = 4
AFTER_CLOSE_END = time(22, 0)
FILLS_TIMEOUT = 120.0
SYNC_TIMEOUT = 300.0
SIGN_IN_HINT = "run sign-in first"
SIGN_IN_COMMAND = (
    "docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml "
    "run --rm --entrypoint python trading -m roboframework.trading sign-in --email <회원 이메일>"
)
# 계좌 폴더의 주문 기록(EngineTrading.md 8절). 머리말의 계좌 종류를 마지막 adopted 줄에서 읽는다.
JOURNAL_FILE_NAME = "journal.jsonl"
PAPER_TAG = "[모의매매]"
LIVE_TAG = "[매매]"
UNKNOWN_TAG = "[매매: 계좌 종류 모름]"
_TAGS = {"paper": PAPER_TAG, "live": LIVE_TAG}
_DRY_RUN_OK = (0, 3)


@dataclass(frozen=True, slots=True, kw_only=True)
class TradingServiceSettings:
    """매매 서비스의 설정.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """

    trading_dir: Path
    targets_dir: Path
    risk_settings: Path
    telegram_dir: Path
    holidays_file: Path
    approval_days: int = DEFAULT_APPROVAL_DAYS
    # 승인 요청의 종목 이름만 읽는다. 없거나 틀리면 코드만 적는다(13.5.1).
    data_dir: Path | None = None
    # 투자 이력을 올릴 계좌 별칭. 없으면 올리기를 끈다(13.8).
    sync_alias: str | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TradingServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#131-설정
        """
        return cls(
            trading_dir=existing_path(environ, TRADING_DIR_ENV, folder=True),
            targets_dir=existing_path(environ, TARGETS_DIR_ENV, folder=True),
            risk_settings=existing_path(environ, RISK_SETTINGS_ENV, folder=False),
            telegram_dir=existing_path(environ, TELEGRAM_DIR_ENV, folder=True),
            holidays_file=existing_path(environ, HOLIDAYS_ENV, folder=False),
            approval_days=_approval_days(environ),
            data_dir=_data_dir(environ),
            sync_alias=environ.get(SYNC_ALIAS_ENV, "").strip() or None,
        )


def _data_dir(environ: Mapping[str, str]) -> Path | None:
    raw = environ.get(DATA_DIR_ENV, "").strip()
    try:
        return Path(raw).expanduser() if raw else None
    except RuntimeError:
        return None


def _approval_days(environ: Mapping[str, str]) -> int:
    raw = environ.get(APPROVAL_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_APPROVAL_DAYS
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        raise ValueError(f"{APPROVAL_DAYS_ENV}={raw!r} must be a whole number of days, 0 or more")
    return value


class TradingStateError(Exception):
    """상태 파일이 깨졌다. 덮어쓰지 않고 그날은 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class TradingDayState:
    """거래일 하루의 진행. 단계마다 상태 파일에 적는다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """

    day: date
    targets: dict[str, Any] | None = None
    approval_needed: bool | None = None
    confirmation: dict[str, Any] | None = None
    approval: str | None = None
    order: dict[str, Any] | None = None
    notices: tuple[str, ...] = field(default=())
    after_close: dict[str, Any] | None = None

    @property
    def request_id(self) -> str:
        return f"trade-{self.day.isoformat()}"

    @property
    def is_over(self) -> bool:
        """그날 할 일이 더 없는지."""
        stopped = (self.targets or {}).get("status") == "failed"
        stopped = stopped or (self.confirmation or {}).get("status") == "failed"
        return stopped or (self.order or {}).get("status") in ("done", "skipped")

    def to_json(self) -> str:
        data = asdict(self)
        data["day"] = self.day.isoformat()
        data["notices"] = list(self.notices)
        return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "TradingDayState":
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("state must be an object")
        for name in ("targets", "confirmation", "order", "after_close"):
            if data.get(name) is not None and not isinstance(data[name], dict):
                raise ValueError(f"{name} must be an object")
        if data.get("approval") not in (None, "approved", "rejected", "expired"):
            raise ValueError("approval is unknown")
        needed = data.get("approval_needed")
        if needed is not None and not isinstance(needed, bool):
            raise ValueError("approval_needed must be a boolean")
        notices = data.get("notices", [])
        if not isinstance(notices, list) or not all(isinstance(item, str) for item in notices):
            raise ValueError("notices must be a list of names")
        return cls(
            day=date.fromisoformat(data["day"]),
            targets=data.get("targets"),
            approval_needed=needed,
            confirmation=data.get("confirmation"),
            approval=data.get("approval"),
            order=data.get("order"),
            notices=tuple(notices),
            after_close=data.get("after_close"),
        )


class TradingDays:
    """`<계좌 폴더>/service/days/<날짜>.json`의 상태 파일들.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """

    def __init__(self, trading_dir: Path) -> None:
        self._folder = Path(trading_dir) / "service" / "days"

    def path(self, day: date) -> Path:
        return self._folder / f"{day.isoformat()}.json"

    def read(self, day: date) -> TradingDayState:
        """그날 상태. 없으면 빈 상태이고, 깨졌으면 TradingStateError다."""
        path = self.path(day)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return TradingDayState(day=day)
        except (OSError, UnicodeDecodeError) as error:
            raise TradingStateError(f"cannot read {path}: {type(error).__name__}") from None
        try:
            state = TradingDayState.from_json(text)
        except (ValueError, KeyError, TypeError) as error:
            raise TradingStateError(f"{path} is broken: {error}") from None
        if state.day != day:
            raise TradingStateError(f"{path} is for {state.day}")
        return state

    def write(self, state: TradingDayState) -> None:
        path = self.path(state.day)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".day-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(state.to_json())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def approved_before(self, day: date) -> int:
        """day 앞의 날 가운데 승인한 날의 수. 깨진 파일은 세지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
        """
        count = 0
        try:
            names = sorted(os.listdir(self._folder))
        except FileNotFoundError:
            return 0
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                past = date.fromisoformat(name.removesuffix(".json"))
                if past < day and self.read(past).approval == "approved":
                    count += 1
            except (ValueError, TradingStateError):
                _LOG.warning("trading state %s is unreadable and not counted", name)
        return count


class TradingLoop:
    """거래일마다 목표, 확인 요청, 주문을 차례로 한다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """

    def __init__(
        self,
        settings: TradingServiceSettings,
        run_module: RunModule,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
        background: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._settings = settings
        self._run_module = run_module
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._calendar = MarketCalendar(settings.holidays_file)
        self._days = TradingDays(settings.trading_dir)
        self._folder = TelegramFolder(settings.telegram_dir)
        # 상태 파일에 적을 수 없을 때 같은 알림을 되풀이하지 않으려고 기억한다.
        self._told: set[tuple[date, str]] = set()
        # 그날의 만료, 주문, 마감 시각. tick이 휴장일 파일의 개장 시각으로 정한다.
        self._expires_at = self._order_at = self._deadline = datetime.min.replace(tzinfo=UTC)
        # 회원 로그인 확인(13.9). 올리기가 켜졌을 때만 한다. 아침 확인은 따로 된 스레드에서 한다.
        self._session = (
            SessionCheck(settings.trading_dir, run_module, self._post, self._now, stop)
            if settings.sync_alias is not None
            else None
        )
        self._background = background if background is not None else _run_in_thread
        self._checking = threading.Event()

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(CHECK_INTERVAL.total_seconds())

    def tick(self) -> None:
        """지금 할 때가 된 단계를 한다."""
        local = self._local()
        day = local.date()
        self._morning_session_check(local)
        if local.time() < TARGETS_TIME:
            return
        try:
            if not self._calendar.is_trading_day(day):
                return
            opening = datetime.combine(day, self._calendar.open_time(day), _KST)
        except MarketCalendarError as error:
            self._tell_once(day, "calendar", f"[매매] {day} 휴장일을 알 수 없어 오늘은 주문하지 않는다: {error}")
            return
        self._trade(day, local, opening)
        if local >= opening + AFTER_CLOSE_DELAY:
            try:
                self._after_close(day)
            except Exception:  # noqa: BLE001 - 기록 단계의 실패가 매매 고리를 멈추면 안 된다(13.8).
                _LOG.exception("the after-close step of %s failed", day)

    def _morning_session_check(self, local: datetime) -> None:
        """아침의 회원 로그인 확인을 따로 된 스레드에 맡긴다. 쉬는 날에도 한 번 한다(13.9)."""
        session = self._session
        if session is None or not morning_due(local) or self._checking.is_set():
            return
        day = local.date()
        if session.morning_done(day):
            return
        self._checking.set()

        def work() -> None:
            try:
                if session.check(MORNING) != STOPPED:
                    session.mark_morning(day)
            finally:
                self._checking.clear()

        try:
            self._background(work)
        except Exception as error:  # noqa: BLE001 - 스레드를 못 띄워도 매매는 그대로다(13.9).
            self._checking.clear()
            session.mark_morning(day)
            _LOG.warning("cannot start the morning session check: %s", type(error).__name__)

    def _trade(self, day: date, local: datetime, opening: datetime) -> None:
        """목표, 확인 요청, 주문 가운데 할 때가 된 단계를 한다."""
        try:
            state = self._days.read(day)
        except TradingStateError as error:
            self._tell_once(day, "state", f"[매매] {day} 상태 파일이 깨져 오늘은 멈춘다: {error}")
            return
        if state.is_over:
            return
        self._expires_at = opening
        self._order_at = opening + ORDER_DELAY
        self._deadline = opening + DEADLINE_AFTER_OPEN
        if state.targets is None:
            state = self._read_targets(state)
            if state.is_over:
                return
        if local >= self._deadline and not _order_started(state):
            if state.targets is None:
                self._post(
                    f"[매매] {day} 목표가 개장 30분 뒤까지 오지 않아 오늘은 주문하지 않는다. "
                    "목표 서비스를 본다."
                )
                detail = "not arrived"
                self._days.write(replace(state, targets={"status": "failed", "detail": detail}))
            elif "late" not in state.notices:
                self._post(f"[매매] {day} 늦게 켜져 오늘은 하지 않았다.")
                self._days.write(replace(state, notices=(*state.notices, "late")))
            return
        if state.targets is None:
            return
        if state.approval_needed and state.confirmation is None:
            if self._local().time() < CONFIRM_TIME:
                return
            state = self._confirm(state)
            if state.is_over:
                return
        if self._now() >= self._order_at:
            self._order(state)

    # ---- 단계 ----

    def _read_targets(self, state: TradingDayState) -> TradingDayState:
        """목표 서비스의 결과 파일을 본다. 아직 없으면 state를 그대로 돌려준다."""
        day = state.day
        settings = self._settings
        result = read_result(settings.targets_dir, day)
        if result is None:
            return state
        if result["status"] == WAITING:
            # 목표 서비스가 새 종가를 기다려 다시 만든다(13.7.2). 그날을 끝내지 않고 한 번만 알린다.
            if WAITING_NOTICE not in state.notices:
                until = _clock_text(result.get("retry_until"))
                self._post(
                    f"[매매] {day} 직전 거래일의 종가를 기다리는 중이다. "
                    f"{until}까지 오면 목표를 다시 만든다: {result['detail']}"
                )
                state = replace(state, notices=(*state.notices, WAITING_NOTICE))
                self._days.write(state)
            return state
        now = self._now().isoformat()
        name = result.get("file")
        if result["status"] == "done" and not _is_plain_file_name(name):
            result = {"status": "failed", "detail": f"결과 파일의 목표 파일 이름 {name!r}이 파일 이름이 아님"}
        path = settings.targets_dir / str(result.get("file", ""))
        # 원본을 한 번만 읽어 계좌 폴더의 사본에 쓴다. 미리 보기와 주문은 사본만 쓴다(E997).
        copy = self._copy_file(day)
        digest = _copy_targets(path, copy) if result["status"] == "done" else None
        if result["status"] == "done" and digest is not None:
            approved = self._days.approved_before(day)
            state = replace(
                state,
                targets={"status": "done", "path": str(path), "copy": str(copy), "at": now, "sha256": digest},
                approval_needed=approved < settings.approval_days,
            )
            self._days.write(state)
            _LOG.info("targets of %s are %s", day, path)
            return state
        detail = result["detail"] if result["status"] == "failed" else f"목표 파일 {path}이 없음"
        self._post(f"[매매] {day} 목표를 만들지 못해 오늘은 주문하지 않는다: {detail}")
        state = replace(state, targets={"status": "failed", "detail": detail, "at": now})
        self._days.write(state)
        _LOG.error("targets of %s failed: %s", day, detail)
        return state

    def _confirm(self, state: TradingDayState) -> TradingDayState:
        day = state.day
        expires_at = self._expires_at
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": "too late"})
            self._days.write(state)
            return state
        path = str((state.targets or {}).get("copy", ""))
        tag = account_tag(self._settings.trading_dir)
        if tag == UNKNOWN_TAG:
            self._post(f"{UNKNOWN_TAG} {day} 계좌 종류를 알 수 없어 승인 요청을 보내지 않고 오늘은 주문하지 않는다.")
            state = replace(state, confirmation={"status": "failed", "detail": "unknown account mode"})
            self._days.write(state)
            return state
        # 사본이 없거나 받은 뒤 바뀌었으면 미리 보기를 부르지 않는다(13.3).
        refusal = self._copy_problem(state)
        if refusal is not None:
            self._post(f"[매매] {day} 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: {refusal}")
            state = replace(state, confirmation={"status": "failed", "detail": refusal})
            self._days.write(state)
            return state
        preview_file = self._preview_file(day)
        try:
            preview_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # 지난 회차의 파일로 메시지를 만들지 않게 먼저 지운다.
            preview_file.unlink(missing_ok=True)
        except OSError as error:
            _LOG.error("cannot clear the preview file: %s", type(error).__name__)
        result = self._run_module(
            "roboframework.trading",
            ["run", "--targets", path, "--dry-run", "--preview-out", str(preview_file)],
            self._seconds_until_deadline(),
            True,
        )
        if self._stop.is_set() and result.code is None:
            return state
        if result.code not in _DRY_RUN_OK:
            detail = _command_failure(result)
            self._post(f"[매매] {day} 주문 미리 보기가 실패해 오늘은 주문하지 않는다: {detail}")
            state = replace(state, confirmation={"status": "failed", "detail": detail})
            self._days.write(state)
            return state
        nth = self._days.approved_before(day) + 1
        try:
            if not self._targets_unchanged(state):
                raise PreviewError("목표 파일이 목표를 받은 뒤 바뀜")
            preview = read_preview(preview_file, day)
            method = target_method(Path(path))
            names = read_names(self._settings.data_dir, day)
            previous = read_previous_day(self._settings.trading_dir / JOURNAL_FILE_NAME, day)
            listing = order_list_messages(preview, names, tag=tag)
            summary = summary_message(
                preview,
                names,
                nth=nth,
                total=self._settings.approval_days,
                expires_at=expires_at,
                method=method,
                listed=len(listing),
                tag=tag,
                previous=previous,
            )
        except (PreviewError, ArithmeticError, ValueError, TypeError) as error:
            # 내용을 모르는 채 승인받지 않게 확인 요청을 보내지 않는다.
            detail = str(error) if isinstance(error, PreviewError) else f"메시지를 만들 수 없음: {error!r}"
            self._post(f"[매매] {day} 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: {detail}")
            state = replace(state, confirmation={"status": "failed", "detail": detail})
            self._days.write(state)
            return state
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": "too late"})
        else:
            for text in listing:
                self._folder.post_text(text)
            self._folder.post_confirmation(state.request_id, summary, expires_at=expires_at)
            state = replace(
                state,
                confirmation={
                    "request_id": state.request_id,
                    "sent_at": self._now().isoformat(),
                    "expires_at": expires_at.isoformat(),
                },
            )
        self._days.write(state)
        return state

    def _order(self, state: TradingDayState) -> None:
        day = state.day
        if state.approval_needed and state.approval is None:
            state = replace(state, approval=self._approval(state))
            self._days.write(state)
        if state.approval_needed and state.approval != "approved":
            why = "거절" if state.approval == "rejected" else "만료"
            self._post(f"[매매] {day} 승인이 없어({why}) 오늘은 주문하지 않았다.")
            self._days.write(replace(state, order={"status": "skipped", "detail": state.approval}))
            return
        if "copy" not in (state.targets or {}):
            self._post(f"[매매] {day} {OLD_STATE_REASON}이라 오늘은 주문하지 않았다.")
            self._days.write(replace(state, order={"status": "skipped", "detail": "no approved copy"}))
            return
        if not self._targets_unchanged(state):
            self._post(f"[매매] {day} 목표 파일이 목표를 받은 뒤 바뀌어 오늘은 주문하지 않았다.")
            self._days.write(replace(state, order={"status": "skipped", "detail": "targets changed"}))
            return
        started = self._now()
        state = replace(state, order={"status": "started", "at": started.isoformat()})
        self._days.write(state)
        path = str((state.targets or {}).get("copy", ""))
        _LOG.info("running the order round of %s", day)
        result = self._run_module(
            "roboframework.trading", ["run", "--targets", path], ORDER_TIMEOUT, False
        )
        self._post(self._result_text(day, result, started))
        self._days.write(
            replace(
                state,
                order={"status": "done", "exit_code": result.code, "at": self._now().isoformat()},
            )
        )
        _LOG.info("order round of %s ended with exit code %s", day, result.code)

    def _after_close(self, day: date) -> None:
        """장 마감 뒤 체결을 적고 투자 이력을 올린다. 실패하면 정한 간격으로 다시 하고 끝내 안 되면 한 번 알린다.

        @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
        """
        try:
            state = self._days.read(day)
        except TradingStateError:
            return  # 주문 단계가 이미 알렸다.
        step = dict(state.after_close or {})
        if step.get("status") in ("done", "failed"):
            return
        attempts = int(step.get("attempts", 0))
        last = step.get("at")
        if last is not None and self._now() < datetime.fromisoformat(last) + AFTER_CLOSE_RETRY:
            return
        if self._local().time() >= AFTER_CLOSE_END:
            if attempts:
                self._after_close_failed(state, step, attempts)
            # 한 번도 하지 못했으면 알리지 않는다. 다음 거래일의 올리기가 함께 올린다.
            return
        if (
            self._session is not None
            and self._settings.sync_alias is not None
            and "session" not in step
            and self._checking.is_set()
        ):
            # 아침 확인이 도는 중이면 다음 tick으로 미룬다. 두 확인이 겹치면 같은 알림이 두 번 나간다(13.9).
            _LOG.info("waiting for the morning session check before the after-close step of %s", day)
            return
        attempts += 1
        failures: list[str] = []
        if step.get("fills") != 0:
            _LOG.info("recording the fills of %s", day)
            fills = self._run_module(
                "roboframework.trading", ["fills", "--date", day.isoformat()], FILLS_TIMEOUT, True
            )
            step["fills"] = fills.code
            if fills.code != 0:
                failures.append(f"체결 적기: {_command_failure(fills)}")
        final = False
        alias = self._settings.sync_alias
        if alias is not None and self._session is not None and "session" not in step:
            # 그날 첫 시도에서만 올리기 전에 확인한다(13.9).
            status = self._session.check(BEFORE_SYNC)
            if status == STOPPED:
                return  # 멈춤 신호에 끊겼다. 이 시도는 세지 않고 다음에 켤 때 다시 한다.
            step["session"] = status
        if alias is None:
            step["sync"] = "off"
        elif step.get("session") in SESSION_HUMAN:
            # 사람이 할 일이면 sync도 같은 까닭으로 실패하므로 부르지 않는다. 알림은 확인이 한다.
            step["sync"] = f"skipped: {step['session']}"
        else:
            _LOG.info("uploading the trading history of %s", day)
            sync = self._run_module("roboframework.trading", ["sync", "--alias", alias], SYNC_TIMEOUT, True)
            step["sync"] = sync.code
            if SIGN_IN_HINT in sync.stderr:
                step["login"] = True
                final = True
                failures.append("올리기: 회원 로그인이 풀림")
            elif sync.code == 2:
                final = True
                failures.append(f"올리기: {_command_failure(sync)}")
            elif sync.code != 0:
                failures.append(f"올리기: {_command_failure(sync)}")
        step |= {"attempts": attempts, "at": self._now().isoformat(), "detail": "\n".join(failures)}
        if not failures:
            step["status"] = "done"
            self._days.write(replace(self._days.read(day), after_close=step))
            _LOG.info("after-close step of %s is done", day)
            return
        _LOG.warning("after-close attempt %s of %s failed: %s", attempts, day, "; ".join(failures))
        step["status"] = "pending"
        if final or attempts >= AFTER_CLOSE_ATTEMPTS:
            self._after_close_failed(state, step, attempts)
            return
        self._days.write(replace(self._days.read(day), after_close=step))

    def _after_close_failed(self, state: TradingDayState, step: dict[str, Any], attempts: int) -> None:
        """그날 장 마감 뒤 단계를 실패로 적고 한 번만 알린다."""
        day = state.day
        step = {**step, "status": "failed", "attempts": attempts}
        self._days.write(replace(self._days.read(day), after_close=step))
        if step.get("login"):
            text = (
                f"[매매] {day} 투자 이력을 올리지 못했다: 회원 로그인이 풀렸다. "
                "서버에서 다시 로그인한 뒤에는 다음 거래일에 함께 올린다.\n"
                f"{SIGN_IN_COMMAND}"
            )
        else:
            detail = step.get("detail") or "시도할 시간이 지남"
            text = (
                f"[매매] {day} 장 마감 뒤 기록을 마치지 못했다({attempts}번 시도). "
                f"주문과 다음 날 매매는 그대로 한다.\n{detail}"
            )
        self._post(text)

    def _copy_problem(self, state: TradingDayState) -> str | None:
        """미리 보기 전에 사본을 본다. 없으면 옛 상태 파일, 해시가 다르면 바뀜이다. 괜찮으면 None이다."""
        if "copy" not in (state.targets or {}):
            return OLD_STATE_REASON
        if not self._targets_unchanged(state):
            return "목표 파일이 목표를 받은 뒤 바뀜"
        return None

    def _targets_unchanged(self, state: TradingDayState) -> bool:
        """목표 파일이 목표를 받을 때 잰 SHA-256과 같은지. 값이 없거나 잴 수 없으면 아니다."""
        targets = state.targets or {}
        expected = targets.get("sha256")
        copy = targets.get("copy")
        return isinstance(expected, str) and isinstance(copy, str) and _sha256(Path(copy)) == expected

    def _copy_file(self, day: date) -> Path:
        return self._settings.trading_dir / "service" / "targets" / f"{day}.json"

    def _preview_file(self, day: date) -> Path:
        return self._settings.trading_dir / "service" / "previews" / f"{day}.json"

    def _approval(self, state: TradingDayState) -> str:
        if not state.confirmation or "request_id" not in state.confirmation:
            return "expired"
        answer = self._folder.read_answer(state.request_id)
        if answer is None or answer.expired:
            return "expired"
        return "approved" if answer.decision == "approved" else "rejected"

    def _result_text(self, day: date, result: CommandResult, started: datetime) -> str:
        record = _read_result(self._settings.trading_dir / "last_result.json", started)
        code = result.code if result.code is not None else "없음(시간 초과)"
        if record is None:
            reason = result.last_error_line or "결과 파일이 없음"
            return f"[매매] {day} 주문 결과: 끝나지 못함 (종료 코드 {code})\n{reason}"
        lines = [f"[매매] {day} 주문 결과: {record.get('status')} (종료 코드 {code})"]
        if record.get("message"):
            lines.append(f"메시지: {record['message']}")
        for order in record.get("orders") or []:
            lines.append(
                f"주문 {order.get('symbol')} {order.get('side')} {order.get('quantity')}: "
                f"{order.get('status')}"
            )
        for decision in record.get("decisions") or []:
            if not decision.get("approved", True):
                reasons = ", ".join(decision.get("reasons") or [])
                lines.append(
                    f"거부 {decision.get('symbol')} {decision.get('side')} "
                    f"{decision.get('quantity')}: {reasons}"
                )
        for issue in record.get("issues") or []:
            lines.append(f"문제 {issue.get('kind')} {issue.get('symbol') or '-'}: {issue.get('detail')}")
        if result.code not in (0, 3) and result.last_error_line:
            lines.append(result.last_error_line)
        return "\n".join(lines)

    # ---- 도움 ----

    def _post(self, text: str) -> None:
        if text.startswith(f"{LIVE_TAG} "):
            text = account_tag(self._settings.trading_dir) + text[len(LIVE_TAG) :]
        try:
            self._folder.post_text(text)
        except OSError as error:
            _LOG.error("cannot leave a notice in the telegram folder: %s", type(error).__name__)
        _LOG.info("notice: %s", text.splitlines()[0])

    def _tell_once(self, day: date, key: str, text: str) -> None:
        if (day, key) in self._told:
            return
        self._told.add((day, key))
        self._post(text)

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")

    def _local(self) -> datetime:
        return self._now().astimezone(_KST)

    def _seconds_until_deadline(self) -> float:
        return (self._deadline - self._now()).total_seconds()


def _clock_text(value: object) -> str:
    """ISO 시각을 한국 시각의 `HH:MM`으로. 읽지 못하면 "마지막 시각"이다."""
    try:
        return datetime.fromisoformat(str(value)).astimezone(_KST).strftime("%H:%M")
    except (TypeError, ValueError):
        return "마지막 시각"


def _run_in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="session-check", daemon=True).start()


def account_tag(trading_dir: Path) -> str:
    """머리말. 주문 기록의 마지막 adopted 줄의 계좌 종류로 정하고, 모르면 UNKNOWN_TAG다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    mode = None
    try:
        with (trading_dir / JOURNAL_FILE_NAME).open(encoding="utf-8") as stream:
            for line in stream:
                if '"adopted"' not in line:
                    continue
                record = json.loads(line)
                if isinstance(record, dict) and record.get("type") == "adopted":
                    snapshot = record.get("snapshot")
                    mode = snapshot.get("mode") if isinstance(snapshot, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return UNKNOWN_TAG
    return _TAGS.get(mode, UNKNOWN_TAG) if isinstance(mode, str) else UNKNOWN_TAG


def _copy_targets(source: Path, copy: Path) -> str | None:
    """원본을 한 번 읽어 사본에 권한 600으로 쓰고 그 내용의 SHA-256을 돌려준다. 못 하면 None이다."""
    try:
        content = source.read_bytes()
        copy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=copy.parent, prefix=".targets-", suffix=".part")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
            os.replace(temporary, copy)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as error:
        _LOG.error("cannot copy the targets file: %s", type(error).__name__)
        return None
    return hashlib.sha256(content).hexdigest()


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _is_plain_file_name(name: object) -> bool:
    """경로 구분자나 `..` 없는 파일 이름인지. 결과 파일이 목표 폴더 밖을 가리키지 못하게 한다."""
    return (
        isinstance(name, str)
        and name not in ("", ".")
        and ".." not in name
        and "/" not in name
        and "\\" not in name
        and "\0" not in name
    )


def _order_started(state: TradingDayState) -> bool:
    return (state.order or {}).get("status") == "started"


def _command_failure(result: CommandResult) -> str:
    if result.code is None:
        return "시간 안에 끝나지 않음"
    return f"종료 코드 {result.code}" + (f", {result.last_error_line}" if result.last_error_line else "")


def _read_result(path: Path, started: datetime) -> dict[str, Any] | None:
    """이번 회차가 쓴 결과 파일. 아니면 None이다."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(record["at"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return None
    if at.utcoffset() is None or at < started:
        return None
    return record if isinstance(record, dict) else None
