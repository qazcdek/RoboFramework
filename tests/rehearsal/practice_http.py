"""연습용 가짜 서버 둘이 함께 쓰는 HTTPS 서버, 요청의 장부, 고장의 차례. 표준 라이브러리만 쓰고 밖으로 연결하지 않는다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import argparse
import hashlib
import json
import os
import re
import signal
import ssl
import sys
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

KST = timezone(timedelta(hours=9))
# 끝낼 때의 종료 코드: 설정이 틀림, 모르는 요청이 와서 멈춤, 서버 안의 오류.
BAD_CONFIG, UNEXPECTED, BROKEN = 2, 3, 4

_BODY_LIMIT = 1_000_000
_IDLE_SECONDS = 30
_POLL_SECONDS = 0.05
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_ACCOUNT_LIKE = re.compile(r"(?<![0-9])[0-9]{8}-[0-9]{2}(?![0-9])")
_SECRET_LIKE = re.compile(r"[0-9]{8,}|[A-Za-z0-9+=_-]{32,}")
_WHEN = {"call", "nth", "times", "page", "prefix", "not_before", "date", "after"}
# 답을 바꾸는 고장과 저마다 받는 인자. 두 서버가 모두 낸다.
_ANSWER_FAULTS: dict[str, set[str]] = {
    "no_answer": {"seconds", "apply"},
    "late": {"seconds"},
    "cut": {"apply"},
    "accepted_then_cut": set(),
    "http_error": {"status", "apply"},
    "broken_json": {"apply"},
    "rate_limit": set(),
    "token_rejected": set(),
    "refuse": {"code", "message", "status"},
}


class ConfigError(ValueError):
    """연습의 설정이 틀렸다. 고장의 이름을 잘못 적은 것이 조용히 지나가지 않게 시작하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """


@dataclass(frozen=True, slots=True)
class Request:
    """받은 요청 하나.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    method: str
    target: str
    headers: Mapping[str, str]
    body: bytes

    @property
    def path(self) -> str:
        """물음표 앞의 경로."""
        return urlsplit(self.target).path


@dataclass(slots=True)
class Call:
    """알아본 요청. names는 고장의 when.call과 견줄 이름들, record는 장부에 적을 칸들이다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    names: tuple[str, ...]
    record: dict[str, Any] = field(default_factory=dict)
    page: int = 1
    data: dict[str, Any] = field(default_factory=dict)
    # 연습이 모르는 요청이면 그 까닭. 답하고 나서 서버를 멈춘다.
    unexpected: str | None = None


@dataclass(slots=True)
class Answer:
    """보낼 답. kind는 장부에 적는 답의 갈래다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    payload: Any
    kind: str = "ok"
    status: int = 200
    code: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    reply_record: dict[str, Any] = field(default_factory=dict)


class App(ABC):
    """서버 하나의 속. 상태는 JSON으로 적을 수 있는 dict여야 한다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    name: str
    host: str
    calls: frozenset[str]
    # 상태를 바꾸거나 답의 내용을 정하는, 이 서버만의 고장과 인자.
    own_faults: Mapping[str, set[str]]
    state: dict[str, Any]
    # 판정하는 쪽이 읽는 장부도 적는가.
    is_judged = False

    @property
    @abstractmethod
    def secrets(self) -> tuple[str, ...]:
        """장부에 남기지 않을 값."""

    @abstractmethod
    def read(self, request: Request) -> Call:
        """요청을 알아본다. 상태를 바꾸지 않는다."""

    @abstractmethod
    def change(self, fault: Mapping[str, Any], call: Call | None) -> None:
        """이 서버만의 고장을 상태나 call.data에 넣는다."""

    @abstractmethod
    def answer(self, call: Call) -> Answer:
        """상태를 바꾸고 답한다."""

    @abstractmethod
    def refusal(self, call: Call, *, code: str, message: str, status: int) -> Answer:
        """증권사나 텔레그램이 거절하는 모양의 답."""

    @abstractmethod
    def shortcut(self, kind: str, call: Call) -> Answer:
        """rate_limit과 token_rejected의 답."""

    def judged(self, call: Call, answer: Answer, fault: str | None, applied: bool) -> dict[str, Any] | None:
        """판정하는 쪽이 읽는 장부(requests.jsonl)의 줄. 그런 장부가 없는 서버면 None."""
        return None

    def can_change(self, fault: Mapping[str, Any]) -> bool:
        """지금 이 고장을 넣을 수 있는가. 없으면 다음 요청을 기다린다."""
        return True

    def wait_seconds(self, call: Call) -> float:
        """답할 것이 생기기를 기다리는 가장 긴 시간."""
        return 0.0

    def is_ready(self, call: Call) -> bool:
        """지금 답할 것이 있는가."""
        return True


def now() -> datetime:
    """지금의 한국 시각. 연습은 컨테이너의 시계를 옮긴다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    return datetime.now(KST)


