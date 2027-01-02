"""python -m roboframework.api: 토큰 파일을 만들고 127.0.0.1에서 엔진 API를 띄운다.

@doc: knowledge/semantic/design/EngineApi.md#4-켜기
"""

import argparse
import fcntl
import os
import secrets
import signal
import socket
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.api.settings import ApiSettings

DEFAULT_PORT = 8731
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_RUNNING = 3
EXIT_PORT_IN_USE = 4
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _serve(app: Any, host: str, port: int) -> None:
    import uvicorn

    # uvicorn은 멈춘 뒤 받은 신호를 다시 일으킨다. SIGTERM이 프로세스를 바로 끝내면
    # 토큰 파일을 지우지 못하므로, 다시 일으킨 SIGTERM을 정상 종료로 바꾼다.
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _exit_on_term)
    stop_workers = getattr(getattr(app, "state", None), "stop_workers", None)

    class _Server(uvicorn.Server):
        def handle_exit(self, sig: int, frame: Any) -> None:
            # 남은 요청을 기다리기 전에 모델 자료를 읽는 자식을 끝내 곧 꺼지게 한다.
            if callable(stop_workers):
                stop_workers()
            super().handle_exit(sig, frame)

    config = uvicorn.Config(
        app, host=host, port=port, log_level="warning", access_log=False, timeout_graceful_shutdown=5
    )
    server = _Server(config)
    try:
        server.run()
    except SystemExit as error:
        # uvicorn은 주소에 묶지 못하면 sys.exit(1)로 끝낸다(앞의 검사와 묶기 사이에 남이 잡은 때).
        if error.code not in (None, 0):
            raise _PortInUse(port) from None
        raise
    except KeyboardInterrupt:
        pass
    if not server.started:
        raise _PortInUse(port)


class _PortInUse(Exception):
    pass


def _port_free(host: str, port: int) -> bool:
    """그 주소와 포트에 지금 묶을 수 있는지 본다(uvicorn처럼 SO_REUSEADDR)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for family, kind, proto, _, address in infos:
        with socket.socket(family, kind, proto) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(address)
            except OSError:
                return False
    return True


def _exit_on_term(signum: int, frame: Any) -> None:
    raise SystemExit(EXIT_OK)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    serve: Callable[[Any, str, int], None] | None = None,
) -> int:
    """설정을 읽고 토큰 파일을 쓴 뒤 서버를 띄운다. 끝나면 자기 토큰 파일만 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.api")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--token-file")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.host not in _LOCAL_HOSTS:
            raise ValueError(f"--host must be one of {', '.join(sorted(_LOCAL_HOSTS))}")
        settings = ApiSettings.from_env(os.environ if environ is None else environ)
        token_file = Path(args.token_file).expanduser() if args.token_file else settings.default_token_file
        if not token_file.is_absolute():
            raise ValueError("--token-file must be an absolute path")
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    from roboframework.api.app import create_app

    # 같은 토큰 파일을 쓰는 API가 이미 떠 있으면(포트가 달라도) 그 토큰 파일을 건드리지 않고 멈춘다.
    token_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = open(token_file.with_name(token_file.name + ".lock"), "a+b")  # noqa: SIM115
    try:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"error: another engine api is running with the token file {token_file}", file=sys.stderr)
            return EXIT_RUNNING
        if not _port_free(args.host, args.port):
            print(f"error: {args.host}:{args.port} is already in use", file=sys.stderr)
            return EXIT_PORT_IN_USE
        token = secrets.token_urlsafe(32)
        write_token(token_file, token)
        try:
            print(f"engine api on http://{args.host}:{args.port} (token file {token_file})", flush=True)
            (serve or _serve)(create_app(settings, token=token), args.host, args.port)
        except _PortInUse:
            print(f"error: {args.host}:{args.port} is already in use", file=sys.stderr)
            return EXIT_PORT_IN_USE
        finally:
            _remove_own_token(token_file, token)
    finally:
        lock.close()
    return EXIT_OK


def _remove_own_token(path: Path, token: str) -> None:
    """토큰 파일이 아직 자기 토큰일 때만 지운다."""
    try:
        if path.read_text(encoding="utf-8").strip() == token:
            path.unlink()
    except OSError:
        pass


def write_token(path: Path, token: str) -> None:
    """토큰을 같은 폴더의 임시 파일에 권한 600으로 써서 이름을 바꾼다.

    @doc: knowledge/semantic/design/EngineApi.md#31-인증
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(token + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
