"""가 바퀴의 줄을 차례로 돌려 `observed.jsonl`을 적는 틀.

`status`와 `lock`은 엔진이 남긴 결과 파일과 `stopped.json`에서, `checks`는 엔진의 파일과 가짜 텔레그램의 장부에서 읽는다. 사람이 쳐야
하는 명령은 치지 않고 무엇을 칠지 말하며 멈춘다. 아직 만들지 않은 줄에서도 멈춘다. 그런 줄을 지난 것으로 적지 않는다.

@doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
"""

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from box import CASH, SEOUL, Box, BoxRefused, _write, quiet_problem

from roboframework.services.market_days import MarketCalendar
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_commands import read_image_release
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_stop import LiveStop
from roboframework.trading.practice import RUNS_FOLDER, make_permit
from roboframework.trading.rehearsal_rows import Round, rows_of

EXIT_PERSON = 5
OBSERVED = "observed.jsonl"
_AMOUNT = Decimal(3_600_000)
_START = time(7, 0)
_READY = time(7, 29, 50)
_ASK = time(8, 0)
_ORDER = time(9, 1)
# 봇이 보낼 함을 두 번은 보고도 남는 시간(초).
_TELLING = 90.0
# 진짜 회차가 없으면 시험 회차의 상태를 쓰는 줄(EngineLive.md 8.2.9).
_TRIAL_ROWS = ("trial_days", "trial_switch_off")
_TOOL = "python -m roboframework.trading"
# 사람의 차례(EngineLive.md 9절의 13). 이 틀은 치지 않는다.
PERSON = {
    "look": f"{_TOOL} adopt",
    "look_with_stocks": f"{_TOOL} adopt",
    "enter": f"{_TOOL} live open, 이어서 live enter",
    "enter_month_not_met": f"{_TOOL} live enter",
    "enter_not_qualified": f"{_TOOL} live enter",
    "trial_days": f"{_TOOL} auto on",
    "killed_after_look": f"{_TOOL} live clear, 이어서 adopt",
    "broken_journal": f"{_TOOL} live clear",
    "app_order_after_clear": f"{_TOOL} live clear",
    "person_7_open": f"{_TOOL} adopt, 이어서 fills, live clear",
}


class PersonTurn(Exception):
    """사람이 명령을 쳐야 다음으로 간다. 글은 칠 명령이다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """


@dataclass(slots=True)
class Play:
    """줄 하나를 돌리는 동안의 상자. 날들은 시작할 때 정해져 있다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """

    box: Box
    record: Path
    days: Sequence[date]
    image: str
    release: int
    environ: Mapping[str, str]
    results: list[dict[str, Any]] = field(default_factory=list)
    begun: datetime = field(init=False)
    told_before: int = field(init=False)

    def __post_init__(self) -> None:
        self.begun = self.box.now()
        self.told_before = len(_lines(self.record / "telegram-ledger.jsonl"))

    def clock(self, day: date, at: time) -> None:
        """그날 그때로 옮긴다. 앞의 회차가 끝나기를 기다리고 그 결과를 먼저 모은다."""
        self.box.advance(datetime.combine(day, at, tzinfo=SEOUL))
        self.gather()

    def gather(self) -> None:
        """이 줄이 시작된 뒤에 엔진이 적은 회차의 결과를 모은다."""
        account = self.box.account
        for path in (*sorted(account.results_dir.glob("*.json")), account.last_result_file):
            try:
                found = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            if datetime.fromisoformat(found["at"]) >= self.begun and found not in self.results:
                self.results.append(found)

    def permit(self, level: PermitLevel) -> None:
        """연습 도구로 줄의 마지막 날까지의 허가를 만든다. 사람의 `live permit`은 부르지 않는다."""
        make_permit(
            self.box.root, self.environ, round_=Round.OFF, level=level, image=self.image, release=self.release, amount=_AMOUNT,
            until=self.days[-1], at=self.box.now(),
        )  # fmt: skip

    def place_targets(self, day: date, *, is_told: bool = True) -> None:
        """미리 만든 실전의 목표를 목표 폴더에 둔다. is_told면 목표 서비스가 다 만들었다는 결과도 둔다."""
        folder = self.box.root / "live" / "targets"
        _write(folder / f"{day}.json", (self.box.root / "live-targets" / f"{day}.json").read_text(encoding="utf-8"))
        if is_told:
            (folder / "service").mkdir(mode=0o700, exist_ok=True)
            result = {"account": "live", "day": day.isoformat(), "status": "done", "file": f"{day}.json"}
            _write(folder / "service" / f"{day}.json", json.dumps(result))

    def state(self, day: date) -> dict[str, Any]:
        """매매 서비스의 그날 상태. 아직 없으면 비었다."""
        path = self.box.account.service_days_dir / f"{day}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def texts(self) -> list[str]:
        """이 줄 동안 봇이 텔레그램에 보낸 글."""
        lines = _lines(self.record / "telegram-ledger.jsonl")[self.told_before :]
        return [line["message"]["text"] for line in lines if line.get("call") == "sendMessage" and line["answer"]["kind"] == "ok"]

    def morning(self, day: date) -> bool:
        """07:30과 08:00을 지나 승인을 묻는 글이 텔레그램에 갈 때까지. 묻지 않고 끝났으면 거짓이다."""
        self.place_targets(day)
        self.clock(day, _READY)
        self.box.wait(lambda: self.state(day).get("targets"), f"{day} 매매가 목표를 받지 않았다")
        self.clock(day, _ASK)
        self.box.wait(lambda: self.state(day).get("confirmation") or self.state(day).get("order"), f"{day} 승인을 묻지 않았다")
        if "request_id" not in (self.state(day).get("confirmation") or {}):
            return False
        self.box.wait(lambda: any(is_of(day, text) for text in self.texts()), f"{day} 승인 글이 텔레그램에 가지 않았다")
        return True

    def answered(self, day: date) -> None:
        """정한 단추의 답이 폴더에 적힐 때까지."""
        name = self.state(day)["confirmation"]["request_id"]
        self.box.wait((self.box.telegram / "answers" / f"{name}.json").exists, f"{day} 단추의 답이 오지 않았다")

    def ordered(self, day: date, *words: str) -> bool:
        """개장 뒤의 주문 단계가 끝날 때까지. 그날의 글에 words가 모두 있는 것이 텔레그램에 갔으면 참이다."""
        self.clock(day, _ORDER)
        self.box.wait(
            lambda: (self.state(day).get("order") or {}).get("status") in ("done", "skipped"), f"{day} 주문 단계가 끝나지 않았다", 180
        )
        self.gather()
        try:
            self.box.wait(lambda: any(is_of(day, text) and all(word in text for word in words) for text in self.texts()), "", _TELLING)
        except BoxRefused:
            return False  # 말하지 않은 것도 이 줄의 결과다
        return True

    def status(self, *, is_trial: bool) -> str | None:
        """마지막 진짜 회차의 상태. 없으면 시험 회차를 보는 줄에서만 마지막 시험 회차의 것이다."""
        made = sorted(self.results, key=lambda item: datetime.fromisoformat(item["at"]))
        chosen = [item for item in made if not item["dry_run"]] or (made if is_trial else [])
        return str(chosen[-1]["status"]) if chosen else None

    def lock(self) -> str | None:
        """지금의 잠금. 읽을 수 없으면 `unreadable`이다. 엔진의 읽기를 그대로 쓴다."""
        try:
            found = LiveStop(self.box.account)._read()
        except LivePermitError:
            return "unreadable"
        return None if found is None else str(found["status"])