def need(condition: object, message: str) -> None:
    """아니면 ConfigError.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    if not condition:
        raise ConfigError(message)


def is_count(value: object, least: int = 0) -> bool:
    """least 이상의 정수인가. 참·거짓은 아니다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    return type(value) is int and value >= least


def only_keys(value: object, allowed: set[str], where: str, required: set[str] = frozenset()) -> dict[str, Any]:  # type: ignore[assignment]
    """dict이고 아는 칸만 있는지 본다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be an object")
    need(not set(value) - allowed, f"{where} has unknown fields: {sorted(set(value) - allowed)}")
    need(not required - set(value), f"{where} needs {sorted(required - set(value))}")
    return value


class Schedule:
    """고장의 차례. 요청마다 몇째인지 세어 이번에 낼 고장을 고른다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    def __init__(self, faults: object, app: App) -> None:
        need(isinstance(faults, list), "faults must be a list")
        self._app = app
        self._faults: list[dict[str, Any]] = [self._checked(fault, app) for fault in faults]  # type: ignore[union-attr]
        names = [fault["name"] for fault in self._faults]
        need(len(set(names)) == len(names), "fault names must differ")
        # 고장마다 조건에 맞은 요청의 수와 실제로 낸 수, 이름마다 지나간 요청의 수.
        self.state: dict[str, dict[str, int]] = {"seen": {}, "fired": {}, "passed": {}}

    @staticmethod
    def _checked(fault: object, app: App) -> dict[str, Any]:
        kinds = {**_ANSWER_FAULTS, **app.own_faults}
        kind = fault.get("do") if isinstance(fault, dict) else None
        need(kind in kinds, f"unknown fault {kind!r}; it must be one of {sorted(kinds)}")
        fault = only_keys(fault, {"name", "when", "do"} | kinds[kind], f"fault {kind}", {"name", "when", "do"})
        name = fault["name"]
        need(isinstance(name, str) and name.strip(), "a fault needs a name")
        when = only_keys(fault["when"], _WHEN, f"{name}.when", {"call"})
        need(when["call"] in app.calls | {"start"}, f"{name}: unknown call {when['call']!r}")
        need(when["call"] != "start" or kind in app.own_faults, f"{name}: only a state change can happen at start")
        need(is_count(when.get("nth", 1), 1) and is_count(when.get("page", 1), 1), f"{name}: nth and page start at 1")
        need(when.get("times") in (None, "always") or is_count(when["times"], 1), f"{name}: times is a count or 'always'")
        clock = when.get("not_before", "00:00")
        need(isinstance(clock, str) and _CLOCK.fullmatch(clock), f"{name}: not_before is HH:MM")
        try:
            date.fromisoformat(when.get("date", "2026-01-01"))
        except (TypeError, ValueError):
            raise ConfigError(f"{name}: date is YYYY-MM-DD") from None
        need(isinstance(when.get("prefix", ""), str), f"{name}: prefix must be a text")
        if "after" in when:
            after = only_keys(when["after"], {"call", "count"}, f"{name}.after", {"call", "count"})
            need(after["call"] in app.calls and is_count(after["count"], 1), f"{name}: after needs a call and a count")
        seconds = fault.get("seconds", 1)
        need(type(seconds) in (int, float) and 0 < seconds <= 3600, f"{name}: seconds must be 0-3600")
        need(type(fault.get("apply", False)) is bool, f"{name}: apply is true or false")
        need(kind != "refuse" or isinstance(fault.get("code"), str), f"{name}: refuse needs a code")
        need(isinstance(fault.get("message", ""), str), f"{name}: message must be a text")
        need(type(fault.get("status", 500)) is int and 200 <= fault.get("status", 500) < 600, f"{name}: bad status")
        need(kind != "http_error" or fault.get("status", 500) >= 500, f"{name}: http_error is 5xx")
        return fault

    def pick(
        self, call: Call | None, *, counted: set[str] | None = None, changes_only: bool = False
    ) -> list[dict[str, Any]]:
        """이번 요청에 낼 고장들. 긴 폴링 중에는 아직 세지 않은 상태 변화만 다시 본다.

        @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
        """
        if counted is None:
            counted = set()
        picked: list[dict[str, Any]] = []
        names = ("start",) if call is None else call.names
        for fault in self._faults:
            when, name = fault["when"], fault["name"]
            is_answer = fault["do"] in _ANSWER_FAULTS
            if name in counted or (changes_only and is_answer):
                continue
            if not self._matches(when, names, call) or (not is_answer and not self._app.can_change(fault)):
                continue
            counted.add(name)
            seen = self.state["seen"][name] = self.state["seen"].get(name, 0) + 1
            nth, times = when.get("nth", 1), when.get("times", 1)
            is_taken = is_answer and any(other["do"] in _ANSWER_FAULTS for other in picked)
            if not is_taken and seen >= nth and (times == "always" or seen < nth + times):
                self.state["fired"][name] = self.state["fired"].get(name, 0) + 1
                picked.append(fault)
        return picked

    def _matches(self, when: Mapping[str, Any], names: Sequence[str], call: Call | None) -> bool:
        at, after = now(), when.get("after")
        return (
            when["call"] in names
            and (call is None or when.get("page", call.page) == call.page)
            and (call is None or "prefix" not in when or str(call.data.get("prefix", "")).startswith(when["prefix"]))
            and at.strftime("%H:%M") >= when.get("not_before", "00:00")
            and when.get("date", at.date().isoformat()) == at.date().isoformat()
            and (after is None or self.state["passed"].get(after["call"], 0) >= after["count"])
        )

    def passed(self, call: Call) -> None:
        """이 요청이 지나갔다. after가 센다."""
        for name in call.names:
            self.state["passed"][name] = self.state["passed"].get(name, 0) + 1

    def unused(self) -> list[str]:
        """한 번도 내지 않은 고장. 연습이 그 고장을 보지 못한 것이다."""
        return [fault["name"] for fault in self._faults if not self.state["fired"].get(fault["name"])]


