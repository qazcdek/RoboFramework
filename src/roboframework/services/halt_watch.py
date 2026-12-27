"""긴급 정지가 켜지고 풀리는 것을 봇이 보는 파일로 알아채 텔레그램으로 알린다. 누른 곳이 어디든 같다.

보기만 한다. 정지 파일을 만들거나 지우는 코드는 여기에 없다.

@doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
"""

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.broker.client import AccountMode
from roboframework.market import Market, require_aware
from roboframework.notify.live import LIVE_HEAD, PAPER_HEAD, _one_line
from roboframework.risk.emergency import halt_state
from roboframework.services.halt_place import halt_file_of
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import TelegramFolder, _write_private, read_small_text

if TYPE_CHECKING:
    from roboframework.services.telegram_live import LiveDesk

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
SEEN_FILE_NAME = "halt_seen.json"
# 볼 수 없는 것이 이만큼 이어지면 알린다. 잠깐 못 본 것은 알리지 않는다.
UNSEEN_AFTER = timedelta(minutes=1)
_REASON_LIMIT = 200
_FROM_APP, _FROM_TELEGRAM = "desktop", "telegram"
_NO_REASONS = ("", "no reason", "manual")


@dataclass(frozen=True, slots=True)
class _Seen:
    """사용자가 아는 것: 켜졌는지(앞에 알린 것을 잃었으면 None), 어느 정지인지(파일의 표), 볼 수 없다고 알렸는지."""

    halted: bool | None = False
    mark: str | None = None
    unseen: bool = False


