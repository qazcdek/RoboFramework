"""가 바퀴의 줄 가운데 사람이 칠 명령이 없는 것을 모두 돌린다: 묶음마다 새 뿌리와 새 상자에서 돌고, 정한 것과 견준다.

스스로 잠그는 줄은 사람의 `live clear` 없이는 다음 줄로 갈 수 없어 묶음을 나눈다. 그래서 바퀴 하나를 처음부터 끝까지 돈 것이 아니고,
`rehearsal.jsonl`에 적지 않으며 허가의 조건이 되지 않는다. 정한 것과 다르게 끝난 줄은 고치지 않고 그대로 보인다.

@doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import rows
from box import SEOUL, Box, BoxRefused, BoxTooLate, _write
from rows import SEEN, Step, _lines
from seed import AT, HELD_PRICE, PAPER_AT, _require_empty_folder, _require_folder, _require_seed_paths, make_root, stock
from steps import _broker, _faults, _killed_after_look, broken_before_morning

from roboframework.trading import rehearsal
from roboframework.trading.practice import RUNS_FOLDER, PracticeRefused
from roboframework.trading.rehearsal_rows import ROWS, Round, rows_of

_RUN = "tour"


@dataclass(frozen=True, slots=True, kw_only=True)
class Group:
    """새 뿌리 하나에서 이어 도는 줄들.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """

    rows: tuple[str, ...]
    # 이 묶음에서만 다르게 도는 줄. 표의 줄이 아닌 변형을 볼 때 쓴다.
    steps: Mapping[str, Step] = field(default_factory=dict)
    kis: Mapping[str, Any] = field(default_factory=dict)
    held: Mapping[int, int] = field(default_factory=dict)
    at: datetime = AT


def _look(row: str, do: str, call: str = "query", *, other: Mapping[str, Any] | None = None, **more: Any) -> Group:
    """승인한 날 개장 뒤의 조회에 고장 하나를 내는 변형.

    회차가 멈출 고장은 `free_look`, 견디고 주문까지 갈 것은 `first_order_blocked`의 하는 일로 본다.
    """

    def fault(day: date) -> Sequence[dict[str, Any]]:
        return [_broker(day, do, call, **more)]

    usual = rows.STEPS[row]
    return Group(rows=(row,), steps={row: Step(play=usual.play, days=usual.days, faults=_faults(kis=fault))},
                 kis={"other_account": {"account_number": "00000002", "holdings": {}, **other}} if other else {})  # fmt: skip


# 줄마다 정한 것은 EngineLive.md 8.2.9의 표다. `look_…`, `…_early`, `killed_late`는 표에 없는 변형이라 가까운 줄과 견줘 본다.
# @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
GROUPS: Mapping[str, Group] = {
    "calm": Group(rows=(
        "prepare", "prepare_missing", "barrier_4_key", "barrier_5_mounts", "barrier_6_network", "barrier_7_real_side",
        "no_permit", "ended_permit", "other_release", "direct_not_approved", "direct_late", "direct_holiday",
        "trial_days", "trial_switch_off", "approval_rejected", "approval_none", "approval_late", "approval_paper_button",
    )),
    "faults": Group(rows=(
        "missing_field", "direct_twice", "second_page_cut", "halt_telegram", "halt_one_unwritable", "fills_recover",
    ), kis={"page_rows": {"orders": 1}}),
    "free": Group(rows=(
        "free_halt", "free_switch", "free_permit", "free_approval", "free_trading_day", "free_limits", "free_look", "free_bundle",
    )),
    "paper": Group(rows=("paper_named_live", "paper_store_with_live_keys", "paper_folder", "paper_targets"),
                   at=PAPER_AT),
    "blocked": Group(rows=("first_order_blocked", "locked_look", "locked_trial", "locked_order")),
    "halt_app": Group(rows=("halt_app",)),
    "killed": Group(rows=("killed_after_look",)),
    "killed_late": Group(rows=("killed_after_look",), steps={"killed_after_look": Step(
        play=_killed_after_look, days=2, faults=_faults(kis=lambda day: [_broker(day, "late", "orders", seconds=25)]))}),
    "more": Group(rows=("one_stock_more",)),
    "less": Group(rows=("one_stock_less",), held={1: 3},
                  kis={"holdings": {stock(1).symbol: {"quantity": 3, "average_price": HELD_PRICE}}}),
    "unknown": Group(rows=("unknown_filled", "person_1_halt", "person_2_compare", "person_4_copy", "person_5_decide", "person_6_test",
                           "person_3_keys", "person_7_open")),
    "canceled": Group(rows=("unknown_canceled",)),
    "amended": Group(rows=("unknown_amended",)),
    "journal": Group(rows=("broken_journal",)),
    "other_keys": Group(rows=("other_account_keys",)),
    "journal_early": Group(rows=("broken_journal",), steps={"broken_journal": Step(play=broken_before_morning)}),
    "other_keys_early": Group(rows=("other_account_keys",), steps={"other_account_keys": Step(play=broken_before_morning)}),
    "full_disk": Group(rows=("full_disk_before",)),
    "stop_broken": Group(rows=("stop_file_broken",)),
    "stop_link": Group(rows=("stop_file_link",)),
    "stop_open": Group(rows=("stop_file_writable",)),
    "lock_left": Group(rows=("lock_not_removed",)),
    "look_late": _look("first_order_blocked", "late", seconds=5),
    "look_no_answer": _look("free_look", "no_answer", seconds=60, times="always"),
    "look_cut": _look("free_look", "cut", times="always"),
    "look_token": _look("free_look", "token_rejected", times="always"),
    "look_token_stuck": _look("free_look", "token_stuck", "balance"),
    "look_token_once": _look("first_order_blocked", "token_rejected"),
    # 다른 계좌의 답: 현금이 비슷함, 적음, 많음, 가진 주식이 다름
    "look_other_near": _look("first_order_blocked", "other_account", "balance", times="always", other={"cash": 2_950_000}),
    "look_other": _look("free_look", "other_account", "balance", times="always", other={"cash": 300_000}),
    "look_other_rich": _look("free_look", "other_account", "balance", times="always", other={"cash": 5_000_000}),
    "look_other_held": _look("free_look", "other_account", "balance", times="always", other={
        "cash": 3_000_000, "holdings": {stock(2).symbol: {"quantity": 3, "average_price": HELD_PRICE}}}),
}  # fmt: skip


def not_run() -> dict[str, str]:
    """이 도구가 돌리지 않는 가의 줄과 사람이 칠 것.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    run = {row for group in GROUPS.values() for row in group.rows}
    return {name: rows.PERSON.get(name, "") for name in rows_of(Round.OFF) if name not in run}