class Ledger:
    """요청의 장부. 한 줄씩 더하고 디스크에 닿은 뒤에 돌아온다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    def __init__(self, path: Path, secrets: Sequence[str]) -> None:
        self._secrets = sorted((secret for secret in secrets if secret), key=len, reverse=True)
        self._file = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab")

    def add(self, line: Mapping[str, Any]) -> None:
        """한 줄을 더한다. 설정에 있는 비밀은 어느 칸에 있어도 가린다."""
        text = json.dumps(self._hide({"at": now().isoformat(timespec="milliseconds"), **line}), ensure_ascii=False)
        self._file.write(text.encode("utf-8", "backslashreplace") + b"\n")
        self._file.flush()
        os.fsync(self._file.fileno())

    def _hide(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self._hide(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._hide(item) for item in value]
        if isinstance(value, str):
            for secret in self._secrets:
                value = value.replace(secret, "***")
            return _ACCOUNT_LIKE.sub("***", value)
        return value

    def close(self) -> None:
        """파일을 닫는다."""
        self._file.close()


def safe_text(value: object, pattern: str) -> str | None:
    """정한 꼴이면 그대로, 아니면 '(이상함)'. 없으면 None. 요청의 아무 글이나 장부에 옮기지 않으려는 것이다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    if value is None:
        return None
    return value if isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) else "(이상함)"


