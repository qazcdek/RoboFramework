"""피드백 서비스의 명령줄. heartbeat와 healthcheck는 다른 서비스와 같은 파일과 환경 변수를 쓴다.

@doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
"""

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from roboframework.feedback.files import FeedbackPaths
from roboframework.feedback.service import FeedbackBusyError, FeedbackService
from roboframework.services.runner import ServiceSettings, is_heartbeat_fresh, write_heartbeat

# 종료 코드: 살아 있지 않음·할 일이 죽음, 설정이 틀림, 다른 서비스가 같은 폴더를 씀.
# @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
EXIT_UNHEALTHY = 1
# @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
EXIT_BAD_SETTINGS = 2
# @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
EXIT_IN_USE = 3

_logger = logging.getLogger("roboframework.feedback")


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stop: threading.Event | None = None,
    service: FeedbackService | None = None,
) -> int:
    """`run`은 피드백 서비스를 stop까지 돌리고, `healthcheck`는 heartbeat가 새로우면 0이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.feedback")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run the feedback service")
    commands.add_parser("healthcheck", help="exit 0 if the heartbeat is fresh")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    try:
        settings = ServiceSettings.from_env(env)
    except ValueError as error:
        print(f"invalid settings: {error}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    if args.command == "healthcheck":
        fresh = is_heartbeat_fresh(settings.heartbeat_file, settings.heartbeat_max_age, datetime.now(UTC))
        return 0 if fresh else EXIT_UNHEALTHY
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if service is None:
        try:
            service = FeedbackService(FeedbackPaths.from_env(env))
        except ValueError as error:
            _logger.error("invalid settings: %s", error)
            return EXIT_BAD_SETTINGS
    if stop is None:
        stop = threading.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: stop.set())
    return _run(service, settings, stop)


def _run(service: FeedbackService, settings: ServiceSettings, stop: threading.Event) -> int:
    failed: list[BaseException] = []

    def work() -> None:
        try:
            service.serve(stop)
        except BaseException as error:  # noqa: BLE001 - 종류만 남기고 서비스를 끝낸다
            failed.append(error)
        finally:
            stop.set()

    worker = threading.Thread(target=work, name="feedback-work")
    _logger.info("feedback service started: pid=%d", os.getpid())
    worker.start()
    # LLM을 부르는 동안에도 살아 있음을 알리게 heartbeat는 따로 쓴다.
    while True:
        try:
            write_heartbeat(settings.heartbeat_file, datetime.now(UTC))
        except OSError as error:
            _logger.error("feedback heartbeat failed, work goes on: %s", type(error).__name__)
        if stop.wait(settings.heartbeat_interval):
            break
    worker.join()
    if failed:
        if isinstance(failed[0], FeedbackBusyError):
            _logger.error("feedback folder is in use by another service")
            return EXIT_IN_USE
        _logger.error("feedback work failed: %s", type(failed[0]).__name__)
        return EXIT_UNHEALTHY
    _logger.info("feedback service stopped")
    return 0
