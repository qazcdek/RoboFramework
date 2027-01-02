"""연습의 판정과 기록: 정한 것과 다르면 지나지 못하고, 온전하지 않은 바퀴는 기록에 남지 않는다. 모두 지어낸 파일이다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
@doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.trading import live_commands, rehearsal
from roboframework.trading.live_guard import PermitLevel
from roboframework.trading.rehearsal import RehearsalAnswer, RehearsalError, judge, record, rehearsal_answer
from roboframework.trading.rehearsal_rows import LOOK_FAULTS, NOT_SEEN_ROWS, ROWS, Round, rows_of

AT = datetime(2027, 1, 4, 3, 0, tzinfo=UTC)
IMAGE = "sha256:" + "a" * 64
ORDER = "/uapi/domestic-stock/v1/trading/order-cash"
CANCEL = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
BALANCE = "/uapi/domestic-stock/v1/trading/inquire-balance"


def _request(path: str = BALANCE, answer: str = "ok", side: str = "buy", **changes: object) -> dict[str, object]:
    order = {"symbol": "000001", "side": side, "quantity": "1", "price": "10000"} if path == ORDER else None
    return {"at": AT.isoformat(), "method": "GET" if path == BALANCE else "POST", "path": path, "code": "TTTC0000", "order": order,
            "answer": answer, "same_key": True, "same_account": True} | changes  # fmt: skip


class _Round:
    """정한 대로 돈 바퀴 하나. 시험이 한 곳씩 틀리게 한다."""

    def __init__(self, folder: Path, round_: Round, run: str = "r1", release: int = 1) -> None:
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700)
        self.folder, self.round = folder, round_
        self.first = {"type": "started", "format": "roboframework.rehearsal-run", "format_version": 1, "run": run, "round": round_.value,
                      "image": IMAGE, "release": release, "at": AT.isoformat()}  # fmt: skip
        self.last: list[dict[str, object]] = [{"type": "finished", "at": AT.isoformat()}]
        self.rows: list[dict[str, object]] = []
        self.requests: dict[str, list[dict[str, object]]] = {}
        for name, row in rows_of(round_).items():
            orders = [_request(ORDER, side=row.side or "buy") for _ in range(row.orders[0])]
            sent = [_request(answer=answer) for answer in row.answers] + orders
            sent += [_request(answer="server_error")] if row.has_look_fault else []
            if not sent and row.requests[0]:
                sent = [_request()]
            self.requests[name] = sent
            lock = {"free": None, "locked": "broker_error"}.get(row.lock, row.lock)
            self.rows.append({"type": "row", "row": name, "status": row.status, "lock": lock, "checks": dict.fromkeys(row.checks, True)})

    def row(self, name: str) -> dict[str, object]:
        return next(item for item in self.rows if item["row"] == name)

    def write(self) -> Path:
        sent: list[dict[str, object]] = []
        lines = [self.first]
        for item in self.rows:
            before = len(sent)
            sent += self.requests.get(item["row"], [])
            lines.append({"requests_before": before, "last_request": len(sent), **item})
        numbered = [{"number": number, **item} for number, item in enumerate(sent, start=1)]
        for name, items in (("requests.jsonl", numbered), ("observed.jsonl", [*lines, *self.last])):
            path = self.folder / name
            path.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")
            path.chmod(0o600)
        return self.folder


@pytest.fixture
def make(tmp_path: Path) -> Callable[..., _Round]:
    """정한 대로 돈 바퀴를 만든다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    made: list[str] = []

    def new(round_: Round = Round.OFF, release: int = 1) -> _Round:
        made.append(f"r{len(made) + 1}")
        return _Round(tmp_path / "runs" / made[-1], round_, made[-1], release)

    return new


