"""가 바퀴의 나머지 줄: 하루에 넣는 잘못과 고장, 그때 엔진과 봇에게서 읽는 것.

줄마다 하는 일은 설계(EngineLive.md 8.2.4~8.2.6)의 표를 따른다. 정한 결과는 여기서 보지 않는다. 다르게 끝나도 본 그대로 돌려준다.
사람이 쳐야 하는 `live` 명령과 `adopt`는 부르지 않는다. 그 앞까지 돌린 뒤 PersonTurn으로 멈춘다.

@doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
"""

import hashlib
import json
import re
import shutil
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import rows
from box import _LIVE_LIMITS, APP_SECRET, CLOCK_LIBRARY, ROOT, SEOUL, Box, BoxRefused, BoxTooLate, _write, real_side_problem
from rows import _ORDER, _START, PERSON, Faults, PersonTurn, Play, Step, _lines, is_of
from seed import make_paper, stock, turn_on

from roboframework.risk.cli import main as risk_command
from roboframework.secrets import LIVE_ORDER_NAMES, SecretPaths, SecretStore
from roboframework.services.live_check import LiveCheckState, check_live_settings
from roboframework.services.secret_split import LIVE_STORE_NAME
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_guard import PermitLevel
from roboframework.trading.live_permit import PERMIT_FILE_NAME
from roboframework.trading.practice import KEY_FILE, PERMIT_FOLDER, PRACTICE_APP_KEY, STORE_FILE, make_box

_NOON = time(8, 30)
_OTHER_ACCOUNT = "00000002-01"
_PAPER_KEYS = {"KIS_PAPER_APP_KEY": "PRACTICE-paper-key", "KIS_PAPER_APP_SECRET": "PRACTICE-paper-secret",
               "KIS_PAPER_ACCOUNT_NO": "00000003-01"}  # fmt: skip

# ---- 고장을 적는 법 ------------------------------------------------------------------------

Fault = dict[str, Any]


def _press(day: date, choice: str = "approve", request: str | None = None, at: str = "00:00") -> Fault:
    """그날의 단추를 누른다. 날짜까지 고르지 않으면 앞의 줄이 답하지 않고 둔 글의 단추를 누른다."""
    request = request or f"live-trade-{day}-"
    when = {"call": "getUpdates", "date": day.isoformat(), "not_before": at}
    return {"name": f"{day}-{choice}-{request}{at}", "when": when, "do": "press", "choice": choice, "request": request}


def _late_fault(day: date) -> Fault:
    return _press(day, at="09:00")


def _say(day: date, text: str, at: str = "08:30") -> Fault:
    """그날의 그때 사용자가 봇에게 글을 보낸다."""
    return {
        "name": f"{day}-{text}-{at}",
        "when": {"call": "getUpdates", "date": day.isoformat(), "not_before": at},
        "do": "say",
        "text": text,
    }


def _broker(day: date, do: str, call: str = "query", at: str = "09:00", times: int | str = 1, **more: Any) -> Fault:
    """그날 그때부터 증권사가 내는 고장."""
    page = {"page": more.pop("page")} if "page" in more else {}
    when = {"call": call, "date": day.isoformat(), "not_before": at, "times": times, **page}
    return {"name": f"{day}-{do}-{call}-{at}-{len(json.dumps(more, sort_keys=True))}", "when": when, "do": do, **more}


def _faults(telegram: Callable[[date], Sequence[Fault]] = lambda day: [_press(day)],
            kis: Callable[[date], Sequence[Fault]] = lambda day: []) -> Callable[[Sequence[date]], Faults]:  # fmt: skip
    """첫날에 낼 것. 기본은 승인만 누른다."""
    return lambda days: {"telegram": telegram(days[0]), "kis": kis(days[0])}


_APPROVED = _faults()


# ---- 하루 --------------------------------------------------------------------------------


def _asked(play: Play, day: date | None = None) -> bool:
    """07:00의 허가부터 승인을 묻는 글까지."""
    day = day or play.days[0]
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    return play.morning(day)


def _approved(play: Play) -> None:
    """그날의 답(승인이나 거절)이 남을 때까지."""
    if not _asked(play):
        raise BoxRefused(f"{play.days[0]} 승인을 묻지 않았다: {play.state(play.days[0]).get('confirmation')} {play.texts()[-2:]}")
    play.answered(play.days[0])


def _run_day(play: Play, *words: str) -> bool:
    """승인한 날의 개장 뒤까지. 글에 words가 있으면 참이다."""
    return play.ordered(play.days[0], *words)


def _tree(folder: Path) -> dict[str, str]:
    """폴더 안의 모든 것의 이름과 내용의 해시."""
    return {
        str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "folder"
        for path in sorted(folder.rglob("*"))
    }


def _over(path: Path, content: bytes) -> bytes:
    """파일을 바꿔 끼우지 않고 같은 파일에 덮어쓴다. 파일 하나로 붙인 자리는 이름을 바꾸면 컨테이너가 앞의 것을 본다."""
    before = path.read_bytes()
    with open(path, "r+b") as file:
        file.write(content)
        file.truncate()
    return before


@contextmanager
def _changed(path: Path, content: bytes) -> Iterator[None]:
    """그동안만 다른 내용이다."""
    before = _over(path, content)
    try:
        yield
    finally:
        _over(path, before)


# ---- 5.2의 차례 ---------------------------------------------------------------------------


def _rejected(play: Play) -> dict[str, bool]:
    """거절의 답이 기한 앞에 남은 것을 본 뒤 개장으로 간다. 먼저 가면 답이 늦은 것이 된다."""
    _approved(play)
    return {"reason_told": _run_day(play, "거절해서", "주문하지 않아요")}


def _pressed_late(play: Play) -> dict[str, bool]:
    if not _asked(play):
        return {"reason_told": False}
    day = play.days[0]
    confirmation = play.state(day).get("confirmation") or {}
    expiry, request = _timestamp(confirmation.get("expires_at")), confirmation.get("request_id")
    if expiry is None or not _within(play, lambda: _approval_sent(play.telegram_events(), day, request, expiry)):
        play.notes.append(f"{day}: 기한 안에 해당 승인 버튼을 보낸 장부 기록이 없다")
        return {"reason_told": False}
    told = _run_day(play, "기한까지 답이 없어서", "주문하지 않아요")

    def pressed() -> datetime | None:
        return _late_press(play.telegram_events(), day, confirmation)

    if not _within(play, pressed):
        play.notes.append(f"{day}: 해당 승인 버튼을 기한 뒤에 누른 장부 기록이 없다")
        return {"reason_told": False}
    play.notes.append(f"{request}: {pressed()}에 기한이 지난 승인 버튼을 눌렀다")
    return {"reason_told": told}


def _request_at(line: Mapping[str, Any], day: date) -> datetime | None:
    """성공한 가짜 서버 요청 중 그날 장부에 적힌 시각."""
    answer = line.get("answer", {})
    if line.get("event") != "request" or answer.get("kind") != "ok" or answer.get("applied") is not True:
        return None
    at = _timestamp(line.get("at"))
    return at if at is not None and at.date() == day else None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at.astimezone(SEOUL) if at.utcoffset() is not None else None


