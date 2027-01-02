"""에이전트 창구를 켠 봇의 받기: 연결이 더 받은 `ag:` 버튼과 `/agents`, `/card`를 가려 창구의 사건으로 바꾼다.

연결(`roboframework.notify.telegram.TelegramBot`)의 공개 자리(`button_prefixes`, `extra_commands`, `caught_up`,
`answer_press`)만 쓴다. 누가 보냈는지, 늦은 버튼인지, 어느 버튼에 알림을 띄울지는 연결이 정하지 않으므로 여기서 한다.
창구를 끈 봇은 이 모듈을 가져오지 않는다.

@doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from roboframework.market import require_aware
from roboframework.notify.telegram import (
    ButtonPress,
    Command,
    CommandName,
    ExtraCommand,
    TelegramBot,
    TelegramEvent,
)
from roboframework.services.telegram_agents import RESUME_WITHIN, AgentButton, AgentCommand

# 창구를 켤 때 연결에 주는 더 받을 버튼의 앞말.
# @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
BUTTON_PREFIXES = ("ag",)
# 창구를 켤 때 연결에 주는 더 받을 명령.
# @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
EXTRA_COMMANDS = ("agents", "card")
# 버튼을 눌렀을 때 바로 띄우는 짧은 알림. 엔진의 답은 뒤에 글로 간다.
PRESS_NOTICE = "받았습니다. 답은 곧 글로 옵니다."
REFUSED_NOTICE = "이 대화에서는 받지 않습니다."
_DATA_LIMIT = 64
# 버튼의 짧은 알림은 받은 뒤 이 시간 안에만 띄운다. 늦으면 버린다(텔레그램도 늦은 알림은 받지 않는다).
# @doc: knowledge/semantic/design/Deploy.md#1472-받기
NOTICE_KEEP = timedelta(seconds=10)


class AgentsReceiver:
    """연결의 받기를 감싸 창구의 버튼과 명령을 가린다. 연결을 이어받지 않고 공개 함수만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """

    def __init__(self, bot: TelegramBot, *, clock: Callable[[], datetime] | None = None) -> None:
        self._bot = bot
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        # 아직 띄우지 않은 알림 하나(버튼, 글). 뒤에 온 것이 앞의 것을 바꾼다.
        self._notice: tuple[ButtonPress, str] | None = None
        # 밀린 것 없이 다 받은 마지막 받기를 시작한 때. 이 뒤에 누른 버튼만 누른 때를 어림할 수 있다.
        self._drained_at: datetime | None = None

    def poll(self, *args: Any, **options: Any) -> tuple[TelegramEvent | AgentButton | AgentCommand, ...]:
        """연결의 `poll`을 부르고 더 받은 것을 창구의 사건으로 바꿔 `update_id`의 차례에 끼운다. 알림은 띄우지 않고 적어 둔다.

        @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
        """
        self._notice = None
        started = require_aware(self._clock(), "clock()")
        events = self._bot.poll(*args, **options)
        # 이 묶음의 버튼은 앞의 받기로 재야 한다. 이번 때를 먼저 적으면 묵은 다시 돌림이 통한다.
        drained_at = self._drained_at
        if self._bot.caught_up:
            self._drained_at = started
        if not any(isinstance(event, ButtonPress | ExtraCommand) for event in events):
            return events
        heard: list[Any] = []
        for event in events:
            if isinstance(event, ButtonPress):
                button = self._button(event, drained_at)
                if button is not None:
                    heard.append(button)
            elif isinstance(event, ExtraCommand):
                heard.append(self._command(event))
            else:
                heard.append(event)
        # 연결은 더 받은 것을 묶음의 맨 뒤에 준다. 보낸 차례로 되돌린다.
        return tuple(sorted(heard, key=lambda event: event.update_id or 0))

    def show_notice(self) -> bool:
        """마지막 묶음의 `ag:` 버튼에 짧은 알림을 많아야 하나 띄운다. 불렀으면(실패해도) 참이다. 늦었으면 버린다.

        고리가 그 묶음의 긴급 정지와 승인을 모두 다루고 답까지 보낸 뒤에 부른다.

        @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
        """
        notice, self._notice = self._notice, None
        if notice is None:
            return False
        press, text = notice
        if require_aware(self._clock(), "clock()") - press.pressed_at > NOTICE_KEEP:
            return False
        self._bot.answer_press(press, text)
        return True

    def _button(self, press: ButtonPress, drained_at: datetime | None) -> AgentButton | None:
        if not self._from_the_user(press) or len(press.data.encode()) > _DATA_LIMIT:
            self._notice = (press, REFUSED_NOTICE)
            return None
        self._notice = (press, PRESS_NOTICE)
        late = drained_at is None or press.pressed_at - drained_at > RESUME_WITHIN
        return AgentButton(data=press.data, update_id=press.update_id, late=late)

    def _command(self, event: ExtraCommand) -> AgentCommand | Command:
        if self._from_the_user(event):
            return AgentCommand(name=event.name, args=event.args, update_id=event.update_id, sent_at=event.sent_at)
        # 1:1이 아닌 대화나 다른 사람의 명령은 듣지 않는다. 끈 봇처럼 모르는 명령(도움말)이 된다.
        return Command(name=CommandName.UNKNOWN, args=event.args, message_id=event.message_id,
                       sent_at=event.sent_at, update_id=event.update_id)

    def _from_the_user(self, event: ButtonPress | ExtraCommand) -> bool:
        """등록한 대화가 1:1이고 보낸 사람이 그 대화의 사용자인가. 대화가 등록한 것인지는 연결이 보았다."""
        return (event.chat_type == "private" and event.sender_id == self._bot.chat_id
                and event.sender_is_bot is not True)
