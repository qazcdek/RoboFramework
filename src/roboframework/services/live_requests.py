"""실전 매매 서비스가 텔레그램의 실전 단추(넣기, 되돌리기)의 요청을 처리한다. 저녁과 밤에만 하고 증권사를 부르지 않는다.

바꾸는 것은 엔진의 `answer_requests`다. 여기서는 부르고, 답을 보낼 함에 둔 뒤에만 요청을 지운다.

@doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
"""

import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.market import Market
from roboframework.marketdata.files import write_private_file
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import _write_private, read_small_text
from roboframework.services.trading_live import LEAVE_FROM, LEAVE_UNTIL, clean_line
from roboframework.trading.accounts import AccountPaths

if TYPE_CHECKING:
    from roboframework.trading.live_buttons import LiveAnswer
    from roboframework.trading.live_ledger import LiveChange

# 봇이 쓰는 요청의 폴더(telegram_live_buttons.REQUESTS_FOLDER와 같다).
REQUESTS_FOLDER = "live_requests"
# 봇의 단추의 폴더. 여기에는 이미 한 단추(done-<동작>.json)를 쓰고, 끝난 요청의 given_up.json을 지운다.
STATE_FOLDER = "buttons"
# 끝맺지 못한 요청을 다시 하는 사이.
# @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
RETRY = timedelta(minutes=30)
_RETRAIN_DIR_ENV = "ROBOFRAMEWORK_RETRAIN_DIR"
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
# 다시 배운 모델의 이름. 끝이 지문이라 숫자가 이어지면 계좌번호로 보고 가려지므로 빼고 가린다.
_MODEL = re.compile(r"((?<![0-9A-Za-z_+/=-])(?:base|[0-9]{4}-(?:0[1-9]|1[0-2]))-[0-9a-f]{12}(?![0-9A-Za-z_+/=-]))", re.ASCII)
_TITLES = {"enter": "실전에 넣기", "rollback": "실전을 이전 모델로 되돌리기"}
_NOWHERE = "*"  # 요청 하나가 아니라 모두를 못 한 까닭
_LIMIT = 300
# 되풀이마다 달라지는 것: 날짜와 시각, 여섯 자리부터의 번호. 종료 코드 같은 작은 숫자는 까닭의 일부다.
_PASSING = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?"
    r"|(?:[0-9]{2}-[0-9]{2} )?[0-9]{1,2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]+)?)?|[0-9]{6,}", re.ASCII)
_MOST_DONE = 50
_LOG = logging.getLogger(LOGGER_NAME)


