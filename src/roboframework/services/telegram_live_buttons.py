"""텔레그램 봇의 실전 단추 둘: 실전에 넣기, 실전을 이전 모델로 되돌리기. 실전의 창구를 켤 때만 가져온다.

봇은 요청 파일만 쓴다. 바꾸는 것은 실전 매매 서비스(live_requests)이고 장부와 제안으로 다시 본다.

@doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
"""

import json
import logging
import os
import re
import stat
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, time as day_time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.market import Market, require_aware
from roboframework.notify.live import LIVE_HEAD
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import _write_private, read_small_text, sync_folder
from roboframework.services.telegram_live import LiveDesk
from roboframework.services.telegram_retrain import NOTICE_KEEP, ROUND_BUDGET, RetrainPress

if TYPE_CHECKING:
    from roboframework.notify.telegram import ButtonPress

# 실전 텔레그램 폴더 안의 요청의 폴더. 봇이 쓰고 실전 매매 서비스가 읽고 지운다.
# @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
REQUESTS_FOLDER = "live_requests"
# 확인 단추를 이 안에 눌러야 한다.
# @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
CONFIRM_KEEP = timedelta(minutes=10)
# 맡긴 요청을 그만둘 수 있는 때. 서비스가 요청을 다루지 않는 07:00~18:10의 안쪽이고, 이 사이에 맡긴 것만이다.
# @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
GIVE_UP_FROM = day_time(7, 0)
# @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
GIVE_UP_UNTIL = day_time(17, 55)
# 물은 바로 뒤에 같은 단추를 다시 누르면 글을 또 보내지 않는다.
_ASK_AGAIN = timedelta(minutes=1)
_STATE_FOLDER = "buttons"
_MOST_PRESSES = 100
_MOST_REQUESTS = 200
_KST = Market.KR.timezone
_LETTERS = {"enter": "s", "rollback": "b"}
_ACTIONS = {letter: action for action, letter in _LETTERS.items()}
# 끝의 l은 실전이다. ly는 확인, ln은 그만두기.
_BUTTON = re.compile(r"rt:([sb]):([0-9]{4}-(?:0[1-9]|1[0-2])):([0-9a-f]{16}):l([yn]?)", re.ASCII)
_MODEL = re.compile(r"(?:base|[0-9]{4}-[0-9]{2})-([0-9a-f]{12})", re.ASCII)
_LABELS = {"enter": "실전에 넣기", "rollback": "실전을 이전 모델로 되돌리기"}
_YES = {"enter": "네, 실전에 넣어요", "rollback": "네, 실전을 되돌려요"}
_NO = "그만두기"
_LONGEST_NAME = 200
_NO_ASK = "\n(확인할 시간이 지났거나 다시 물어서 단추를 달지 않았어요. 처음 글의 단추를 다시 눌러 주세요.)"
_NO_CARD = "\n(뒤에 온 글이 있어 단추를 달지 않았어요.)"

ASKED = "아래에 온 [실전매매] 글에서 한 번 더 확인해 주세요."
TAKEN = "실전에 맡겼어요. 저녁 18:10 뒤에 하고 글로 답해요."
WAITING = "이미 맡긴 요청이에요. 저녁 18:10 뒤에 하고 글로 답해요."
# 실전이 그대로라는 말은 맡긴 요청을 이 누름으로 지운 때에만 한다. 봇은 실전의 장부를 보지 못한다.
GIVEN_UP = "그만뒀어요. 실전은 그대로예요."
NOT_TAKEN = "그만뒀어요. 이 누름으로 바뀐 것은 없어요."
DONE = "이미 한 요청이에요. 다시 하지 않아요. 한 일은 앞서 온 [실전매매] 답에 있어요."
PAST = "지난 단추예요. 이 누름으로 바뀐 것은 없어요. 맡긴 요청이 어떻게 됐는지는 [실전매매] 답을 봐 주세요."
TOO_LATE = "이미 맡겨서 여기서는 멈출 수 없어요. 할 일은 아래에 온 [실전매매] 글에 있어요."
UNKNOWN = "멈췄는지 확인하지 못했어요. 맡긴 요청이 있으면 저녁에 바뀔 수 있어요. [실전매매] 답을 꼭 봐 주세요."
STALE = "지난 단추라 듣지 않아요. 이 누름으로 바뀐 것은 없어요."
LATE = "확인할 시간이 지났어요. 이 누름으로 바뀐 것은 없어요. 처음 글의 단추를 다시 눌러 주세요."
NOT_WRITTEN = "실전에 맡기지 못했어요. 이 누름으로 바뀐 것은 없어요. 조금 뒤에 다시 눌러 주세요."
_LOG = logging.getLogger(LOGGER_NAME)