@pytest.mark.parametrize("round_", Round)
def test_a_round_as_expected_passes(make, round_: Round) -> None:
    """정한 것과 모두 같으면 줄마다 지났다. 단위 시험으로만 보는 셋은 보지 않음이다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    found = judge(make(round_).write())
    assert found.is_passed and found.problems == {} and (found.round, found.image, found.release) == (round_, IMAGE, 1)
    assert {name for name, result in found.rows.items() if result == "not_seen"} == set(NOT_SEEN_ROWS)
    assert set(found.rows) == {*rows_of(round_), *NOT_SEEN_ROWS}


def test_the_table() -> None:
    """가에서는 어느 줄도 주문을 보내지 않는다. 줄은 모두 어느 바퀴에 들고, 보지 않는 셋은 표에 없다. 문서에 이름이 모두 있다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    assert all(row.orders == (0, 0) for row in rows_of(Round.OFF).values())
    assert all(row.rounds and row.text for row in ROWS.values()) and not set(NOT_SEEN_ROWS) & set(ROWS)
    assert all(set(row.answers) <= rehearsal.ANSWERS for row in ROWS.values())
    assert any(row.orders[0] for row in rows_of(Round.ON).values())
    text = next(path / "knowledge" for path in Path(__file__).parents if (path / "knowledge").is_dir())
    text = (text / "semantic/design/EngineLive.md").read_text(encoding="utf-8")
    section = text[text.index("#### 8.2.9") : text.index("## 9. ")]
    named = {line.split("|")[1].strip(" `"): line for line in section.splitlines() if line.startswith("| `")}
    assert set(NOT_SEEN_ROWS) <= set(named)
    assert all(f"`{name}`" in section for name in {*rehearsal.ANSWERS, *LOOK_FAULTS})
    assert {name: named[name] for name in ROWS} == {name: _document_line(name) for name in ROWS}


def _document_line(name: str) -> str:
    """표의 줄 하나가 문서에 적혀 있어야 하는 모양. 바퀴, 요청과 주문의 수, 쪽, 상태, 잠금, 고장, 확인이 모두 든다."""

    def count(limits: tuple[int, int | None]) -> str:
        low, high = limits
        return "" if limits == (0, None) else str(low) if low == high else f"{low}건부터"

    row = ROWS[name]
    faults = [f"`{answer}`" for answer in row.answers] + ["조회의 고장"] * row.has_look_fault
    orders = "보지 않음" if row.orders == (0, None) else count(row.orders) + {"buy": ", 매수만", "sell": ", 매도만", None: ""}[row.side]
    lock = {None: "", "free": "잠기지 않음", "locked": "무엇이든 잠김"}.get(row.lock, f"`{row.lock}`")
    cells = (
        f"`{name}`", row.text + (f" (답 {', '.join(faults)})" if faults else ""),
        ", ".join("가" if item is Round.OFF else "나" for item in row.rounds), "고장 중 " * row.is_quiet_in_fault + count(row.requests), orders,
        f"`{row.status.value}`" if row.status else "", lock, ", ".join(f"`{check}`" for check in row.checks),
    )  # fmt: skip
    return "|" + "|".join(f" {cell} " if cell else " " for cell in cells) + "|"


def _set(name: str, **changes: object) -> Callable[[_Round], None]:
    return lambda found: found.row(name).update(changes)


def _add(name: str, *requests: dict[str, object]) -> Callable[[_Round], None]:
    return lambda found: found.requests[name].extend(requests)


