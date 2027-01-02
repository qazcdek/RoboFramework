"""두 층의 확인 명령이 함께 쓰는 것: 새 프로세스의 준비와 재기, 폴더와 쓰기 확인, 먼저 적고 재는 차례.

@doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
"""

import dataclasses
import multiprocessing
import os
import pickle
import tempfile
import threading
from collections.abc import Callable, Mapping
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Protocol

from .confirmation import ConfirmationAttempt, ConfirmationLedger


class ConfirmationRunError(Exception):
    """확인이 실패했다. 확인 구간의 값이 새지 않게 원래 오류를 담지 않고 장부에만 적는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """


class Session(Protocol):
    """준비를 마친 확인. 장부에 적은 뒤 measure로 재거나, 재지 않고 stop으로 끝낸다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def measure(self, *arguments: object) -> Any:
        """재고 값을 돌려준다."""
        ...

    def stop(self) -> None:
        """재지 않고 끝낸다."""
        ...


class LocalSession:
    """이 프로세스에서 준비를 마친 것을 재는 세션.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def __init__(
        self, prepared: object, measure: Callable[..., Any], follow: Callable[[Any], object] | None = None
    ) -> None:
        self._prepared = prepared
        self._measure = measure
        self._follow = follow

    def measure(self, *arguments: object) -> Any:
        """준비한 것을 잰다."""
        return self._measure(self._prepared, *arguments)

    def follow(self) -> Any:
        """measure 뒤에 이어 잴 것을 잰다."""
        assert self._follow is not None
        return self._follow(self._prepared)

    def stop(self) -> None:
        """끝낼 것이 없다."""


class ProcessSession:
    """새 프로세스에서 준비하고, 부른 쪽이 장부에 적은 뒤에 재라고 하면 잰다.

    prepare(시세, *arguments)와 measure(준비한 것, *measure의 인자)는 모듈의 함수여야 한다. 준비가 실패하거나
    준비를 마치기 전에 죽으면 ValueError라 세지 않는다. follow(준비한 것)를 주면 measure의 값을 보낸 뒤 이어서 재고,
    부른 쪽은 follow로 받는다. 이어 재다 죽어도 먼저 받은 값은 남는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def __init__(
        self,
        load_data: Callable[[], object],
        prepare: Callable[..., object],
        measure: Callable[..., object],
        arguments: tuple,
        follow: Callable[[Any], object] | None = None,
    ) -> None:
        self._follows = follow is not None
        context = multiprocessing.get_context("spawn")
        self._connection, child = context.Pipe(duplex=True)
        self._process = context.Process(target=_run_in_process, args=(child, load_data, prepare, measure, follow, *arguments))
        try:
            self._process.start()
            child.close()
            try:
                kind, value = self._connection.recv()
            except EOFError:
                self._process.join()
                raise ValueError(
                    f"the confirmation process ended while preparing, exit code {self._process.exitcode}; "
                    "nothing was recorded"
                ) from None
        except BaseException:
            self.stop()
            raise
        if kind != "ready":
            self.stop()
            raise ValueError(f"the confirmation cannot run, nothing was recorded: {value}")

    def measure(self, *arguments: object) -> Any:
        """재라고 하고 값을 받는다. 프로세스가 죽거나 실패하면 까닭의 글을 담은 예외다."""
        return self._receive(("go", arguments), is_last=not self._follows)

    def follow(self) -> Any:
        """measure 뒤에 이어 잰 값을 받는다. 실패는 measure와 같다."""
        return self._receive(None, is_last=True)

    def _receive(self, message: object, *, is_last: bool) -> Any:
        # 이어 잴 것이 남았으면 프로세스와 통로를 그대로 둔다.
        keeps = False
        try:
            if message is not None:
                self._connection.send(message)
            try:
                kind, value = self._connection.recv()
            except EOFError:
                self._process.join()
                raise _ProcessFailure(
                    f"the confirmation process ended without a result, exit code {self._process.exitcode}"
                ) from None
            keeps = kind == "result" and not is_last
            if not keeps:
                self._process.join()
        except KeyboardInterrupt:
            self._process.terminate()
            raise
        finally:
            if not keeps:
                self._connection.close()
        if kind != "result":
            raise _ProcessFailure(value)
        return value

    def stop(self) -> None:
        """재지 않고 끝낸다."""
        if self._process.is_alive():
            self._process.terminate()
        self._process.join()
        self._connection.close()


def require_loader(load_data: object) -> None:
    """새 프로세스로 넘길 수 있는 함수인지 본다. 아니면 TypeError.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    if not callable(load_data):
        raise TypeError("load_data must be callable")
    try:
        pickle.dumps(load_data)
    except Exception as error:
        raise TypeError(f"load_data must be picklable: {error}") from error