@dataclass(frozen=True, slots=True)
class LiveButton:
    """실전의 단추 하나가 가리키는 것: 동작, 달, 16자.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """

    action: str
    month: str
    fingerprint: str

    def data(self, answer: str = "") -> str:
        """단추의 값. answer는 확인이면 y, 그만두기면 n이다."""
        return f"rt:{_LETTERS[self.action]}:{self.month}:{self.fingerprint}:l{answer}"


@dataclass(frozen=True, slots=True)
class _Card:
    """보인 단추와 그것이 바꾸는 것의 이름들."""

    button: LiveButton
    now: str
    next: str
    at: datetime


def parse_live_button(data: str) -> tuple[LiveButton, str] | None:
    """실전의 단추의 값과 확인 글자. 모의의 것이거나 꼴이 틀리면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    found = _BUTTON.fullmatch(data)
    return None if found is None else (LiveButton(_ACTIONS[found[1]], found[2], found[3]), found[4])


class LiveButtons:
    """실전의 단추를 보이고, 한 번 더 묻고, 요청 파일로 쓴다. 봇 고리의 스레드에서만 부른다.

    retrain은 다시 학습 폴더(없으면 넣기의 글을 보내지 않음), takes_all은 다시 학습의 창구가 없어 모든 `rt:` 단추를 여기서 받는지다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """

    def __init__(
        self, live: LiveDesk, bot: Any, *, retrain: Path | None, clock: Callable[[], datetime],
        monotonic: Callable[[], float] = time.monotonic, takes_all: bool = False,
    ) -> None:  # fmt: skip
        self._live, self._bot, self._retrain = live, bot, retrain
        self._clock, self._monotonic, self._takes_all = clock, monotonic, takes_all
        self._presses: deque[ButtonPress] = deque(maxlen=_MOST_PRESSES)
        self._notice: tuple[ButtonPress, str] | None = None
        self._offered: tuple[str, str] | None = None  # 표시를 쓰지 못해도 켜져 있는 동안 같은 글을 되풀이하지 않는다
        self._offer_failed: str | None = None
        self._told_late: set[str] = set()  # 멈출 수 없다고 글로 말한 요청

    # 누름

    def take(self, event: object) -> bool:
        """실전의 단추면 줄에 넣기만 하고 참을 준다. 파일은 그 묶음의 긴급 정지와 승인을 모두 다룬 뒤에 본다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        if not isinstance(event, RetrainPress) or not (self._takes_all or parse_live_button(event.press.data)):
            return False
        self._presses.append(event.press)
        return True

    def answer_presses(self) -> int:
        """줄의 단추를 다루고 그 수를 준다. 시간이 다 되면 남겨 둔다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        until, done = self._monotonic() + ROUND_BUDGET, 0
        while self._presses and (done == 0 or self._monotonic() < until):
            press = self._presses.popleft()
            done += 1
            try:
                self._notice = (press, self._answer(press)) if self._is_ours(press) else self._notice
            except Exception as error:  # noqa: BLE001 - 단추 하나의 탈이 다음 단추를 막지 않는다.
                _LOG.error("cannot answer a live button: %s", type(error).__name__)
                self._notice = (press, UNKNOWN if press.data.endswith(":ln") else NOT_WRITTEN)
        return done

    def show_notice(self) -> bool:
        """마지막 단추에 짧은 알림을 띄운다. 불렀으면(실패해도) 참이다. 늦었으면 버린다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        notice, self._notice = self._notice, None
        if notice is None or self._now() - notice[0].pressed_at > NOTICE_KEEP:
            return False
        self._bot.answer_press(*notice)
        return True

    def _is_ours(self, press: "ButtonPress") -> bool:
        if press.chat_type == "private" and press.sender_id == self._bot.chat_id and press.sender_is_bot is not True:
            return True
        _LOG.warning("a live button was pressed by someone else; ignored")
        return False

    def _answer(self, press: "ButtonPress") -> str:
        found = parse_live_button(press.data)
        if found is None:
            return STALE
        button, answer = found
        if not self._live.ready():
            return UNKNOWN if answer == "n" else NOT_WRITTEN
        if _button_of(self._read(f"done-{button.action}")) == button:
            return DONE
        if answer == "n":
            return self._give_up(button)
        if self._is_waiting(button):
            return WAITING
        card = self._shown(button.action)
        if card is None or card.button != button or self._is_offer_over(button):
            return STALE
        asking = self._asking()
        is_asked = asking is not None and asking[0] == button
        if not answer:
            if not (is_asked and asking is not None and timedelta(0) <= press.pressed_at - asking[1] < _ASK_AGAIN):
                self._ask(card, press)
            return ASKED
        if not is_asked or asking is None or not timedelta(0) <= press.pressed_at - asking[1] <= CONFIRM_KEEP:
            return LATE
        self._leave(card, press)
        return TAKEN

    def _give_up(self, button: LiveButton) -> str:
        """물은 것을 지운다. 이미 맡겼으면 서비스가 다루지 않은 것이 분명할 때만 요청을 지우고, 확실할 때만 그만뒀다고 한다."""
        waiting, is_whole = self._waiting(button)
        if not waiting and not is_whole:
            return UNKNOWN
        asking = self._asking()
        if waiting:
            now = self._now()
            if not all(_is_untouched(asked_at, now) for _, asked_at in waiting):
                self._tell_too_late(button, waiting[0][0])
                return TOO_LATE
            try:
                for path, _ in waiting:
                    path.unlink()
                sync_folder(self._requests())
            except OSError as error:
                _LOG.error("cannot take back a live request: %s", type(error).__name__)
                return UNKNOWN
            if self._waiting(button) != ([], True):
                return UNKNOWN
            _LOG.info("took back the live request %s of %s", button.action, button.month)
        elif asking is None or asking[0] != button:
            return NOT_TAKEN if _button_of(self._read("given_up")) == button else PAST
        try:
            if asking is not None and asking[0] == button:
                self._forget_asking()
            self._keep("given_up", _button_document(button))
            if waiting:
                self._live.folder.post_text(f"{LIVE_HEAD} 맡겼던 '{_LABELS[button.action]}'를 그만뒀어요. 실전은 그대로예요.")
        except OSError as error:  # 그만둔 것은 끝났다.
            _LOG.error("cannot note that a live request was given up: %s", type(error).__name__)
        return GIVEN_UP if waiting else NOT_TAKEN

    def _tell_too_late(self, button: LiveButton, path: Path) -> None:
        """짧은 알림은 늦으면 뜨지 않으므로 할 일을 글로도 한 번 보낸다."""
        if path.name in self._told_late:
            return
        after = (
            "새 모델을 넣었다는 답이 오면 그 글의 '실전을 이전 모델로 되돌리기'를 눌러 주세요."
            if button.action == "enter"
            else "되돌린 것을 다시 바꾸는 단추는 없어요. 컴퓨터의 터미널에서 live 명령으로 바꿔 주세요."
        )
        self._live.folder.post_text(
            f"{LIVE_HEAD} '{_LABELS[button.action]}'는 이미 맡겨서 여기서는 멈출 수 없어요. "
            "실전이 곧 바뀌거나 이미 바뀌었을 수 있어요.\n"
            f"할 일: {after} 주문까지 바로 막으려면 /halt를 보내 주세요."
        )
        self._told_late.add(path.name)

    def _ask(self, card: _Card, press: "ButtonPress") -> None:
        """무엇이 무엇으로 바뀌는지 보이고 한 번 더 묻는다. 글을 두지 못하면 물은 것도 아니다."""
        head = "실전에 새 모델을 넣을까요?" if card.button.action == "enter" else "실전을 이전 모델로 되돌릴까요?"
        text = (
            f"{LIVE_HEAD} {head} 실제 돈의 계좌가 쓰는 모델이 바뀌어요.\n"
            f"지금 실전: {card.now}\n바꿀 것: {card.next}\n"
            "모의의 모델은 이 단추로 바뀌지 않아요. 이 단추는 주문을 켜지 않아요.\n"
            f"{int(CONFIRM_KEEP.total_seconds() // 60)}분 안에 눌러 주세요. 누르지 않으면 실전은 그대로예요."
        )
        self._keep("asking", {**_button_document(card.button), "at": press.pressed_at.isoformat()})
        try:
            self._live.folder.post_text(
                text, live_button={**_button_document(card.button), "asked_at": press.pressed_at.isoformat()}
            )
        except OSError:
            self._forget_asking()
            raise

    def _leave(self, card: _Card, press: "ButtonPress") -> None:
        folder = self._requests()
        if not os.path.lexists(folder):
            folder.mkdir(mode=0o700)
        if not _is_own_folder(folder):
            raise NotADirectoryError("the folder of live requests cannot be used")
        # 이름이 받은 번호라 같은 누름이 다시 와도 하나다. 처리는 누른 차례대로 한다.
        path, asked_at = folder / f"tg-{press.update_id:012d}.json", require_aware(press.pressed_at, "pressed_at")
        try:
            _write_private(path, {**_button_document(card.button), "asked_at": asked_at.isoformat()})
        except OSError:
            if not os.path.lexists(path):
                raise  # 남았으면(폴더만 디스크에 내리지 못함) 맡긴 것이다. 맡기지 못했다고 답하지 않는다.
        _LOG.info("left the live request %s of %s", card.button.action, card.button.month)
        try:
            self._forget_asking()
            self._file("given_up").unlink(missing_ok=True)
            what = "새 모델 넣기" if card.button.action == "enter" else "이전 모델로 되돌리기"
            can_stop = _is_untouched(asked_at, self._now())
            self._live.folder.post_text(
                f"{LIVE_HEAD} 실전의 {what}를 맡겼어요. 저녁 18:10 뒤(밤이면 곧)에 하고 답해요. 그 전에는 실전이 그대로예요.\n"
                f"지금 실전: {card.now}\n바꿀 것: {card.next}"
                + (f"\n마음이 바뀌면 오늘 {GIVE_UP_UNTIL:%H:%M} 앞에 위 글의 '{_NO}'를 눌러 주세요." if can_stop else "")
            )
        except OSError as error:  # 요청은 남았다. 한 일의 답은 서비스가 보낸다.
            _LOG.error("cannot tell the live request that was left: %s", type(error).__name__)

    # 보이기

    def post_offer(self) -> bool:
        """열린 제안이 있고 아직 보내지 않았으면 "실전에 넣기"의 글을 실전의 보낼 함에 둔다. 두었으면 참이다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        if self._retrain is None or not self._live.ready():
            return False
        from roboframework.trading.live_offer import read_offer

        try:
            offer = read_offer(self._retrain)
        except ValueError as error:  # 깨진 제안은 다시 학습이 알린다(live_offer_file).
            self._note_failure(type(error).__name__)
            return False
        self._offer_failed = None
        if offer is None or not offer.is_open or self._today() > offer.until:
            return False
        button = LiveButton("enter", offer.month, offer.fingerprint[:16])
        if self._offered is None:
            told = self._read("offered") or {}
            self._offered = (str(told.get("month")), str(told.get("fingerprint")))
        if self._offered == (button.month, button.fingerprint):
            return False
        now = self._model_name(offer.live_fingerprint)
        self._live.folder.post_text(
            f"{LIVE_HEAD} {offer.month} 판정에서 이긴 모델을 실전에 넣을 수 있어요. 판정의 수익은 [다시 학습] 글에 있어요.\n"
            f"지금 실전: {now}\n넣을 모델: {offer.policy}\n"
            f"단추를 누르면 한 번 더 물어요. {offer.until}까지 눌러야 해요. 누르지 않으면 실전은 그대로예요.",
            live_button={**_button_document(button), "now": now, "next": offer.policy},
        )
        self._offered = (button.month, button.fingerprint)
        self._keep("offered", _button_document(button))
        return True

    def rows(self, content: Mapping[str, Any], posted_at: datetime | None) -> tuple[str, list[list[list[str]]]]:
        """실전의 보낼 함의 글에 붙일 말과 단추. 보이는 단추는 보내기 앞에 적고, 적지 못하면 OSError다. 지난 것이나 틀린 것이면 단추가
        없다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        given = content.get("live_button")
        button = _button_of(given)
        if button is None or not isinstance(given, Mapping):
            return "", []
        if "asked_at" in given:
            asking = self._asking()
            is_now = asking is not None and asking[0] == button and self._now() - asking[1] <= CONFIRM_KEEP \
                and asking[1].isoformat() == given["asked_at"]
            return ("", [[[_YES[button.action], button.data("y")]], [[_NO, button.data("n")]]]) if is_now else (_NO_ASK, [])
        now, following = given.get("now"), given.get("next")
        if not all(isinstance(name, str) and name.strip() and len(name) <= _LONGEST_NAME for name in (now, following)):
            return "", []
        at, last = posted_at or self._now(), self._shown(button.action)
        if last is not None and last.button != button and last.at > at:
            return _NO_CARD, []  # 늦게 다시 보내는 앞의 글이다. 새 글의 단추를 지난 것으로 만들지 않는다.
        self._keep(f"shown-{button.action}", {**_button_document(button), "now": now, "next": following, "at": at.isoformat()})
        return "", [[[_LABELS[button.action], button.data()]]]

    def _model_name(self, fingerprint: str) -> str:
        """지문의 모델의 이름. 다시 학습이 두는 정책의 폴더 이름의 끝 12자가 지문의 앞이다."""
        assert self._retrain is not None
        try:
            with os.scandir(self._retrain / "live" / "policies") as entries:
                for entry in entries:
                    found = _MODEL.fullmatch(entry.name)
                    if found is not None and found[1] == fingerprint[:12]:
                        return entry.name
        except OSError:
            pass
        return f"이름을 모르는 모델(지문 {fingerprint[:12]})"

    def _is_offer_over(self, button: LiveButton) -> bool:
        """넣기의 제안이 닫혔거나 바뀌었거나 기한이 지났는가. 읽지 못하면 아니다(서비스가 다시 본다)."""
        if button.action != "enter" or self._retrain is None:
            return False
        from roboframework.trading.live_offer import read_offer

        try:
            offer = read_offer(self._retrain)
        except ValueError:
            return False
        return offer is None or not offer.is_open or self._today() > offer.until \
            or (offer.month, offer.fingerprint[:16]) != (button.month, button.fingerprint)

    def _note_failure(self, name: str) -> None:
        if name != self._offer_failed:  # 고리마다 같은 로그를 남기지 않는다.
            self._offer_failed = name
            _LOG.error("cannot read the offer to the live account: %s", name)

    # 파일

    def _requests(self) -> Path:
        return self._live.folder.folder / REQUESTS_FOLDER

    def _is_waiting(self, button: LiveButton) -> bool:
        """같은 요청이 아직 처리되지 않고 있는가."""
        return bool(self._waiting(button)[0])

    def _waiting(self, button: LiveButton) -> tuple[list[tuple[Path, datetime | None]], bool]:
        """같은 요청의 파일과 맡긴 때(모르면 None), 그리고 폴더의 요청을 모두 읽었는가."""
        folder = self._requests()
        try:
            names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
        except FileNotFoundError:
            return [], True
        found: list[tuple[Path, datetime | None]] = []
        is_whole = len(names) <= _MOST_REQUESTS
        for name in names[:_MOST_REQUESTS]:
            try:
                content = json.loads(read_small_text(folder / name))
            except (OSError, ValueError, RecursionError):
                is_whole = False
                continue
            if _button_of(content) == button:
                found.append((folder / name, _time_of(content.get("asked_at"))))
        return found, is_whole

    def _shown(self, action: str) -> _Card | None:
        found = self._read(f"shown-{action}")
        button = _button_of(found)
        try:
            assert found is not None
            at = require_aware(datetime.fromisoformat(found["at"]), "at")
            now, following = found["now"], found["next"]
        except (AssertionError, KeyError, TypeError, ValueError):
            return None
        if button is None or button.action != action or not isinstance(now, str) or not isinstance(following, str):
            return None
        return _Card(button, now, following, at)

    def _asking(self) -> tuple[LiveButton, datetime] | None:
        found = self._read("asking")
        button = _button_of(found)
        try:
            return None if button is None or found is None else (
                button, require_aware(datetime.fromisoformat(found["at"]), "at"))
        except (KeyError, TypeError, ValueError):
            return None

    def _forget_asking(self) -> None:
        self._file("asking").unlink(missing_ok=True)

    def _file(self, name: str) -> Path:
        return self._live.folder.folder / _STATE_FOLDER / f"{name}.json"

    def _keep(self, name: str, content: dict[str, Any]) -> None:
        _write_private(self._file(name), content)

    def _read(self, name: str) -> dict[str, Any] | None:
        try:
            found = json.loads(read_small_text(self._file(name)))
        except (OSError, ValueError, RecursionError):
            return None
        return found if isinstance(found, dict) else None

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")

    def _today(self) -> str:
        return self._now().astimezone(_KST).date().isoformat()


