"""주문 구성 요소 명령줄: adopt, transfer, run, status.

@doc: knowledge/semantic/design/EngineTrading.md#9-명령
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.allocation import KisCostModel
from roboframework.broker import BrokerClient, BrokerError
from roboframework.market import Currency
from roboframework.risk import RiskGate, RiskSettingsError
from roboframework.services.collection_settings import data_dir_from_env
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalError, JournalLockedError, OrderJournal
from roboframework.trading.prices import MarketView, StalePricesError, read_market
from roboframework.trading.results import (
    EXIT_OK,
    EXIT_STOPPED,
    EXIT_USAGE,
    exit_code_for,
    result_record,
    write_result,
)
from roboframework.trading.runner import OrderRunner, RunResult, record_transfer
from roboframework.trading.targets import TargetsError, load_targets

_SEOUL = ZoneInfo("Asia/Seoul")
BrokerFactory = Callable[[AccountPaths, MarketView], BrokerClient]


class _UsageError(Exception):
    pass


def _default_broker(paths: AccountPaths, market: MarketView) -> BrokerClient:
    from roboframework.broker.kis import KisPaperBroker

    return KisPaperBroker.from_env(
        token_path=paths.token_file,
        order_journal_path=paths.broker_orders_file,
        instrument_for=market.instrument_for,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    broker_factory: BrokerFactory | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#9-명령
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    now = clock or (lambda: datetime.now(UTC))
    try:
        paths = AccountPaths.from_env(env)
        if args.command == "transfer":
            record_transfer(OrderJournal(paths.folder), _amount(args.amount, "--amount"), at=now(), note=args.note)
            print(f"recorded transfer {args.amount}")
            return EXIT_OK
        if args.command == "status":
            return _status(paths, env, now())
        market = read_market(_data_dir(env), now().astimezone(_SEOUL).date())
        runner = OrderRunner(
            broker=(broker_factory or _default_broker)(paths, market),
            gate=RiskGate.from_env(env),
            journal=OrderJournal(paths.folder),
            cost_model=KisCostModel.bankis(),
            clock=now,
        )
        if args.command == "adopt":
            return _adopt(runner, paths, market, args)
        return _run(runner, paths, market, args, now)
    except (_UsageError, TargetsError, RiskSettingsError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except (StalePricesError, BrokerError, JournalError, JournalLockedError) as error:
        print(f"stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_STOPPED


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
    run.add_argument("--name", default="daily")
    run.add_argument("--dry-run", action="store_true")
    commands.add_parser("status", help="show the journal state without calling the broker")
    return parser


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


def _adopt(runner: OrderRunner, paths: AccountPaths, market: MarketView, args: argparse.Namespace) -> int:
    baseline = None if args.baseline is None else _amount(args.baseline, "--baseline")
    try:
        snapshot = runner.adopt(prices=market.prices, baseline_equity=baseline, note=args.note)
    except ValueError as error:
        print(f"stopped: adopt refused: {error}", file=sys.stderr)
        return EXIT_STOPPED
    cash = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), Decimal(0))
    view = OrderJournal(paths.folder).view()
    print(f"adopted: {len(snapshot.positions)} holdings, KRW cash {cash}")
    print(f"baseline equity: {view.baseline_equity}")
    return EXIT_OK


def _run(
    runner: OrderRunner,
    paths: AccountPaths,
    market: MarketView,
    args: argparse.Namespace,
    now: Callable[[], datetime],
) -> int:
    target = load_targets(Path(args.targets), market, day=now().astimezone(_SEOUL).date())
    result = runner.run_once(target=target, prices=market.prices, run_name=args.name, dry_run=args.dry_run)
    code = exit_code_for(result)
    if not result.dry_run:
        write_result(paths, result_record(result, at=now(), exit_code=code))
    _print_result(result, code, market)
    return code


def _print_result(result: RunResult, code: int, market: MarketView) -> None:
    label = " (dry run)" if result.dry_run else ""
    print(f"run {result.run_id}: {result.status.value}{label}, exit code {code}")
    print(f"prices from {market.last_day}")
    if result.message:
        print(f"message: {result.message}")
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


def _status(paths: AccountPaths, env: Mapping[str, str], now: datetime) -> int:
    view = OrderJournal(paths.folder).view()
    today = now.astimezone(_SEOUL).date()
    value, count = view.ordered_today(today)
    try:
        halted = "yes" if RiskGate.from_env(env).is_halted() else "no"
    except RiskSettingsError:
        halted = "unknown"
    last_status = None if view.last_run is None else view.runs.get(view.last_run)
    print(f"account folder: {paths.folder}")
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
    return EXIT_OK