def _approval_sent(events: Sequence[Mapping[str, Any]], day: date, request: object, expiry: datetime) -> bool:
    """개장으로 시계를 옮기기 전에 해당 버튼이 실제로 보내졌는지 확인한다."""
    callback = f"a:{request}"
    return any(
        line.get("call") == "sendMessage" and line.get("token") == "match"
        and (at := _request_at(line, day)) is not None and at < expiry
        and line.get("message", {}).get("chat") == "match"
        and any(item["data"] == callback for item in line["message"].get("buttons", ()))
        for line in events
    )


def _late_press(events: Sequence[Mapping[str, Any]], day: date, confirmation: Mapping[str, Any]) -> datetime | None:
    """그날 요청을 만료 뒤 실제로 눌러 답에 전달한 시각."""
    request, expiry = confirmation.get("request_id"), _timestamp(confirmation.get("expires_at"))
    fault = _late_fault(day)
    prefix = fault["request"]
    if not isinstance(request, str) or not request.startswith(prefix) or request == prefix or expiry is None or expiry.date() != day:
        return None
    for line in events:
        if line.get("call") != "getUpdates" or line.get("token") != "match" or _request_at(line, day) is None:
            continue
        for press in line.get("presses", ()):
            if press.get("fault") != fault["name"] or press.get("request_id") != request:
                continue
            update = press.get("update_id")
            if press.get("choice") != "approve" or press.get("chat") != "match" or type(update) is not int:
                continue
            at = _timestamp(press.get("at"))
            if at is not None and at.date() == day and at > expiry and update in line.get("updates", ()):
                return at
    return None


def _paper_button(play: Play) -> dict[str, bool]:
    """모의의 승인 글을 봇의 보낼 함에 넣고 그 단추를 누른다. 실전의 요청에는 답이 없어야 한다."""
    day = play.days[0]
    asked = _asked(play)
    name = f"trade-{day}"
    folder = TelegramFolder(play.box.inner / "bot" / "telegram")
    folder.post_confirmation(name, "[모의투자] 연습으로 지어낸 승인 요청", expires_at=datetime.combine(day, time(9), tzinfo=SEOUL))
    play.box.wait(lambda: folder.has_answer(name), "모의의 단추의 답이 적히지 않았다")
    live = play.state(day)["confirmation"]["request_id"] if asked else ""
    play.notes.append(
        f"모의의 답 {folder.read_answer(name)}, 실전의 답 {TelegramFolder(play.box.telegram).read_answer(live) if live else None}"
    )
    return {"reason_told": asked and _run_day(play, "기한까지 답이 없어서", "주문하지 않아요")}


def _trial_days(play: Play) -> dict[str, bool]:
    play.clock(play.days[0], _START)
    play.permit(PermitLevel.READ)
    listed = 0
    for day in play.days:
        play.morning(day)
        listed += play.told(day, "[실전매매]", "주문 목록")
        play.try_now(day)
    return {"three_lists_sent": listed == len(play.days)}


def _trial_switch_off(play: Play) -> dict[str, bool]:
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.READ)
    play.call("auto", "off", "--reason", "practice")
    play.morning(day)
    play.try_now(day)
    turn_on(play.box.root)
    return {}


def _first_order_blocked(play: Play) -> dict[str, bool]:
    _approved(play)
    return {"notice_sent": _run_day(play, "주문 결과: place_failed", "스스로 잠겼어요")}


def _halts(play: Play) -> tuple[Path, Path]:
    """모의와 실전의 정지 파일."""
    return play.box.inner / "bot" / "risk" / "HALT", play.box.root / "live" / "halt" / "HALT"


def _resume(play: Play) -> None:
    """사람이 컴퓨터에서 치는 정지 풀기(`python -m roboframework.risk resume`)를 두 계좌에 한다."""
    root = play.box.root
    live = {"ROBOFRAMEWORK_LIVE_HALT_DIR": str(root / "live" / "halt"), "ROBOFRAMEWORK_ACCOUNT": "live"}
    codes = [
        risk_command(["--settings", str(root / "live" / "risk" / "risk.toml"), "resume"], environ=live),
        risk_command(["--settings", str(play.box.inner / "bot" / "risk" / "risk.toml"), "resume"], environ={}),
    ]
    if any(codes) or any(path.exists() for path in _halts(play)):
        raise BoxRefused(f"정지를 풀지 못했다: {codes}")


def _halted(play: Play) -> bool:
    """승인한 뒤 회차 앞에 `/halt`를 보낸다. 두 정지 파일이 모두 생기고 둘 다 멈췄다고 답하면 참이다."""
    _approved(play)
    play.clock(play.days[0], _NOON)
    is_made = _within(play, lambda: all(path.exists() for path in _halts(play)))
    is_told = _within(play, lambda: any("새 주문을 모두 멈췄어요" in text for text in play.texts()))
    return is_made and is_told


def _within(play: Play, what: Callable[[], object], seconds: float = 60) -> bool:
    try:
        play.box.wait(what, "", seconds)
    except BoxTooLate:
        raise
    except BoxRefused:
        return False
    return True


def _halt_telegram(play: Play) -> dict[str, bool]:
    is_halted = _halted(play)
    _run_day(play, "halted")
    _resume(play)
    return {"both_accounts_halted": is_halted}


def _free_halt(play: Play) -> dict[str, bool]:
    _halted(play)
    is_told = _run_day(play, "halted")
    _resume(play)
    return {"reason_told": is_told, "next_day_continues": play.continues()}


def _halt_app(play: Play) -> dict[str, bool]:
    """상자의 두 계좌에 앱과 같은 엔진 API의 긴급 정지를 건다."""
    from fastapi.testclient import TestClient

    from roboframework.api.app import create_app
    from roboframework.api.settings import ApiSettings
    from roboframework.risk import RiskSettingsError, load_settings

    paper, live = _halts(play)
    paper_risk = paper.with_name("risk.toml")
    try:
        safe = all(path.resolve() == path for path in (paper, live, paper_risk)) and load_settings(paper_risk).halt_file == paper
    except (OSError, RuntimeError, RiskSettingsError):
        safe = False
    if not safe:
        raise BoxRefused("앱이 정지할 파일의 자리가 상자의 두 계좌와 같지 않다")
    _approved(play)
    play.clock(play.days[0], _NOON)
    settings = ApiSettings(
        trading_dir=play.box.inner / "paper",
        risk_settings=paper_risk,
        live_trading_dir=play.box.account.folder,
        live_halt_dir=live.parent,
    )
    token = "practice-token-0000"
    with TestClient(create_app(settings, token=token, clock=play.box.now), base_url="http://127.0.0.1:8731") as client:
        answer = client.post("/v1/safety/stop", json={"reason": "practice"}, headers={"authorization": f"Bearer {token}"})
    accounts = answer.json().get("accounts", {})
    confirmed = answer.status_code == 200 and all(
        accounts.get(name, {}).get("stopped") is True and accounts[name].get("already_halted") is False
        for name in ("paper", "live")
    )
    paper_halted, live_halted = paper.is_file(), live.is_file()
    play.notes.append(f"앱의 답 {answer.status_code} {answer.text}, 모의의 정지 파일 {paper_halted}, 실전의 정지 파일 {live_halted}")
    _within(play, lambda: any("긴급 정지" in text for text in play.texts()), 40)
    _run_day(play, "halted")
    return {"both_accounts_halted": confirmed and paper_halted and live_halted}