def safe_path(path: str) -> str:
    """모르는 경로에서 계좌번호나 키처럼 보이는 것을 가린다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    return _SECRET_LIKE.sub("***", path)[:200]


class PracticeServer(ThreadingHTTPServer):
    """TLS로만 받는 가짜 서버. 요청마다 고장을 고르고, 상태를 바꾸고, 장부에 적은 뒤에 답한다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    daemon_threads = True
    block_on_close = False

    def __init__(
        self, address: tuple[str, int], app: App, config: Mapping[str, Any], folder: Path, certificate: Path, key: Path
    ) -> None:
        self.app = app
        self.exit_code = 0
        self._schedule = Schedule(config.get("faults", []), app)
        self._digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(certificate, key)
        self._state_path = folder / f"{app.name}-state.json"
        ledger_path = folder / f"{app.name}-ledger.jsonl"
        self._sequence = 0
        resumed = self._resume(ledger_path)
        # 문을 열지 못하면 장부를 만들지 않는다.
        super().__init__(address, _Handler)
        self.ledger = Ledger(ledger_path, app.secrets)
        self._requests = Ledger(folder / "requests.jsonl", app.secrets) if app.is_judged else None
        self.ledger.add({"event": "start", "server": app.name, "resumed": resumed})
        if not resumed:
            changes = self._schedule.pick(None)
            for fault in changes:
                app.change(fault, None)
                self.ledger.add({"event": "change", "faults": [fault["name"]]})
            self._save()

    def _resume(self, ledger_path: Path) -> bool:
        if not self._state_path.exists():
            need(not ledger_path.exists(), f"{ledger_path.name} is there without its state; use a new folder")
            return False
        try:
            saved = json.loads(self._state_path.read_text(encoding="utf-8"))
            digest, stopped = saved["config"], saved["stopped"]
            sequence, schedule, state = saved["sequence"], saved["schedule"], saved["app"]
            is_same_version = set(state) == set(self.app.state)
        except (OSError, ValueError, KeyError, TypeError):
            raise ConfigError(f"cannot read {self._state_path.name}; use a new folder") from None
        need(digest == self._digest, "the config changed since this folder was started; use a new folder")
        need(not stopped, "the practice was stopped by an unexpected request; use a new folder")
        need(is_same_version, f"{self._state_path.name} was made by another version of this server; use a new folder")
        self._sequence, self._schedule.state, self.app.state = sequence, schedule, state
        return True

    def _save(self, *, stopped: bool = False) -> None:
        saved = {
            "config": self._digest,
            "stopped": stopped,
            "sequence": self._sequence,
            "schedule": self._schedule.state,
            "app": self.app.state,
        }
        handle, name = tempfile.mkstemp(dir=self._state_path.parent, prefix=".state-")
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(saved, file)
        os.replace(name, self._state_path)

    def finish_request(self, request: Any, client_address: Any) -> None:
        """TLS 인사는 요청마다의 스레드에서 한다. 인증서를 거절하고 끊은 상대는 요청을 보낸 것이 아니다."""
        request.settimeout(_IDLE_SECONDS)
        try:
            tls = self._tls.wrap_socket(request, server_side=True)
        except OSError:
            return
        with tls:
            try:
                self.RequestHandlerClass(tls, client_address, self)
            except Exception:
                # 클라이언트가 연결 종료를 보고 서버를 정상 종료하기 전에 오류를 기록한다.
                self.handle_error(tls, client_address)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """상대가 끊은 것은 넘기고, 그 밖의 오류면 종류만 적고 멈춘다."""
        error = sys.exc_info()[1]
        # 장부나 상태를 쓰지 못한 것도 OSError이므로 연결의 오류만 넘긴다.
        if isinstance(error, (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        print(f"{self.app.name}: internal error {type(error).__name__}", file=sys.stderr, flush=True)
        self.stop(BROKEN)

    def stop(self, code: int = 0) -> None:
        """서버를 멈춘다. 처음 정한 종료 코드가 남는다."""
        if not self._stopping.is_set():
            self.exit_code = code
            self._stopping.set()
            threading.Thread(target=self.shutdown, daemon=True).start()

    def finish(self) -> int:
        """멈춘 뒤에 마지막 줄을 적고 종료 코드를 준다."""
        self.server_close()
        with self._lock:
            self.ledger.add({"event": "stop", "exit_code": self.exit_code, "unused_faults": self._schedule.unused()})
            self.ledger.close()
            if self._requests is not None:
                self._requests.close()
        return self.exit_code

    def exchange(self, request: Request) -> tuple[Answer, Mapping[str, Any] | None]:
        """요청 하나를 셈한다. 돌려주는 것은 답과, 보낼 때 낼 고장이다.

        @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
        """
        counted: set[str] = set()
        with self._lock:
            call = self.app.read(request)
            if request.headers.get("host", "").lower() != self.app.host:
                call.unexpected = call.unexpected or "host"
            faults = [] if call.unexpected else self._schedule.pick(call, counted=counted)
            for fault in faults:
                if fault["do"] in self.app.own_faults:
                    self.app.change(fault, call)
        fault = next((each for each in faults if each["do"] in _ANSWER_FAULTS), None)
        wait_seconds = 0 if fault or call.unexpected else self.app.wait_seconds(call)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline and not self._stopping.wait(_POLL_SECONDS):
            with self._lock:
                faults.extend(self._apply_poll_changes(call, counted))
                if self.app.is_ready(call):
                    break
        with self._lock:
            if wait_seconds > 0 and not self._stopping.is_set():
                # 마지막 대기 뒤 시각이 바뀌어도 빈 응답을 먼저 보내지 않는다.
                faults.extend(self._apply_poll_changes(call, counted))
            answer, applied = self._answer(call, fault)
            reply_record = answer.reply_record if fault is None or fault["do"] == "late" else {}
            self._sequence += 1
            self.ledger.add(
                {
                    "event": "request",
                    "seq": self._sequence,
                    "method": request.method,
                    **call.record,
                    **reply_record,
                    "answer": {
                        "kind": fault["do"] if fault else answer.kind,
                        "status": answer.status,
                        "code": answer.code,
                        "applied": applied,
                    },
                    "faults": [each["name"] for each in faults],
                    **({"unexpected": call.unexpected} if call.unexpected else {}),
                }
            )
            if self._requests is not None:
                line = self.app.judged(call, answer, fault["do"] if fault else None, applied)
                self._requests.add({"number": self._sequence, "method": request.method, **(line or {})})
            if not call.unexpected:
                self._schedule.passed(call)
            self._save(stopped=call.unexpected is not None)
        if call.unexpected:
            self.stop(UNEXPECTED)
        return answer, fault

    def _apply_poll_changes(self, call: Call, counted: set[str]) -> list[dict[str, Any]]:
        changes = self._schedule.pick(call, counted=counted, changes_only=True)
        for change in changes:
            self.app.change(change, call)
        return changes

    def _answer(self, call: Call, fault: Mapping[str, Any] | None) -> tuple[Answer, bool]:
        """답과, 요청이 상태에 들어갔는지."""
        if call.unexpected:
            return Answer({"error": "unexpected request; the practice stops"}, kind="unexpected", status=404), False
        if fault is None or fault["do"] in ("late", "accepted_then_cut"):
            answer = self.app.answer(call)
            return answer, answer.kind == "ok"
        if fault["do"] in ("rate_limit", "token_rejected"):
            return self.app.shortcut(fault["do"], call), False
        if fault["do"] == "refuse":
            options = {"code": fault["code"], "message": fault.get("message", ""), "status": fault.get("status", 200)}
            return self.app.refusal(call, **options), False
        applied = False
        answer = Answer({})
        if fault.get("apply") or fault["do"] == "cut" and call.data.get("is_query"):
            answer = self.app.answer(call)
            applied = answer.kind == "ok"
        if fault["do"] == "http_error":
            answer = Answer(None, status=fault.get("status", 500))
        return answer, applied

    def incomplete(self, method: str, target: str) -> None:
        """보내다 끊긴 요청. 셈하지 않고 장부에만 적는다."""
        with self._lock:
            self.ledger.add({"event": "incomplete", "method": method, "path": safe_path(urlsplit(target).path)})

    def pause(self, seconds: float) -> None:
        """멈추라고 하면 바로 깨는 기다리기."""
        self._stopping.wait(seconds)


class _Handler(BaseHTTPRequestHandler):
    server: PracticeServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        """주소에 토큰이 있으므로 아무것도 찍지 않는다."""

    def _handle(self) -> None:
        self.close_connection = True
        length = self.headers.get("content-length", "0")
        # 길이가 이상하거나 너무 크면 빈 본문으로 본다. 우리 요청이 아니므로 모르는 요청이 된다.
        size = int(length) if length.isdigit() and int(length) <= _BODY_LIMIT else 0
        body = self.rfile.read(size)
        if len(body) != size:
            self.server.incomplete(self.command, self.path)
            return
        headers = {name.lower(): value for name, value in self.headers.items()}
        answer, fault = self.server.exchange(Request(self.command, self.path, headers, body))
        kind = fault["do"] if fault else None
        raw = b"" if answer.payload is None else json.dumps(answer.payload, ensure_ascii=False).encode()
        if fault is not None and kind in ("late", "no_answer"):
            self.server.pause(fault.get("seconds", 2 if kind == "late" else 90))
        if kind in ("no_answer", "accepted_then_cut"):
            return
        if kind == "broken_json":
            raw = (raw if len(raw) > 2 else b'{"output": [')[: max(2, len(raw) // 2)]
        self.send_response(answer.status)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(raw) if kind != "cut" else max(len(raw), 64)))
        self.send_header("connection", "close")
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw if kind != "cut" else raw[: len(raw) // 2])

    def __getattr__(self, name: str) -> Any:
        # 어떤 방법의 요청도 장부를 거친다.
        if name.startswith("do_"):
            return self._handle
        raise AttributeError(name)


def read_config(path: Path) -> dict[str, Any]:
    """설정 파일을 읽는다. 오류의 글에 내용을 옮기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise ConfigError(f"cannot read the config: {type(error).__name__}") from None
    need(isinstance(config, dict), "the config must be an object")
    return config  # type: ignore[no-any-return]


def run(make: Any, argv: Sequence[str] | None = None) -> int:
    """명령 하나로 서버를 띄운다. 받을 준비가 되면 포트를 한 줄로 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    parser = argparse.ArgumentParser(description=make.__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--folder", type=Path, required=True, help="where the ledger and the state are kept")
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True, help="0 picks a free port")
    options = parser.parse_args(argv)
    try:
        config = read_config(options.config)
        server = PracticeServer(
            (options.host, options.port), make(config), config, options.folder, options.certificate, options.key
        )
    except (ConfigError, OSError) as error:
        print(f"cannot start: {error}", file=sys.stderr)
        return BAD_CONFIG
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: server.stop())
    print(json.dumps({"ready": True, "port": server.server_address[1]}), flush=True)
    server.serve_forever(poll_interval=_POLL_SECONDS)
    return server.finish()