def differences(line: Mapping[str, Any], requests: Sequence[Mapping[str, Any]], *, group: str = "") -> list[str]:
    """줄 하나가 표의 정한 것과 다른 곳들. 판정(`practice judge`)이 쓰는 것과 같은 비교다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    content = b"".join(json.dumps(item, ensure_ascii=False).encode() + b"\n" for item in requests)
    scoped = rehearsal._requests(content)[line["requests_before"] : line["last_request"]]
    found = rehearsal._compare(ROWS[line["row"]], line, scoped)
    if group == "look_token_stuck" and not _token_stuck_reissued_once(line["days"][0], scoped):
        found.append("token_stuck: 당일 개장 뒤 잔고 거절·토큰 발급 한 번·잔고 재거절을 확인하지 못함")
    return found


def _token_stuck_reissued_once(day: str, requests: Sequence[rehearsal.Request]) -> bool:
    calls = []
    for item in requests:
        local = item.at.astimezone(SEOUL)
        if local.date().isoformat() == day and local.hour >= 9:
            calls.append((item.method, item.path, item.answer))
    refused = ("GET", rehearsal.BALANCE_PATH, "token_refused")
    return calls == [refused, ("POST", rehearsal._TOKEN_PATH, "ok"), refused]


def play(name: str, group: Group, root: Path, *, images: tuple[str, str], clock_library: Path,
         environ: Mapping[str, str]) -> list[dict[str, Any]]:  # fmt: skip
    """묶음 하나를 새 뿌리에서 돌리고 상자를 지운다. 줄마다 본 것과 정한 것과의 다름을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    begun = started = time.monotonic()
    make_root(root, clock_library, held={stock(number): count for number, count in group.held.items()})
    box = Box(root)
    kept, problem = {row: rows.STEPS[row] for row in group.steps}, None
    rows.STEPS.update(group.steps)
    try:
        rows.start(box, _RUN, *images, at=group.at, environ=environ, wanted=group.rows, kis=group.kis)
        started = time.monotonic()
        rows.run(box, _RUN, images[0], environ=environ)
    except BoxTooLate:
        raise
    except Exception as error:  # noqa: BLE001 - 줄이 끝까지 가지 못한 것도 결과다. 그 줄에서 멈춘 까닭을 남긴다.
        problem = str(error) if isinstance(error, BoxRefused) else f"{type(error).__name__}: {error}"
    finally:
        rows.STEPS.update(kept)
        if problem is not None:
            _write(root / "trading.log", box.compose("logs", "--no-color", "trading", check=False).stdout)
        box.stop()
    record = root / RUNS_FOLDER / _RUN
    requests = _lines(record / "requests.jsonl")
    found = [{"group": name, **line, "different": differences(line, requests, group=name)} for line in _lines(record / SEEN)]
    done = {line["row"] for line in found}
    if problem is not None:
        row = next((row for row in group.rows if row not in done), group.rows[-1])
        found.append({"group": name, "row": row, "different": [f"stopped: {problem}"], "person": None})
    orders = [item for item in requests if item["method"] != "GET" and "token" not in item["path"]]
    print(f"== {name}: 요청 {len(requests)}건, 주문과 취소 {len(orders)}건, 띄우기 {started - begun:.0f}초, "
          f"모두 {time.monotonic() - begun:.0f}초", flush=True)  # fmt: skip
    for line in found:
        print(
            f"   {line['row']}: {'; '.join(line['different']) or '정한 것과 같음'}"
            f"{' (사람의 차례에서 멈춤)' if line['person'] else ''}",
            flush=True,
        )
    return found