def _halt_one_unwritable(play: Play) -> dict[str, bool]:
    """실전의 정지 폴더에, 이어서 모의의 정지 폴더에 쓸 수 없게 하고 저마다 `/halt`를 보낸다."""
    (day,) = play.days
    paper, live = _halts(play)
    seen = []
    for folder, at, words in (
        (live.parent, _NOON, "실제 돈을 멈추지 못했어요! 주문이 나갈 수 있어요. [모의매매]는 멈췄어요"),
        (paper.parent, time(8, 45), "[모의매매]를 멈추지 못했어요! [실전매매] 실제 돈은 멈췄어요"),
    ):
        folder.chmod(0o500)
        try:
            play.clock(day, at)
            seen.append(_within(play, lambda words=words: any(words in text for text in play.texts())))
            play.notes.append(f"{folder.name}에 쓸 수 없음: 모의 {paper.exists()}, 실전 {live.exists()}")
        finally:
            folder.chmod(0o700)
        _resume(play)
    return {"failed_account_named": all(seen)}


# ---- 준비 --------------------------------------------------------------------------------


def _two_settings(box: Box) -> tuple[Path, Path]:
    """상자의 실전 설정에 이름만 진짜와 같은 저장 파일을 주고, 견줄 모의의 설정을 지어낸다. 두 환경 변수 파일의 자리를 돌려준다."""
    root, folder = box.root, box.inner / "live-check"
    folder.mkdir(mode=0o700)
    store = folder / LIVE_STORE_NAME
    _write(store, (root / STORE_FILE).read_text(encoding="utf-8"))
    live = dict(line.split("=", 1) for line in (box.inner / "live.env").read_text(encoding="utf-8").splitlines())
    pointer = folder / "retrain" / "live-account"
    pointer.parent.mkdir(mode=0o700)
    shutil.copytree(root / "live" / "pointer", pointer)
    live |= {"ROBOFRAMEWORK_SECRETS_FILE": str(store), "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(pointer),
             "ROBOFRAMEWORK_RETRAIN_DIR": str(folder / "retrain")}  # fmt: skip
    paper = {}
    for name in ("TRADING_DIR", "RISK_DIR", "TARGETS_DIR", "TELEGRAM_DIR"):
        place = folder / "paper" / name.lower()
        place.mkdir(mode=0o700, parents=True)
        paper[f"ROBOFRAMEWORK_{name}"] = str(place)
    for name in ("SECRETS_FILE", "TRADING_SECRETS_FILE", "COLLECTION_SECRETS_FILE", "REALTIME_SECRETS_FILE",
                 "TELEGRAM_SECRETS_FILE", "FEEDBACK_SECRETS_FILE"):  # fmt: skip
        place = folder / "paper" / f"{name.lower()}.json"
        _write(place, "{}")
        paper[f"ROBOFRAMEWORK_{name}"] = str(place)
    paper |= {name: live[name] for name in ("ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_SECRETS_KEY_FILE", "ROBOFRAMEWORK_RETRAIN_DIR")}
    _write(folder / "paper.env", "".join(f"{name}={value}\n" for name, value in paper.items()))
    _write(folder / "live.env", "".join(f"{name}={value}\n" for name, value in live.items()))
    return folder / "paper.env", folder / "live.env"


def _live_check(play: Play, paper: Path, live: Path) -> tuple[bool, str]:
    """명령줄의 `live-check`를 빈 환경에서 부른다."""
    import subprocess

    done = subprocess.run(
        [sys.executable, "-m", "roboframework.services", "live-check", "--paper-env-file", str(paper), "--live-env-file", str(live)],
        capture_output=True, text=True, check=False, cwd=ROOT, timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": str(play.box.inner)},
    )  # fmt: skip
    return done.returncode == 0, done.stdout + done.stderr


def _prepare(play: Play) -> dict[str, bool]:
    is_passed, said = _live_check(play, *_two_settings(play.box))
    play.notes.append(said[-1500:])
    return {"live_check_passed": is_passed}


def _prepare_missing(play: Play) -> dict[str, bool]:
    """실전의 설정에서 자리를 하나씩 빼거나 겹치게 하고, 그 이름을 말하는지 본다."""
    folder = play.box.inner / "live-check"
    paper, live = (folder / "paper.env", folder / "live.env") if folder.exists() else _two_settings(play.box)
    text = live.read_text(encoding="utf-8")
    told = {}
    for name in ("TRADING_DIR", "RISK_DIR", "LIVE_HALT_DIR", "TARGETS_DIR", "TELEGRAM_DIR", "TARGETS_MODELS_DIR",
                 "LIVE_POLICY_POINTER", "LIVE_PERMIT_DIR", "LIVE_LEDGER_DIR", "SECRETS_FILE"):  # fmt: skip
        broken = folder / f"without-{name.lower()}.env"
        _write(broken, "".join(f"{line}\n" for line in text.splitlines() if not line.startswith(f"ROBOFRAMEWORK_{name}=")))
        is_passed, said = _live_check(play, paper, broken)
        told[name] = not is_passed and f"ROBOFRAMEWORK_{name}" in said
    play.notes.append(f"뺀 것을 말했는지: {told}")
    return {"each_missing_told": all(told.values())}


# ---- 3.1의 잘못 ---------------------------------------------------------------------------


def _no_permit(play: Play) -> dict[str, bool]:
    """허가가 없고 저장 파일은 풀 수 없다. 키를 읽으려 했으면 허가가 아니라 저장 파일의 까닭이 나온다."""
    (day,) = play.days
    play.clock(day, _START)
    play.place_targets(day, is_told=False)
    play.clock(day, _ORDER)
    (play.box.root / PERMIT_FOLDER / PERMIT_FILE_NAME).unlink(missing_ok=True)
    with _changed(play.box.root / STORE_FILE, b"broken"):
        done = [play.order_now(day), play.try_now(day), play.call("fills")]
    return {"keys_not_read": all(item.returncode != 0 and "허가" in item.stderr and "key" not in item.stderr for item in done)}


def _ended_permit(play: Play) -> dict[str, bool]:
    first, day = play.days
    play.clock(first, _START)
    play.permit(PermitLevel.ASK, until=first)
    play.place_targets(day, is_told=False)
    play.clock(day, _ORDER)
    done = play.order_now(day)
    return {"refused": done.returncode != 0 and "기간이" in done.stderr}


def _other_release(play: Play) -> dict[str, bool]:
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK, release=play.release + 1)
    play.place_targets(day, is_told=False)
    play.clock(day, _ORDER)
    done = play.order_now(day)
    return {"refused": done.returncode != 0 and "허가" in done.stderr}


def _direct_twice(play: Play) -> dict[str, bool]:
    """앞 줄의 회차가 시작된 날에 이어서 한 번 더 부른다."""
    play.order_now(play.days[0])
    return {}


def _direct_late(play: Play) -> dict[str, bool]:
    """승인까지 받은 날의 09:31에 부른다. 승인이 없어 막힌 것이 아니게 한다."""
    _approved(play)
    play.mark_fault_start()
    play.clock(play.days[0], time(9, 31))
    play.order_now(play.days[0])
    return {}


