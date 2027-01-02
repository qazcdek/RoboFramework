"""주문 구성 요소 명령줄: adopt, transfer, run, status, sync, sign-in, sign-out, check-session, auto, bundle, live.

@doc: knowledge/semantic/design/EngineTrading.md#9-명령
"""

import argparse
import getpass
import json
import os
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.accounts import AccountError, AccountFailure, SupabaseAuth
from roboframework.allocation import CostModel, KisCostModel
from roboframework.broker import AccountMode, BrokerClient, BrokerError
from roboframework.market import Currency, Instrument
from roboframework.risk import RiskGate, RiskSettingsError
from roboframework.services.collection_settings import data_dir_from_env
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.trading.accounts import AccountPaths, foreign_folder, named_account
from roboframework.trading.auto_switch import AutoSwitchError, read_auto_switch, set_auto_switch
from roboframework.trading.fills import FillReport, WrongAccountError, record_fills
from roboframework.trading.history import PostgrestClient, SyncError, SyncSummary, sync_history
from roboframework.trading.live_guard import LiveGuard, LiveInputs, LivePermitError
from roboframework.trading.journal import JournalError, JournalLockedError, OrderJournal, other_account
from roboframework.trading import live_commands, terminal
from roboframework.trading.member import require_email, sign_in_member, sign_out_member
from roboframework.trading.session_keeper import (
    SessionCheck,
    SessionStatus,
    keep_session,
    password_stamp,
    stored_credentials,
)
from roboframework.trading.open_broker import open_broker
from roboframework.trading.owner import OwnerError, check_owner
from roboframework.trading.paper_holdings import paper_holdings_path, publish_paper_holdings
from roboframework.trading.prices import MarketView, StalePricesError, read_market
from roboframework.trading.results import (
    EXIT_OK,
    EXIT_STOPPED,
    EXIT_USAGE,
    exit_code_for,
    failure_note,
    result_record,
    write_result,
)
from roboframework.trading.runner import OrderRunner, RunResult, RunStatus, record_transfer
from roboframework.trading.adjust import AdjustError, file_sha256, load_adjust_file
from roboframework.trading.preview import preview_record, write_preview
from roboframework.trading.targets import TargetsError, load_target_file

_SEOUL = ZoneInfo("Asia/Seoul")
BrokerFactory = Callable[[AccountPaths, MarketView], BrokerClient]


class _UsageError(Exception):
    pass


