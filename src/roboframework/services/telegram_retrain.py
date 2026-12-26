"""텔레그램 봇의 다시 학습 창구: 알릴 일을 보낼 함에 옮기고, 버튼을 요청 파일로 쓴다. 켤 때만 가져온다.

다시 학습 폴더에 쓰는 것은 `requests/`의 요청뿐이다. 무엇으로 바꿀지는 믿는 코드가 살핌에서 자기 상태로 정한다.

@doc: knowledge/semantic/design/Deploy.md#148-다시-학습의-알림과-버튼켤-때만
"""

import json
import logging
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import require_aware
from roboframework.notify.telegram import ButtonPress, TelegramBot
from roboframework.services import retrain_notices as notices
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import TelegramFolder, _write_private

# 창구를 켜는 변수. 비었거나 off면 끈다.
# @doc: knowledge/semantic/design/Deploy.md#1481-켜기와-붙이는-폴더
RETRAIN_BOT_ENV = "ROBOFRAMEWORK_TELEGRAM_RETRAIN"
_DIR_ENV = "ROBOFRAMEWORK_RETRAIN_DIR"
_SWAP_ENV = "ROBOFRAMEWORK_RETRAIN_SWAP"
# 보낸 표시가 없을 때(처음 켬) 이보다 오래된 알릴 일은 보내지 않고 지난 것으로 친다.
# @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
FIRST_BACK = timedelta(days=7)
# 판정의 알릴 일이 온 뒤 보고가 쓰이기를 기다리는 때.
# @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
REPORT_WAIT = timedelta(minutes=2)
# 버튼의 짧은 알림은 받은 뒤 이 시간 안에만 띄운다(텔레그램도 늦은 알림은 받지 않는다).
# @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
NOTICE_KEEP = timedelta(seconds=10)
# 같은 탈은 이 안에 다시 알리지 않는다(풀렸다 다시 나도).
# @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
TROUBLE_AGAIN = timedelta(days=1)
_TROUBLE_FILE = Path("retrain") / "trouble.json"
TAKEN = "받았습니다. 다음 살핌(18:10이나 20:55)에 하고 글로 답합니다."
STALE = "지난 버튼이라 듣지 않습니다."
NOT_WRITTEN = "요청을 남기지 못했습니다. 조금 뒤에 다시 눌러 주세요."
_LOG = logging.getLogger(LOGGER_NAME)


@dataclass(frozen=True, slots=True)
class RetrainPress:
    """다시 학습의 버튼을 누른 것 하나.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """

    press: ButtonPress

    @property
    def update_id(self) -> int:
        return self.press.update_id


@dataclass(frozen=True, slots=True)
class RetrainBotSettings:
    """창구의 설정: 다시 학습 폴더와, 저절로 바꾸기가 켜져 있는지(글에만 쓴다).

    @doc: knowledge/semantic/design/Deploy.md#1481-켜기와-붙이는-폴더
    """

    root: Path
    is_auto: bool

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RetrainBotSettings | None":
        """켜지 않았으면 None. 값의 모양이 틀리면 변수 이름을 담은 ValueError다. 폴더가 있는지는 보지 않는다(도는 동안 본다).

        @doc: knowledge/semantic/design/Deploy.md#1481-켜기와-붙이는-폴더
        """
        value = environ.get(RETRAIN_BOT_ENV, "").strip().lower()
        if value not in ("", "on", "off"):
            raise ValueError(f"{RETRAIN_BOT_ENV} must be on or off")
        if value != "on":
            return None
        root = Path(environ.get(_DIR_ENV, "").strip())
        if not root.is_absolute():
            raise ValueError(f"{RETRAIN_BOT_ENV}=on needs {_DIR_ENV} (an absolute path)")
        swap = environ.get(_SWAP_ENV, "").strip() or "off"
        if swap not in ("off", "auto"):
            raise ValueError(f"{_SWAP_ENV} must be off or auto")
        return cls(root, swap == "auto")


