"""실전이 스스로 잠그는 파일(`stopped.json`). 있거나 읽을 수 없으면 잠긴 것이고, 사람이 `live clear`로만 푼다.

회차는 주문하기 앞에 이 파일을 먼저 만들고 탈 없이 끝났을 때만 지운다. 그래서 도중에 죽거나 디스크가 차도 잠긴 채 남는다.

@doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
"""

import json
import os
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalLockedError, OrderJournal
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_permit import read_own_file, sync_folder, write_own_file

# 회차 앞의 이상을 적으려고 다른 회차가 쥔 주문 기록의 잠금을 기다리는 한도.
# @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
LOCK_WAIT_SECONDS = 30.0
_POLL_SECONDS = 0.1
# 끝나지 않았거나 도는 중인 일이 미리 적는 상태.
_RUNNING = "running"
_FORMAT = {"format": "roboframework.live-stop", "format_version": 1, "account": AccountMode.LIVE.value}
_FIELDS = {*_FORMAT, "at", "run_id", "status", "message"}
_MAX_TEXT = 500


class LiveStop:
    """실전 계좌 폴더 하나의 잠금. 쓰거나 지우지 못하면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """

    def __init__(self, paths: AccountPaths) -> None:
        self._paths = paths
        # 이 객체가 주문하려고 미리 잠근 회차.
        self._ordering: str | None = None

    def refusal(self) -> str | None:
        """잠겼으면 까닭. 읽을 수 없는 것도 잠긴 것이다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        try:
            found = self.read()
        except LivePermitError as error:
            return f"live trading is locked: {error}"
        if found is None:
            return None
        if found["status"] == _RUNNING:
            return f"live trading is locked: {found['run_id']} started at {found['at']} and did not finish"
        return f"live trading is locked since {found['at']}: {found['status']}: {found['message']}"

    def order_refusal(self) -> str | None:
        """지금 주문하면 안 되는 까닭. 이 객체가 주문하려고 건 표만 있으면 None이다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        return None if self._running() == [self._ordering] else self.refusal()

    def arm(self, run_id: str, at: datetime, *, is_ordering: bool = False) -> bool:
        """일을 시작하기 앞에 "끝나지 않았다"고 미리 잠근다. 이상으로 이미 잠겼으면 그대로 두고 거짓이다.

        다른 일이 끝나지 않은 채면 이름을 이어 적는다. 모두 끝나야 풀린다. is_ordering은 주문하는 회차만 준다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        if self.refusal() is not None:
            names = self._running()
            if names and run_id not in names:
                self._rename([*names, run_id])
            return bool(names)
        self._write(run_id, _RUNNING, "", at, is_replacing=False)
        self._ordering = run_id if is_ordering else None
        return True

    def end_ordering(self) -> None:
        """주문하는 회차가 끝났다. 남은 표가 있어도 이 객체는 더 주문하지 못한다. 파일은 바꾸지 않는다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        self._ordering = None

    def disarm(self, run_id: str) -> None:
        """탈 없이 끝난 일이 미리 건 잠금을 푼다. 이상의 잠금과 다른 일이 건 것은 남는다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        names = self._running()
        if run_id not in names:
            return
        others = [name for name in names if name != run_id]
        if others:
            self._rename(others)
        else:
            self._remove()

    def lock(self, run_id: str, status: str, message: str, at: datetime) -> None:
        """이상의 까닭을 적어 잠근다. 앞의 이상이 있으면 그것을 남긴다. account.json이 없는 폴더에는 새로 만들지 않는다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        if self.refusal() is None:
            # 실전 계좌의 폴더가 아니면 이상을 적을 자리도 아니다(모의의 폴더로 잘못 부른 때).
            if os.path.lexists(self._paths.account_file):
                self._write(run_id, status, message, at, is_replacing=False)
        elif names := self._running():
            # 끝나지 않았다는 표는 누가 걸었든 진짜 까닭으로 바꾼다. 그 일이 다시 되어도 풀리지 않는다.
            if others := [name for name in names if name != run_id]:
                message = f"(unfinished: {' '.join(others)[:_MAX_TEXT // 2]}) {message}"
            self._write(run_id, status, message, at, is_replacing=True)

    def lock_waiting(self, run_id: str, status: str, message: str, at: datetime) -> None:
        """주문 기록의 잠금을 쥐지 않은 쪽이 부르는 lock. 잠금을 얻어 적고, LOCK_WAIT_SECONDS 안에 얻지 못하면 그냥 적는다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        if not os.path.lexists(self._paths.account_file):
            return self.lock(run_id, status, message, at)  # 실전의 폴더가 아니면 잠금 파일도 만들지 않는다
        journal, until = OrderJournal(self._paths.folder), time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                with journal.lock():
                    return self.lock(run_id, status, message, at)
            except JournalLockedError:
                if time.monotonic() >= until:
                    return self.lock(run_id, status, message, at)
            except OSError:
                return self.lock(run_id, status, message, at)
            time.sleep(_POLL_SECONDS)

    def clear(self, reason: str, at: datetime) -> None:
        """잠근 것과 푼 까닭을 `live_clears.jsonl`에 남긴 뒤 푼다. 남기지 못하면 풀지 않는다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        try:
            stopped = self.read()
        except LivePermitError as error:
            stopped = {"message": str(error)}
        line = json.dumps({"at": require_aware(at, "at").isoformat(), "reason": reason, "stopped": stopped}, ensure_ascii=False)
        path = self._paths.live_clears_file
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with open(descriptor, "wb") as stream:
                stream.write(line.encode() + b"\n")
                stream.flush()
                os.fsync(descriptor)
        except OSError as error:
            raise LivePermitError(f"{path.name} cannot be written: {type(error).__name__}") from None
        self._remove()
        left = self.refusal()
        if left is not None:
            raise LivePermitError(f"{self._paths.live_stop_file.name} was removed but {left}")

    def _running(self) -> list[str]:
        """끝나지 않은 일의 이름들. 이상으로 잠겼거나 읽을 수 없거나 잠기지 않았으면 비어 있다."""
        try:
            found = self.read()
        except LivePermitError:
            return []
        return found["run_id"].split() if found is not None and found["status"] == _RUNNING else []

    def _rename(self, names: list[str]) -> None:
        """끝나지 않은 일의 이름만 바꾼다. 처음 잠근 시각은 남긴다."""
        path = self._paths.live_stop_file
        write_own_file(path.parent, path.name, {**(self.read() or {}), "run_id": " ".join(names)}, is_replacing=True)

    def read(self) -> Mapping[str, Any] | None:
        """잠금을 건드리지 않고 기록을 읽는다. 모양이 틀리면 LivePermitError다."""
        path = self._paths.live_stop_file
        found = read_own_file(path.parent, path.name)
        if found is None:
            return None
        texts = all(isinstance(found.get(name), str) for name in _FIELDS - {"format_version"})
        if set(found) != _FIELDS or not texts or any(found[name] != value for name, value in _FORMAT.items()):
            raise LivePermitError(f"{path.name} has another format")
        return found

    def _write(self, run_id: str, status: str, message: str, at: datetime, *, is_replacing: bool) -> None:
        path = self._paths.live_stop_file
        document = {
            **_FORMAT, "at": require_aware(at, "at").isoformat(), "run_id": run_id, "status": status,
            "message": message[:_MAX_TEXT],
        }  # fmt: skip
        write_own_file(path.parent, path.name, document, is_replacing=is_replacing)

    def _remove(self) -> None:
        path = self._paths.live_stop_file
        try:
            os.unlink(path)
            sync_folder(path.parent)
        except OSError as error:
            raise LivePermitError(f"{path.name} cannot be removed: {type(error).__name__}") from None