WRONG: dict[str, tuple[Round, str, Callable[[_Round], None]]] = {
    "an order while off": (Round.OFF, "trial_days", _add("trial_days", _request(ORDER))),
    "a cancel while off": (Round.OFF, "trial_days", _add("trial_days", _request(CANCEL))),
    "an unknown post": (Round.OFF, "trial_days", _add("trial_days", _request("/uapi/other"))),
    "an unknown post while on": (Round.ON, "approved_days", _add("approved_days", _request("/uapi/other"))),
    "a second order": (Round.ON, "first_order", _add("first_order", _request(ORDER))),
    "no order": (Round.ON, "first_order", lambda found: found.requests.update(first_order=[_request()])),
    "an order sent as a look": (Round.OFF, "trial_days", _add("trial_days", _request(ORDER, method="GET"))),
    "a cancel sent as a look": (Round.OFF, "trial_days", _add("trial_days", _request(CANCEL, method="GET"))),
    "a sale at first": (Round.ON, "first_order", lambda found: found.requests.update(first_order=[_request(ORDER, side="sell")])),
    **{
        f"{row} without a look": (Round.OFF, row, lambda found, row=row: found.requests.update({row: []}))
        for row in ("one_stock_more", "one_stock_less", "unknown_filled", "unknown_canceled", "unknown_amended")
    },
    "no failed look after the run": (
        Round.ON, "look_fails_after_run",
        lambda found: found.requests.update(look_fails_after_run=[_request(answer="server_error"), _request(ORDER), _request()]),
    ),
    "only a late look after the run": (
        Round.ON, "look_fails_after_run", lambda found: found.requests.update(look_fails_after_run=[_request(ORDER), _request(answer="late")]),
    ),
    "only the token failed": (
        Round.OFF, "free_look",
        lambda found: found.requests.update(free_look=[_request("/oauth2/tokenP", answer="none", method="POST"), _request()]),
    ),
    "the fills were always read": (Round.OFF, "fills_recover", lambda found: found.requests.update(fills_recover=[_request()])),
    "a buy while leaving": (Round.ON, "leave_at_night", _add("leave_at_night", _request(ORDER, side="buy"))),
    "a request in silence": (Round.OFF, "ended_permit", _add("ended_permit", _request())),
    "nothing asked": (Round.OFF, "look", lambda found: found.requests.update(look=[])),
    "the fault did not happen": (Round.ON, "order_rejected", lambda found: found.requests.update(order_rejected=[_request(ORDER)])),
    "not in the table": (Round.OFF, "look", _add("look", _request(answer="unexpected"))),
    "a real key": (Round.OFF, "look", _add("look", _request(same_key=False))),
    "a real account": (Round.OFF, "look", _add("look", _request(same_account=False))),
    "another status": (Round.OFF, "one_stock_more", _set("one_stock_more", status="done")),
    "no status": (Round.OFF, "one_stock_more", _set("one_stock_more", status=None)),
    "not locked": (Round.OFF, "one_stock_more", _set("one_stock_more", lock=None)),
    "locked by another": (Round.OFF, "one_stock_more", _set("one_stock_more", lock="running")),
    "locked although free": (Round.OFF, "free_halt", _set("free_halt", lock="halted")),
    "not locked at all": (Round.OFF, "locked_look", _set("locked_look", lock=None)),
    "a false check": (Round.OFF, "look", _set("look", checks={"adopted": True, "cash_equal": False})),
    "a word as a check": (Round.OFF, "look", _set("look", checks={"adopted": True, "cash_equal": "yes"})),
    "a missing check": (Round.OFF, "look", _set("look", checks={"adopted": True})),
    "one more check": (Round.OFF, "look", _set("look", checks={"adopted": True, "cash_equal": True, "all": True})),
}


@pytest.mark.parametrize("name", list(WRONG))
def test_a_wrong_result_does_not_pass(make, name: str, tmp_path: Path) -> None:
    """한 줄이 정한 것과 다르면 그 줄만 지나지 못했고, 바퀴도 지나지 못했다. 그래도 기록에는 남는다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    round_, row, spoil = WRONG[name]
    found = make(round_)
    spoil(found)
    result = judge(found.write())
    assert not result.is_passed and list(result.problems) == [row]
    assert [item for item, state in result.rows.items() if state == "failed"] == [row]
    record(tmp_path / "runs", result, at=AT)
    assert rehearsal_answer(tmp_path / "runs", PermitLevel.READ, 1).problem


MORNING = datetime(2027, 1, 3, 23, 30, tzinfo=UTC).isoformat()  # 서울 08:30
QUIET = ("direct_late", "other_account_keys", "full_disk_before", "broken_journal", "free_permit", "free_trading_day")
TOKEN = "/oauth2/tokenP"


def _quiet(make, row: str, requests: list[dict[str, object]], start: int, end: int) -> rehearsal.Verdict:
    """앞 줄들의 요청 뒤로 start와 end번째 사이가 고장인 줄."""
    found = make()
    found.requests[row] = requests
    before = sum(len(found.requests[item["row"]]) for item in found.rows[: found.rows.index(found.row(row))])
    found.row(row).update(fault_from=before + start, fault_until=before + end)
    return judge(found.write())


@pytest.mark.parametrize("row", QUIET)
def test_the_morning_looks_are_counted_apart(make, row: str) -> None:
    """고장이 걸린 동안의 요청이 0건이면 앞뒤 아침의 승인 조회가 있어도 지난다. 고장 중의 것은 아침이어도 하나면 막힌다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    looks = [
        _request(TOKEN, at=MORNING),
        _request(at=MORNING),
        _request("/uapi/domestic-stock/v1/trading/inquire-psbl-order", at=MORNING, method="GET"),
        _request("/uapi/domestic-stock/v1/trading/inquire-daily-ccld", at=MORNING, method="GET"),
    ]
    assert {name for name, item in ROWS.items() if item.is_quiet_in_fault} == set(QUIET)
    for start in (0, 1, len(looks)):
        assert _quiet(make, row, looks, start, start).is_passed
    for start, end in ((0, 1), (1, 2), (2, 3), (0, 3)):
        assert list(_quiet(make, row, looks, start, end).problems) == [row]
    unmarked = make()
    unmarked.requests[row] = looks
    assert list(judge(unmarked.write()).problems) == [row]