def returns_file(ledger: ConfirmationLedger, candidate: str) -> Path:
    """후보의 확인 구간의 날마다의 수익 파일.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    return ledger.directory / "returns" / f"{candidate}.json"


def prepare_folder(ledger: ConfirmationLedger, candidate: str, *, create: bool) -> None:
    """장부의 폴더가 없거나 기록이 없으면 만들라고 밝혔을 때만 쓴다. 모르는 파일이나 이 후보의 수익 파일이 있으면 거절.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    directory = ledger.directory
    if directory.exists() and not directory.is_dir():
        raise ValueError(f"the confirmation folder {directory} is not a folder")
    if not create and (not directory.exists() or ledger.is_empty):
        state = "has no confirmation record" if directory.exists() else "does not exist"
        raise ValueError(f"the confirmation folder {directory} {state}; say that a new ledger is wanted to use it")
    directory.mkdir(parents=True, exist_ok=True)
    ledger.require_known_files()
    if returns_file(ledger, candidate).exists():
        raise ValueError(f"a returns file for {candidate} already exists without a ledger record")
    require_writable_returns(ledger)


def require_writable_returns(ledger: ConfirmationLedger) -> None:
    """수익 폴더를 만들고 실제로 파일을 써 본다. 쓸 수 없으면 적기 전에 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    require_writable_folder(ledger.directory / "returns")


def require_writable_folder(folder: Path) -> None:
    """날마다의 수익을 둘 폴더를 만들고 파일을 하나 써 본다. 쓸 수 없으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".", suffix=".tmp") as probe:
            probe.write(b"{}")
    except OSError as error:
        raise ValueError(f"the returns folder {folder} cannot be written: {error}") from error


def run_counted[V](
    ledger: ConfirmationLedger,
    session: Session,
    started: ConfirmationAttempt,
    judge: Callable[[Any], tuple[bool, Mapping[str, object], V]],
    *arguments: object,
) -> V:
    """장부에 적고, 재고, judge(잰 값)가 낸 (통과, 적을 값, 보일 값)을 장부에 적은 뒤 보일 값을 돌려준다.

    적은 뒤에는 실패하거나 죽어도 한 번으로 센다. 실패의 까닭은 장부에만 적고 ConfirmationRunError를 낸다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def finish(found: Any) -> tuple[ConfirmationAttempt, V]:
        passed, outcome, verdict = judge(found)
        # JSON으로 적을 수 없는 값(무한대 등)이면 여기서 실패로 적힌다.
        return dataclasses.replace(started, passed=passed, gates=outcome), verdict

    return run_recorded(
        ledger,
        session,
        started,
        finish,
        *arguments,
        check=lambda: require_writable_returns(ledger),
        name=f"confirmation of {started.candidate_id}",
    )


def run_recorded[V](
    ledger: Any,
    session: Session,
    started: Any,
    judge: Callable[[Any], tuple[Any, V]],
    *arguments: object,
    check: Callable[[], object],
    name: str,
) -> V:
    """check를 하고 ledger.begin(started)으로 적은 뒤에만 잰다. judge(잰 값)는 (끝난 기록, 보일 값)을 낸다.

    확인 장부와 홀드아웃 장부가 함께 쓴다. 적은 뒤에는 실패하거나 죽어도 한 번으로 센다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    try:
        # 준비하는 동안 바뀌었을 수 있어 적기 바로 앞에서 한 번 더 본다.
        check()
        # 돌리다 멈춰도 다시 확인하지 못하게 재기 전에 적는다.
        ledger.begin(started)
    except BaseException:
        session.stop()
        raise
    finished = None
    interrupted = False
    try:
        finished, verdict = judge(session.measure(*arguments))
    except KeyboardInterrupt:
        interrupted = True
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 실패로 적는다
        failure = failure_text(error)
    if interrupted:
        raise KeyboardInterrupt
    if finished is None:
        ledger.finish(dataclasses.replace(started, error=failure))
        raise ConfirmationRunError(f"{name} failed; see the ledger")
    ledger.finish(finished)
    return verdict


def describe_error(error: BaseException) -> str:
    """예외의 종류와 글. 글로 바꾸다 실패하면 종류만 낸다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    try:
        text = f"{type(error).__name__}: {error}"
    except BaseException:  # noqa: BLE001 - 글로 바꾸다 또 실패할 수 있다
        text = type(error).__name__
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def failure_text(error: BaseException) -> str:
    """재다 난 예외를 장부에 적을 글로 바꾼다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    return error.text if isinstance(error, _ProcessFailure) else describe_error(error)


class _ProcessFailure(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def _run_in_process(
    connection: Connection,
    load_data: Callable[[], object],
    prepare: Callable[..., object],
    measure: Callable[..., object],
    follow: Callable[[Any], object] | None,
    *arguments: object,
) -> None:
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        prepared = prepare(load_data(), *arguments)
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        connection.send(("refused", describe_error(error)))
        return
    connection.send(("ready", None))
    try:
        command, values = connection.recv()
    except EOFError:
        return
    if command != "go":
        return
    try:
        message: tuple[str, object] = ("result", measure(prepared, *values))
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        message = ("error", describe_error(error))
    connection.send(message)
    if follow is None or message[0] == "error":
        return
    try:
        message = ("result", follow(prepared))
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        message = ("error", describe_error(error))
    connection.send(message)


def _exit_with_parent() -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)
