"""앱의 정지 명령을 계좌별로 한 번씩 실행한다.

@doc: knowledge/semantic/design/EngineApi.md#2315-앞의-주소에서-달라지는-것
"""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock, Thread

from fastapi.responses import JSONResponse

from roboframework.api.live_accounts import LiveAccountView
from roboframework.api.reading import halt_info
from roboframework.risk import RiskSettingsError, load_settings
from roboframework.risk.emergency import halt, halt_state

_LOG = logging.getLogger(__name__)
_TIMEOUT = 3.0


@dataclass(frozen=True, slots=True)
class _Result:
    stopped: bool | None
    already_halted: bool | None = None
    code: str | None = None
    note: dict | None = None

    def public(self) -> dict:
        return {"stopped": self.stopped, "already_halted": self.already_halted, "code": self.code}


_UNCONFIRMED = _Result(None, code="stop_unconfirmed")


class _Lane:
    """한 계좌에서 도는 정지와 뒤에 한 번 실행할 정지를 관리한다."""

    def __init__(self, name: str, apply: Callable[[str], _Result]) -> None:
        self._name, self._apply = name, apply
        self._lock = Lock()
        self._running = False
        self._next: tuple[str, Future[_Result]] | None = None

    def submit(self, reason: str) -> Future[_Result]:
        with self._lock:
            if self._next is not None:
                return self._next[1]
            future: Future[_Result] = Future()
            if self._running:
                self._next = reason, future
            else:
                self._running = True
                Thread(target=self._work, args=(reason, future), name=f"stop-{self._name}", daemon=True).start()
            return future

    def _work(self, reason: str, future: Future[_Result]) -> None:
        while True:
            try:
                result = self._apply(reason)
            except Exception as error:
                _LOG.warning("%s halt could not be checked (%s)", self._name, type(error).__name__)
                result = _UNCONFIRMED
            _LOG.warning("%s halt from desktop: %s", self._name, result.code or "confirmed")
            future.set_result(result)
            with self._lock:
                if self._next is None:
                    self._running = False
                    return
                reason, future = self._next
                self._next = None


class AccountStops:
    """독립된 두 정지 작업의 결과를 모아 답한다.

    @doc: knowledge/semantic/design/EngineApi.md#2315-앞의-주소에서-달라지는-것
    """

    def __init__(self, live: LiveAccountView, clock: Callable[[], datetime]) -> None:
        self._live, self._clock = live, clock
        self._lanes = {"paper": _Lane("paper", self._paper_stop), "live": _Lane("live", self._live_stop)}

    async def run(self, reason: str) -> JSONResponse:
        reason = f"desktop: {reason}" if reason else "desktop"
        jobs = {name: asyncio.wrap_future(lane.submit(reason)) for name, lane in self._lanes.items()}
        done, _ = await asyncio.wait(jobs.values(), timeout=_TIMEOUT)
        results = {name: future.result() if future in done else _UNCONFIRMED for name, future in jobs.items()}
        paper, live = results["paper"], results["live"]
        accounts = {name: result.public() for name, result in results.items()}
        if paper.stopped and live.stopped:
            return JSONResponse({"status": "ok", "stopped": True, "already_halted": paper.already_halted,
                                 "halt": paper.note, "accounts": accounts})
        code, message = _failure(paper, live)
        return JSONResponse({"error": {"code": code, "message": message}, "accounts": accounts}, status_code=500)

    def _paper_stop(self, reason: str) -> _Result:
        risk = self._live.settings.risk_settings
        if risk is None:
            return _Result(False, code="stop_not_applied")
        try:
            path = load_settings(risk).halt_file
        except RiskSettingsError:
            return _Result(False, code="stop_failed_settings_broken")
        return self._stop(path, reason, "stop_not_applied", with_note=True)

    def _live_stop(self, reason: str) -> _Result:
        at = self._live.halt_path()
        if at is None:
            return _Result(None, code="stop_live_unknown")
        if self._live.halt_shared():
            return _Result(False, code="halt_file_shared")
        return self._stop(at, reason, "stop_live_not_applied", with_note=False)

    def _stop(self, path: Path, reason: str, code: str, *, with_note: bool) -> _Result:
        try:
            created = halt(path, reason=reason, now=self._clock())
            if halt_state(path) is True:
                return _Result(True, not created, note=halt_info(path) if with_note else None)
        except OSError:
            pass
        return _Result(False, code=code)


def _failure(paper: _Result, live: _Result) -> tuple[str, str]:
    if paper.code == "stop_unconfirmed":
        return "stop_unconfirmed", "모의의 정지를 아직 확인하지 못했습니다. 정지 상태를 다시 확인하세요."
    if paper.code == "stop_failed_settings_broken" and live.stopped:
        return paper.code, "실전은 멈췄습니다. 모의는 한도 설정 오류로 주문이 거부되며, 설정을 고치면 주문이 재개될 수 있습니다."
    if not paper.stopped:
        live_text = "실전은 멈췄습니다." if live.stopped else "실전의 정지도 확인하지 못했습니다."
        return "stop_not_applied", f"모의를 멈추지 못했습니다. 모의 주문이 나갈 수 있습니다. {live_text}"
    if live.code in ("stop_live_unknown", "stop_unconfirmed"):
        return live.code, "모의는 멈췄습니다. 실전의 정지를 확인하지 못했습니다. 텔레그램에서 /halt를 보내거나 증권사 앱에서 막으세요."
    return "stop_live_not_applied", "모의는 멈췄지만 실전은 멈추지 못했습니다. 텔레그램에서 /halt를 보내거나 증권사 앱에서 막으세요."