class _LiveRefused(Exception):
    pass


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    broker_factory: BrokerFactory | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    password_prompt: Callable[[str], str] | None = None,
    live_inputs: LiveInputs | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#9-명령
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    now = clock or (lambda: datetime.now(UTC))
    try:
        if args.command == "run" and args.preview_out is not None and not args.dry_run:
            raise _UsageError("--preview-out needs --dry-run")
        if args.command == "run" and args.adjust_sha256 is not None and args.adjust is None:
            raise _UsageError("--adjust-sha256 needs --adjust")
        if args.command == "run" and args.adjust is not None and args.adjust_sha256 is None and not args.dry_run:
            raise _UsageError("--adjust needs --adjust-sha256 of the approved file unless --dry-run")
        if args.command == "live":
            return live_commands.run(args, env, now)
        if args.command == "blend-targets":
            return _blend_targets(args)
        paths = AccountPaths.from_env(env)
        named = named_account(env)
        account = named or AccountMode.PAPER
        if args.command == "paper-us-holdings":
            return _refresh_us_paper_holdings(paths, account, env, now, http=http, lookup=lookup)
        if args.command == "paper-holdings":
            if account is not AccountMode.PAPER:
                raise WrongAccountError("holdings export is only for the paper account")
            output = paper_holdings_path(env)
            if output is None or Path(args.output) != output:
                raise _UsageError("--output must be the configured paper_holdings.json path")
            if (foreign := foreign_folder(paths, account)) is not None:
                raise WrongAccountError(foreign)
            market = read_market(_data_dir(env), now().astimezone(_SEOUL).date())
            broker = open_broker(paths, market, env) if broker_factory is None else broker_factory(paths, market)
            try:
                publish_paper_holdings(output, broker, clock=now)
            except OSError as error:
                print(f"stopped: cannot publish paper holdings: {type(error).__name__}", file=sys.stderr)
                return EXIT_STOPPED
            return EXIT_OK
        if account is AccountMode.LIVE and args.command == "auto" and args.action == "on":
            return live_commands.turn_on(paths, args.reason, env, now)
        live = access = None
        if account is AccountMode.PAPER:
            if (args.command, getattr(args, "action", None)) == ("auto", "on"):
                _refuse_live_folder(paths)
        else:
            if args.command == "run" and (args.name is not None or args.adjust is not None):
                raise _UsageError("--name and --adjust cannot be used with a live account")
            if args.command in ("adopt", "run", "fills"):
                if live_inputs is None:
                    # 장부와 묶음은 실전에서만 올린다.
                    from roboframework.trading.live_access import LiveAccess

                    access = LiveAccess(paths, env, now, is_adopting=args.command == "adopt")
                live = LiveGuard.from_env(paths, live_inputs or access.inputs(), env)
                refusal = live.permit_refusal(now().astimezone(_SEOUL).date())
                if refusal is not None:
                    raise _LiveRefused(refusal)
        if args.command in ("adopt", "run", "fills", "transfer") and (foreign := foreign_folder(paths, account)) is not None:
            # 다른 계좌의 폴더다. 결과 파일도, 스스로 잠그는 파일도, 기록의 잠금도 만들지 않는다.
            preview = Path(args.preview_out) if args.command == "run" and args.preview_out is not None else None
            if preview is not None and not (preview.parent.resolve() / preview.name).is_relative_to(paths.folder.resolve()):
                preview.unlink(missing_ok=True)  # 남은 파일이 이번 것으로 읽히지 않게 한다. 남의 폴더 안이면 두고 상태로 알린다
            if args.command == "run" and (account is AccountMode.LIVE or not os.path.lexists(paths.account_file)):
                wrong = RunResult(status=RunStatus.WRONG_ACCOUNT, message=foreign, dry_run=args.dry_run)
                _print_result(wrong, exit_code_for(wrong), None)
            raise WrongAccountError(foreign)
        make_broker = broker_factory or (lambda paths, market: open_broker(paths, market, env, access))
        if args.command == "transfer" or (args.command == "auto" and args.action != "status"):
            is_turning_off = args.command == "auto" and args.action == "off"
            _require_own_journal(paths, account, is_turning_off=is_turning_off)
        if args.command == "transfer":
            record_transfer(OrderJournal(paths.folder), _amount(args.amount, "--amount"), at=now(), note=args.note)
            print(f"recorded transfer {args.amount}")
            return EXIT_OK
        if args.command == "status":
            return _status(paths, env, now(), named)
        if args.command == "auto":
            return _auto(paths, args, now(), account)
        if args.command == "fills":
            return _fills(paths, env, args, now, make_broker, account, live)
        if args.command == "compare":
            return _compare(paths, env, args, now)
        if args.command == "bundle":
            return _bundle(paths, env, args, now())
        if args.command == "paper-pilot":
            if account is not AccountMode.PAPER:
                raise WrongAccountError("paper-pilot is only for the paper account")
            return _paper_pilot(paths, env, args, now())
        if args.command in ("sync", "sign-in", "sign-out", "check-session"):
            return _account_command(args, paths, env, http=http, lookup=lookup, prompt=password_prompt, now=now)
        market = read_market(_data_dir(env), now().astimezone(_SEOUL).date())
        cost_model = KisCostModel.bankis()
        try:
            broker = make_broker(paths, market)
        except WrongAccountError as error:
            if args.command != "run":
                raise
            if args.preview_out is not None:
                Path(args.preview_out).unlink(missing_ok=True)  # 남은 파일이 이번 것으로 읽히지 않게 한다
            wrong = RunResult(status=RunStatus.WRONG_ACCOUNT, message=str(error), dry_run=args.dry_run)
            return _finish_run(_lock_wrong(wrong, live, now()), paths, market, at=now(), named=named)
        runner = OrderRunner(
            broker=broker,
            gate=RiskGate.from_env(env, account),
            journal=OrderJournal(paths.folder),
            cost_model=cost_model,
            clock=now,
            auto_switch=lambda: read_auto_switch(paths, account),
            account=account,
            live=live,
        )
        if args.command == "adopt":
            return _adopt(runner, paths, market, args, account, now())
        return _run(runner, paths, market, args, now, cost_model, named, live)
    except WrongAccountError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return EXIT_STOPPED
    except (_UsageError, TargetsError, AdjustError, RiskSettingsError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except _LiveRefused as error:
        print(f"stopped: {error}", file=sys.stderr)
        return EXIT_STOPPED
    except (StalePricesError, BrokerError, JournalError, JournalLockedError, LivePermitError) as error:
        print(f"stopped: {type(error).__name__.lstrip('_')}: {error}", file=sys.stderr)
        return EXIT_STOPPED


def _refresh_us_paper_holdings(
    paths: AccountPaths,
    account: AccountMode,
    environ: Mapping[str, str],
    clock: Callable[[], datetime],
    *,
    http: Callable[[HttpRequest], HttpResponse] | None,
    lookup: Callable[[str], str | None] | None,
) -> int:
    """미국 모의 보유만 조회하고 앱이 읽는 저장본을 바꾼다."""
    if account is not AccountMode.PAPER:
        raise WrongAccountError("US holdings refresh is only for the paper account")
    if paths.folder.is_symlink() or not paths.folder.is_dir():
        raise WrongAccountError("US holdings refresh needs an existing paper account directory")
    if (foreign := foreign_folder(paths, account)) is not None:
        raise WrongAccountError(foreign)

    from roboframework.broker.kis_us import KisUsHoldingsSnapshot, KisUsPaperHoldings
    from roboframework.secrets import get_secret
    from roboframework.trading.paper_holdings import publish_us_paper_holdings

    def read_snapshot() -> KisUsHoldingsSnapshot:
        token = paths.folder / "kis_us_holdings_token.json"
        try:
            info = token.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("invalid US paper holdings token file")
        return KisUsPaperHoldings.from_env(
            token_path=token,
            lookup=lookup if lookup is not None else lambda name: get_secret(name, environ=environ),
            http=http,
            clock=clock,
        ).read_snapshot()

    try:
        snapshot = publish_us_paper_holdings(paths.folder, read_snapshot)
    except (OSError, TypeError, ValueError) as error:
        print(f"stopped: US paper holdings refresh failed: {type(error).__name__}", file=sys.stderr)
        return EXIT_STOPPED
    print(f"US paper holdings: {len(snapshot.positions)} positions, read at {snapshot.finished_at.isoformat()}")
    return EXIT_OK


def _refuse_live_folder(paths: AccountPaths) -> None:
    """모의 명령이 실전 계좌의 폴더를 만나면 WrongAccountError다. account.json은 실전의 폴더에만 있다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    if os.path.lexists(paths.account_file):
        raise WrongAccountError(f"the folder has {paths.account_file.name}, so it is not of a {AccountMode.PAPER} account")


def _require_own_journal(paths: AccountPaths, account: AccountMode, *, is_turning_off: bool) -> None:
    """계좌 폴더에 쓰는 명령이 다른 계좌의 폴더에 쓰지 않게 한다. 끄기는 기록을 읽지 못해도 두 계좌 모두 듣는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    try:
        records = OrderJournal(paths.folder).records()
    except JournalError:
        if account is AccountMode.PAPER or is_turning_off:
            return
        raise
    wrong = other_account(records, account, allow_unknown=is_turning_off)
    if wrong is not None:
        raise WrongAccountError(wrong)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.trading")
    commands = parser.add_subparsers(dest="command", required=True)
    adopt = commands.add_parser("adopt", help="accept the broker account as the known account")
    adopt.add_argument("--baseline", help="baseline equity in won")
    adopt.add_argument("--note", default="")
    transfer = commands.add_parser("transfer", help="record a deposit (+) or withdrawal (-)")
    transfer.add_argument("--amount", required=True)
    transfer.add_argument("--note", default="")
    run = commands.add_parser("run", help="run one daily order round")
    run.add_argument("--targets", required=True)
    run.add_argument("--name", help="run name (default: daily; not for a live account)")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--preview-out", help="with --dry-run, write the order preview JSON here")
    run.add_argument("--adjust", help="order adjust file that only lowers buys (roboframework.order-adjust)")
    run.add_argument("--adjust-sha256", help="SHA-256 of the approved adjust file (needed with --adjust unless --dry-run)")
    commands.add_parser("status", help="show the journal state without calling the broker")
    fills = commands.add_parser("fills", help="add the broker's fills of a day to the journal")
    fills.add_argument("--date", help="exchange date YYYY-MM-DD (default: today in Seoul)")
    fills.add_argument(
        "--adjust-small-cash",
        action="store_true",
        help="after recording fills cleanly, auto-adjust small (<=5%) evening KRW cash diffs into the journal",
    )
    commands.add_parser("paper-us-holdings", help="refresh the paper account's US holdings snapshot")
    holdings = commands.add_parser("paper-holdings", help="publish the paper account's held stock symbols")
    holdings.add_argument("--output", required=True, help="the configured paper_holdings.json path")
    compare = commands.add_parser("compare", help="compare the journal's fills with the backtest fill model")
    period = compare.add_mutually_exclusive_group(required=True)
    period.add_argument("--date", help="exchange date YYYY-MM-DD: one row per order")
    period.add_argument("--month", help="month YYYY-MM: rows of every run day and the calibration summary")
    pilot = commands.add_parser("paper-pilot", help="plan or inspect a fixed-candidate paper pilot")
    pilot_actions = pilot.add_subparsers(dest="action", required=True)
    plan = pilot_actions.add_parser("plan", help="register a paper pilot before its first trading day")
    plan.add_argument("--start", required=True, type=date.fromisoformat)
    plan.add_argument("--tier", required=True, choices=("soft", "strict"))
    plan.add_argument("--experiment-id", required=True)
    plan.add_argument("--trial", required=True, type=int)
    plan.add_argument("--fingerprint", required=True)
    plan.add_argument("--benchmark", help="soft only, predeclared cumulative after-cost return (0.01 means 1%%)")
    plan.add_argument("--research-allocations", type=Path, help="soft only, absolute isolated allocation journal")
    pilot_status = pilot_actions.add_parser("status", help="recheck the pilot without accessing the broker")
    pilot_status.add_argument("pilot_id")
    pilot_admit = pilot_actions.add_parser("admit", help="admit a verified research preview to the paper-only pilot")
    pilot_admit.add_argument("pilot_id")
    pilot_admit.add_argument("--preview", required=True, type=Path)
    pilot_export = pilot_actions.add_parser("export-live-evidence", help="freeze the completed soft pilot evidence")
    pilot_export.add_argument("pilot_id")
    pilot_export.add_argument("--output", required=True, type=Path)
    pilot_admit.add_argument("--sha256", required=True, help="checksum from research-paper-targets")
    bundle = commands.add_parser("bundle", help="count the paper account's month of one bundle, settle it, or record the two marks")
    bundle.add_argument("action", choices=("status", "reviewed", "settle", "close"))
    bundle.add_argument("--month", help="month YYYY-MM (status: default this month in Seoul)")
    bundle.add_argument("--reason", help="close, settle --unknown, settle --never-qualified: why (up to 200 characters)")
    bundle.add_argument("--unknown", action="store_true", help="settle: the result will never be known (needs --reason)")
    bundle.add_argument(
        "--never-qualified", action="store_true", help="settle: the losing bundle was not qualified even then (needs --reason)"
    )
    sync = commands.add_parser("sync", help="upload the journal to the Supabase trading history")
    sync.add_argument("--alias", required=True)
    sign_in = commands.add_parser("sign-in", help="sign in to the member account (asks the password)")
    sign_in.add_argument("--email", required=True)
    commands.add_parser("sign-out", help="sign out of the member account")
    check = commands.add_parser("check-session", help="check the member session; renew or sign in again if needed")
    check.add_argument("--json", action="store_true", help='print {"status": ..., "detail": ...}')
    auto = commands.add_parser("auto", help="turn the daily auto trading on or off, or show it")
    auto.add_argument("action", choices=("on", "off", "status"))
    auto.add_argument("--reason", help="why (up to 200 characters)")
    blend = commands.add_parser("blend-targets", help="blend two daily-targets v1 files for a 1-3 month transition")
    blend.add_argument("--old", required=True, type=Path, help="current model daily-targets JSON")
    blend.add_argument("--new", required=True, type=Path, help="new model daily-targets JSON")
    blend.add_argument("--output", required=True, type=Path, help="destination blended daily-targets JSON")
    blend.add_argument("--start-day", required=True, help="transition start date YYYY-MM-DD")
    blend.add_argument("--until-day", required=True, help="transition end date YYYY-MM-DD (at most 93 days)")
    blend.add_argument("--new-share", default="0.5", help="share of the new model strictly between 0 and 1 (default: 0.5)")
    blend.add_argument("--account-value", help="optional account value in won for small-account rounding warning")
    live_commands.add_parser(commands)
    return parser


def _blend_targets(args: argparse.Namespace) -> int:
    """전환기 두 목표 파일(`daily-targets` v1)을 비율 합산해 원자적으로 저장한다."""
    import contextlib
    import hashlib
    import tempfile

    from roboframework.trading.transition_blend import (
        TransitionWindow,
        blend_target_documents,
        small_account_warning,
    )

    try:
        window = TransitionWindow(
            start_day=date.fromisoformat(args.start_day),
            until_day=date.fromisoformat(args.until_day),
            new_share=_amount(args.new_share, "--new-share"),
        )
        old_bytes = args.old.read_bytes()
        new_bytes = args.new.read_bytes()
        old_doc = json.loads(old_bytes.decode("utf-8"))
        new_doc = json.loads(new_bytes.decode("utf-8"))
        blended = blend_target_documents(
            old_doc,
            new_doc,
            window=window,
            old_sha256=hashlib.sha256(old_bytes).hexdigest(),
            new_sha256=hashlib.sha256(new_bytes).hexdigest(),
        )
        warning = (
            small_account_warning(_amount(args.account_value, "--account-value"))
            if args.account_value is not None
            else None
        )
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
        print(f"stopped: cannot blend targets: {error}", file=sys.stderr)
        return EXIT_STOPPED
    output: Path = args.output
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps(blended, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=output.parent, prefix=".blend-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, output)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    if warning is not None:
        print(f"warning: {warning}", file=sys.stderr)
    print(
        f"blended targets: day={blended['day']} stocks={len(blended['target']['weights'])} "
        f"cash={blended['target']['cash']} new_share={window.new_share} output={output}"
    )
    return EXIT_OK


def _auto(paths: AccountPaths, args: argparse.Namespace, now: datetime, account: AccountMode) -> int:
    if args.action == "status":
        if args.reason is not None:
            raise _UsageError("--reason is only for on and off")
        switch = read_auto_switch(paths, account)
    else:
        try:
            switch = set_auto_switch(
                paths, enabled=args.action == "on", by="command", reason=args.reason, at=now, account=account
            )
        except AutoSwitchError as error:
            print(f"stopped: {error.code}: {error}", file=sys.stderr)
            return EXIT_STOPPED
    print(f"auto trading: {'on' if switch.enabled else 'off'}")
    print(f"changed at: {'-' if switch.changed_at is None else switch.changed_at.isoformat()}")
    print(f"changed by: {switch.changed_by or '-'}")
    print(f"reason: {switch.reason or '-'}")
    if switch.problem is not None:
        print(f"problem: {switch.problem}")
    print("emergency halt is separate and was not changed")
    return EXIT_OK


def _bundle(paths: AccountPaths, env: Mapping[str, str], args: argparse.Namespace, now: datetime) -> int:
    """`bundle`: 묶음의 한 달을 다시 세어 JSON으로 내거나, 사람의 표시 둘(체결의 견줌을 봄, 묶음을 닫음)이나
    끝난 달의 굳힌 결과를 적는다.
    증권사를 부르지 않고 주문도, 실전 계좌를 켜는 일도 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar
    from roboframework.trading import bundle_month, bundle_sources

    today = now.astimezone(_SEOUL).date()
    if args.month is None and args.action != "status":
        raise _UsageError(f"bundle {args.action} needs --month")
    decides = args.unknown or args.never_qualified
    if decides and args.action != "settle":
        raise _UsageError("--unknown and --never-qualified are only for settle")
    if args.reason is not None and args.action != "close" and not decides:
        raise _UsageError("--reason is only for close, settle --unknown and settle --never-qualified")
    if decides and not (args.reason or "").strip():
        raise _UsageError("settle --unknown and settle --never-qualified need --reason")
    month = args.month or today.isoformat()[:7]
    holidays = env.get(HOLIDAYS_ENV, "").strip()
    if not holidays:
        raise _UsageError(f"{HOLIDAYS_ENV} is not set")
    sources = bundle_sources.month_sources(paths, MarketCalendar(Path(holidays)), env)
    try:
        if args.action == "reviewed":
            is_new = bundle_month.mark_fills_reviewed(sources, month, at=now)
            print(f"{'recorded' if is_new else 'already recorded'}: the fills of {month} were reviewed")
            return EXIT_OK
        if args.action == "settle":
            is_new = bundle_month.settle_month(
                sources, month, at=now, never_qualified=args.never_qualified, give_up=args.unknown, note=args.reason
            )
            settled = bundle_month.read_marks(paths).settled_month(month)
            outcome = "" if settled is None else f" as {settled.outcome.value}"
            print(f"{'settled' if is_new else 'already settled'}: {month}{outcome}")
            return EXIT_OK
        report = bundle_month.count_month(sources, month, today=today)
        if month > today.isoformat()[:7]:
            raise _UsageError(f"{month} has not started")
        if args.action == "status":
            print(json.dumps(report.to_document(), ensure_ascii=False))
            return EXIT_OK
        if report.bundle is None:
            raise bundle_month.BundleMonthError(f"no bundle is known in {month}")
        is_new = bundle_month.close_bundle(
            paths, report.bundle, reason="lost" if report.has_lost else "declined", note=args.reason, at=now
        )
    except bundle_month.BundleMonthError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return EXIT_STOPPED
    print(f"{'closed' if is_new else 'already closed'}: the bundle of {month}")
    return EXIT_OK


def _paper_pilot(paths: AccountPaths, env: Mapping[str, str], args: argparse.Namespace, now: datetime) -> int:
    """기록에 있는 모의 검증을 등록하거나, 실제 모의 증거를 다시 확인한다."""
    from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
    from roboframework.trading.paper_pilot import PilotPlan, Tier, evaluate_pilot, read_plan, register_plan

    holidays = env.get(HOLIDAYS_ENV, "").strip()
    if not holidays:
        raise _UsageError(f"{HOLIDAYS_ENV} is not set")
    calendar = MarketCalendar(Path(holidays))
    if args.action == "plan":
        plan = PilotPlan(
            start=args.start, registered_at=now, tier=Tier(args.tier), experiment_id=args.experiment_id,
            trial=args.trial, fingerprint=args.fingerprint,
            benchmark=None if args.benchmark is None else _amount(args.benchmark, "--benchmark"),
            research_allocations=args.research_allocations,
        )
        try:
            print(register_plan(paths, plan, calendar))
        except MarketCalendarError as error:
            raise _UsageError(str(error)) from None
        return EXIT_OK
    if args.action == "admit":
        from roboframework.trading.paper_import import admit

        try:
            print(admit(
                paths, args.pilot_id, args.preview, expected_sha256=args.sha256, calendar=calendar, now=now,
            ))
        except MarketCalendarError as error:
            raise _UsageError(str(error)) from None
        return EXIT_OK
    if args.action == "export-live-evidence":
        from roboframework.storage.files import StorageError
        from roboframework.trading.soft_live_evidence import export_soft_live_evidence

        try:
            evidence = export_soft_live_evidence(paths, args.pilot_id, calendar, args.output, now=now)
        except (MarketCalendarError, OSError, StorageError) as error:
            raise _UsageError(str(error)) from None
        print(evidence.id)
        return EXIT_OK
    plan = read_plan(paths, args.pilot_id)
    try:
        report, _ = evaluate_pilot(paths, plan, calendar, today=now.astimezone(_SEOUL).date())
    except MarketCalendarError as error:
        raise _UsageError(str(error)) from None
    print(json.dumps(report, ensure_ascii=False))
    return EXIT_OK if report["paper_requirements_met"] else EXIT_STOPPED


def _amount(text: str, name: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _UsageError(f"{name} must be a number, got {text!r}") from None
    if not value.is_finite():
        raise _UsageError(f"{name} must be finite")
    return value


def _data_dir(env: Mapping[str, str]) -> Path:
    try:
        return data_dir_from_env(env)
    except ValueError as error:
        raise _UsageError(str(error)) from None


def _adopt(
    runner: OrderRunner, paths: AccountPaths, market: MarketView, args: argparse.Namespace, account: AccountMode, now: datetime
) -> int:
    baseline = None if args.baseline is None else _amount(args.baseline, "--baseline")
    confirm = _confirm_sale if account is AccountMode.LIVE else None
    is_first = account is AccountMode.LIVE and _is_first_live(paths)
    if is_first and not _turn_off_left_switch(paths, now):
        return EXIT_STOPPED
    try:
        snapshot = runner.adopt(prices=market.prices, baseline_equity=baseline, note=args.note, confirm=confirm)
    except ValueError as error:
        print(f"stopped: adopt refused: {error}", file=sys.stderr)
        return EXIT_STOPPED
    # 받아들이는 사이에 켜졌을 수 있다. 이제 account.json이 있어 다른 길로는 켜지지 않는다.
    is_off = not is_first or _turn_off_left_switch(paths, now)
    cash = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), Decimal(0))
    view = OrderJournal(paths.folder).view()
    print(f"adopted: {len(snapshot.positions)} holdings, KRW cash {cash}")
    print(f"baseline equity: {view.baseline_equity}")
    return EXIT_OK if is_off else EXIT_STOPPED


def _is_first_live(paths: AccountPaths) -> bool:
    """실전의 첫 받아들이기인지. 받아들인 줄이 있거나 다른 계좌의 폴더면 아니다(그때의 거절은 회차 쪽이 한다)."""
    return not any(record["type"] == "adopted" for record in OrderJournal(paths.folder).records())


def _turn_off_left_switch(paths: AccountPaths, now: datetime) -> bool:
    """앞서 남은 스위치 파일이 켜져 있거나 읽을 수 없으면 끄고 말한다. 끄지 못하면 거짓이다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    left = read_auto_switch(paths, AccountMode.LIVE)
    if not left.enabled and left.problem is None:
        return True
    was = "켜져 있던" if left.enabled else "읽을 수 없던"
    try:
        set_auto_switch(paths, enabled=False, by="command", reason=f"첫 adopt가 앞서 남은({was}) 스위치를 껐다", at=now, account=AccountMode.LIVE)
    except AutoSwitchError as error:
        print(f"stopped: 앞서 남은 자동 투자 스위치를 끄지 못했다: {error}", file=sys.stderr)
        return False
    print(f"앞서 이 폴더에 남아 {was} 자동 투자 스위치를 껐다. 켜려면 auto on을 다시 친다.")
    return True


def _confirm_sale(instrument: Instrument, held: Decimal, recorded: Decimal) -> bool:
    """기록보다 많은 종목 하나를 엔진이 팔아도 되는지 사람에게 묻는다. 터미널이 아니면 거짓이다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    print(f"{instrument.symbol}: 계좌에 {held}주, 기록에 {recorded}주가 있다. 받아들이면 다음 회차에 엔진이 이것을 팔 수 있다.")
    print("팔고 싶지 않으면 받아들이기 앞에 다른 계좌로 옮긴다. 분할이나 권리로 늘어난 수량도 여기에 보인다.")
    return terminal.ask("그래도 되면 '팔아도 됨'이라고 친다: ") == "팔아도 됨"


def _run(
    runner: OrderRunner,
    paths: AccountPaths,
    market: MarketView,
    args: argparse.Namespace,
    now: Callable[[], datetime],
    cost_model: CostModel,
    named: AccountMode | None,
    live: LiveGuard | None,
) -> int:
    day = now().astimezone(_SEOUL).date()
    target = load_target_file(Path(args.targets), market, day=day)
    adjust = None
    if args.adjust is not None:
        # 조정 파일은 그날의 것이고 이 목표 파일로 만든 미리 보기에서 나온 것이어야 한다.
        adjust = load_adjust_file(
            Path(args.adjust),
            day=day,
            targets_sha256=file_sha256(Path(args.targets)),
            expected_sha256=args.adjust_sha256,
        )
    preview = None if args.preview_out is None else Path(args.preview_out)
    if preview is not None:
        # 남은 파일이 이번 시험 회차의 것으로 읽히지 않게 먼저 지운다.
        preview.unlink(missing_ok=True)
    account = named or AccountMode.PAPER
    wrong = None
    if not target.is_for(account):
        owner = "no account" if target.account is None else f"the account {target.account.value}"
        wrong = f"the targets name {owner}, not {account.value}"
    elif live is not None:
        wrong = live.wrong_targets(Path(args.targets), target.sha256, day)
    if wrong is None:
        result = runner.run_once(
            target=target.target,
            prices=market.prices,
            run_name="daily" if args.name is None else args.name,
            dry_run=args.dry_run,
            adjust=adjust,
            targets_sha256=target.sha256,
            holdings_review=target.holdings_review,
        )
    else:
        # 증권사를 부르지 않고 주문 기록에도 남기지 않는다. 바른 목표가 오면 그날 다시 돌 수 있다.
        result = RunResult(status=RunStatus.WRONG_ACCOUNT, message=wrong, dry_run=args.dry_run)
        if not target.is_for(account):
            # 묶음이 장부와 다른 것은 잠그지 않는다. 회차마다 다시 보고, 장부를 바꾼 날에는 보통 있는 일이다.
            result = _lock_wrong(result, live, now())
    if preview is not None:
        record = preview_record(
            result,
            target=target,
            day=day,
            price_day=market.last_day,
            prices=market.prices,
            cost_model=cost_model,
        )
        if record is not None:
            try:
                write_preview(preview, record)
            except OSError as error:
                _print_result(result, EXIT_STOPPED, market, named)
                print(f"error: cannot write preview {preview}: {type(error).__name__}", file=sys.stderr)
                return EXIT_STOPPED
    return _finish_run(result, paths, market, at=now(), named=named)


def _lock_wrong(result: RunResult, live: LiveGuard | None, at: datetime) -> RunResult:
    """실전의 진짜 회차가 부르기 앞에 틀린 계좌를 만났으면 스스로 잠근다."""
    if live is None or result.dry_run:
        return result
    reason = f"{result.status.value}: {result.message}"
    try:
        live.stop.lock_waiting(f"{at.astimezone(_SEOUL).date()}-daily", result.status.value, result.message, at)
        if live.stop.refusal() is None:
            return result  # account.json이 없는 폴더라 잠그지 않았다. 잠겼다고 하지 않는다
    except LivePermitError as error:
        reason = f"{reason} (NOT locked: {error})"
    return replace(result, stopped=reason)


def _finish_run(result: RunResult, paths: AccountPaths, market: MarketView, *, at: datetime, named: AccountMode | None) -> int:
    """결과 파일을 쓰고(시험 회차는 빼고) 보인 뒤 종료 코드를 돌려준다."""
    code = exit_code_for(result)
    if not result.dry_run:
        write_result(paths, result_record(result, at=at, exit_code=code, account=named))
    _print_result(result, code, market, named)
    return code


def _print_result(result: RunResult, code: int, market: MarketView | None, named: AccountMode | None = None) -> None:
    label = " (dry run)" if result.dry_run else ""
    print(f"run {result.run_id}: {result.status.value}{label}, exit code {code}")
    if (unpaid := getattr(result, "unpaid", 0)) > 0:
        print(f"unpaid: {unpaid}")
    if market is not None:
        print(f"prices from {market.last_day}")
    if result.message:
        print(f"message: {result.message}")
    if named is AccountMode.LIVE and (note := failure_note(result)) is not None:
        print(f"explain: {note}")
    if result.cash is not None and result.cash.text is not None:
        print(f"cash: {result.cash.text}")
    if result.stopped is not None:
        print(f"live trading is locked: {result.stopped}. Look into it, then run live clear")
    for issue in result.issues:
        symbol = "-" if issue.instrument is None else issue.instrument.symbol
        print(f"issue {issue.kind.value} {symbol}: {issue.detail}")
    for decision in result.decisions:
        request = decision.request
        verdict = "approved" if decision.approved else "rejected " + ",".join(
            r.reason.value for r in decision.rejections
        )
        print(f"order {request.client_order_id} {request.side.value} {request.instrument.symbol} {request.quantity}: {verdict}")
        for rejection in decision.rejections:
            print(f"  {rejection.detail}")
    for order in result.orders:
        print(f"placed {order.request.client_order_id} as {order.order_id}: {order.status.value}")
    if result.adjusted is not None:
        for change in result.adjusted.changes:
            print(f"adjusted buy {change.symbol}: {change.before} -> {change.after}")


def _status(paths: AccountPaths, env: Mapping[str, str], now: datetime, named: AccountMode | None) -> int:
    view = OrderJournal(paths.folder).view()
    today = now.astimezone(_SEOUL).date()
    account = named or AccountMode.PAPER
    value, count = view.ordered_today(today)
    try:
        gate = RiskGate.from_env(env, account)
        halted = {True: "yes", False: "no", None: "unknown"}[gate.halt_state()]
        if account is AccountMode.LIVE and (unseen := gate.live_halt().detail) is not None:
            halted = f"unknown ({unseen})"
    except RiskSettingsError:
        halted = "unknown"
    last_status = None if view.last_run is None else view.runs.get(view.last_run)
    print(f"account folder: {paths.folder}")
    if named is not None:
        print(f"account: {named.value}")
    print(f"adopted: {'yes' if view.adopted else 'no'}")
    print(f"baseline equity: {view.baseline_equity}")
    print(f"day start equity ({today}): {view.day_start_equity(today)}")
    print(f"ordered today: {value} in {count} orders")
    print(f"last run: {view.last_run} {last_status or 'unfinished' if view.last_run else ''}".rstrip())
    if view.last_error:
        print(f"last error: {view.last_error}")
    if view.unfinished:
        print(f"unfinished runs: {', '.join(view.unfinished)}")
    print(f"emergency halt: {halted}")
    if account is AccountMode.LIVE:
        from roboframework.trading.live_stop import LiveStop

        print(f"live stop: {LiveStop(paths).refusal() or 'no'}")
    switch = read_auto_switch(paths, account)
    print(f"auto trading: {'on' if switch.enabled else 'off'}" + (f" ({switch.problem})" if switch.problem else ""))
    return EXIT_OK


def _account_command(
    args: argparse.Namespace,
    paths: AccountPaths,
    env: Mapping[str, str],
    *,
    http: Callable[[HttpRequest], HttpResponse] | None,
    lookup: Callable[[str], str | None] | None,
    prompt: Callable[[str], str] | None,
    now: Callable[[], datetime],
) -> int:
    seen: dict[str, str | None] = {}

    def capture(name: str) -> str | None:
        if lookup is None:
            from roboframework.secrets import get_secret

            seen[name] = get_secret(name)
        else:
            seen[name] = lookup(name)
        return seen[name]

    try:
        target = paths.session_file(env)

        def make_auth(session_path: Path) -> SupabaseAuth:
            return SupabaseAuth.from_env(session_path=session_path, lookup=capture, environ=env, http=http)

        if args.command in ("check-session", "sync"):

            def secret(name: str) -> str | None:
                if lookup is not None:
                    return lookup(name)
                from roboframework.secrets import get_secret

                return get_secret(name, environ=env)

            check = keep_session(
                paths,
                make_auth,
                target,
                credentials=lambda: stored_credentials(secret),
                password_stamp=lambda: password_stamp(env),
                at=now(),
                ask_server=args.command == "check-session",
            )
            if args.command == "check-session":
                return _print_session(check, as_json=args.json)
            if check.status is SessionStatus.NOT_CONFIGURED:
                print(f"error: {check.detail}", file=sys.stderr)
                return EXIT_USAGE
            if not check.status.usable:
                print(f"stopped: {check.status.value}: {check.detail}", file=sys.stderr)
                return EXIT_STOPPED
            if check.status is not SessionStatus.OK:
                print(f"session: {check.status.value}")
        auth = make_auth(target)
        if args.command == "sign-in":
            try:
                require_email(args.email)
            except ValueError as error:
                print(f"error: {error}", file=sys.stderr)
                return EXIT_USAGE
            password = (prompt or getpass.getpass)("password: ")
            signed = sign_in_member(paths, make_auth, target, args.email, password, at=now())
            print("signed in")
            if signed.owner_newly_bound:
                print("this member now owns the account folder")
            return EXIT_OK
        if args.command == "sign-out":
            # 세션을 지우기 전에 그 회원을 주인으로 정한다. 정하지 못하면 OwnerError로 로그아웃하지 않는다.
            sign_out_member(paths, auth, target, at=now())
            print("signed out")
            return EXIT_OK
        member = auth.session_user()
        if member is not None:
            check_owner(paths, member.id, at=now())
        client = PostgrestClient(
            url=env["SUPABASE_URL"].strip(),
            publishable_key=str(seen["SUPABASE_PUBLISHABLE_KEY"]).strip(),
            access_token=auth.access_token,
            http=http,
        )
        summary = sync_history(paths, alias=args.alias, client=client)
    except AccountError as error:
        if error.kind is AccountFailure.CONFIG:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_USAGE
        hint = (
            " (run sign-in first)"
            if error.kind in (AccountFailure.NOT_SIGNED_IN, AccountFailure.SESSION_EXPIRED)
            else ""
        )
        print(f"stopped: {error.kind.value}: {error}{hint}", file=sys.stderr)
        return EXIT_STOPPED
    except SyncError as error:
        print(f"stopped: {error} (run sync again to continue)", file=sys.stderr)
        return EXIT_STOPPED
    except OwnerError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return EXIT_STOPPED
    return _print_summary(summary)


def _print_session(check: SessionCheck, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": check.status.value, "detail": check.detail}))
    else:
        print(f"{check.status.value}: {check.detail}")
    return EXIT_OK if check.status.usable else EXIT_STOPPED


def _print_summary(summary: SyncSummary) -> int:
    for table, count in summary.added.items():
        print(f"{table}: added {count}, already there {summary.existing.get(table, 0)}")
    for day in summary.unvalued:
        print(f"no valuation for {day} (no account check after the run, or a held price is missing)")
    for client_order_id in summary.fills_waiting:
        print(f"fills of {client_order_id} wait until the order is uploaded")
    for warning in summary.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for run_id, reason in summary.skipped:
        print(f"skipped run {run_id}: {reason}", file=sys.stderr)
    return EXIT_STOPPED if summary.skipped else EXIT_OK


def _fills(
    paths: AccountPaths,
    env: Mapping[str, str],
    args: argparse.Namespace,
    now: Callable[[], datetime],
    broker_factory: BrokerFactory,
    account: AccountMode,
    live: LiveGuard | None,
) -> int:
    today = now().astimezone(_SEOUL).date()
    try:
        day = today if args.date is None else date.fromisoformat(args.date)
    except ValueError:
        raise _UsageError(f"--date must be YYYY-MM-DD, got {args.date!r}") from None
    try:
        market = read_market(_data_dir(env), today)
    except (_UsageError, StalePricesError):
        # 체결은 우리 주문의 종목으로 적으므로 최근가가 없어도 된다.
        market = MarketView(last_day=today)
    try:
        broker = broker_factory(paths, market)
    except WrongAccountError as error:
        if live is not None:
            live.stop.lock_waiting(f"fills-{day}", "fills", str(error), now())
        raise
    # 장 마감 뒤 모의 검증일에는 증권사의 전체 주문과 체결을 대조한다.
    pilot = _paper_close(paths, env, day, now()) if account is AccountMode.PAPER else None
    journal = OrderJournal(paths.folder)
    report = record_fills(
        journal,
        broker,
        day=day,
        cost_model=KisCostModel.bankis(),
        at=now(),
        account=account,
        stop=None if live is None else live.stop,
        paper_pilot=pilot is not None,
    )
    code = _print_fills(report, day)
    if pilot is not None and report.issues:
        from roboframework.trading.paper_pilot import record_order_incident

        with journal.lock():
            record_order_incident(paths, day, {issue.kind for issue in report.issues}, at=now())
    if code == EXIT_OK and (getattr(args, "adjust_small_cash", False) or pilot is not None):
        from roboframework.trading.cash_check import reconcile_small_cash_diff

        snapshot = broker.snapshot()
        if getattr(args, "adjust_small_cash", False):
            _, notice = reconcile_small_cash_diff(journal, snapshot, at=now(), account=account)
            if notice is not None:
                print(notice)
        if pilot is not None:
            from roboframework.trading.paper_pilot import record_close

            calendar, needs_nav = pilot
            try:
                with journal.lock():
                    record_close(paths, day, calendar, snapshot, journal.records(),
                                 data=_data_dir(env) if needs_nav else None)
            except (OSError, ValueError, LivePermitError) as error:
                print(f"stopped: paper pilot reconciliation: {type(error).__name__}: {error}", file=sys.stderr)
                return EXIT_STOPPED
    return code


def _paper_close(paths: AccountPaths, env: Mapping[str, str], day: date, at: datetime):
    """검증의 정산 증거를 모을 날이면 그날의 달력과 성과 측정 여부를 준다."""
    if day != at.astimezone(_SEOUL).date() or not (paths.folder / "paper-pilots").is_dir():
        return None
    from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
    from roboframework.services.trading import AFTER_CLOSE_DELAY
    from roboframework.trading.paper_pilot import Tier, tracked

    holidays = env.get(HOLIDAYS_ENV, "").strip()
    if not holidays:
        raise _UsageError(f"{HOLIDAYS_ENV} is not set for a paper pilot")
    calendar = MarketCalendar(Path(holidays))
    try:
        tiers = tracked(paths, day, calendar)
        if not tiers:
            return None
        opening = datetime.combine(day, calendar.open_time(day), tzinfo=_SEOUL)
    except MarketCalendarError as error:
        raise _UsageError(str(error)) from None
    return (calendar, Tier.SOFT in tiers) if at >= opening + AFTER_CLOSE_DELAY else None



def _compare(
    paths: AccountPaths,
    env: Mapping[str, str],
    args: argparse.Namespace,
    now: Callable[[], datetime],
) -> int:
    """`compare`: 주문 기록과 저장된 일봉만 읽어 견줌 줄(하루)이나 한 달의 보정 판단을 JSON으로 출력한다.
    증권사와 계좌를 부르지 않고 기록을 잠그지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    from roboframework.storage.daily_bars import DailyBarError
    from roboframework.storage.files import StorageError

    records = OrderJournal(paths.folder).records()
    try:
        return _compare_records(records, env, args)
    except _UsageError:
        raise
    except (DailyBarError, StorageError) as error:
        # 저장된 일봉을 읽지 못한 것은 일지의 탓이 아니다. 멈춤(1)이지만 망가진 기록으로 적지 않는다.
        print(f"stopped: {type(error).__name__}: stored daily bars cannot be read", file=sys.stderr)
        return EXIT_STOPPED
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        # 줄의 모양이 틀린 기록은 입력 오류(2)가 아니라 망가진 기록(1)이다.
        raise JournalError(f"journal line has an unexpected shape: {type(error).__name__}") from None


def _compare_records(records: list[dict], env: Mapping[str, str], args: argparse.Namespace) -> int:
    """`compare`의 몸통: 날이나 달을 읽어 comparison_document를 출력한다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    from roboframework.trading.compare import CompareDateError, comparison_document, run_days

    if args.date is not None:
        try:
            day = date.fromisoformat(args.date)
        except ValueError:
            raise _UsageError(f"--date must be YYYY-MM-DD, got {args.date!r}") from None
        run_days(records)  # 회차 날짜가 깨진 기록은 날을 주어도 1로 멈춘다(일봉의 자리를 묻기 전에).
        try:
            document = comparison_document(records, _data_dir(env), day=day)
        except CompareDateError as error:
            raise _UsageError(f"--date: {error}") from None
    else:
        try:
            first = date.fromisoformat(f"{args.month}-01")
        except ValueError:
            raise _UsageError(f"--month must be YYYY-MM, got {args.month!r}") from None
        if not any(item.year == first.year and item.month == first.month for item in run_days(records)):
            # 회차가 없는 달은 일봉의 자리를 묻지 않는다(지금까지와 같음).
            print(json.dumps({"month": args.month, "days": [], "summary": None, "missing": "no_run"}))
            return EXIT_OK
        try:
            document = comparison_document(records, _data_dir(env), month=(first.year, first.month))
        except CompareDateError as error:
            raise _UsageError(f"--month: {error}") from None
        document["month"] = args.month
    print(json.dumps(document, ensure_ascii=False))
    return EXIT_OK


def _print_fills(report: FillReport, day: date) -> int:
    for line in report.written:
        if line["fee"] is None and line["tax"] is None:
            cost = f"estimated cost {line['estimated_cost']}"
        else:
            cost = f"fee {line['fee']} tax {line['tax']} (estimated {line['estimated_cost']})"
        print(
            f"fill {line['client_order_id']} ({line['order_id']}) {line['side']} {line['instrument']['symbol']}: "
            f"+{line['added_quantity']} to {line['filled_quantity']} at {line['average_price']}, {cost}"
        )
    print(f"fills of {day}: {len(report.written)} written, {report.unchanged} unchanged, {len(report.issues)} issues")
    for issue in report.issues:
        print(f"issue {issue.kind} {issue.order_id} {issue.symbol}: {issue.detail}", file=sys.stderr)
    return EXIT_STOPPED if report.issues else EXIT_OK