def is_of(day: date, text: str) -> bool:
    """그날을 말하는 글인지.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    return f"{day.month}월 {day.day}일" in text or day.isoformat() in text


# ---- 줄 ----------------------------------------------------------------------------------

Faults = Mapping[str, Sequence[Mapping[str, Any]]]


@dataclass(frozen=True, slots=True, kw_only=True)
class Step:
    """줄 하나를 돌리는 법. play는 checks를 돌려주고, faults는 그 줄의 날들에 두 가짜 서버가 할 일이다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """

    play: Callable[[Play], Mapping[str, bool]]
    days: int = 1
    faults: Callable[[Sequence[date]], Faults] = lambda days: {}


def _look(play: Play) -> dict[str, bool]:
    adopted = [item for item in OrderJournal(play.box.account.folder).records() if item["type"] == "adopted"]
    if not adopted or not play.box.account.account_file.exists():
        if play.box.now().date() != play.days[0]:
            play.clock(play.days[0], _START)
        play.permit(PermitLevel.READ)
        raise PersonTurn(PERSON["look"])
    cash = [Decimal(item["cash"]) for item in adopted[-1]["snapshot"]["balances"] if item["currency"] == "KRW"]
    return {"adopted": True, "cash_equal": cash == [Decimal(CASH)]}


def _approval_none(play: Play) -> dict[str, bool]:
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    return {"reason_told": play.morning(day) and play.ordered(day, "기한까지 답이 없어서", "주문하지 않아요")}


def _direct_not_approved(play: Play) -> dict[str, bool]:
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    play.place_targets(day, is_told=False)
    play.clock(day, _ORDER)
    # 묻지 않은 날에 터미널에서 주문 명령을 바로 부른 것과 같다.
    play.box.execute("trading", *_TOOL.split(), "run", "--targets", f"/targets/{day}.json")
    return {}


def _broken_look(play: Play) -> bool:
    """승인한 날의 회차가 개장 뒤의 첫 조회에서 멈춘다. 그 까닭을 텔레그램으로 말했으면 참이다."""
    day = play.days[0]
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    if not play.morning(day):
        return False
    play.answered(day)
    return play.ordered(day, "주문 결과: broker_error", "메시지: ")


def _missing_field(play: Play) -> dict[str, bool]:
    _broken_look(play)
    return {}


def _free_look(play: Play) -> dict[str, bool]:
    is_told = _broken_look(play)
    # 다음 거래일에 사람이 아무것도 하지 않아도 다시 묻는다.
    return {"reason_told": is_told, "next_day_continues": play.morning(play.days[1]) and play.lock() is None}


def _approved_with(name: str, call: str, **fault: Any) -> Callable[[Sequence[date]], Faults]:
    """첫날의 승인을 누르고, 개장 뒤의 조회에 고장 하나를 계속 낸다."""

    def make(days: Sequence[date]) -> Faults:
        day = days[0].isoformat()
        press = {"call": "getUpdates", "date": day}
        after_open = {"call": call, "date": day, "not_before": "09:00", "times": "always"}
        return {
            "telegram": [{"name": f"{name}-approve", "when": press, "do": "press", "choice": "approve", "request": "live-"}],
            "kis": [{"name": name, "when": after_open, **fault}],
        }

    return make


# 만든 줄. 나머지는 사람의 차례(PERSON)이거나 아직 만들지 않았다.
STEPS = {
    "look": Step(play=_look),
    "approval_none": Step(play=_approval_none),
    "direct_not_approved": Step(play=_direct_not_approved),
    "missing_field": Step(play=_missing_field, faults=_approved_with("missing-field", "balance", do="drop_field", field="output2")),
    "free_look": Step(play=_free_look, days=2, faults=_approved_with("look-fails", "query", do="http_error")),
}


# ---- 바퀴 --------------------------------------------------------------------------------


def make_plan(calendar: MarketCalendar, names: Sequence[str], at: datetime) -> dict[str, list[date]]:
    """줄마다 쓸 거래일. 표의 차례대로 하루도 겹치지 않게 준다. 07:00을 지나 시작하면 다음 날부터다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    local = at.astimezone(SEOUL)
    day = local.date() if local.time() < _START else local.date() + timedelta(days=1)
    plan = {}
    for name in names:
        wanted: list[date] = []
        while len(wanted) < (STEPS[name].days if name in STEPS else 1):
            if calendar.is_trading_day(day):
                wanted.append(day)
            day += timedelta(days=1)
        plan[name] = wanted
    return plan