@pytest.mark.parametrize(
    "extra",
    [{}, {"at": "2027-01-04T09:00:00+09:00"}, {"at": "2027-01-04T06:59:59+09:00"}, {"path": ORDER}, {"path": CANCEL},
     {"path": "/uapi/other", "method": "GET"}, {"path": "/uapi/domestic-stock/v1/quotations/chk-holiday", "method": "GET"},
     {"path": TOKEN, "method": "GET"}, {"path": TOKEN, "answer": "token_refused"}, {"method": "POST"},
     {"same_key": False}, {"same_account": False}, {"answer": "unexpected"}, {"answer": "page_cut"}, {"answer": "other_account"}],
)  # fmt: skip
def test_other_requests_outside_the_fault_do_not_pass(make, extra: dict[str, object]) -> None:
    """고장 밖이어도 아침이 아닌 조회, 보내기, 지어낸 것이 아닌 키의 요청은 놓치지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    at = {} if not extra else {"at": MORNING}
    assert list(_quiet(make, "direct_late", [_request(**at | extra)], 0, 0).problems) == ["direct_late"]


def _drop(name: str) -> Callable[[_Round], None]:
    return lambda found: found.rows.remove(found.row(name))


NOT_WHOLE: dict[str, Callable[[_Round], None]] = {
    "a row is missing": _drop("locked_order"),
    "one row only": lambda found: found.rows.__delitem__(slice(1, None)),
    "not finished": lambda found: found.last.clear(),
    "a row twice": lambda found: found.rows.append(dict(found.rows[0])),
    "an unknown row": lambda found: found.rows.append({**found.rows[0], "row": "extra"}),
    "a row of the other round": lambda found: found.rows.append({**found.rows[0], "row": "first_order"}),
    "a row that is not seen": lambda found: found.rows.append({**found.rows[0], "row": NOT_SEEN_ROWS[0]}),
    "requests of no row": lambda found: found.rows[-1].update(last_request=0),
    "an order after the row": lambda found: found.row("trial_days").update(requests_before=1),
    "requests before as a word": lambda found: found.rows[0].update(requests_before="0"),
    "requests before as yes": lambda found: found.rows[0].update(requests_before=False),
    "more requests than there are": lambda found: found.rows[-1].update(last_request=999),
    "a fault in another row": _set("prepare", fault_from=0, fault_until=0),
    "half of a fault": _set("direct_late", fault_from=0),
    "a fault before the row": _set("direct_late", fault_from=0, fault_until=999),
    "a fault as a word": _set("direct_late", fault_from="0", fault_until="0"),
    "a count as a word": lambda found: found.rows[-1].update(last_request="1"),
    "an unknown status": _set("look", status="fine"),
    "a lock that is no name": _set("look", lock=True),
    "checks as a list": _set("look", checks=["adopted"]),
    "one more field": _set("look", note="x"),
    "the release of the rehearsal": lambda found: found.first.update(release=900_001),
    "the release as a word": lambda found: found.first.update(release="1"),
    "another round": lambda found: found.first.update(round="all"),
    "an image name": lambda found: found.first.update(image="robo:1"),
    "another format": lambda found: found.first.update(format_version=2),
    "a time without a zone": lambda found: found.first.update(at="2027-01-04T03:00:00"),
}


@pytest.mark.parametrize("name", list(NOT_WHOLE))
def test_a_round_that_is_not_whole_is_not_judged(make, name: str) -> None:
    """골라 돌렸거나, 도중에 끝냈거나, 모양이 틀린 바퀴는 판정하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    found = make()
    NOT_WHOLE[name](found)
    with pytest.raises(RehearsalError):
        judge(found.write())