def find_trouble(root: Path) -> str | None:
    """다시 학습 폴더와 그 안의 `requests/`를 지금 쓸 수 없는 까닭. 괜찮으면 None이다. 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    if not _is_usable(root, os.R_OK | os.X_OK):
        return "다시 학습 폴더가 없거나 읽을 수 없다"
    requests = root / "requests"
    if not _is_usable(requests, os.W_OK | os.X_OK):
        return "버튼의 요청을 남길 폴더(requests/)가 없거나 쓸 수 없다"
    try:
        room = os.statvfs(requests)
    except OSError as error:
        return f"버튼의 요청을 남길 폴더를 볼 수 없다({type(error).__name__})"
    # inode의 수를 세지 않는 파일 시스템은 f_files가 0이다.
    if room.f_bavail == 0 or (room.f_files and room.f_favail == 0):
        return "다시 학습 폴더의 디스크가 가득 찼다"
    return None


def _is_usable(folder: Path, mode: int) -> bool:
    try:
        info = os.stat(folder)
    except OSError:
        return False
    # 붙인 뒤에 호스트에서 지운 폴더는 컨테이너에 그대로 보이지만 링크 수가 0이고 아무것도 쓸 수 없다.
    return stat.S_ISDIR(info.st_mode) and info.st_nlink > 0 and os.access(folder, mode)


class TroubleTeller:
    """다시 학습의 탈을 한 번만 보낼 함에 둔다. 알린 때는 텔레그램 폴더에 남아 봇을 다시 켜도 거듭 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """

    def __init__(self, folder: TelegramFolder, *, clock: Callable[[], datetime]) -> None:
        self._folder, self._clock = folder, clock
        self._file = folder.folder / _TROUBLE_FILE
        self._last: str | None = None  # 바로 앞에 본 탈

    def tell(self, trouble: str | None) -> bool:
        """앞에 본 것과 다른 탈이면 로그에 남기고, 하루 안에 알린 적이 없으면 보낼 함에 둔다. 둔 때만 참이다.

        보낼 함에 둘 수 없으면 OSError이고 다음에 다시 한다.

        @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
        """
        if trouble == self._last:
            return False
        if trouble is None:
            _LOG.info("the retraining desk works again")
            self._last = None
            return False
        now = require_aware(self._clock(), "clock()")
        told = self._read()
        is_new = trouble not in told or not timedelta(0) <= now - told[trouble] <= TROUBLE_AGAIN
        if is_new:
            self._folder.post_text(
                f"[다시 학습] {trouble}. 다시 학습의 알림과 버튼만 쉬거나 듣지 못한다. 긴급 정지(/halt), 승인, 매매의 알림은"
                " 그대로다. 고친 뒤 봇을 다시 띄운다(Deploy.md 14.8.6).")
        self._last = trouble
        _LOG.error("the retraining desk has a trouble: %s", trouble)
        if is_new:
            kept = {name: at for name, at in told.items() if timedelta(0) <= now - at <= TROUBLE_AGAIN}
            _write_private(self._file, {name: at.isoformat() for name, at in (kept | {trouble: now}).items()})
        return is_new

    def _read(self) -> dict[str, datetime]:
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))
            return {name: require_aware(datetime.fromisoformat(at), "at") for name, at in found.items()}
        except (OSError, AttributeError, TypeError, ValueError, RecursionError):
            return {}


class RetrainReceiver:
    """연결의 받기를 감싸 `rt:` 버튼만 가린다. 그 밖의 사건과 연결의 다른 자리는 그대로 넘긴다.

    에이전트 창구를 함께 켜면 그 창구의 받기(`AgentsReceiver`)가 이것을 연결로 받는다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """

    def __init__(self, bot: TelegramBot) -> None:
        self._bot = bot

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bot, name)

    def poll(self, *args: Any, **options: Any) -> tuple[Any, ...]:
        """연결의 `poll`을 부르고 `rt:` 버튼을 RetrainPress로 바꿔 보낸 차례에 끼운다.

        @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
        """
        events = self._bot.poll(*args, **options)
        if not any(_is_ours(event) for event in events):
            return events
        # 연결은 더 받은 버튼을 묶음의 맨 뒤에 준다. 보낸 차례로 되돌린다.
        heard = [RetrainPress(event) if _is_ours(event) else event for event in events]
        return tuple(sorted(heard, key=lambda event: event.update_id or 0))


def _is_ours(event: object) -> bool:
    return isinstance(event, ButtonPress) and event.data.partition(":")[0] == notices.PREFIX


class RetrainDesk:
    """알릴 일을 한 번씩 보낼 함에 옮기고 버튼을 요청 파일로 쓴다. 봇 고리의 스레드에서만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#148-다시-학습의-알림과-버튼켤-때만
    """

    def __init__(self, settings: RetrainBotSettings, folder: TelegramFolder, bot: Any, *,
                 clock: Callable[[], datetime]) -> None:
        self._root, self._is_auto = settings.root, settings.is_auto
        self._folder, self._bot, self._clock = folder, bot, clock
        self._told_file = folder.folder / "retrain" / "told.json"
        # 옮긴 알릴 일의 id. 아직 읽지 않았으면 None이다.
        self._told: set[str] | None = None
        self._is_written = True
        self._seen: tuple[object, ...] | None = None  # 다 옮긴 때의 파일의 표시
        self._teller = TroubleTeller(folder, clock=clock)
        self._unread: str | None = None  # 알릴 일을 읽지 못한 까닭
        self._unasked: str | None = None  # 마지막 요청을 쓰지 못한 까닭
        self._post_failed: str | None = None
        # 아직 띄우지 않은 버튼의 짧은 알림 하나. 뒤에 온 것이 앞의 것을 바꾼다.
        self._notice: tuple[ButtonPress, str] | None = None

    # 버튼

    def take(self, event: object) -> bool:
        """다시 학습의 버튼이면 요청 파일로 쓰고 참을 준다. 낯선 사람의 것과 지난 것은 쓰지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
        """
        if not isinstance(event, RetrainPress):
            return False
        press = event.press
        if press.chat_type != "private" or press.sender_id != self._bot.chat_id or press.sender_is_bot is True:
            _LOG.warning("a retraining button was pressed by someone else; ignored")
            return True
        button = notices.parse_button(press.data)
        if button is None or notices.is_stale(self._root, button):
            _LOG.info("an old retraining button was pressed; ignored")
            self._notice = (press, STALE)
            return True
        try:
            self._ask(button, press.update_id)
        except Exception as error:  # noqa: BLE001 - 요청을 못 써도 같은 묶음의 긴급 정지와 승인은 다뤄야 한다(14.8.6).
            _LOG.error("cannot leave a retraining request: %s", type(error).__name__)
            self._unasked = type(error).__name__
            self._notice = (press, NOT_WRITTEN)
            return True
        self._unasked = None
        self._notice = (press, TAKEN)
        return True

    def _ask(self, button: notices.Button, update_id: int) -> None:
        folder = self._root / "requests"
        if not folder.is_dir():
            raise FileNotFoundError("no requests folder")  # 봇이 다시 학습 폴더에 폴더를 만들지 않는다.
        content = {"action": button.action, "month": button.month, "fingerprint": button.fingerprint}
        for path in folder.glob("tg-*.json"):
            try:
                if json.loads(path.read_text(encoding="utf-8")) == content:
                    # 같은 버튼을 거듭 눌렀다. 하나만 두어야 둘째가 지난 버튼으로 답하지 않는다. 믿는 코드는 고친 때를
                    # 누른 때로 보고 그 앞의 등록을 버리므로 때만 새로 적는다.
                    os.utime(path)
                    return
            except (OSError, ValueError):
                continue
        # 같은 누름이 다시 와도 같은 이름이라 믿는 코드가 두 번 하지 않는다. 자릿수를 맞춰 누른 차례대로 읽힌다.
        _write_private(folder / f"tg-{update_id:012d}.json", content)
        _LOG.info("left the retraining request %s of %s", button.action, button.month)

    def show_notice(self) -> bool:
        """마지막 버튼에 짧은 알림을 띄운다. 불렀으면(실패해도) 참이다. 늦었으면 버린다.

        @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
        """
        notice, self._notice = self._notice, None
        if notice is None or self._now() - notice[0].pressed_at > NOTICE_KEEP:
            return False
        self._bot.answer_press(*notice)
        return True

    # 알릴 일

    def post_new(self) -> int:
        """아직 옮기지 않은 알릴 일을 보낼 함에 두고 옮긴 수를 준다. 폴더의 탈은 한 번 알리고 다음 고리에 다시 본다.

        @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
        """
        posted = 0
        try:
            trouble = find_trouble(self._root)
            if _is_usable(self._root, os.R_OK | os.X_OK):
                posted = self._post_new()
            if trouble is None and self._unread is not None:
                trouble = f"다시 학습의 알릴 일을 읽지 못했다({self._unread})"
            if trouble is None and self._unasked is not None:
                trouble = f"버튼의 요청을 쓰지 못했다({self._unasked})"
            self._teller.tell(trouble)
        except OSError as error:  # 텔레그램 폴더에 쓰지 못했다. 알릴 길이 없으므로 로그에만 남긴다.
            if self._post_failed != type(error).__name__:  # 고리마다 같은 로그를 남기지 않는다.
                self._post_failed = type(error).__name__
                _LOG.error("cannot pass on the retraining notices: %s", self._post_failed)
            return posted
        self._post_failed = None
        return posted

    def _post_new(self) -> int:
        if not self._is_written:
            self._write_told()  # 적을 수 없는 동안은 더 옮기지 않는다. 다시 켠 뒤 여럿이 거듭 가지 않게 한다.
        try:
            marks = notices.file_marks(self._root)
            if marks == self._seen or not any(marks):  # 파일이 없으면(빈 폴더) 처음 켠 것으로 적지 않는다.
                self._unread = None
                return 0
            found, now = notices.read_notices(self._root), self._now()
        except OSError as error:
            self._unread = type(error).__name__
            return 0
        self._unread = None
        if self._told is None:
            self._told = self._read_told()
        if self._told is None:
            self._told = {notice.id for notice in found if now - notice.at > FIRST_BACK}
            self._write_told()
        posted = 0
        for notice in found:
            if notice.id in self._told:
                continue
            if notices.is_early(notice, self._root) and now - notice.at < REPORT_WAIT:
                return posted
            text, rows = notices.write_up(notice, self._root, is_auto=self._is_auto)
            self._folder.post_text(text, buttons=rows or None)
            # 보낼 함에 둔 뒤에 표시한다. 사이에 꺼지면 다시 켠 뒤 한 번 더 간다(잃는 것보다 낫다).
            self._told.add(notice.id)
            posted += 1
            self._write_told()
        self._seen = marks
        return posted

    def _read_told(self) -> set[str] | None:
        try:
            found = json.loads(self._told_file.read_text(encoding="utf-8"))["ids"]
        except FileNotFoundError:
            return None
        except (KeyError, TypeError, ValueError, RecursionError):
            found = None
        if not isinstance(found, list):
            _LOG.error("the marks of the retraining notices are broken; starting over")
            return None
        return {item for item in found if isinstance(item, str)}

    def _write_told(self) -> None:
        self._is_written = False
        _write_private(self._told_file, {"ids": sorted(self._told or ())})
        self._is_written = True

    # 보낼 때

    def buttons(self, content: Mapping[str, Any]) -> tuple[str, notices.Rows]:
        """보낼 함의 글에 붙일 말과 버튼. 없으면 빈 글과 빈 목록이다. 모양이 틀린 버튼은 빼고 글은 보낸다.

        @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
        """
        if content.get("offer") == "rollback":
            row = notices.rollback_row(self._root)
            return ("", []) if row is None else (notices.refusal_line(self._root), [row])
        try:
            rows = [[[label, data] for label, data in row if label.strip() and notices.parse_button(data)]
                    for row in content.get("buttons") or ()]
        except (AttributeError, TypeError, ValueError):
            return "", []
        return "", [row for row in rows if row]

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")
