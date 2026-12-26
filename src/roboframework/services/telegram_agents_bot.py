"""에이전트 창구를 켠 봇이 쓰는 텔레그램 연결: 버튼이 달린 꾸밈 없는 글을 보내고 `ag:` 버튼과 `/agents`, `/card`를 받는다.

연결(`roboframework.notify.telegram.TelegramBot`)에는 아직 이 둘의 공개 함수가 없어 그 안쪽 함수(`_call`, `_message`,
`_answer`)에 기댄다. 창구를 끈 봇은 이 클래스를 쓰지 않고 원래 연결을 그대로 쓴다. `ag:`가 아닌 버튼과 그 밖의 명령은
원래 연결의 함수에 그대로 넘긴다.

@doc: knowledge/semantic/design/Deploy.md#1474-연결에-덧붙인-것
"""

import logging
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from roboframework.notify.telegram import (
    Command,
    CommandName,
    TelegramBot,
    TelegramError,
    TelegramEvent,
    _send_options,
)
from roboframework.services.telegram_agents import RESUME_WITHIN, AgentButton, AgentCommand

_LOG = logging.getLogger(__name__)
# 버튼을 눌렀을 때 바로 띄우는 짧은 알림. 엔진의 답은 뒤에 글로 간다.
PRESS_NOTICE = "받았습니다. 답은 곧 글로 옵니다."
REFUSED_NOTICE = "이 대화에서는 받지 않습니다."
_PREFIX = "ag:"
_NAMES = ("agents", "card")
_DATA_LIMIT = 64
# 버튼의 짧은 알림은 받은 뒤 이 시간(초) 안에만 띄운다. 늦으면 버린다(텔레그램도 늦은 알림은 받지 않는다).
# @doc: knowledge/semantic/design/Deploy.md#1472-받기
NOTICE_KEEP = 10.0
# getUpdates 한 번이 주는 업데이트의 가장 큰 수. 이만큼 오면 밀린 것이 더 있을 수 있다.
_BATCH_LIMIT = 100


class AgentsTelegramBot(TelegramBot):
    """에이전트 창구의 버튼과 명령을 함께 받는 연결.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결에-덧붙인-것
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._presses: list[AgentButton] = []
        # 아직 띄우지 않은 알림 하나(callback id, 글, 받은 시각). 뒤에 온 것이 앞의 것을 바꾼다.
        self._notice: tuple[str, str, float] | None = None
        self._notice_clock = options.get("monotonic") or time.monotonic
        # 밀린 것 없이 다 받은 마지막 때. 이 뒤에 누른 버튼만 누른 때를 어림할 수 있다.
        self._drained_at: datetime | None = None
        self._drained_now: datetime | None = None
        self._press_late = True

    def send_buttons(
        self,
        text: str,
        rows: Sequence[Sequence[tuple[str, str]]],
        *,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> object:
        """글을 꾸밈 없이(`parse_mode` 없이, 링크 미리 보기 없이) 버튼과 함께 한 통으로 보낸다. 나누지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1474-연결에-덧붙인-것
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must not be empty")
        keyboard = [[{"text": label, "callback_data": data} for label, data in row] for row in rows]
        payload: dict[str, object] = {
            "chat_id": self.chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return self._call("sendMessage", payload, **options)  # type: ignore[arg-type]

    def poll(self, *args: Any, **options: Any) -> tuple[TelegramEvent, ...]:
        """원래 받기에 더해 이 묶음의 `ag:` 버튼을 `update_id`의 차례에 끼워 준다. 알림은 띄우지 않고 적어 둔다.

        @doc: knowledge/semantic/design/Deploy.md#1474-연결에-덧붙인-것
        """
        self._presses, self._notice, self._drained_now = [], None, None
        events = super().poll(*args, **options)
        if self._drained_now is not None:
            # 받기 위치까지 정한 뒤에만 옮긴다. 위치를 남기지 못하면 같은 업데이트가 다시 온다.
            self._drained_at = self._drained_now
        presses, self._presses = self._presses, []
        if not presses:
            return events
        merged = [*events, *presses]
        return tuple(sorted(merged, key=lambda event: event.update_id or 0))  # type: ignore[arg-type,return-value]

    def show_notice(self, *, timeout_seconds: float) -> bool:
        """마지막 묶음의 `ag:` 버튼에 짧은 알림을 많아야 하나 띄운다. 불렀으면 참이다. 늦었으면 버린다.

        고리가 그 묶음의 긴급 정지와 승인을 모두 다루고 답까지 보낸 뒤에 부른다. 실패해도 예외를 내지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1474-연결에-덧붙인-것
        """
        notice, self._notice = self._notice, None
        if notice is None or self._notice_clock() - notice[2] > NOTICE_KEEP:
            return False
        try:
            self._call("answerCallbackQuery", {"callback_query_id": notice[0], "text": notice[1]},
                       quick=True, timeout_seconds=timeout_seconds)
        except TelegramError as error:
            _LOG.warning("cannot answer an agents button: %s", error.kind)
        return True

    def _updates(self, payload: Mapping[str, object]) -> list[tuple[int, dict[str, object]]]:
        updates = super()._updates(payload)
        now = self._now()
        self._press_late = self._drained_at is None or now - self._drained_at > RESUME_WITHIN
        if len(updates) < _BATCH_LIMIT:
            self._drained_now = now
        return updates

    def _message(self, update_id: int, message: object, *, edited: bool) -> Any:
        event = super()._message(update_id, message, edited=edited)
        if not isinstance(event, Command) or event.name is not CommandName.UNKNOWN:
            return event
        assert isinstance(message, dict)
        name = str(message.get("text", "")).split()[0][1:].split("@", 1)[0].lower()
        if name not in _NAMES:
            return event
        if not self._from_the_user(message.get("chat"), message.get("from")):
            # 1:1이 아닌 대화나 다른 사람의 명령은 듣지 않는다. 원래대로 모르는 명령(도움말)이 된다.
            return event
        return AgentCommand(name=name, args=event.args, update_id=update_id, sent_at=event.sent_at)

    def _answer(self, update_id: int, query: object, confirmations: Any, now: datetime) -> Any:
        data = query.get("data") if isinstance(query, dict) else None
        if not isinstance(data, str) or not data.startswith(_PREFIX):
            return super()._answer(update_id, query, confirmations, now)
        assert isinstance(query, dict)
        message, callback_id = query.get("message"), query.get("id")
        if not isinstance(message, dict) or not isinstance(callback_id, str):
            return None
        if not self._from_our_chat(update_id, message):
            return None
        if not self._from_the_user(message.get("chat"), query.get("from")) or len(data.encode()) > _DATA_LIMIT:
            self._notice = (callback_id, REFUSED_NOTICE, self._notice_clock())
            return None
        if all(press.update_id != update_id for press in self._presses):
            self._presses.append(AgentButton(data=data, update_id=update_id, late=self._press_late))
        self._notice = (callback_id, PRESS_NOTICE, self._notice_clock())
        return None

    def _from_the_user(self, chat: object, sender: object) -> bool:
        """등록한 대화가 1:1이고 보낸 사람이 그 대화의 사용자인가."""
        if not isinstance(chat, dict) or chat.get("type") != "private" or chat.get("id") != self.chat_id:
            return False
        return isinstance(sender, dict) and sender.get("id") == self.chat_id and sender.get("is_bot") is not True