class HaltWatch:
    """계좌마다 정지 파일을 보고, 사용자가 아는 것과 달라졌으면 봇의 보낼 함에 한 번 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """

    def __init__(
        self, folder: TelegramFolder, paper_settings: Path | None, live: "LiveDesk | None", *, clock: Callable[[], datetime]
    ) -> None:
        self._folder, self._paper_settings, self._live, self._clock = folder, paper_settings, live, clock
        self._accounts = [AccountMode.PAPER] if paper_settings is not None else []
        if live is not None:
            self._accounts.append(AccountMode.LIVE)
        self._path = folder.folder / SEEN_FILE_NAME
        self._seen = _read_seen(self._path, self._accounts)
        self._unsaved = False
        self._unseen_since: dict[AccountMode, datetime] = {}

    def look(self) -> None:
        """한 번 본다. 알릴 것이 없으면 아무 파일도 쓰지 않는다. 적지 못한 알림은 다음에 다시 한다(OSError)."""
        now = require_aware(self._clock(), "clock()")
        for account in self._accounts:
            told = self._seen.get(account, _Seen())
            path = self._file(account)
            halted = None if path is None else halt_state(path)
            mark = _mark(path) if halted and path is not None else None
            if halted is None or path is None or (halted and mark is None):
                self._not_seen(account, told, now)
                continue
            self._unseen_since.pop(account, None)
            found = _Seen(halted=halted, mark=mark)
            if found == told:
                continue
            if (found.halted, found.mark) == (told.halted, told.mark):
                text = f"{_head(account)} 긴급 정지를 다시 볼 수 있어요. 지금은 {'켜져' if halted else '꺼져'} 있어요."
            elif halted:
                text = _on_text(account, path, now, self._live is not None)
            elif told.halted is None:
                text = (
                    f"{_head(account)} 긴급 정지는 지금 꺼져 있어요. 주문이 나갈 수 있어요.\n"
                    "봇이 앞에 무엇을 알렸는지 적은 파일을 읽지 못해 지금 상태를 다시 알려요. 멈추려면 /halt 를 보내세요."
                )
            else:
                text = _off_text(account, now)
            self._tell(account, found, text)
        if self._unsaved:
            self._save()

    def said(self, account: AccountMode, *, halted: bool) -> _Seen:
        """성공한 명령의 답을 받으면 사용자가 알게 될 것.

        파일이 이미 없거나 아직 알리지 않은 다른 곳의 정지면 표를 비워, `look`이 마저 알린다.
        """
        path = self._file(account) if halted else None
        mark = None if path is None else _mark(path)
        if path is None or mark is None:
            return _Seen(halted=halted)
        told = self._seen.get(account, _Seen())
        is_known = (told.halted and told.mark == mark) or _note(path)[0].startswith(_FROM_TELEGRAM)
        return _Seen(halted=halted, mark=mark if is_known else None)

    def answered(self, account: AccountMode, said: _Seen) -> None:
        """그 답을 정말 보냈거나 보낼 함에 둔 뒤에 적는다. 파일에 쓰지 못하면 OSError이고 다음 `look`이 다시 쓴다."""
        if account in self._accounts and self._seen.get(account, _Seen()) != said:
            self._seen[account], self._unsaved = said, True
            self._save()

    def untold_line(self, account: AccountMode) -> str | None:
        """풀기 직전에 부른다. 아직 알리지 않은, 텔레그램 밖에서 켠 정지가 있으면 답에 더할 줄이다."""
        path = self._file(account) if account in self._accounts else None
        if path is None or not halt_state(path):
            return None
        told, (raw, at) = self._seen.get(account, _Seen()), _note(path)
        if raw.startswith(_FROM_TELEGRAM) or (told.halted and told.mark == _mark(path)):
            return None
        place, reason = _origin(raw)
        when = "" if at is None else f" {_when(at)}에"
        return (
            f"아직 알리지 않은 정지가 있었고 함께 풀렸어요:{when} {place}에서 켬. 까닭: {_plain(reason)}. "
            "다시 멈추려면 /halt 를 보내세요."
        )

    def now_text(self, halts: object) -> str:
        """보낼 함의 글이 말하는 상태(`halts`)가 보내는 지금과 다르면 붙일 줄. 같으면 비었다(14.11)."""
        lines = []
        for name, said in halts.items() if isinstance(halts, Mapping) else ():
            account = AccountMode(name)
            path = self._file(account) if account in self._accounts else None
            state = None if path is None else halt_state(path)
            told = self._seen.get(account, _Seen())
            if state and not told.halted:
                # 이 글로 켜짐을 알게 된다. 다음에 보기 전에 풀려도 풀렸다고 알리게 한다.
                self._seen[account], self._unsaved = _Seen(halted=True), True
            if state is not said:
                word = "켜져 있는지 볼 수 없어요" if state is None else "켜져 있어요" if state else "풀려 있어요"
                lines.append(f"\n지난 글이에요. {_head(account)} 긴급 정지는 지금 {word}.")
        return "".join(lines)

    def is_past(self, halts: object) -> bool:
        """글이 말하는 계좌(`halts`)마다 정지 파일을 보았고 모두 글과 다른가. 하나라도 같거나 볼 수 없으면 아니다."""
        states = []
        for name, said in halts.items() if isinstance(halts, Mapping) else ():
            account = AccountMode(name)
            path = self._file(account) if account in self._accounts else None
            state = None if path is None else halt_state(path)
            states.append(state is not None and state is not said)
        return bool(states) and all(states)

    def _file(self, account: AccountMode) -> Path | None:
        """그 계좌의 정지 파일. 자리를 모르거나 폴더를 쓸 수 없으면 None(모름)이다."""
        if account is AccountMode.PAPER:
            return halt_file_of(self._paper_settings)
        return None if self._live is None else self._live.halt_file()

    def _not_seen(self, account: AccountMode, told: _Seen, now: datetime) -> None:
        if account is AccountMode.LIVE and self._live is not None and self._live.halt_file() is None:
            return  # 실전의 폴더가 막힌 것은 실전의 창구가 알린다(14.9). 두 번 알리지 않는다.
        since = self._unseen_since.setdefault(account, now)
        if told.unseen or now - since < UNSEEN_AFTER:
            return
        last = "모름" if told.halted is None else "켜짐" if told.halted else "꺼짐"
        text = (
            f"{_head(account)} 긴급 정지가 켜졌는지 꺼졌는지 볼 수 없어요. 마지막으로 본 것은 {last}이에요.\n"
            "컴퓨터에서 위험 관리 폴더와 한도 파일을 확인하세요."
        )
        self._tell(account, _Seen(halted=told.halted, mark=told.mark, unseen=True), text)

    def _tell(self, account: AccountMode, found: _Seen, text: str) -> None:
        # 글을 먼저 둔다. 그 사이에 꺼지면 한 번 더 알릴 수는 있어도 빠지지는 않는다.
        self._folder.post_text(text, halts={account.value: None if found.unseen else found.halted})
        self._seen[account], self._unsaved = found, True
        _LOG.warning("emergency halt of %s: %s", account.value, "unseen" if found.unseen else "on" if found.halted else "off")

    def _save(self) -> None:
        content = {
            account.value: {"halted": seen.halted, "mark": seen.mark, "unseen": seen.unseen} for account, seen in self._seen.items()
        }
        _write_private(self._path, content)
        self._unsaved = False