def start(
    box: Box, run: str, image: str, gpu: str, *, at: datetime, environ: Mapping[str, str], wanted: Sequence[str] | None = None
) -> None:
    """바퀴의 줄과 날과 고장을 정하고 상자를 띄운다. 이미 시작한 바퀴면 정해 둔 것으로 이어서 띄운다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    table = list(rows_of(Round.OFF))
    if unknown := set(wanted or ()) - set(table):
        raise BoxRefused(f"가 바퀴에 없는 줄이다: {', '.join(sorted(unknown))}")
    box.check(environ, now=datetime.now(SEOUL))  # 막이 먼저다. 걸리면 이미지의 번호도 읽지 않는다.
    observed = box.root / RUNS_FOLDER / run / OBSERVED
    if lines := _lines(observed):
        if lines[-1]["type"] == "finished":
            raise BoxRefused("이미 끝난 바퀴다. 다른 이름으로 시작한다")
        box.start(run, image, gpu, at=at, environ=environ)
        return
    holidays = box.root / "holidays.json"
    calendar = MarketCalendar(holidays if holidays.exists() else Path(__file__).resolve().parents[1] / "market-days-kr.json")
    plan = make_plan(calendar, [name for name in table if wanted is None or name in wanted], at)
    faults: dict[str, list[Mapping[str, Any]]] = {"kis": [], "telegram": []}
    for name, days in plan.items():
        for server, items in (STEPS[name].faults(days) if name in STEPS else {}).items():
            faults[server] += items
    found, release = read_image_release(image)
    is_new = box.start(run, image, gpu, at=at, environ=environ, faults=faults)
    try:
        if not is_new:
            raise BoxRefused("이 이름의 바퀴에 앞의 장부가 남아 있다. 다른 이름으로 시작한다")
        _write(_plan_file(box, run), json.dumps({name: [day.isoformat() for day in days] for name, days in plan.items()}))
        _add(observed, {
            "type": "started", "format": "roboframework.rehearsal-run", "format_version": 1, "run": run, "round": Round.OFF.value,
            "image": found, "release": release, "at": box.now().isoformat(),
        })  # fmt: skip
    except BaseException:
        box.stop()
        raise


def run(box: Box, name: str, image: str, *, environ: Mapping[str, str]) -> int:
    """남은 줄을 차례로 돌린다. 사람의 차례면 칠 것을 말하고 EXIT_PERSON, 만들지 않은 줄이면 BoxRefused다. 다 돌면 끝 줄을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    record = box.root / RUNS_FOLDER / name
    observed, requests = record / OBSERVED, record / "requests.jsonl"
    lines = _lines(observed)
    if not lines or lines[-1]["type"] == "finished":
        raise BoxRefused("시작한 바퀴가 아니거나 이미 끝났다")
    found, release = read_image_release(image)
    if (found, release) != (lines[0]["image"], lines[0]["release"]):
        raise BoxRefused("시작한 때의 이미지가 아니다")
    done = {line["row"] for line in lines if line["type"] == "row"}
    for row, days in json.loads(_plan_file(box, name).read_text(encoding="utf-8")).items():
        if row in done:
            continue
        if (problem := quiet_problem(datetime.now(SEOUL))) is not None:
            raise BoxRefused(problem)
        if row not in STEPS and row not in PERSON:
            raise BoxRefused(f"{row}은 아직 만들지 않은 줄이다. 여기까지의 결과는 남아 있다")
        marker = box.inner / f"before-{name}-{row}"
        try:
            if row not in STEPS:
                raise PersonTurn(PERSON[row])
            if not marker.exists():
                # 앞 줄의 끝에 적은 번호를 옮기지 않고 장부를 다시 읽는다. 사람이 친 명령의 요청도 이 줄의 것이다.
                _write(marker, str(len(_lines(requests))))
            play = Play(box, record, [date.fromisoformat(day) for day in days], found, release, environ)
            checks = dict(STEPS[row].play(play))
        except PersonTurn as turn:
            print(f"{row}: 사람의 차례다. 이 도구는 치지 않는다. 터미널에서 직접 친 뒤 rows를 다시 부른다.")
            print(f"  docker exec -it {box.container('trading')[:12]} {turn}")
            return EXIT_PERSON
        last = _settled(box, requests)
        play.gather()
        status, lock = play.status(is_trial=row in _TRIAL_ROWS), play.lock()
        _add(observed, {
            "type": "row", "row": row, "requests_before": int(marker.read_text(encoding="utf-8")), "last_request": last,
            "status": status, "lock": lock, "checks": checks,
        })  # fmt: skip
        print(f"{row}: status {status}, lock {lock}, checks {checks}, 요청 {last}번까지")
    _add(observed, {"type": "finished", "at": box.now().isoformat()})
    print("정한 줄을 다 돌렸다. 판정은 python -m roboframework.trading.practice judge로 한다.")
    return 0


def _plan_file(box: Box, run: str) -> Path:
    return box.inner / f"plan-{run}.json"


def _settled(box: Box, requests: Path) -> int:
    """도는 명령이 없고 장부가 더 늘지 않을 때의 마지막 번호. 다음 줄에 이 줄의 요청이 섞이지 않게 한다."""
    count = -1

    def is_quiet() -> bool:
        nonlocal count
        before, count = count, len(_lines(requests))
        return not box.busy() and before == count

    box.wait(is_quiet, "요청이 멎지 않는다")
    return count


def _lines(path: Path) -> list[dict[str, Any]]:
    """끝맺은 줄만. 쓰는 중인 마지막 줄은 다음에 읽는다."""
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in content.split(b"\n")[:-1]]


def _add(path: Path, line: Mapping[str, Any]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "ab") as file:
        file.write(json.dumps(line, ensure_ascii=False).encode() + b"\n")
        file.flush()
        os.fsync(file.fileno())