class LiveRequests:
    """실전의 단추의 요청을 엔진에 넘기고, 답을 알린 뒤 지운다. post는 글을 보낼 함에 두고 두었는지를 준다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """

    def __init__(
        self, environ: Mapping[str, str], clock: Callable[[], datetime], post: Callable[..., bool],
        telegram_dir: Path, trading_dir: Path,
    ) -> None:  # fmt: skip
        self._environ, self._clock, self._post = environ, clock, post
        self._requests = telegram_dir / REQUESTS_FOLDER
        # 답한 요청(done)과, 요청마다 이미 말한 못 한 까닭(told). 다시 켜도 이어 간다.
        self._file = AccountPaths(trading_dir).folder / "service" / "live_requests.json"
        self._note = _read_note(self._file)
        self._retry_at: datetime | None = None
        self._failed: set[str] = set()  # 30분을 기다리는 요청
        self._stuck: set[str] = set()  # 답했는데 지우지 못한 요청

    def tick(self) -> None:
        """저녁과 밤이면 요청을 처리한다. 요청이 없으면 아무것도 하지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
        """
        names = self._names()
        if names is None:
            return
        self._forget_answered(names)
        waiting = names - set(self._note["done"])
        now = self._clock()
        if not waiting or LEAVE_UNTIL <= now.astimezone(Market.KR.timezone).time() < LEAVE_FROM:
            return
        if self._retry_at is not None and now < self._retry_at and waiting <= self._failed:
            return
        from roboframework.trading.live_buttons import answer_requests

        try:
            # 시각을 고정해 넘기지 않는다. 그 뒤에 쓰인 요청이 앞날의 것으로 보여 버려진다.
            answers = answer_requests(self._environ, self._clock, self._requests, self._retrain())
        except Exception as error:  # noqa: BLE001 - 무엇이 틀렸든 요청을 남기고 뒤에 다시 한다
            _LOG.error("cannot do the live requests: %s", type(error).__name__)
            self._retry_at, self._failed = now + RETRY, waiting
            self._tell_failure(_NOWHERE, "실전의 단추", str(error) or type(error).__name__)
            return
        if _NOWHERE in self._note["told"]:
            self._keep(told={name: whys for name, whys in self._note["told"].items() if name != _NOWHERE})
        failed = {answer.name for answer in answers if not answer.is_final}
        self._retry_at, self._failed = (now + RETRY if failed else None), failed
        for answer in answers:
            title = _TITLES.get(answer.action or "", "실전의 단추")
            if answer.is_final:
                self._finish(answer, title)
            else:
                self._tell_failure(answer.name, title, answer.text)

    def offer_rollback(self, text: str) -> bool:
        """실전을 되돌리는 단추를 단 글을 둔다. 돌아갈 묶음이 없거나 장부를 모르면 글도 두지 않고 거짓이다.

        @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
        """
        button = self._rollback()
        return button is not None and self._post(text, live_button=button)

    def _finish(self, answer: "LiveAnswer", title: str) -> None:
        """끝난 답을 알린 뒤에만 요청을 지운다. 알리지 못했으면 남겨 두고 다음 tick에 엔진이 같은 답을 준다."""
        is_done = answer.code in ("entered", "rolled_back")
        more = "이 단추는 주문을 켜지 않아요." if is_done else "이 요청으로 바뀐 것은 없어요."
        text = f"[매매] '{title}' 단추의 답이에요. {_clean(answer.text)}\n{more}"
        if is_done:
            self._mark_done(answer.name)
        with suppress(OSError):  # 봇의 "그만뒀어요"의 근거. 요청이 끝났으면 옛것이다
            (self._requests.parent / STATE_FOLDER / "given_up.json").unlink(missing_ok=True)
        button = self._rollback() if answer.code == "entered" else None
        if not (self._post(text) if button is None else self._post(text, live_button=button)):
            return
        self._keep(done=[*self._note["done"], answer.name][-_MOST_DONE:])
        self._forget_answered({answer.name})

    def _mark_done(self, name: str) -> None:
        """봇이 이미 한 단추를 다시 묻지 않게 적는다. 적지 못해도 봇이 한 번 더 물을 뿐이다."""
        try:
            asked = json.loads(read_small_text(self._requests / f"{name}.json"))
            done = {key: asked[key] for key in ("action", "month", "fingerprint")}
            if done["action"] in _TITLES:
                _write_private(self._requests.parent / STATE_FOLDER / f"done-{done['action']}.json", done)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            _LOG.warning("cannot note a done live button: %s", type(error).__name__)

    def _forget_answered(self, names: set[str]) -> None:
        """답한 요청을 지운다. 지우지 못하면 답했다는 표시가 남아 다음 tick에 지우기만 다시 한다."""
        from roboframework.trading.live_buttons import forget_request

        gone = set()
        for name in names.intersection(self._note["done"]):
            try:
                forget_request(self._requests, name)
                gone.add(name)
            except OSError as error:
                if name not in self._stuck:
                    self._stuck.add(name)  # 같은 로그를 tick마다 남기지 않는다
                    _LOG.error("cannot remove an answered live request: %s", type(error).__name__)
        if gone:
            self._keep(done=[name for name in self._note["done"] if name not in gone],
                       told={name: whys for name, whys in self._note["told"].items() if name not in gone})

    def _tell_failure(self, name: str, title: str, why: str) -> None:
        """못 한 까닭을 요청마다 까닭 하나에 한 번만 알린다."""
        cause = _clean(why)
        # 때나 긴 번호만 다른 까닭은 같은 것이다. 며칠 이어져도 글이 되풀이되지 않는다. 자르기 앞의 글로 견준다.
        mark = sha256(_PASSING.sub("#", " ".join(why.split())).encode()).hexdigest()[:16]
        whys = self._note["told"].get(name, [])
        if mark in whys:
            return
        if self._post(
            f"[매매] '{title}' 요청을 아직 끝내지 못했어요. 저녁과 밤에 {int(RETRY.total_seconds() // 60)}분마다 다시 하고, "
            f"되면 알려요. 같은 까닭은 다시 알리지 않아요.\n까닭: {cause}"
        ):
            self._keep(told={**self._note["told"], name: [*whys, mark]})

    def _rollback(self) -> dict[str, str] | None:
        """되돌리기 단추가 가리키는 것과, 지금 것과 돌아갈 것의 이름. 붙일 수 없으면 None이다."""
        from roboframework.trading.live_buttons import rollback_button
        from roboframework.trading.live_change import open_desk
        from roboframework.trading.live_ledger import read_ledger

        try:
            found = rollback_button(self._environ, self._clock)
            if found is None:
                return None
            entered = read_ledger(open_desk(self._environ, self._clock).ledger).entered
            if entered[-1].month != found[0] or entered[-2].sha256[:16] != found[1]:
                return None  # 사이에 바뀌었다
        except Exception as error:  # noqa: BLE001 - 아침의 매매 고리에서도 부른다. 단추를 달지 못할 뿐이다.
            _LOG.warning("no live rollback button: %s", type(error).__name__)
            return None
        return {"action": "rollback", "month": found[0], "fingerprint": found[1], "now": _bundle_name(entered[-1]),
                "next": _bundle_name(entered[-2])}  # fmt: skip

    def _retrain(self) -> Path | None:
        """다시 학습의 폴더. 없으면 None이고 넣기만 거절된다."""
        text = self._environ.get(_RETRAIN_DIR_ENV, "").strip()
        return Path(text) if os.path.isabs(text) and os.path.isdir(text) else None

    def _names(self) -> set[str] | None:
        """기다리는 요청의 이름. 폴더가 없거나 볼 수 없으면 None이다."""
        if self._requests.is_symlink():
            return None
        try:
            found = os.listdir(self._requests)
        except OSError:
            return None
        return {name[:-5] for name in found if name.endswith(".json") and _NAME.fullmatch(name[:-5])}

    def _keep(self, **changes: Any) -> None:
        self._note = {**self._note, **changes}
        try:
            self._file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private_file(self._file, json.dumps(self._note, sort_keys=True) + "\n")
        except OSError as error:  # 켜져 있는 동안은 기억한다
            _LOG.error("cannot note the live requests: %s", type(error).__name__)