@pytest.mark.parametrize(
    "change",
    [{"number": 3}, {"number": True}, {"answer": "fine"}, {"account": "1"}, {"order": {}}, {"path": BALANCE + "?a=1"}, {"at": "now"},
     {"same_key": 1}, {"code": 1}, {"method": ""}],
)  # fmt: skip
def test_a_broken_request_is_not_judged(make, change: dict[str, object]) -> None:
    """요청의 장부의 한 줄이라도 모양이 틀리거나 차례가 빠졌으면 판정하지 않는다. 잘린 줄과, 끝난 뒤에 온 요청도 그렇다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    path = make().write() / "requests.jsonl"
    whole = path.read_bytes()
    extra = {"number": whole.count(b"\n") + 1, **_request(ORDER)}
    path.write_bytes(whole + json.dumps(extra).encode() + b"\n")
    with pytest.raises(RehearsalError, match="belong to no row"):
        judge(path.parent)
    path.write_bytes(whole)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([json.dumps(json.loads(lines[0]) | change), *lines[1:]]) + "\n", encoding="utf-8")
    with pytest.raises(RehearsalError, match="line 1"):
        judge(path.parent)
    path.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(RehearsalError, match="cut"):
        judge(path.parent)
    path.unlink()
    with pytest.raises(RehearsalError, match="does not exist"):
        judge(path.parent)


@pytest.fixture
def book(make, tmp_path: Path) -> SimpleNamespace:
    """기록에 바퀴를 하나씩 더한다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    folder = tmp_path / "root"
    folder.mkdir(mode=0o700)
    count = iter(range(1000))

    def add(round_: Round, release: int = 1, *, passed: bool = True) -> None:
        found = make(round_, release)
        # 장부의 해시가 바퀴마다 다르다.
        found.requests["look" if round_ is Round.OFF else "approved_days"].append(
            _request(at=(AT + timedelta(seconds=next(count))).isoformat())
        )
        if not passed:
            found.row("ended_permit")["checks"] = {"refused": False}
        record(folder, judge(found.write()), at=AT)

    def ask(release: int = 1) -> str:
        """허가마다의 답: 지남 +, 넘길 수 있음 ~, 막힘 -. read ask run sell의 차례."""
        found = [rehearsal_answer(folder, level, release) for level in PermitLevel]
        return "".join("+" if item.problem is None else "~" if item.can_override else "-" for item in found)

    return SimpleNamespace(add=add, ask=ask, folder=folder, file=folder / "rehearsal.jsonl")


OFF, ON = Round.OFF, Round.ON


