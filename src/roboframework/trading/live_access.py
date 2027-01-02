"""허가, 계좌의 짝, 실전 장부를 파일에서 읽어 LiveGuard에 답한다. 물을 때마다 새로 읽는다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import same_bundle
from roboframework.trading.fills import WrongAccountError
from roboframework.trading.journal import JournalError, OrderJournal
from roboframework.trading.live_guard import LiveInputs, LivePermit, LivePermitError, PermitLevel
from roboframework.trading.live_ledger import LiveChange, LiveLedgerError, read_ledger
from roboframework.trading.live_permit import permit_folder, read_account, read_permit, record_account
from roboframework.trading.live_stop import LiveStop

# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
LEDGER_DIR_ENV = "ROBOFRAMEWORK_LIVE_LEDGER_DIR"
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
POINTER_DIR_ENV = "ROBOFRAMEWORK_LIVE_POLICY_POINTER"
# 낮에 친 물러나기의 요청. 장부의 폴더에 둔다.
# @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
LEAVE_REQUEST_FILE = "leave.request.json"
_SEOUL = ZoneInfo("Asia/Seoul")
_POINTER_FILE = "current.json"


class LiveAccess:
    """실전 계좌 하나에 들어가도 되는지. 연결을 만든 키의 확인값을 기억해 그 뒤의 허가와도 견준다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """

    def __init__(
        self,
        paths: AccountPaths,
        environ: Mapping[str, str],
        now: Callable[[], datetime],
        *,
        is_adopting: bool = False,
    ) -> None:
        self._paths = paths
        self._environ = environ
        self._now = now
        self._is_adopting = is_adopting
        self._opened: str | None = None
        self._stop = LiveStop(paths)

    def inputs(self) -> LiveInputs:
        """LiveGuard가 묻는 것 모두.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        return LiveInputs(
            permit=self.permit,
            bundle_since=self.bundle_since,
            wrong_account=self.wrong_account,
            wrong_targets=self.wrong_targets,
            leaving=self.leaving,
            record_account=self.record_account,
            stop=self._stop,
        )

    def permit(self) -> LivePermit:
        """지금 파일의 허가. 없거나 어긋나면 LivePermitError다. 기간은 부르는 쪽이 본다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        return read_permit(permit_folder(self._environ), now=self._now()).permit

    def today(self) -> date:
        """서울의 오늘.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        return self._now().astimezone(_SEOUL).date()

    def order_level(self) -> PermitLevel | None:
        """지금 주문에 쓸 수 있는 허가의 단계. 스스로 잠겨 있으면 read이고, 오늘이 기간 밖이거나 계좌의 짝이 맞지 않으면 None이다.

        실전 구현이 요청마다 부른다. 부를 때마다 파일을 새로 읽고, 허가를 읽지 못하면 LivePermitError다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        if self._is_adopting:
            return None
        now = self._now()
        file = read_permit(permit_folder(self._environ), now=now)
        if not file.permit.first <= now.astimezone(_SEOUL).date() <= file.permit.until:
            return None
        if self._opened != file.account_check or read_account(self._paths.account_file) != file.account_check:
            return None
        return file.permit.level if self._stop.order_refusal() is None else PermitLevel.READ

    def open_with(self, check: str) -> None:
        """이 확인값의 키로 연결을 만들어도 되는지 보고 기억한다. 다른 계좌의 것이면 WrongAccountError다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        self._opened = check
        wrong = self.wrong_account()
        if wrong is not None:
            raise WrongAccountError(wrong)

    def wrong_account(self) -> str | None:
        """허가, account.json, 연결을 만든 키의 확인값이 서로 다르면 까닭. 하나라도 모르면 다른 것이다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        try:
            permitted = read_permit(permit_folder(self._environ), now=self._now()).account_check
            recorded = read_account(self._paths.account_file)
            if recorded is None and (not self._is_adopting or self._has_adopted()):
                return "the account folder has no account.json"
        except (LivePermitError, JournalError) as error:
            return str(error)
        if recorded not in (None, permitted):
            return "account.json and the live permit are of different accounts"
        if self._opened != permitted:
            return "the live order keys are not of the permitted account"
        return None

    def _has_adopted(self) -> bool:
        return any(record["type"] == "adopted" for record in OrderJournal(self._paths.folder).records())

    def record_account(self) -> None:
        """첫 받아들이기의 account.json을 만든다. 연결을 만들기 앞이면 LivePermitError다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        if self._opened is None:
            raise LivePermitError("the live account is unknown")
        record_account(self._paths.account_file, self._opened)

    def bundle_since(self) -> date | None:
        """장부의 지금 묶음이 쓰이기 시작한 날. 모르면 None이다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        try:
            return self._change().first_day
        except LiveLedgerError:
            return None

    def wrong_targets(self, path: Path, sha256: str | None, day: date) -> str | None:
        """목표 파일의 묶음이 장부와 가리키는 파일의 지금 묶음이 아니면 까닭. 모르는 것도 다른 것이다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        try:
            change = self._change()
        except LiveLedgerError as error:
            return f"the live ledger is unknown: {error}"
        if change.first_day > day:
            return f"the bundle in the live ledger starts on {change.first_day}"
        try:
            pointed = json.loads(self._pointer())
            if not change.is_pointer(pointed):
                return "the live policy pointer is not the one in the live ledger"
        except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
            return f"the live policy pointer is unknown: {type(error).__name__}"
        return self._other_bundle(change, path, sha256, pointed, day)

    def leaving(self) -> str | None:
        """낮에 친 물러나기의 요청이 장부의 폴더에 남아 있거나, 있는지 볼 수 없으면 까닭.

        @doc: knowledge/semantic/design/EngineLive.md#72-되돌리기와-물러나기
        """
        return leave_problem(self._environ)

    def _change(self) -> LiveChange:
        folder = self._environ.get(LEDGER_DIR_ENV, "").strip()
        if not folder:
            raise LiveLedgerError(f"{LEDGER_DIR_ENV} is not set")
        change = read_ledger(Path(folder)).current
        if change is None:
            raise LiveLedgerError("no bundle has entered")
        return change

    def _pointer(self) -> bytes:
        folder = self._environ.get(POINTER_DIR_ENV, "").strip()
        if not folder:
            raise ValueError(f"{POINTER_DIR_ENV} is not set")
        with open(os.open(Path(folder) / _POINTER_FILE, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            return stream.read()

    def _other_bundle(
        self, change: LiveChange, path: Path, sha256: str | None, pointed: dict, day: date,
    ) -> str | None:
        from roboframework.trading.bundle_sources import read_target_bundle

        try:
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != sha256:
                return "the targets changed while they were read"
            file = json.loads(content)
            if pointed.get("kind") == "pilot":
                from roboframework.experiments.live_pointer import LivePointer
                from roboframework.trading.soft_live_guard import require_soft_live

                require_soft_live(
                    Path(self._environ[POINTER_DIR_ENV]), change, LivePointer.from_document(pointed), target=file, day=day,
                )
            if change.bundle is None:
                return "the live ledger holds cash, but the targets name stocks" if file["target"]["weights"] else None
            holidays = Path(self._environ.get(HOLIDAYS_ENV, ""))
            found = read_target_bundle(file, self._paths, MarketCalendar(holidays))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            return f"the bundle of the targets is unknown: {type(error).__name__}"
        if same_bundle(found, change.bundle) is not True:
            return "the targets are not of the bundle in the live ledger"
        return None


def leave_problem(environ: Mapping[str, str]) -> str | None:
    """물러나기의 요청이 장부의 폴더에 남아 있거나, 있는지 볼 수 없으면 까닭.

    @doc: knowledge/semantic/design/EngineLive.md#72-되돌리기와-물러나기
    """
    folder = environ.get(LEDGER_DIR_ENV, "").strip()
    if not folder:
        return f"whether a leave request is waiting is unknown: {LEDGER_DIR_ENV} is not set"
    try:
        # 폴더가 없는 것은 요청이 없는 것이 아니다.
        place = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.stat(LEAVE_REQUEST_FILE, dir_fd=place, follow_symlinks=False)
        except FileNotFoundError:
            return None
        finally:
            os.close(place)
    except OSError as error:
        return f"whether a leave request is waiting is unknown: {type(error).__name__}"
    return f"the leave request ({LEAVE_REQUEST_FILE}) is not finished, so nothing is bought"