def _work_roots(work: Path, names: Sequence[str]) -> list[Path]:
    """모든 뿌리를 첫 묶음을 돌리기 전에 확인한다."""
    _require_folder(work)
    roots = [work / name for name in names]
    for root in roots:
        _require_seed_paths(root)
    _require_empty_folder(work)
    return roots


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """`tour.py --work <빈 폴더> --image … --gpu-image … --clock-library …`. 다르게 끝난 줄이 있으면 1이다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    parser = argparse.ArgumentParser(prog="tour.py", description="run every row of the practice that needs no command of a person")
    parser.add_argument("--work", type=Path, required=True, help="a folder for one root per group, outside the repository")
    parser.add_argument("--image", required=True)
    parser.add_argument("--gpu-image", required=True)
    parser.add_argument("--clock-library", type=Path, required=True)
    parser.add_argument("--groups", help=f"comma separated (default: all of {', '.join(GROUPS)})")
    args = parser.parse_args(argv)
    names = args.groups.split(",") if args.groups else list(GROUPS)
    if unknown := set(names) - set(GROUPS):
        parser.error(f"unknown groups: {', '.join(sorted(unknown))}")
    if len(set(names)) != len(names):
        parser.error("groups must not repeat")
    os.umask(0o077)  # live-check는 남이 바꿀 수 있는 폴더를 문제로 본다
    try:
        roots = _work_roots(args.work, names)
        args.work.mkdir(mode=0o700, exist_ok=True)
    except (OSError, PracticeRefused) as error:
        print(f"멈춤: {error}", file=sys.stderr)
        return 1
    begun, found = time.monotonic(), []
    results = args.work / "tour.jsonl"
    for index, (name, root) in enumerate(zip(names, roots, strict=True)):
        try:
            lines = play(name, GROUPS[name], root, images=(args.image, args.gpu_image), clock_library=args.clock_library,
                         environ=os.environ if environ is None else environ)  # fmt: skip
        except (BoxTooLate, PracticeRefused) as error:
            print(f"멈춤: {error}. 남은 묶음: {', '.join(names[index:])}", file=sys.stderr)
            return 1
        found += lines
        for line in lines:
            rows._add(results, line)
    print(f"모두 {time.monotonic() - begun:.0f}초. 돌리지 않은 줄: {', '.join(not_run())}")
    return 1 if any(line["different"] for line in found) else 0


if __name__ == "__main__":
    sys.exit(main())
