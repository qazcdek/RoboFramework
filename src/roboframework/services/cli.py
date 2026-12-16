"""서비스 실행기의 명령줄: `run <서비스>`와 `healthcheck`.

@doc: knowledge/semantic/design/Deploy.md#6-명령줄
"""

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import FrameType

from roboframework.services.runner import (
    LOGGER_NAME,
    ServiceRole,
    ServiceSettings,
    is_heartbeat_fresh,
    run_service,
)

EXIT_UNHEALTHY = 1
EXIT_BAD_SETTINGS = 2
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

_logger = logging.getLogger(LOGGER_NAME)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stop: threading.Event | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    if args.command == "run":
        return _run(ServiceRole(args.role), env, stop)
    return _healthcheck(env)


def install_stop_handlers(stop: threading.Event) -> None:
    """SIGTERM과 SIGINT를 받으면 `stop`을 설정하는 처리기를 단다. 주 스레드에서만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """

    def _handle(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.services")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one service until SIGTERM or SIGINT")
    run.add_argument("role", choices=[role.value for role in ServiceRole])
    commands.add_parser("healthcheck", help="exit 0 if the heartbeat is fresh")
    return parser


def _run(role: ServiceRole, environ: Mapping[str, str], stop: threading.Event | None) -> int:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)
    try:
        settings = ServiceSettings.from_env(environ)
    except ValueError as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    if stop is None:
        stop = threading.Event()
        install_stop_handlers(stop)
    return run_service(role, settings, stop)


def _healthcheck(environ: Mapping[str, str]) -> int:
    try:
        settings = ServiceSettings.from_env(environ)
    except ValueError as error:
        print(f"invalid settings: {error}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    fresh = is_heartbeat_fresh(
        settings.heartbeat_file, settings.heartbeat_max_age, datetime.now(UTC)
    )
    return 0 if fresh else EXIT_UNHEALTHY