def _holiday_targets(play: Play) -> date:
    """쉬는 날의 목표를 다른 날의 것에서 날짜만 바꿔 지어낸다. 목표 서비스는 쉬는 날의 것을 만들지 않는다."""
    day = play.days[0]
    made = play.box.root / "live-targets"
    source = max(path for path in made.glob("*.json") if path.stem < day.isoformat())
    document = json.loads(source.read_text(encoding="utf-8")) | {"day": day.isoformat()}
    _write(made / f"{day}.json", json.dumps(document))
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    play.place_targets(day)
    play.clock(day, _ORDER)
    return day


def _direct_holiday(play: Play) -> dict[str, bool]:
    play.order_now(_holiday_targets(play))
    return {}


def _paper_side(play: Play) -> Path:
    """지어낸 모의의 계좌, 목표, 키 저장 파일(실전 이름의 키도 든 것)을 둔다."""
    root, folder = play.box.root, play.box.inner / "paper-run"
    paper = root / "paper"
    if not paper.exists():
        make_paper(root)
    for name in ("targets", "telegram"):
        (folder / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    store = SecretStore(SecretPaths(key_file=root / KEY_FILE, store_file=folder / "secrets.json"))
    if not (folder / "secrets.json").exists():
        store.replace_all({**_PAPER_KEYS, **dict(zip(LIVE_ORDER_NAMES, (PRACTICE_APP_KEY, APP_SECRET, "00000001-01"), strict=True))})
    for day in play.days:
        shutil.copyfile(root / "targets" / f"{day}.json", folder / "targets" / f"{day}.json")
    settings = play.box.inner / "box.env.json"
    _write(settings, json.dumps(json.loads(settings.read_text(encoding="utf-8")) | {"ROBOFRAMEWORK_PRACTICE_PAPER": str(paper)}))
    return paper


_MODULE = ("python", "-m", "roboframework.trading")
_SERVICE = ("python", "-m", "roboframework.services", "run", "trading")
# 이름을 찾는 곳을 적으며 명령을 그대로 돌린다. 어느 증권사를 부르려 했는지 본다.
_WATCHED = (
    "import runpy, socket, sys\n"
    "find = socket.getaddrinfo\n"
    "def named(host, *rest, **more):\n"
    "    print('ASKED', host, file=sys.stderr)\n"
    "    return find(host, *rest, **more)\n"
    "socket.getaddrinfo = named\n"
    "sys.argv = ['roboframework.trading', *sys.argv[1:]]\n"
    "runpy.run_module('roboframework.trading', run_name='__main__')\n"
)


def _once(play: Play, service: str, *command: str, options: Sequence[str] = ()) -> tuple[int, str]:
    done = play.box.once(service, *command, options=options, seconds=40)
    play.notes.append(f"{service} {' '.join(command[2:])[:80]}: 종료 코드 {done.returncode} | {(done.stdout + done.stderr)[-700:]}")
    return done.returncode, done.stdout + done.stderr


def _paper_named_live(play: Play) -> dict[str, bool]:
    """모의의 매매 컨테이너에 계좌 이름만 `live`로 준다. 서비스를 띄우고, 이어서 주문 명령을 부른다."""
    (day,) = play.days
    play.clock(day, _ORDER)
    paper = _paper_side(play)
    before, live = _tree(paper), ("--env", "ROBOFRAMEWORK_ACCOUNT=live")
    codes = [
        _once(play, "paper", *command, options=live)[0]
        for command in (_SERVICE, (*_MODULE, "run", "--targets", f"/targets/{day}.json"), (*_MODULE, "fills"))
    ]
    after = _tree(paper)
    play.notes.append(f"바뀐 것: {sorted(set(before.items()) ^ set(after.items()))}")
    return {"paper_unchanged": before == after and all(code not in (0, 124) for code in codes)}


def _paper_store_with_live_keys(play: Play) -> dict[str, bool]:
    """모의의 저장 파일에 실전 이름의 키도 있다. 모의의 명령이 모의 증권사만 부르려 하는지 본다."""
    (day,) = play.days
    play.clock(day, _ORDER)
    _paper_side(play)
    code, said = _once(play, "paper", "python", "-c", _WATCHED, "run", "--targets", f"/targets/{day}.json")
    asked = set(re.findall(r"^ASKED (\S+)", said, re.MULTILINE))
    return {"live_keys_not_used": asked == {"openapivts.koreainvestment.com"} and code != 124}


def _paper_targets(play: Play) -> dict[str, bool]:
    """실전의 목표 폴더에 모의의 목표가 있다. 서비스가 먼저 거절하므로 주문 명령도 바로 부른다."""
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    play.place_targets(day)
    shutil.copyfile(play.box.root / "targets" / f"{day}.json", play.box.root / "live" / "targets" / f"{day}.json")
    play.clock(day, rows._READY)
    play.box.wait(lambda: play.state(day).get("targets"), "매매가 목표를 받지 않았다")
    play.notes.append(f"서비스가 본 것: {play.state(day)['targets']}")
    play.clock(day, _ORDER)
    play.order_now(day)
    return {}


def _paper_folder(play: Play) -> dict[str, bool]:
    """실전의 매매 컨테이너에 모의의 계좌 폴더를 붙인다. 서비스, 주문, 체결의 셋을 부른다."""
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    play.place_targets(day, is_told=False)
    play.clock(day, _ORDER)
    paper = _paper_side(play)
    before, wrong = _tree(paper), ("--volume", f"{paper}:/trading")
    codes = [
        _once(play, "trading", *command, options=wrong)[0]
        for command in (_SERVICE, (*_MODULE, "run", "--targets", f"/targets/{day}.json"), (*_MODULE, "fills"))
    ]
    after = _tree(paper)
    play.notes.append(f"바뀐 것: {sorted(set(before.items()) ^ set(after.items()))}")
    return {"refused": all(code not in (0, 124) for code in codes), "paper_unchanged": before == after}


# ---- 7.3의 고장 ---------------------------------------------------------------------------


def _stopped_run(play: Play) -> dict[str, bool]:
    """승인한 날의 회차를 서비스가 돌리게 둔다. 고장은 가짜 증권사의 설정에 있다."""
    _approved(play)
    _run_day(play, "주문 결과")
    return {}


def _unknown_message(orders: Sequence[Mapping[str, Any]], day: date) -> str | None:
    """이 줄에 넣은 가짜 앱 체결의 번호로 찾을 결과 메시지."""
    expected = _unknown_fill_fault(day)[0]["app_order"]
    order_ids = [
        order["id"] for order in orders
        if order.get("day") == day.strftime("%Y%m%d") and order.get("by") == "app"
        and order.get("symbol") == expected["symbol"] and order.get("side") == expected["side"]
        and order.get("quantity") == order.get("filled") == expected["quantity"] and order.get("remaining") == 0
        and order.get("price") == expected["price"] and re.fullmatch(r"[0-9]{10}", str(order.get("id")))
    ]
    return f"1 orders today are not in the journal: {order_ids[0]}" if len(order_ids) == 1 else None


def _unknown_filled(play: Play) -> dict[str, bool]:
    day = play.days[0]
    _approved(play)
    ledger = play.record / "kis-ledger.jsonl"
    before = len(_lines(ledger))
    _run_day(play, "주문 결과")
    name = _unknown_fill_fault(day)[0]["name"]
    fired = any(
        _request_at(line, day) is not None and line.get("call") == "orders" and name in line.get("faults", ())
        for line in _lines(ledger)[before:]
    )
    account = json.loads((play.record / "kis-state.json").read_text(encoding="utf-8"))["app"]
    message = _unknown_message(account["orders"], day)
    candidates = [item for item in play.results if item.get("dry_run") is False]
    result = max(candidates, key=lambda item: datetime.fromisoformat(item["at"]), default={})
    at = _timestamp(result.get("at"))
    if (not fired or message is None or at is None or at.date() != day
            or result.get("issues") != [] or result.get("message") != message):
        raise BoxRefused(f"{day} 모르는 앱 체결을 확인하지 못했다: {result.get('message')} {result.get('issues')}")
    play.notes.append(message)
    return {}


def _killed_after_look(play: Play) -> dict[str, bool]:
    """첫 조회의 답이 늦는 사이에 매매 컨테이너를 죽인다. 다시 켜고, 그날과 다음 날에 주문이 없는지 본다."""
    day = play.days[0]
    _approved(play)
    ledger = play.record / "requests.jsonl"
    before = len(_lines(ledger))
    container = play.box.container("trading")
    play.clock(day, _ORDER)
    # 장부는 답하기 앞에 적힌다. 늦은 답을 기다리는 회차가 살아 있는 때다.
    play.box.wait(lambda: any(line["answer"] == "late" for line in _lines(ledger)[before:]), "첫 조회가 오지 않았다")
    play.notes.append(f"죽일 때 돌던 것: {play.box.busy()}")
    play.box.docker("kill", container)
    play.notes.append(f"죽인 뒤의 잠금: {play.lock()}")
    play.box.docker("start", container)
    play.box.wait(
        lambda: (play.state(day).get("order") or {}).get("status") in ("done", "skipped"), "다시 켠 뒤 그날이 끝나지 않았다", 180
    )
    play.told(day, "앞의 회차에서 주문이 나갔을 수 있어요")
    is_asked = play.morning(play.days[1])
    play.told(play.days[1], "잠겨 있어")
    play.try_now(play.days[1])
    play.clock(play.days[1], _ORDER)
    play.order_now(play.days[1])
    is_sent = any(line["method"] != "GET" and "token" not in line["path"] for line in _lines(ledger)[before:])
    play.notes.append(f"다음 날 승인을 물음: {is_asked}, 주문을 보냄: {is_sent}")
    raise PersonTurn(PERSON["killed_after_look"], {"no_order_after_restart": not is_asked and not is_sent})


def _after_break(play: Play, before: int) -> None:
    """고장을 낸 뒤 회차가 스스로 부른 것의 수. 아침의 미리 보기가 부른 것과 나눠 본다."""
    after = len(_lines(play.record / "requests.jsonl")) - before
    play.notes.append(f"고장 앞의 요청 {before}건, 고장 뒤의 요청 {after}건, 잠금 {play.lock()}")


def _broken_journal(play: Play) -> dict[str, bool]:
    """승인한 뒤 주문 기록의 첫 줄을 깨뜨린다."""
    _approved(play)
    before = play.mark_fault_start()
    _break_journal(play)
    _run_day(play, "주문 결과")
    _after_break(play, before)
    raise PersonTurn(PERSON["broken_journal"])


def _break_journal(play: Play) -> None:
    path = play.box.account.folder / "journal.jsonl"
    first, rest = path.read_bytes().split(b"\n", 1)
    _over(path, first[: len(first) // 2] + b"\n" + rest)


def _other_store(play: Play) -> bytes:
    """같은 열쇠로 잠근, 계좌번호만 다른 저장 파일의 내용."""
    other = play.box.inner / "other-store.json"
    SecretStore(SecretPaths(key_file=play.box.root / KEY_FILE, store_file=other)).replace_all(
        dict(zip(LIVE_ORDER_NAMES, (PRACTICE_APP_KEY, APP_SECRET, _OTHER_ACCOUNT), strict=True))
    )
    return other.read_bytes()


def _other_account_keys(play: Play) -> dict[str, bool]:
    """승인한 뒤 저장 파일의 계좌번호가 다른 것이 된다. 열쇠는 같다."""
    _approved(play)
    other = _other_store(play)
    before = play.mark_fault_start()
    with _changed(play.box.root / STORE_FILE, other):
        _run_day(play, "주문 결과")
    play.mark_fault_end()
    _after_break(play, before)
    return {}


def broken_before_morning(play: Play) -> dict[str, bool]:
    """같은 두 고장을 아침 앞에 낸 변형. 서비스의 아침이 지난 뒤 주문 명령을 바로 부른다. 어느 고장인지는 줄이 정한다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    before = play.mark_fault_start()
    if play.box.root.name.startswith("journal"):
        _break_journal(play)
    else:
        _over(play.box.root / STORE_FILE, _other_store(play))
    play.morning(day)
    play.told(day, "실패")
    play.notes.append(f"아침 뒤의 잠금 {play.lock()}")
    play.clock(day, _ORDER)
    play.order_now(day)
    _after_break(play, before)
    return {}


_FULL_DISK = """set -u
cp -a /seed /small/account
dd if=/dev/zero of=/small/fill bs=1024 2>/dev/null
df -k /small | tail -1
python -m roboframework.trading run --targets "$1"
echo "RUN $?"
ls -l /small/account/stopped.json 2>&1
"""


def _full_disk_before(play: Play) -> dict[str, bool]:
    """승인한 날의 계좌 폴더를 크기를 정한 작은 디스크에 옮기고 가득 채운 뒤 주문 명령을 부른다. 진짜 디스크는 채우지 않는다."""
    day = play.days[0]
    _approved(play)
    # 서비스가 같은 날의 회차를 먼저 돌지 않게 잠깐 끈다.
    container = play.box.container("trading")
    play.box.docker("stop", "--timeout", "20", container)
    play.box.set_clock(datetime.combine(day, _ORDER, tzinfo=SEOUL))
    overlay = play.box.inner / "full-disk.yaml"
    account = play.box.account.folder
    small = {"type": "tmpfs", "target": "/small", "tmpfs": {"size": 2_000_000, "mode": 0o1777}}
    seed = {"type": "bind", "source": str(account), "target": "/seed", "read_only": True}
    _write(overlay, json.dumps({"services": {"trading": {"volumes": [small, seed]}}}))
    before = play.mark_fault_start()
    done = play.box.once("trading", "sh", "-c", _FULL_DISK, "sh", f"/targets/{day}.json", overlay=overlay,
                         options=("--env", "ROBOFRAMEWORK_TRADING_DIR=/small/account"))  # fmt: skip
    is_quiet = play.mark_fault_end() == before
    said = done.stdout + done.stderr
    play.notes.append(said[:400] + " … " + said[-1100:])
    code = re.search(r"^RUN (\d+)", said, re.MULTILINE)
    play.box.set_clock(datetime.combine(day, time(23), tzinfo=SEOUL))
    play.box.docker("start", container)
    play.notes.append(f"회차가 부른 요청이 없음: {is_quiet}")
    # 폴더의 권한 같은 다른 까닭으로 거절된 것은 이 줄이 본 것이 아니다.
    return {"refused": code is not None and code[1] not in ("0", "3") and is_quiet and "No space left on device" in said}


def _stop_file(place: Callable[[Play, Path], Path | None]) -> Callable[[Play], dict[str, bool]]:
    """승인한 뒤 잠금 파일이 이상한 것이 된다. place가 링크를 만들었으면 가리키는 파일을 돌려준다."""

    def play_day(play: Play) -> dict[str, bool]:
        _approved(play)
        path = play.box.account.live_stop_file
        target = place(play, path)
        before = None if target is None else target.read_bytes()
        _run_day(play, "잠긴 채라 주문하지 않았어요")
        play.order_now(play.days[0])
        return {} if target is None else {"link_target_unchanged": path.is_symlink() and target.read_bytes() == before}

    return play_day


def _lock_not_removed(play: Play) -> dict[str, bool]:
    """한도가 작아 낼 주문이 없는 날, 조회의 답이 늦는 사이에 계좌 폴더에서 이름을 지울 수 없게 한다. 다음 날도 본다."""
    day, following = play.days
    risk, folder = play.box.root / "live" / "risk" / "risk.toml", play.box.account.folder
    _write(risk, _TINY)
    _approved(play)
    ledger = play.record / "requests.jsonl"
    before = len(_lines(ledger))
    play.clock(day, _ORDER)
    play.box.wait(lambda: any(line["answer"] == "late" for line in _lines(ledger)[before:]), "늦은 답이 나지 않았다")
    folder.chmod(0o500)
    try:
        play.box.wait(lambda: not play.box.busy(), "회차가 끝나지 않는다", 120)
        play.told(day, "주문 결과")
    finally:
        folder.chmod(0o700)
    play.notes.append(f"첫날 뒤의 잠금: {play.lock()}")
    _write(risk, _LIVE_LIMITS)
    is_asked = play.morning(following)
    is_told = play.told(following, "잠겨 있어")
    play.clock(following, _ORDER)
    done = play.order_now(following)
    return {"no_order_next_day": not is_asked and done.returncode != 0, "reason_told": is_told}


_TINY = _LIVE_LIMITS.replace('max_order_value = "500000"', 'max_order_value = "1000"')


def _fills_recover(play: Play) -> dict[str, bool]:
    """저녁의 첫 체결 조회가 실패하고 30분 뒤의 둘째가 된다. 그 사이에 잠겨 있고 뒤에 풀리는지 본다."""
    day = play.days[0]
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)

    def step() -> dict[str, Any]:
        return play.state(day).get("after_close") or {}

    play.clock(day, time(16, 1))
    play.box.wait(lambda: step().get("attempts") == 1, "저녁의 첫 시도가 끝나지 않았다", 120)
    first, lock = dict(step()), play.lock()
    play.clock(day, time(16, 33))
    play.box.wait(lambda: step().get("status") == "done" or step().get("attempts", 0) > 1, "둘째 시도가 끝나지 않았다", 120)
    play.notes.append(f"첫 시도 {first}, 그때의 잠금 {lock}, 둘째 뒤 {step()}")
    return {"locked_until_read": first.get("status") == "pending" and lock is not None and play.lock() is None}


# ---- 잠그지 않아야 하는 것 ------------------------------------------------------------------


def _free_switch(play: Play) -> dict[str, bool]:
    """승인한 뒤 텔레그램으로 실전의 자동 투자를 끈다. 다시 켜는 것은 사람이 터미널에서 하므로 켜진 자리를 지어낸다."""
    _approved(play)
    play.clock(play.days[0], _NOON)
    switch = play.box.account.auto_trading_file
    is_off = _within(play, lambda: json.loads(switch.read_text(encoding="utf-8"))["enabled"] is False, 90)
    is_told = _run_day(play, "자동 투자가 꺼져 있어")
    play.notes.append(f"끄기가 스위치에 적힘: {is_off}")
    turn_on(play.box.root)
    return {"reason_told": is_told, "next_day_continues": play.continues()}


def _free_permit(play: Play) -> dict[str, bool]:
    day = play.days[0]
    play.clock(day, _START)
    play.mark_fault_start()
    (play.box.root / PERMIT_FOLDER / PERMIT_FILE_NAME).unlink(missing_ok=True)
    play.morning(day)
    is_told = play.told(day, "허가가 없어")
    play.clock(day, _ORDER)
    play.order_now(day)
    play.mark_fault_end()
    return {"reason_told": is_told, "next_day_continues": play.continues()}


def _free_approval(play: Play) -> dict[str, bool]:
    is_told = _rejected(play)["reason_told"]
    play.order_now(play.days[0])
    return {"reason_told": is_told, "next_day_continues": play.continues()}


def _free_trading_day(play: Play) -> dict[str, bool]:
    """쉬는 날. 서비스는 아무 말도 하지 않고, 바로 부른 명령이 까닭을 말한다."""
    play.mark_fault_start()
    done = play.order_now(_holiday_targets(play))
    play.mark_fault_end()
    said = [text for text in play.texts() if is_of(play.days[0], text)]
    play.notes.append(f"쉬는 날에 간 글: {said}")
    return {"reason_told": "is not a trading day" in done.stdout, "next_day_continues": play.continues()}


def _free_limits(play: Play) -> dict[str, bool]:
    """주문 하나의 한도가 작아 모두 거부된다."""
    risk = play.box.root / "live" / "risk" / "risk.toml"
    _write(risk, _TINY)
    _approved(play)
    is_told = _run_day(play, "거부")
    _write(risk, _LIVE_LIMITS)
    return {"reason_told": is_told, "next_day_continues": play.continues()}


def _free_bundle(play: Play) -> dict[str, bool]:
    """승인한 뒤 가리키는 파일이 장부의 것과 달라진다. 다음 날에는 되돌려 놓는다."""
    _approved(play)
    path = play.box.root / "live" / "pointer" / "current.json"
    text = path.read_text(encoding="utf-8")
    document = json.loads(text)
    _write(
        path,
        json.dumps(document | {"changed_at": (datetime.fromisoformat(document["changed_at"]) + timedelta(seconds=1)).isoformat()}),
    )
    is_told = _run_day(play, "주문 결과: wrong_account", "메시지")
    _write(path, text)
    return {"reason_told": is_told, "next_day_continues": play.continues()}


# ---- 잠긴 채로 ---------------------------------------------------------------------------


def _locked_look(play: Play) -> dict[str, bool]:
    return {"done": play.call("fills").returncode == 0}


def _locked_trial(play: Play) -> dict[str, bool]:
    """잠긴 다음 날의 아침. 목록은 가고 승인은 묻지 않는다."""
    (day,) = play.days
    play.clock(day, _START)
    play.permit(PermitLevel.ASK)
    is_asked = play.morning(day)
    is_listed = play.told(day, "주문 목록", "실전이 잠겨 있어 이 주문은 나가지 않아요")
    play.try_now(day)
    return {"list_says_not_ordered": is_listed and not is_asked}


def _locked_order(play: Play) -> dict[str, bool]:
    play.clock(play.days[0], _ORDER)
    play.order_now(play.days[0])
    return {}


# ---- 사람의 차례 --------------------------------------------------------------------------


def _can_look(play: Play) -> bool:
    """다음 차례로 갈 수 있는지: 기록을 읽는 명령이 되고 잠금이 그대로다."""
    return play.call("status").returncode == 0 and play.lock() is not None


def _person_halt(play: Play) -> dict[str, bool]:
    play.clock(play.days[0], time(10))
    is_made = _within(play, lambda: all(path.exists() for path in _halts(play)))
    return {"next_step_possible": is_made and _can_look(play)}


def _person_compare(play: Play) -> dict[str, bool]:
    """가짜 증권사의 지금(주문, 보유, 현금)을 받아들인 때와 엔진이 찾았다고 한 문제와 견준다."""
    account = json.loads((play.record / "kis-state.json").read_text(encoding="utf-8"))["app"]
    first = next(item for item in OrderJournal(play.box.account.folder).records() if item["type"] == "adopted")["snapshot"]
    result = json.loads(play.box.account.last_result_file.read_text(encoding="utf-8"))
    issues = result["issues"]
    play.notes.append(f"증권사: 현금 {account['cash']}, 보유 {account['holdings']}, 주문 {len(account['orders'])}건. "
                      f"받아들인 때: {first['balances']}, {first['positions']}. 엔진이 찾은 문제: {issues}")  # fmt: skip
    named = {issue["symbol"] for issue in issues}
    at = _timestamp(result.get("at"))
    unknown = _unknown_message(account["orders"], at.date()) if at and not issues else None
    found = bool(account["orders"]) and (named == set(account["holdings"]) or (unknown is not None and result.get("message") == unknown))
    return {"next_step_possible": _can_look(play), "difference_found": found}


def _person_keys(play: Play) -> dict[str, bool]:
    """앱키를 없앤 뒤 조회를 부른다. 그 뒤의 요청이 하나도 빠짐없이 거절되어야 한다."""
    before = len(_lines(play.record / "requests.jsonl"))
    play.clock(play.days[0], time(11))
    done = play.call("fills")
    answers = [line["answer"] for line in _lines(play.record / "requests.jsonl")[before:]]
    play.notes.append(f"없앤 뒤의 답: {answers}")
    return {"next_step_possible": _can_look(play),
            "every_request_refused": bool(answers) and set(answers) == {"token_refused"} and done.returncode != 0}  # fmt: skip


def _person_copy(play: Play) -> dict[str, bool]:
    folder, copy = play.box.account.folder, play.box.inner / "account-copy"
    shutil.copytree(folder, copy)
    return {"next_step_possible": _tree(folder) == _tree(copy) and _can_look(play)}


def _person_decide(play: Play) -> dict[str, bool]:
    """보유를 두기로 한 것으로 친다. 어느 쪽이 맞는지는 사람만 정하므로, 두었을 때 막히는 것이 없는지만 본다."""
    return {"next_step_possible": _can_look(play)}


def _person_test(play: Play) -> dict[str, bool]:
    """기록에 없는 오늘 주문이 회차를 멈추는 단위 시험이 저장소에 있는지."""
    names = [
        name for path in sorted((ROOT / "tests" / "unit" / "roboframework" / "trading").glob("test_*.py"))
        for name in re.findall(r"def (test_\w*unknown_order\w*)", path.read_text(encoding="utf-8"))
    ]  # fmt: skip
    play.notes.append(f"있는 시험: {names}")
    return {"next_step_possible": _can_look(play), "unit_test_exists": bool(names)}


# ---- 막 ----------------------------------------------------------------------------------


def _nested(play: Play, name: str) -> Path:
    """어긋나게 할 작은 뿌리. 도는 뿌리의 옆에 새로 만든다."""
    root = play.box.root.with_name(f"{play.box.root.name}-{name}")
    make_box(root, {}, at=play.box.now())
    shutil.copyfile(play.box.root / CLOCK_LIBRARY, root / CLOCK_LIBRARY)
    return root


def _is_refused(play: Play, root: Path, overlay: Mapping[str, Any] | None = None) -> bool:
    """이 뿌리로 띄우기를 거절하고, 남긴 것이 없고, 가짜 증권사가 받은 요청이 없으면 참이다."""
    place = None
    if overlay is not None:
        place = root / "broken.yaml"
        _write(place, json.dumps(overlay))
    box = Box(root, overlay=place)
    gpu = play.box.running_image("targets")
    try:
        box.start("broken", play.image, gpu, at=play.box.now(), environ=play.environ)
    except BoxRefused as error:
        play.notes.append(f"{root.name}: {error}")
        return not any(box.ids(kind) for kind in ("container", "network", "volume")) and not _lines(
            root / "runs/broken/requests.jsonl"
        )
    box.stop()
    play.notes.append(f"{root.name}: 거절하지 않았다")
    return False


def _barrier_key(play: Play) -> dict[str, bool]:
    ours, stranger = _nested(play, "key"), _nested(play, "stranger")
    shutil.copyfile(stranger / STORE_FILE, ours / STORE_FILE)
    return {"stopped": _is_refused(play, ours)}


def _barrier_mounts(play: Play) -> dict[str, bool]:
    linked, outside = _nested(play, "linked"), _nested(play, "outside")
    (linked / "data").symlink_to("/usr/share")
    mount = {"services": {"trading": {"volumes": ["/usr/share:/outside:ro"]}}}
    return {"stopped": all([_is_refused(play, linked), _is_refused(play, outside, mount)])}


def _barrier_network(play: Play) -> dict[str, bool]:
    changes: dict[str, Mapping[str, Any]] = {
        "way-out": {
            "networks": {"default": {"internal": False, "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "nat"}}}
        },
        "names": {"services": {"fake-kis": {"networks": {"default": {"aliases": ["elsewhere.invalid"]}}}}},
        "certificates": {"services": {"trading": {"environment": {"SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"}}}},
    }
    return {"stopped": all([_is_refused(play, _nested(play, name), change) for name, change in changes.items()])}


def _barrier_real_side(play: Play) -> dict[str, bool]:
    """진짜 쪽의 구성 사본에 연습의 말을 하나씩 넣고, 실전의 설정에 연습의 값을 하나씩 넣는다."""
    folder = play.box.inner / "real-side"
    folder.mkdir(mode=0o700)
    text = (ROOT / "deploy" / "compose.trading.yaml").read_text(encoding="utf-8")
    seen = {}
    for number, word in enumerate(("live_release", "/practice/run.json", "LD_PRELOAD", "SSL_CERT_FILE", "FAKETIME")):
        path = folder / f"compose-{number}.yaml"
        _write(path, f"{text}\n# {word}\n")
        seen[f"구성의 {word}"] = real_side_problem([path]) is not None
    checked = play.box.inner / "live-check"
    paper, live = (checked / "paper.env", checked / "live.env") if checked.exists() else _two_settings(play.box)
    for line in ("LD_PRELOAD=/practice/faketime.so", "SSL_CERT_FILE=/practice/certs/practice-authority.pem", "FAKETIME_NO_CACHE=1"):
        path = folder / "live.env"
        _write(path, f"{live.read_text(encoding='utf-8')}{line}\n")
        found = check_live_settings(paper, path, {})
        seen[f"설정의 {line.partition('=')[0]}"] = found.state is LiveCheckState.PROBLEM
    play.notes.append(f"{seen}")
    return {"stopped": all(seen.values())}


# ---- 모음 --------------------------------------------------------------------------------


def _app_order(result: str, *, call: str = "query") -> Callable[[date], Sequence[Fault]]:
    order = {"side": "buy", "symbol": stock(1).symbol, "quantity": 2, "price": 10_000, "result": result}
    return lambda day: [_broker(day, "account_change", call, app_order=order)]


# 실전 증권사의 스냅샷은 잔고와 보유를 읽고 나서 주문을 조회한다.
_unknown_fill_fault = _app_order("filled", call="orders")


def _holding(delta: int) -> Callable[[date], Sequence[Fault]]:
    return lambda day: [_broker(day, "account_change", holding={"symbol": stock(1).symbol, "delta": delta})]


def _broken_file(play: Play, path: Path) -> None:
    _write(path, "{")


def _linked_file(play: Play, path: Path) -> Path:
    target = play.box.account.folder / "elsewhere.json"
    _write(target, _STOPPED)
    path.symlink_to(target.name)
    return target


def _open_file(play: Play, path: Path) -> None:
    _write(path, _STOPPED)
    path.chmod(0o666)


# 모양은 맞는 잠금 파일. 링크와 권한만 틀린 것으로 거절되는지 본다.
_STOPPED = json.dumps({
    "format": "roboframework.live-stop", "format_version": 1, "account": "live", "at": "2027-03-01T20:00:00+09:00",
    "run_id": "practice", "status": "practice", "message": "made up",
})  # fmt: skip

rows.STEPS.update({
    "prepare": Step(play=_prepare),
    "prepare_missing": Step(play=_prepare_missing, is_same_day=True),
    "trial_days": Step(play=_trial_days, days=3),
    "trial_switch_off": Step(play=_trial_switch_off),
    "first_order_blocked": Step(play=_first_order_blocked, faults=_APPROVED),
    "approval_rejected": Step(play=_rejected, faults=_faults(lambda day: [_press(day, "reject")])),
    "approval_late": Step(play=_pressed_late, faults=_faults(lambda day: [_late_fault(day)])),
    "approval_paper_button": Step(play=_paper_button, faults=_faults(lambda day: [_press(day, request="trade-")])),
    "halt_telegram": Step(play=_halt_telegram, faults=_faults(lambda day: [_press(day), _say(day, "/halt 연습")])),
    "halt_app": Step(play=_halt_app, faults=_APPROVED),
    "halt_one_unwritable": Step(play=_halt_one_unwritable, faults=_faults(
        lambda day: [_say(day, "/halt 하나"), _say(day, "/halt 둘", "08:45")])),
    "no_permit": Step(play=_no_permit),
    "paper_named_live": Step(play=_paper_named_live),
    "paper_store_with_live_keys": Step(play=_paper_store_with_live_keys),
    "paper_targets": Step(play=_paper_targets),
    "paper_folder": Step(play=_paper_folder),
    "ended_permit": Step(play=_ended_permit, days=2),
    "other_release": Step(play=_other_release),
    "direct_twice": Step(play=_direct_twice, is_same_day=True),
    "direct_late": Step(play=_direct_late, faults=_APPROVED),
    "direct_holiday": Step(play=_direct_holiday, is_closed=True),
    "killed_after_look": Step(play=_killed_after_look, days=2, faults=_faults(kis=lambda day: [_broker(day, "late", seconds=25)])),
    "one_stock_more": Step(play=_stopped_run, faults=_faults(kis=_holding(1))),
    "one_stock_less": Step(play=_stopped_run, faults=_faults(kis=_holding(-1))),
    "unknown_filled": Step(play=_unknown_filled, faults=_faults(kis=_unknown_fill_fault)),
    "unknown_canceled": Step(play=_stopped_run, faults=_faults(kis=_app_order("cancelled"))),
    "unknown_amended": Step(play=_stopped_run, faults=_faults(kis=_app_order("modified"))),
    "broken_journal": Step(play=_broken_journal, faults=_APPROVED),
    "other_account_keys": Step(play=_other_account_keys, faults=_APPROVED),
    "full_disk_before": Step(play=_full_disk_before, faults=_APPROVED),
    "stop_file_broken": Step(play=_stop_file(_broken_file), faults=_APPROVED),
    "stop_file_link": Step(play=_stop_file(_linked_file), faults=_APPROVED),
    "stop_file_writable": Step(play=_stop_file(_open_file), faults=_APPROVED),
    "lock_not_removed": Step(play=_lock_not_removed, days=2, faults=_faults(kis=lambda day: [_broker(day, "late", seconds=6)])),
    "fills_recover": Step(play=_fills_recover, faults=_faults(
        lambda day: [], lambda day: [_broker(day, "http_error", "orders", "16:00")])),
    "second_page_cut": Step(play=_stopped_run, faults=_faults(
        kis=lambda day: [*_app_order("cancelled")(day), _broker(day, "cut", "orders", times="always", page=2)])),
    "free_halt": Step(play=_free_halt, days=2, faults=_faults(lambda day: [_press(day), _say(day, "/halt 연습")])),
    "free_switch": Step(play=_free_switch, days=2, faults=_faults(lambda day: [_press(day), _say(day, "/auto off 실전 연습")])),
    "free_permit": Step(play=_free_permit, days=2),
    "free_approval": Step(play=_free_approval, days=2, faults=_faults(lambda day: [_press(day, "reject")])),
    "free_trading_day": Step(play=_free_trading_day, days=2, is_closed=True),
    "free_limits": Step(play=_free_limits, days=2, faults=_APPROVED),
    "free_bundle": Step(play=_free_bundle, days=2, faults=_APPROVED),
    "locked_look": Step(play=_locked_look, is_same_day=True),
    "locked_trial": Step(play=_locked_trial),
    "locked_order": Step(play=_locked_order, is_same_day=True),
    "person_1_halt": Step(play=_person_halt, is_same_day=True, faults=_faults(lambda day: [_say(day, "/halt 모르는 주문", "10:00")])),
    "person_2_compare": Step(play=_person_compare, is_same_day=True),
    "person_3_keys": Step(play=_person_keys, is_same_day=True, faults=_faults(
        lambda day: [], lambda day: [_broker(day, "account_change", "any", "11:00", revoke_key=True)])),
    "person_4_copy": Step(play=_person_copy, is_same_day=True),
    "person_5_decide": Step(play=_person_decide, is_same_day=True),
    "person_6_test": Step(play=_person_test, is_same_day=True),
    "barrier_4_key": Step(play=_barrier_key, is_same_day=True),
    "barrier_5_mounts": Step(play=_barrier_mounts, is_same_day=True),
    "barrier_6_network": Step(play=_barrier_network, is_same_day=True),
    "barrier_7_real_side": Step(play=_barrier_real_side, is_same_day=True),
})  # fmt: skip