@pytest.mark.parametrize(
    ("rounds", "answers"),
    [
        ([], "----"),
        ([(OFF, 1)], "+---"),
        ([(OFF, 1), (ON, 1)], "++++"),
        ([(ON, 1)], "----"),
        ([(ON, 1), (OFF, 1)], "+---"),  # 가보다 앞의 나는 세지 않는다
        ([(OFF, 1, False), (ON, 1), (OFF, 1)], "+---"),  # 지나지 못한 가 뒤의 나도 세지 않는다
        ([(OFF, 1), (ON, 1), (ON, 1, False)], "+--~"),
        ([(OFF, 1), (ON, 1, False), (ON, 1)], "++++"),
        ([(OFF, 1), (ON, 1), (OFF, 1, False)], "---~"),
        ([(OFF, 1), (ON, 1), (OFF, 1, False), (OFF, 1)], "++++"),
        ([(OFF, 2), (ON, 2)], "---~"),  # 다른 번호로 지난 적이 있으면 sell만 사람이 넘길 수 있다
        ([(OFF, 2), (ON, 1)], "----"),
        ([(OFF, 2), (ON, 2), (OFF, 1)], "+--~"),
        ([(OFF, 2), (ON, 2), (OFF, 1), (ON, 1, False)], "+--~"),
        ([(OFF, 2)], "----"),
        ([(OFF, 2), (ON, 2, False)], "----"),  # 나를 지난 적이 없으면 넘길 수 없다
    ],
)
def test_which_permit_needs_which_round(book, rounds, answers: str) -> None:
    """read는 가, 나머지는 가와 나를 지금 번호로, 바퀴마다 가장 새것으로 본다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    for round_, release, *rest in rounds:
        book.add(round_, release, passed=not rest)
    assert book.ask(1) == answers


def test_a_broken_line_is_never_a_pass(book) -> None:
    """맨 뒤의 깨진 줄은 모름이고, 그 뒤에 온전한 줄이 더해지면 세지 않을 뿐이다. 앞의 줄은 그대로 남는다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    book.add(OFF)
    book.add(ON)
    good = book.file.read_bytes()
    last = good.splitlines()[-1]
    for tail in (b"{", b"{}\n", b"\n", last[:-1], last[:-1] + b"\n", last + b', "x"\n', b"\xff\n"):
        book.file.write_bytes(good + tail)
        assert book.ask() == "---~", tail
    book.file.write_bytes(good + last[:40])
    book.add(ON)
    assert book.ask() == "++++" and book.file.read_bytes().startswith(good)
    book.file.write_bytes(good[:-1])  # 줄바꿈만 잘린 것도 끊긴 줄이다
    assert book.ask()[:3] == "---"
    book.file.write_bytes(good)
    book.file.chmod(0o666)
    assert book.ask() == "----"


@pytest.mark.parametrize("spoil", ["missing", "unknown", "not_seen", "seen", "word", "release", "more", "format"])
def test_a_written_pass_is_checked_again(book, spoil: str) -> None:
    """줄이 빠졌거나, 모르는 줄이 있거나, 허락하지 않은 줄이 "보지 않음"이면 지난 것이 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    book.add(OFF)
    assert book.ask() == "+---"
    line = json.loads(book.file.read_text(encoding="utf-8"))
    rows = line["rows"]
    if spoil == "missing":
        del rows["look"]
    elif spoil == "unknown":
        rows["extra"] = "passed"
    elif spoil == "not_seen":
        rows["look"] = "not_seen"
    elif spoil == "seen":
        rows[NOT_SEEN_ROWS[0]] = "passed"
    elif spoil == "word":
        rows["look"] = True
    elif spoil == "release":
        line["release"] = True
    elif spoil == "more":
        line["passed"] = True
    else:
        line["format_version"] = 2
    book.file.write_text(json.dumps(line) + "\n", encoding="utf-8")
    assert book.ask() == "----"


def test_a_round_is_recorded_once(make, tmp_path: Path, monkeypatch) -> None:
    """같은 바퀴를 고쳐 다시 적거나, 같은 장부로 다른 바퀴라고 적지 못한다. 쓰지 못하면 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    folder = tmp_path / "runs"
    found = make()
    found.row("look")["checks"] = {}
    record(folder, judge(found.write()), at=AT)
    found.row("look")["checks"] = {"adopted": True, "cash_equal": True}
    found.requests["look"].append(_request())
    with pytest.raises(RehearsalError, match="already"):
        record(folder, judge(found.write()), at=AT)
    copied = make()
    with pytest.raises(RehearsalError, match="already"):
        record(folder, judge(copied.write()), at=AT)
    assert len((folder / "rehearsal.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    def full(*_: object) -> None:
        raise OSError(28, "x")

    monkeypatch.setattr("roboframework.trading.rehearsal.os.fsync", full)
    copied.requests["look"].append(_request())
    with pytest.raises(RehearsalError, match="cannot be written"):
        record(folder, judge(copied.write()), at=AT)


def test_the_permit_does_not_use_the_answer_yet(book) -> None:
    """판정은 있지만 허가에는 아직 잇지 않았다. 이을 때까지 어떤 허가도 만들어지지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    book.add(OFF)
    assert rehearsal_answer(book.folder, PermitLevel.READ, 1) == RehearsalAnswer(problem=None)
    assert set(live_commands.NOT_BUILT) == {"rehearsal"}
    assert all("rehearsal" in names for names in live_commands._CONDITIONS.values())