def _bundle_name(change: "LiveChange") -> str:
    assert change.bundle is not None
    month = f"{change.month} 판정, " if change.month is not None else ""
    return f"운용 시도 {change.bundle.trial}번의 묶음({month}{change.first_day}부터 쓴 것)"


def _clean(text: str) -> str:
    """계좌번호와 키 꼴을 가리고 자른 한 줄. 모델의 이름과 환경 변수의 뒷이름은 남긴다."""
    parts = _MODEL.split(text.replace("ROBOFRAMEWORK_", ""))
    # 나눈 조각마다 가린다. 홀수 번째가 모델의 이름이다.
    line = " ".join("".join(
        part if index % 2 else _keep_edges(part) for index, part in enumerate(parts)
    ).split())
    line = line if len(line) <= _LIMIT else line[:_LIMIT] + "…"
    return line if line.endswith((".", "…")) else f"{line}."


def _keep_edges(part: str) -> str:
    if not part.strip():
        return part
    return f"{' ' if part[0].isspace() else ''}{clean_line(part)}{' ' if part[-1].isspace() else ''}"


def _read_note(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return {"done": [str(name) for name in found["done"]],
                "told": {str(name): [str(why) for why in whys] for name, whys in found["told"].items()}}  # fmt: skip
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):  # 깨진 파일이 서비스를 막지 않는다
        return {"done": [], "told": {}}