def _button_document(button: LiveButton) -> dict[str, Any]:
    return {"action": button.action, "month": button.month, "fingerprint": button.fingerprint}


def _button_of(value: object) -> LiveButton | None:
    """파일의 칸 셋에서 단추를. 모양이 틀리면 None이다."""
    if not isinstance(value, Mapping):
        return None
    action, month, fingerprint = (value.get(name) for name in ("action", "month", "fingerprint"))
    if not isinstance(action, str) or action not in _LETTERS:
        return None
    found = parse_live_button(f"rt:{_LETTERS[action]}:{month}:{fingerprint}:l")
    return None if found is None else found[0]


def _time_of(value: object) -> datetime | None:
    try:
        return require_aware(datetime.fromisoformat(value), "asked_at") if isinstance(value, str) else None
    except ValueError:
        return None


def _is_untouched(asked_at: datetime | None, now: datetime) -> bool:
    """서비스가 이 요청을 다뤘을 수 없는가. 오늘 서비스가 쉬는 사이에 맡겼고 지금도 쉬는 때면 그렇다."""
    if asked_at is None or asked_at > now:
        return False
    asked, moment = asked_at.astimezone(_KST), now.astimezone(_KST)
    return asked.date() == moment.date() and GIVE_UP_FROM <= asked.time() and moment.time() < GIVE_UP_UNTIL


def _is_own_folder(folder: Path) -> bool:
    try:
        info = os.lstat(folder)  # 링크인 폴더는 실전 매매 서비스도 듣지 않는다.
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and os.access(folder, os.W_OK | os.X_OK)
