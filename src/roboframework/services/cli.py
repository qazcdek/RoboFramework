"""서비스 실행기의 명령줄: `run <서비스>`, `book homework`, `healthcheck`, `status`, `split-secrets`,
`docker-cleanup`, `engine-api`, `gpu-check`, `agents`, `live-check`, `paper-check`.

@doc: knowledge/semantic/design/Deploy.md#6-명령줄
"""

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING

from roboframework.services.runner import (
    LOGGER_NAME,
    ServiceRole,
    ServiceSettings,
    is_heartbeat_fresh,
    run_service,
)

if TYPE_CHECKING:
    from roboframework.services.collection_settings import CollectionJob

EXIT_UNHEALTHY = 1
EXIT_BAD_SETTINGS = 2
EXIT_DATA_FOLDER_IN_USE = 3
EXIT_GPU_UNUSABLE = 1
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
    if args.command == "status":
        return _status(env)
    if args.command == "book":
        return _book(env, at=args.at, cancel=args.cancel)
    if args.command == "gpu-check":
        return _gpu_check(as_json=args.json)
    if args.command == "split-secrets":
        return _split_secrets(env, args.to, args.names)
    if args.command == "docker-cleanup":
        from roboframework.services.docker_cleanup import run_cli

        return run_cli(args.action, as_json=args.json, environ=env)
    if args.command == "engine-api":
        return _engine_api(args, env)
    if args.command == "agents":
        from roboframework.services.agent_schedule import run_cli as run_agents

        return run_agents(
            args.action, job=args.job, dry_run=args.dry_run, as_json=args.json, environ=env
        )
    if args.command == "live-check":
        from roboframework.services.live_check import run_cli as run_live_check

        return run_live_check(args.paper_env_file, args.live_env_file, env)
    if args.command == "paper-check":
        from roboframework.services.paper_check import run_cli as run_paper_check

        return run_paper_check(
            args.day, args.phase, args.trading_dir, market_days=args.market_days,
            approval_days=args.approval_days, wait_seconds=args.wait_seconds, as_json=args.json, environ=env,
        )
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
    book = commands.add_parser("book", help="book one homework round at a Korean time")
    book.add_argument("service", choices=["homework"])
    which = book.add_mutually_exclusive_group(required=True)
    which.add_argument("--at", help='Korean time "YYYY-MM-DD HH:MM"')
    which.add_argument("--cancel", metavar="NAME", help="remove the booking of that name")
    commands.add_parser("healthcheck", help="exit 0 if the heartbeat is fresh")
    commands.add_parser("status", help="show what the collection service has collected")
    split = commands.add_parser(
        "split-secrets", help="copy only the named keys of the secret store into another store file"
    )
    split.add_argument("--to", required=True, help="absolute path of the store file to write")
    split.add_argument("names", nargs="+", metavar="NAME")
    cleanup = commands.add_parser(
        "docker-cleanup", help="preview, run or schedule the cleanup of unused Docker images"
    )
    cleanup.add_argument(
        "action", choices=["preview", "run", "status", "enable", "disable", "apply"]
    )
    cleanup.add_argument("--json", action="store_true", help="write one JSON object")
    api = commands.add_parser(
        "engine-api", help="check or start the engine api with the trading container's folders"
    )
    api.add_argument("action", choices=["check", "run", "install", "update", "status", "uninstall", "unit"])
    api.add_argument("--env-file", help="env file to read (default: .env in this folder)")
    api.add_argument("--port", type=int, default=8731)
    api.add_argument("--show-passed", action="store_true", help="check: add the values and default places the api would get")
    api.add_argument("--dry-run", action="store_true", help="install: show the unit file and commands only")
    api.add_argument("--ref", default="HEAD", help="update: commit to build (default: HEAD)")
    api.add_argument("--recover", action="store_true", help="update: finish or undo an interrupted update")
    api.add_argument("--unit-file", help="unit: read the values from this unit file (used by install and update)")
    api.add_argument("--json", action="store_true", help="write one JSON object")
    agents = commands.add_parser(
        "agents", help="install, show, stop or remove the agent systemd user timers"
    )
    agents.add_argument(
        "action", choices=["install", "status", "stop", "uninstall", "run", "quiet", "ended", "check"]
    )
    agents.add_argument("job", nargs="?", help="agent job name for run and ended; check: retrain")
    agents.add_argument(
        "--dry-run", action="store_true", help="install: show the files and commands only"
    )
    agents.add_argument("--json", action="store_true", help="write one JSON object")
    live = commands.add_parser(
        "live-check", help="compare the paper and live settings; exit 0 ok, 1 problem, 3 unknown, 4 not ready"
    )
    live.add_argument("--paper-env-file", help="env file of the paper account (default: .env in this folder)")
    live.add_argument("--live-env-file", help="env file of the live account (default: this process's environment)")
    paper = commands.add_parser("paper-check", help="check stored paper order or settlement records without writes")
    paper.add_argument("--day", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    paper.add_argument("--phase", choices=["order", "close"], required=True)
    paper.add_argument("--trading-dir", type=Path, required=True)
    paper.add_argument("--market-days", type=Path, help="calendar used by the paper trading service")
    paper.add_argument("--approval-days", type=int, help="approval days used by the paper trading service")
    paper.add_argument("--wait-seconds", type=int, default=300, help="limit for repeated reads (default: 300, 0: once)")
    paper.add_argument("--json", action="store_true", help="write one JSON object")
    gpu = commands.add_parser(
        "gpu-check", help="exit 0 if PyTorch and XGBoost both compute on an NVIDIA GPU"
    )
    gpu.add_argument("--json", action="store_true", help="write one JSON object")
    return parser


def _engine_api(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    from pathlib import Path

    from roboframework.services.engine_api import run_cli

    if args.env_file:
        env_file: Path | None = Path(args.env_file).expanduser()
    else:
        default = Path.cwd() / ".env"
        env_file = default if default.exists() else None
    if args.action not in ("check", "run"):
        from roboframework.services.engine_service import run_cli as run_service_tool

        return run_service_tool(
            args.action, environ=environ, env_file=env_file, port=args.port, ref=args.ref, recover=args.recover,
            dry_run=args.dry_run, as_json=args.json, unit_file=Path(args.unit_file) if args.unit_file else None,
        )  # fmt: skip
    return run_cli(
        args.action, env_file=env_file, port=args.port, as_json=args.json, environ=environ, show_passed=args.show_passed
    )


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
    if role is ServiceRole.COLLECTION:
        return _run_collection(settings, environ, stop)
    if role is ServiceRole.HOMEWORK:
        return _run_homework(settings, environ, stop)
    if role is ServiceRole.TARGETS:
        return _run_targets(settings, environ, stop)
    if role is ServiceRole.TRADING:
        return _run_trading(settings, environ, stop)
    if role is ServiceRole.TELEGRAM:
        return _run_telegram(settings, environ, stop)
    if role is ServiceRole.REALTIME:
        return _run_realtime(settings, environ, stop)
    return run_service(role, settings, stop)


def _run_collection(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    # 다른 서비스와 healthcheck가 Parquet 라이브러리를 올리지 않도록 여기서 가져온다.
    from roboframework.services.collection import BreakPoint, CollectionLoop
    from roboframework.services.collection_jobs import build_jobs
    from roboframework.services.collection_settings import KEYLESS_NOTE, CollectionSettings
    from roboframework.services.collection_state import (
        CollectionState,
        DataFolderInUseError,
        DataFolderLock,
    )

    from roboframework.services.disk_watch import DiskWatch, disk_alert_from_env

    try:
        collection = CollectionSettings.from_env(environ)
        limit_gb, telegram_dir = disk_alert_from_env(environ)
        try:
            flows_datasets = _flows_datasets(environ)
        except ValueError as error:
            # 이 기능의 설정이 틀려도 시세 수집은 그대로 돈다. 이것만 끄고 알린다(8.8).
            flows_datasets = ()
            _tell_extra_setting(telegram_dir, "시세 밖 자료", str(error))
        try:
            with_financials = _daily_financials(environ, collection.jobs)
        except ValueError as error:
            # 분기 재무(8.10)도 같다. 이것만 끄고 알린다.
            with_financials = False
            _tell_extra_setting(telegram_dir, "분기 재무", str(error))
        with DataFolderLock(collection.data_dir):
            break_point = BreakPoint(stop)
            state = CollectionState(collection.data_dir)
            financials = None
            if with_financials:
                from roboframework.services.collection_jobs import build_daily_financials

                financials = build_daily_financials(collection, break_point, state, telegram_dir=telegram_dir)
                _logger.info("daily financials on")
            if not flows_datasets:
                jobs = build_jobs(collection, break_point, state)
                work: Callable[[], None] = CollectionLoop(jobs, state, break_point, financials=financials).run
            else:
                # 시세 밖 자료의 날마다 갱신(8.8)은 수집과 시세 객체 하나를 나눠 쓴다.
                from roboframework.services.collection_jobs import build_daily_flows, kis_source

                kis = kis_source(collection, break_point)
                jobs = build_jobs(collection, break_point, state, kis=kis)
                flows = build_daily_flows(collection, break_point, state, kis, flows_datasets,
                                          telegram_dir=telegram_dir)
                work = CollectionLoop(jobs, state, break_point, flows=flows, financials=financials).run
                _logger.info("daily flows on: %s", ", ".join(flows_datasets))
            watch = DiskWatch(collection.data_dir, telegram_dir, limit_gb=limit_gb)
            # 몇 시간 걸리는 수집 중에도 보도록 따로 돈다. 서비스가 끝나면 함께 끝난다.
            threading.Thread(target=watch.run, args=(stop,), name="disk-watch", daemon=True).start()
            if collection.keyless:
                _logger.warning("%s", KEYLESS_NOTE)
            _logger.info("data folder %s, collecting %s", collection.data_dir, ", ".join(jobs))
            return run_service(ServiceRole.COLLECTION, settings, stop, work=work)
    except ValueError as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    except DataFolderInUseError as error:
        _logger.error("%s", error)
        return EXIT_DATA_FOLDER_IN_USE


def _tell_extra_setting(telegram_dir: Path | None, label: str, problem: str) -> None:
    text = f"[수집] {label}의 설정이 틀려 그것만 껐다. 시세 수집은 그대로 돈다: {problem}"
    _logger.error("%s", text)
    if telegram_dir is None:
        return
    from roboframework.services.telegram_folder import TelegramFolder

    try:
        TelegramFolder(telegram_dir).post_text(text)
    except OSError as error:
        _logger.error("cannot leave the daily collection setting notice: %s", type(error).__name__)


def _flows_datasets(environ: Mapping[str, str]) -> tuple[str, ...]:
    """시세 밖 자료의 켜는 값(8.8). 비었으면 그 모듈을 가져오지 않는다."""
    if not environ.get("ROBOFRAMEWORK_DAILY_FLOWS", "").strip():
        return ()
    from roboframework.services.collection_flows import flows_from_env

    return flows_from_env(environ)


def _daily_financials(environ: Mapping[str, str], jobs: "Sequence[CollectionJob]") -> bool:
    """분기 재무의 켜는 값(8.10). 비었으면 그 모듈을 가져오지 않는다."""
    if not environ.get("ROBOFRAMEWORK_DAILY_FINANCIALS", "").strip():
        return False
    from roboframework.services.collection_financials import financials_from_env

    return financials_from_env(environ, jobs)


def _run_homework(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    # 실험 모듈은 숙제 서비스에서만 가져온다.
    from roboframework.services.homework import (
        ExperimentHomework,
        HomeworkInUseError,
        HomeworkLock,
        HomeworkLoop,
        HomeworkSettings,
    )

    try:
        homework = HomeworkSettings.from_env(environ)
        with HomeworkLock(homework.homework_dir):
            work = ExperimentHomework(homework, clock=_utc_now)
            loop = HomeworkLoop(work, stop, clock=_utc_now)
            _logger.info(
                "homework folder %s, data folder %s (read only)",
                homework.homework_dir,
                homework.data_dir,
            )
            return run_service(ServiceRole.HOMEWORK, settings, stop, work=loop.run)
    except (OSError, ValueError) as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    except HomeworkInUseError as error:
        _logger.error("%s", error)
        return EXIT_DATA_FOLDER_IN_USE


def _run_targets(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    from roboframework.services.commands import ModuleRunner
    from roboframework.services.targets import (
        FULL_HISTORY_ENV,
        NO_LAYER1,
        TargetsLoop,
        TargetsServiceSettings,
        made_with_another,
        pointed_text,
    )

    try:
        targets = TargetsServiceSettings.from_env(environ)
    except ValueError as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    loop = TargetsLoop(targets, ModuleRunner(environ, stop), stop, clock=_utc_now)
    _logger.info("targets folder %s", targets.targets_dir)
    if targets.account is not None:
        _logger.info("the targets are for the account %s", targets.account)
    if targets.live is not None:
        _logger.info("what the live account holds: the live pointer (%s)", targets.live.shown())
    elif targets.allocation is not None and targets.allocation.pointer is not None:
        pointed = pointed_text(targets.allocation.pointer)
        _logger.info("layer 1 and the policy: the policy pointer (%s)", pointed)
    elif targets.attempt is None:
        _logger.info("layer 1 attempt: the top of the ranking each day")
    elif targets.attempt == NO_LAYER1:
        _logger.info("layer 1 attempt: none (only cash; an allocation attempt is not used)")
    else:
        _logger.info("layer 1 attempt: %d (fixed)", targets.attempt)
    if targets.full_history is not None:
        _logger.info("layer 1 learns from every day since 2016 (%s)", FULL_HISTORY_ENV)
    already = made_with_another(targets, _utc_now())
    if already is not None:
        _logger.warning("%s", already)
    return run_service(ServiceRole.TARGETS, settings, stop, work=loop.run)


def _split_secrets(environ: Mapping[str, str], to: str, names: Sequence[str]) -> int:
    from pathlib import Path

    from roboframework.secrets import SecretError
    from roboframework.services.secret_split import split_secrets

    try:
        split_secrets(environ, Path(to), names)
    except (SecretError, ValueError, OSError) as error:
        # 메시지에는 이름과 경로만 있고 값은 없다.
        text = f"{error.strerror}: {error.filename}" if isinstance(error, OSError) else str(error)
        print(f"error: {text}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return 0


def _run_trading(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    from roboframework.services.commands import ModuleRunner
    from roboframework.services.halt_place import warn_if_outside
    from roboframework.services.telegram_folder import TelegramFolder
    from roboframework.services.trading import TradingLoop, TradingServiceSettings

    try:
        trading = TradingServiceSettings.from_env(environ)
    except ValueError as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    loop = TradingLoop(trading, ModuleRunner(environ, stop), stop, clock=_utc_now, environ=environ)
    warn_if_outside(environ, TelegramFolder(trading.telegram_dir))
    if trading.account is not None:
        _logger.info("the account is %s", trading.account)
    _logger.info(
        "account folder %s, approvals needed for %d trading days",
        trading.trading_dir,
        trading.approval_days,
    )
    return run_service(ServiceRole.TRADING, settings, stop, work=loop.run)


def _run_telegram(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    from roboframework.notify.telegram import TelegramBot, TelegramError
    from roboframework.services.commands import ModuleRunner
    from roboframework.services.halt_place import warn_if_outside
    from roboframework.services.halt_watch import HaltWatch
    from roboframework.services.telegram_folder import TelegramFolder
    from roboframework.services.telegram_service import (
        BotLoop,
        TelegramInUseError,
        TelegramLock,
        TelegramServiceSettings,
    )

    try:
        telegram_settings = TelegramServiceSettings.from_env(environ)
        folder = TelegramFolder(telegram_settings.telegram_dir)
        # 에이전트 창구(Deploy.md 14.7). 끈 때(처음 값)는 None이고 연결도 고리도 이 기능 전과 같다.
        agents = _agents_desk(telegram_settings.telegram_dir, environ, stop)
        extra: dict[str, object] = {}
        if agents is not None:
            from roboframework.services.telegram_agents_bot import BUTTON_PREFIXES, EXTRA_COMMANDS

            extra = {"button_prefixes": BUTTON_PREFIXES, "extra_commands": EXTRA_COMMANDS}
        # 다시 학습의 창구(Deploy.md 14.8). 켜는 값이 없으면 모듈을 가져오지 않고 앞과 같다.
        retrain = None
        if environ.get("ROBOFRAMEWORK_TELEGRAM_RETRAIN", "").strip():
            from roboframework.services.telegram_retrain import RetrainBotSettings, TroubleTeller

            try:
                retrain = RetrainBotSettings.from_env(environ)
            except ValueError as error:
                # 봇은 긴급 정지도 받으므로 이 창구의 설정이 틀려도 뜬다. 이것만 끄고 한 번 알린다(14.8.6).
                try:
                    TroubleTeller(folder, clock=_utc_now).tell(f"설정이 틀려 창구를 껐다: {error}")
                except OSError as failure:
                    _logger.error("cannot leave the retraining setting notice: %s", type(failure).__name__)
        has_live = any(environ.get(name, "").strip() for name in ("ROBOFRAMEWORK_LIVE_TELEGRAM_DIR", "ROBOFRAMEWORK_LIVE_HALT_DIR"))
        if retrain is not None or has_live:
            from roboframework.services.retrain_notices import PREFIX

            extra["button_prefixes"] = (*extra.get("button_prefixes", ()), PREFIX)  # type: ignore[misc]
        # 받기의 429에서도 잠들지 않는다(14.2). 보내기는 모두 기다리지 않는 보내기(quick)다.
        bot = TelegramBot.from_env(
            state_path=folder.state_file, environ=environ, lookup=_lookup(environ), max_rate_limit_retries=0, **extra
        )
        live = live_buttons = None
        if has_live:
            from roboframework.services.telegram_live import LiveDesk
            from roboframework.services.telegram_live_buttons import LiveButtons

            live = LiveDesk.from_env(environ, folder)
            assert live is not None
            # 실전의 단추 둘(Deploy.md 14.12). 요청 파일만 쓴다.
            live_buttons = LiveButtons(
                live, bot, retrain=None if retrain is None else retrain.root, clock=_utc_now, takes_all=retrain is None
            )
            _logger.info("the live folders (outbox, answers, halt file) are watched too")
        retrain_desk = None
        if retrain is not None:
            from roboframework.services.telegram_retrain import RetrainDesk

            retrain_desk = RetrainDesk(retrain, folder, bot, clock=_utc_now, has_live=live is not None)
            _logger.info("retraining desk is on (folder %s)", retrain.root)
        if retrain is not None or has_live:
            from roboframework.services.telegram_retrain import RetrainReceiver

            bot = RetrainReceiver(bot)  # type: ignore[assignment]
        with TelegramLock(folder):
            warn_if_outside(environ, folder)
            desk = None
            if telegram_settings.feedback:
                desk = _feedback_desk(bot, folder, environ)
                if desk is None:
                    return EXIT_BAD_SETTINGS
            risk_settings = environ.get("ROBOFRAMEWORK_RISK_SETTINGS", "").strip()
            halts = HaltWatch(folder, Path(risk_settings) if risk_settings else None, live, clock=_utc_now)
            loop = BotLoop(
                bot,
                folder,
                ModuleRunner(environ, stop),
                stop,
                clock=_utc_now,
                trading_dir=_trading_dir(environ),
                data_dir=_telegram_data_dir(environ),
                feedback=desk,
                agents=agents,  # type: ignore[arg-type]
                retrain=retrain_desk,
                account=environ.get("ROBOFRAMEWORK_ACCOUNT"),
                live=live,
                halts=halts,
                live_buttons=live_buttons,
            )
            if agents is not None:
                agents.start()  # type: ignore[attr-defined]
                _logger.info("agents desk (weekly summary, /agents, /card) is on")
            _logger.info("telegram folder %s", folder.folder)
            return run_service(ServiceRole.TELEGRAM, settings, stop, work=loop.run)
    except (ValueError, OSError, TelegramError) as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    except TelegramInUseError as error:
        _logger.error("%s", error)
        return EXIT_DATA_FOLDER_IN_USE


def _agents_desk(telegram_dir: Path, environ: Mapping[str, str], stop: threading.Event) -> object | None:
    """에이전트 창구(Deploy.md 14.7)를 만든다. 켜는 값이 없으면 그 모듈을 가져오지 않고 None이다."""
    if not environ.get("ROBOFRAMEWORK_TELEGRAM_AGENTS", "").strip():
        return None
    from roboframework.services.telegram_agents import AgentsDesk, ChildRunner, agents_dir

    if agents_dir(environ) is None:
        return None
    return AgentsDesk(telegram_dir, ChildRunner(environ), stop, clock=_utc_now)


def _feedback_desk(bot: object, folder: object, environ: Mapping[str, str]) -> object | None:
    """글 받기(Deploy.md 14.6)를 만들고 켤 때의 일을 한다. 켜지 않으면 None(그 까닭은 알리고 로그에 남겼다)."""
    import time

    from roboframework.services.telegram_feedback import FeedbackDesk, FeedbackStartRefused

    trading_dir = _trading_dir(environ)
    if trading_dir is None:
        _logger.error("feedback needs ROBOFRAMEWORK_TRADING_DIR")
        return None
    desk = FeedbackDesk(
        bot,  # type: ignore[arg-type]
        folder,  # type: ignore[arg-type]
        trading_dir,
        chat_id=bot.chat_id,  # type: ignore[attr-defined]
        clock=_utc_now,
        monotonic=time.monotonic,
    )
    try:
        desk.start()
    except FeedbackStartRefused as error:
        _logger.error("feedback did not start: %s", error)
        return None
    _logger.info("feedback (taking texts) is on")
    return desk


def _run_realtime(
    settings: ServiceSettings, environ: Mapping[str, str], stop: threading.Event
) -> int:
    from roboframework.services.realtime import (
        RealtimeInUseError,
        RealtimeLock,
        RealtimeLoop,
        RealtimeServiceSettings,
        check_keys,
    )

    try:
        realtime = RealtimeServiceSettings.from_env(environ)
        lookup = _lookup(environ)
        check_keys(realtime, lookup)
        with RealtimeLock(realtime.data_dir):
            loop = RealtimeLoop(
                realtime,
                _realtime_sessions(realtime.environments, lookup),
                _realtime_collector(realtime.data_dir),
                stop,
                clock=_utc_now,
                make_status=_realtime_status(realtime, lookup),
            )
            names = ", ".join(environment.value for environment in realtime.environments)
            _logger.info("data folder %s, realtime sessions %s", realtime.data_dir, names)
            return run_service(ServiceRole.REALTIME, settings, stop, work=loop.run)
    except (ValueError, OSError) as error:
        _logger.error("invalid settings: %s", error)
        return EXIT_BAD_SETTINGS
    except RealtimeInUseError as error:
        _logger.error("%s", error)
        return EXIT_DATA_FOLDER_IN_USE


def _realtime_sessions(environments: Sequence[object], lookup: Callable[[str], str]) -> Callable[[], object]:
    def make() -> object:
        from roboframework.collector.realtime import RealtimeSessions
        from roboframework.marketdata.kis_realtime import KisRealtimeClient

        def client(**options: object) -> object:
            return KisRealtimeClient.from_env(lookup=lookup, **options)  # type: ignore[arg-type]

        return RealtimeSessions(environments=environments, make_client=client)  # type: ignore[arg-type]

    return make


def _realtime_collector(data_dir: object) -> Callable[..., object]:
    def make(
        sessions: object, clock: Callable[[], datetime], sleep: Callable[[float], None], **watch: object
    ) -> object:
        from roboframework.collector.realtime import RealtimeQuoteCollector

        # watch는 장중 감시를 켠 날의 watcher=, on_alerts=다(Deploy.md 15.7).
        return RealtimeQuoteCollector(sessions=sessions, data_dir=data_dir, clock=clock, sleep=sleep, **watch)  # type: ignore[arg-type]

    return make


def _realtime_status(realtime: object, lookup: Callable[[str], str]) -> Callable[[], object | None]:
    """장중 확인의 거래정지·하한가 조회. 실전 세션을 열 때만 실전 키로 만들고, 수집의 토큰 파일을 함께 쓴다."""

    def make() -> object | None:
        from roboframework.marketdata.kis import KisEnvironment, KisMarketDataSource
        from roboframework.services.collection_state import service_folder
        from roboframework.services.intraday_alerts import STATUS_CALL_INTERVAL

        if KisEnvironment.LIVE not in realtime.environments:  # type: ignore[attr-defined]
            return None
        return KisMarketDataSource(
            app_key=lookup("KIS_APP_KEY"),
            app_secret=lookup("KIS_APP_SECRET"),
            token_path=service_folder(realtime.data_dir) / "kis_token.json",  # type: ignore[attr-defined]
            call_interval=STATUS_CALL_INTERVAL,
        )

    return make


def _lookup(environ: Mapping[str, str]) -> Callable[[str], str]:
    from roboframework.secrets import get_secret

    return lambda name: get_secret(name, environ=environ)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _status(environ: Mapping[str, str]) -> int:
    from roboframework.services.collection_settings import (
        data_dir_from_env,
        jobs_from_env,
        keyless_jobs,
    )
    from roboframework.services.collection_status import describe_status

    try:
        data_dir, jobs = data_dir_from_env(environ), jobs_from_env(environ)
    except ValueError as error:
        print(f"invalid settings: {error}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    now = datetime.now(UTC)
    text = describe_status(data_dir, jobs, now, keyless_jobs(environ))
    flows_problem: str | None = None
    try:
        flows_datasets = _flows_datasets(environ)
    except ValueError as error:
        flows_datasets, flows_problem = (), str(error)
    if flows_datasets or flows_problem is not None:
        from roboframework.services.collection_flows import flows_status_lines

        lines = flows_status_lines(data_dir, flows_datasets, enabled_jobs=jobs, now=now, problem=flows_problem)
        text = "\n".join([text, *lines])
    financials_problem: str | None = None
    try:
        absent = keyless_jobs(environ)
        with_financials = _daily_financials(environ, tuple(job for job in jobs if job not in absent))
    except ValueError as error:
        with_financials, financials_problem = False, str(error)
    if with_financials or financials_problem is not None:
        from roboframework.services.collection_financials import financials_status_lines

        lines = financials_status_lines(data_dir, enabled_jobs=jobs, now=now, problem=financials_problem)
        text = "\n".join([text, *lines])
    print(text)
    from roboframework.services.homework import (
        HomeworkSettings,
        describe_homework,
        is_homework_configured,
    )

    if is_homework_configured(environ):
        try:
            text = describe_homework(HomeworkSettings.from_env(environ), now)
        except ValueError as error:
            text = f"[숙제]\n  숙제 설정이 틀림: {error}"
        print()
        print(text)
    trading_dir = _trading_dir(environ)
    if trading_dir is not None:
        from roboframework.services.session_check import status_line

        print()
        print(f"[이력 올리기]\n  {status_line(trading_dir)}")
    return 0


def _trading_dir(environ: Mapping[str, str]) -> Path | None:
    """계좌 폴더. 없거나 폴더가 아니면 None(상태 보기에 회원 로그인 확인을 붙이지 않는다)."""
    raw = environ.get("ROBOFRAMEWORK_TRADING_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_absolute() and path.is_dir() else None


def _telegram_data_dir(environ: Mapping[str, str]) -> Path | None:
    """종목 마스터가 없으면 보유 조회에서 종목 코드를 보여준다."""
    from roboframework.services.collection_settings import data_dir_from_env

    try:
        return data_dir_from_env(environ)
    except (ValueError, OSError):
        return None


def _book(environ: Mapping[str, str], *, at: str | None, cancel: str | None) -> int:
    from roboframework.services.homework import (
        HomeworkBookings,
        homework_dir_from_env,
        parse_booking_time,
    )

    try:
        bookings = HomeworkBookings(homework_dir_from_env(environ))
        if cancel is not None:
            if not bookings.cancel(cancel):
                print(f"no booking named {cancel!r}", file=sys.stderr)
                return EXIT_BAD_SETTINGS
            print(cancel)
            return 0
        moment = parse_booking_time(at or "")
        from roboframework.experiments.homework import week_of

        booking, added = bookings.add(moment, week_of)
    except (OSError, ValueError) as error:
        print(f"invalid booking: {error}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    if not added:
        print(f"already booked at {at}", file=sys.stderr)
    print(booking.name)
    return 0


def _gpu_check(*, as_json: bool) -> int:
    # 학습 라이브러리는 이 명령에서만 가져온다.
    from roboframework.services.gpu_check import describe, run_checks

    results = run_checks()
    print(describe(results, as_json=as_json))
    return 0 if all(result.usable for result in results) else EXIT_GPU_UNUSABLE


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