def _read_seen(path: Path, accounts: list[AccountMode]) -> dict[AccountMode, _Seen]:
    """앞에 알린 것. 파일이 없으면 비었고(꺼짐을 앎), 있는데 읽지 못하면 모든 계좌가 모름이라 지금 상태를 한 번 알린다."""
    if not os.path.lexists(path):
        return {}
    try:
        seen = {}
        for name, item in json.loads(read_small_text(path)).items():
            halted, mark, unseen = item["halted"], item["mark"], item["unseen"]
            if not isinstance(halted, bool | None) or not isinstance(mark, str | None) or not isinstance(unseen, bool):
                raise ValueError("wrong field")
            seen[AccountMode(name)] = _Seen(halted=halted, mark=mark, unseen=unseen)
        return seen
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        _LOG.error("cannot read %s: %s; telling the present state once", path.name, type(error).__name__)
        return {account: _Seen(halted=None) for account in accounts}


def _mark(path: Path) -> str | None:
    """어느 정지인지 가리는 표. 풀렸다가 다시 켜지면 달라지고, 읽을 권한이 없어도 안다."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return f"{found.st_mtime_ns}-{found.st_size}"


def _note(path: Path) -> tuple[str, datetime | None]:
    """(적힌 까닭, 켠 시각). 읽을 수 없거나 모양이 다르면 까닭은 비고 시각은 None이다."""
    try:
        data = json.loads(read_small_text(path))
        reason = data.get("reason")
        at = datetime.fromisoformat(str(data.get("halted_at")))
        return reason if isinstance(reason, str) else "", at if at.tzinfo is not None else None
    except (OSError, ValueError, AttributeError, RecursionError):
        return "", None


def _head(account: AccountMode) -> str:
    return LIVE_HEAD if account is AccountMode.LIVE else PAPER_HEAD


def _origin(raw: str) -> tuple[str, str]:
    """(누른 곳, 남은 까닭)."""
    for start, name in ((_FROM_APP, "데스크톱 앱"), (_FROM_TELEGRAM, "텔레그램")):
        if raw.startswith(start):
            return name, raw[len(start) :].lstrip(":")
    return "컴퓨터의 명령이나 다른 프로그램", raw


def _on_text(account: AccountMode, path: Path, now: datetime, has_live: bool) -> str:
    raw, at = _note(path)
    place, raw = _origin(raw)
    if at is None:
        try:
            at = datetime.fromtimestamp(os.stat(path).st_mtime, UTC)
        except (OSError, OverflowError, ValueError):
            at = now
    how = "/resume 모의 를" if has_live else "/resume 을"
    end = "실제 돈의 긴급 정지는 컴퓨터에서만 풀 수 있어요." if account is AccountMode.LIVE else f"풀려면 {how} 보내세요."
    return (
        f"{_head(account)} 긴급 정지가 켜졌어요. 모든 주문을 막아요.\n"
        f"누른 곳: {place}\n시각: {_when(at)}\n까닭: {_plain(raw)}\n{end}"
    )


def _off_text(account: AccountMode, now: datetime) -> str:
    return (
        f"{_head(account)} 긴급 정지가 풀렸어요. 이제 주문이 나갈 수 있어요.\n"
        f"봇이 안 시각: {_when(now)}\n"
        "어디서 풀었는지는 남지 않아요. 직접 푼 것이 아니면 /halt 를 보내세요."
    )


def _when(at: datetime) -> str:
    return f"{at.astimezone(_KST):%Y-%m-%d %H:%M}"


def _plain(reason: str) -> str:
    """사람이 쓴 까닭을 한 줄로. 계좌번호와 키 꼴을 가린 뒤에 자른다. 꾸밈 글자는 보내는 연결이 글자 그대로 보이게 한다."""
    line = _one_line(reason)
    if line in _NO_REASONS:
        return "적지 않음"
    return line if len(line) <= _REASON_LIMIT else line[:_REASON_LIMIT] + "…"
