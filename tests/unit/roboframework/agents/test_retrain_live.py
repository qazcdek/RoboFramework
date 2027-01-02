"""실전과 모의가 서로 다른 모델로 함께 도는 달. 실전의 장부, 가리키는 파일, 정책은 진짜 모양이고 모두 임시 폴더다. 순수익의 답과 시계만
지어낸 것이다. 증권사도 텔레그램도 부르지 않는다.

@doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
"""

import datetime as dt
import json
import os
import shutil
from dataclasses import replace
from io import FileIO
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("torch")

from roboframework.agents import retrain_change, retrain_live  # noqa: E402
from roboframework.agents.retrain_judge import Report, read_report, write_report  # noqa: E402
from roboframework.agents.retrain_pointer import describe_policy, write_pointer  # noqa: E402
from roboframework.agents.retrain_state import RetrainPlaces, read_month  # noqa: E402
from roboframework.experiments.live_pointer import (  # noqa: E402
    LivePointer,
    LivePolicy,
    LivePrediction,
    LiveRule,
    read_live_pointer,
)
from roboframework.trading import live_buttons, live_change, live_ledger  # noqa: E402
from roboframework.trading.accounts import AccountPaths  # noqa: E402
from roboframework.trading.bundle_month import Bundle  # noqa: E402
from roboframework.trading.live_offer import OFFER_DAYS, OFFER_FILE, LiveOffer, read_offer  # noqa: E402
from roboframework.trading.live_permit import record_account  # noqa: E402
from roboframework.trading.live_stop import LiveStop  # noqa: E402

from .test_retrain_change import (  # noqa: E402, F401 - 픽스처도 있다
    EVENING,
    FIRST,
    HOLIDAYS,
    LATER,
    MONTH,
    NEXT,
    NIGHT,
    SECOND,
    _at,
    _Dead,
    _Live,
    data_dir,
    experiment,
    in_process,
    live,
    month_days,
    research,
    settings,
    stay_here,
    world,
)

OCTOBER = month_days("2024-10", HOLIDAYS)
LAST = OCTOBER[OFFER_DAYS]  # 첫 거래일에 판정한 제안의 마지막 날
MORNING_AFTER = OCTOBER[OFFER_DAYS + 1]


class _Real:
    """실전의 장부, 가리키는 파일, 계좌 폴더. 묶음은 장부의 함수로만 넣는다."""

    def __init__(self, live: _Live, root: Path) -> None:  # noqa: F811
        self.live, self.ledger, self.pointer, self.account = live, root / "ledger", root / "live-account", root / "account"
        for folder in (self.ledger, self.pointer, self.account, root / "one", root / "locked"):
            folder.mkdir(parents=True, mode=0o700)
        live_ledger.open_ledger(self.ledger, at=_at(dt.date(2024, 7, 1)))
        live.places = replace(live.places, live_ledger=self.ledger, live_pointer=self.pointer)
        record_account(AccountPaths(self.account).account_file, "a" * 64)
        holidays = root / "holidays.json"
        holidays.write_text(json.dumps({str(year): sorted(map(str, days)) for year, days in HOLIDAYS.items()}))
        places = live.places
        self.env = {
            "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(self.ledger),
            "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(self.pointer), "ROBOFRAMEWORK_TRADING_DIR": str(self.account),
            "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays), "ROBOFRAMEWORK_JOURNAL_DIR": str(places.journal_dir),
            "ROBOFRAMEWORK_ALLOCATION_DIR": str(places.allocation_dir),
            "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(places.settings_file),
            "ROBOFRAMEWORK_CONFIRMATION_DIR": str(root / "one"), "ROBOFRAMEWORK_HOLDOUT_DIR": str(root / "locked"),
        }
        self.requests = root / "requests"
        self.requests.mkdir()
        self.told: list[str] = []

    def put(self, folder: Path | None, at: dt.datetime, *, rule: bool = False, setting: str | None = None,
            **first: Any) -> str | None:
        """folder의 정책(None이면 현금)이나 규칙을 실전에 넣는다. 지문을 준다."""
        pointer, bundle, found = LivePointer(changed_at=at), None, None
        if folder is not None:
            found = describe_policy(folder)
            name = f"{found['month']}-{found['fingerprint'][:12]}"
            if not (self.pointer / "policies" / name).exists():
                shutil.copytree(folder, self.pointer / "policies" / name)
            values = {**found["prediction"], "roll_start": dt.date(2024, 8, 1), "full_history": False, **first}
            pointer = replace(pointer, prediction=LivePrediction(**values), **(
                {"rule": LiveRule(allocation_trial=1, setting_id=found["setting_id"])} if rule else
                {"policy": LivePolicy(name=name, fingerprint=found["fingerprint"], test_id=found["test_id"],
                                      setting_id=setting or found["setting_id"], month=found["month"],
                                      training_end=dt.date.fromisoformat(found["training_end"]))}))
            bundle = Bundle(experiment_id=values["experiment_id"], rule="equal_weight" if rule else "grpo", trial=1,
                            choices=('{"a":1}',), setting='{"rule":"x"}')
        line = live_ledger.plan_change(
            self.ledger, bundle=bundle, first_day=at.date() + dt.timedelta(days=1),
            pointer=live_ledger.pointer_digest(pointer.to_document()), by="command", at=at,
            month=None if bundle is None else "2024-07", reason="그만" if bundle is None else None)
        (self.pointer / "current.json").write_text(json.dumps(replace(pointer, planned=line.sha256).to_document()))
        live_ledger.enter_change(self.ledger, line.number, at=at)
        return None if found is None else found["fingerprint"]

    def press(self, name: str, action: str, month: str, start: str, at: dt.datetime | None = None) -> None:
        asked_at = (at or _at(LATER, dt.time(18, 30))).isoformat()
        (self.requests / f"{name}.json").write_text(
            json.dumps({"action": action, "month": month, "fingerprint": start, "asked_at": asked_at}))

    def answer(self, at: dt.datetime) -> list[tuple[str, str]]:
        """고리가 부르는 것처럼 답을 받고, 끝난 요청은 지운다."""
        found = live_buttons.answer_requests(self.env, lambda: at, self.requests, self.live.places.root)
        for item in found:
            self.told.append(item.text)
            if item.is_final:
                live_buttons.forget_request(self.requests, item.name)
        return [(item.name, item.code) for item in found]

    @property
    def now(self) -> str | None:
        policy = read_live_pointer(self.pointer).policy
        assert live_ledger.read_ledger(self.ledger).current.is_pointer(json.loads((self.pointer / "current.json").read_text()))
        return None if policy is None else policy.fingerprint


@pytest.fixture
def real(live: _Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Real:  # noqa: F811
    """장부를 막 연 실전. 허가와 묶음의 자격은 따로 된 시험이 보므로 여기서는 있는 것으로 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live.places.root.chmod(0o700)
    monkeypatch.setattr(live_buttons, "_require_ready_account", lambda desk: None)
    monkeypatch.setattr(live_buttons, "require_qualified", lambda *_, **__: None)
    made = _Real(live, tmp_path / "real")
    made.patch = monkeypatch
    return made


def _base(real: _Real) -> str:
    """모의가 쓰던 모델을 실전에도 넣는다."""
    live = real.live  # noqa: F811
    found = real.put(live.places.live / "policies" / live.now_used.policy, _at(dt.date(2024, 7, 2)))
    assert found == live.now_used.fingerprint
    return found


def _together(real: _Real) -> tuple[str, str]:
    """후보가 이겨 모의에 더해지고 실전은 앞 모델 그대로인 달. 실전의 지문과 더해진 모델의 지문."""
    live, base = real.live, _base(real)  # noqa: F811
    new = live.candidate()
    live.returns[new] = 0.02
    live.look(FIRST)
    live.look(FIRST, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.stage, real.now) == (new, "added", base)
    return base, new


def _won(real: _Real) -> tuple[str, str]:
    """더해진 모델이 한 달을 이겨 제안이 열린 저녁."""
    base, new = _together(real)
    real.live.returns[new] = 0.03
    real.live.look(LATER)
    return base, new


def _offer(real: _Real) -> LiveOffer | None:
    return read_offer(real.live.places.root)


# ── (가)와 (나) ───────────────────────────────────────────────────────────────


def _all_bytes(places: RetrainPlaces) -> dict[str, bytes]:
    return {str(path.relative_to(places.root)): path.read_bytes() for path in sorted(places.root.rglob("*"))
            if path.is_file() and path.name != "run.lock"}


def _two_months(live: _Live, *, won: bool) -> dict[str, bytes]:  # noqa: F811
    before = live.now_used.fingerprint
    new = live.candidate()
    live.returns[new] = 0.02
    for day in (FIRST, SECOND):
        live.look(day)
        live.look(day, NIGHT)
    live.returns.update({before: 0.02, new: 0.03 if won else 0.01})
    live.look(LATER)
    live.look(LATER, NIGHT)
    return _all_bytes(live.places)


@pytest.mark.parametrize("kind", ["opened", "cash", "rule", "other layer"])
@pytest.mark.parametrize("won", [True, False])
def test_without_a_live_twin_everything_is_as_before(live: _Live, tmp_path: Path, kind: str, won: bool) -> None:  # noqa: F811
    """장부만 열렸거나, 현금이거나, 규칙이거나, 1층이 다르면 판정, 상태, 알림, 가리키는 파일이 실전이 없는 것과 바이트까지 같다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    kept = tmp_path / "kept"
    shutil.copytree(live.places.root, kept, symlinks=True)
    number, journal = live.number, live.places.allocation_dir
    shutil.copytree(journal, tmp_path / "kept-journal")
    plain = _two_months(live, won=won)

    for place, copy in ((live.places.root, kept), (journal, tmp_path / "kept-journal")):
        shutil.rmtree(place)
        shutil.copytree(copy, place, symlinks=True)
    live.number = number
    live.returns.clear()
    real = _Real(live, tmp_path / "real")
    policy = live.places.live / "policies" / live.now_used.policy
    if kind == "cash":
        real.put(policy, _at(dt.date(2024, 7, 2)))
        real.put(None, _at(dt.date(2024, 7, 3)))
    elif kind == "rule":
        real.put(policy, _at(dt.date(2024, 7, 2)), rule=True)
    elif kind == "other layer":
        real.put(policy, _at(dt.date(2024, 7, 2)), experiment_id="d" * 64)
    assert _two_months(live, won=won) == plain and f"reports/{NEXT}.json" in plain and OFFER_FILE not in plain


@pytest.mark.parametrize("change", [0.03, 0.02, 0.01])
def test_the_added_model_is_judged_against_the_live_one(real: _Real, change: float) -> None:
    """더해진 모델이 실전의 모델을 이기면 모의에서 굳고 제안이 열린다. 비기거나 지면 모의만 실전의 모델로 돌아가고 제안은 없다.
    어느 쪽이든 실전은 그대로다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns.update({base: 0.02, new: change})
    live.look(LATER)
    report = read_report(live.places, NEXT)
    won = change == 0.03
    assert (report.trial["first"], report.trial["won"], report.notes["live"]) == (base, won, base)
    offer = _offer(real)
    if won:
        assert (offer.month, offer.fingerprint, offer.live_fingerprint) == (NEXT, new, base)
        assert (offer.policy, offer.until, offer.stage) == (live.now_used.policy, str(LAST), "open")
        assert set(offer.to_document()) == {"format", "format_version", "month", "policy", "fingerprint", "live_fingerprint",
                                            "offered_at", "until", "stage"}
    else:
        assert offer is None
    live.look(LATER, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.stage) == (new if won else base, "settled") and real.now == base


def test_the_opponent_is_the_live_model_at_the_judgment(real: _Real, tmp_path: Path) -> None:
    """달 가운데 실전의 모델이 달라졌으면 판정하는 때의 그 모델과 견주는 날 모두를 견준다. 지면 모의가 처음 보는 그 모델로 돌아간다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    other = live.learn(tmp_path / "other", "2024-07")
    real.put(tmp_path / "other", _at(dt.date(2024, 9, 19)))
    # 그 뒤의 함께 굴리기에는 실전의 모델이 든다.
    live.candidate(NEXT)
    live.look(dt.date(2024, 9, 20))
    given = live.rolled[-1]
    assert other in given and base not in given
    live.returns.update({base: 0.0, new: 0.03, other: 0.05})
    live.asked.clear()
    live.look(LATER)
    report = read_report(live.places, NEXT)
    assert (report.trial["first"], report.trial["days"], report.next) == (other, len(month_days(NEXT, HOLIDAYS)) - 1, other)
    assert report.candidate["first"] == other
    live.look(LATER, NIGHT)
    now = live.now_used
    assert (now.fingerprint, now.stage, now.changed_by, now.previous.fingerprint) == (other, "settled", "rule_back", new)
    assert real.now == other


def test_the_candidate_faces_the_live_model_too(real: _Real) -> None:
    """더해진 모델이 지고 후보가 실전의 모델을 이기면 후보를 더하고 `previous`는 실전의 모델이다. 이긴 후보는 곧바로 제안되지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, tried = _together(real)
    new = live.candidate(NEXT)
    live.returns.update({base: 0.02, tried: 0.01, new: 0.03})
    live.look(LATER)
    live.look(LATER, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.previous.fingerprint) == (new, base) and _offer(real) is None


def test_a_settled_paper_model_does_not_stand_in_for_the_live_one(real: _Real, tmp_path: Path) -> None:
    """모의가 실전과 다른 굳은 모델을 돌리고 있어도 후보는 실전의 모델과 견준다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    other = live.learn(tmp_path / "other", "2024-07")
    real.put(tmp_path / "other", _at(dt.date(2024, 7, 2)))
    new = live.candidate()
    live.returns.update({live.now_used.fingerprint: 0.05, new: 0.02, other: 0.01})
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert (report.trial, report.candidate["first"], report.candidate["won"]) == (None, other, True)


def test_off_does_not_compare_a_model_with_itself(real: _Real) -> None:
    """꺼 두어 굳히지 못한 모델이 이미 실전에 들었어도 자기와 견주지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    _, new = _together(real)
    real.put(live.places.live / "policies" / live.now_used.policy, _at(dt.date(2024, 9, 19)))
    live.places = replace(live.places, is_auto=False)
    live.candidate(NEXT)
    live.asked.clear()
    live.look(LATER)
    report = read_report(live.places, NEXT)
    assert report.trial is None and len(live.asked) == 1 and report.candidate["first"] == new


def test_a_model_already_in_the_live_account_is_settled(real: _Real) -> None:
    """돌려 보던 모델이 그사이 실전에 들어갔으면 돌려 본 달의 판정을 하지 않고 굳힌다. 두 번 하지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    _, new = _together(real)
    real.put(live.places.live / "policies" / live.now_used.policy, _at(dt.date(2024, 9, 19)))
    live.asked.clear()
    live.look(LATER)
    assert read_report(live.places, NEXT) is None and live.asked == [] and _offer(real) is None
    assert (live.now_used.fingerprint, live.now_used.stage) == (new, "settled")
    before = live.now_used
    live.look(LATER, NIGHT)
    assert live.now_used == before


@pytest.mark.parametrize(("spoil", "why"), [
    ("torn", "cut"), ("short", "ledger"), ("gone", "ledger"), ("pending", "unfinished"), ("pointer", "pointer"), ("other pointer", "pointer"),
    ("unset", "unset"), ("no pointer", "unset"), ("policy", "policy")])
def test_an_unknown_ledger_changes_nothing(real: _Real, spoil: str, why: str) -> None:
    """장부나 가리키는 파일을 모르면 판정도 저절로 하는 바꿈도 하지 않고 까닭을 한 번 알린다. 후보는 남는다. 다시 알게 되면 이어서 한다. 사람의
    되돌리기는 그동안에도 듣는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.candidate(NEXT)
    live.returns.update({base: 0.02, new: 0.01})
    places, book, pointer = live.places, real.ledger / "bundles.jsonl", real.pointer / "current.json"
    kept = {path: path.read_bytes() for path in (book, pointer)}
    if spoil == "torn":
        book.write_bytes(kept[book] + b'{"at"')
    elif spoil == "short":
        book.write_bytes(kept[book][:-3])
    elif spoil == "gone":
        book.unlink()
    elif spoil == "pending":
        live_ledger.plan_change(real.ledger, bundle=None, first_day=LATER, pointer="a" * 64, by="leave", reason="x",
                                at=_at(dt.date(2024, 9, 30)))
    elif spoil == "pointer":
        pointer.write_text("{")
    elif spoil == "other pointer":
        pointer.write_text(json.dumps({**json.loads(kept[pointer]), "planned": "a" * 64}))
    elif spoil == "unset":
        live.places = replace(places, live_ledger=None)
    elif spoil == "no pointer":
        live.places = replace(places, live_pointer=None)
    else:
        other = live.learn(places.root / "work" / "x", "2024-07")
        real.put(places.root / "work" / "x", _at(dt.date(2024, 9, 30)))
        shutil.rmtree(real.pointer / "policies" / f"2024-07-{other[:12]}")
    asked = len(live.asked)
    for time in (EVENING, NIGHT):
        live.look(LATER, time)
    report = read_report(live.places, NEXT)
    assert (report.stage, report.reason, report.trial) == ("asking", "live_unknown", None)
    assert len(live.asked) == asked and live.now_used.fingerprint == new and read_month(live.places, NEXT).stage == "checked"
    assert [item for item in live.notices() if item[0] == "live"] == [("live", f"live_unknown:{why}")]
    if spoil in ("pending", "policy"):
        live.ask("p1", action="rollback", month=live.now_used.month, fingerprint=base[:16])
        live.look(OCTOBER[1])
        assert live.now_used.fingerprint == base
        return
    book.write_bytes(kept[book])
    pointer.write_bytes(kept[pointer])
    live.places = places
    live.look(OCTOBER[1])
    live.look(OCTOBER[1], NIGHT)
    assert live.now_used.fingerprint == base and [item for item in live.notices() if item[0] == "live"][-1] == ("live", "ok")


def _live_notices(live: _Live) -> list[str]:  # noqa: F811
    return [code for key, code in live.notices() if key == "live"]


def test_a_judgment_lost_to_an_unknown_ledger_is_closed(real: _Real) -> None:
    """모름이 이어지면 이레마다와 판정할 달의 첫 거래일에 다시 알린다. 달이 지나면 그 판정과 후보를 닫고 알린다. 돌려 보던 모델은 그대로
    돌고, 장부가 고쳐지면 그달의 날로 판정한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.candidate(NEXT)
    live.returns.update({base: 0.01, new: 0.02})
    book, november = real.ledger / "bundles.jsonl", month_days("2024-11", HOLIDAYS)
    kept, told = book.read_bytes(), ["live_unknown:cut"]
    book.write_bytes(kept + b'{"at"')
    live.asked.clear()
    live.look(dt.date(2024, 9, 27))
    live.look(dt.date(2024, 9, 30))
    assert _live_notices(live) == told
    live.look(LATER)  # 판정할 달의 첫 거래일
    live.look(LATER, NIGHT)
    assert _live_notices(live) == told * 2
    live.look(OCTOBER[3])
    assert _live_notices(live) == told * 2
    live.look(LATER + dt.timedelta(days=7))
    live.look(LATER + dt.timedelta(days=7), NIGHT)
    assert _live_notices(live) == told * 3 and read_report(live.places, NEXT).stage == "asking"
    live.look(november[0])
    report = read_report(live.places, NEXT)
    assert (report.stage, report.reason) == ("dropped", "live_unknown") and live.asked == []
    assert [code for key, code in live.notices() if key.startswith(f"dropped:{NEXT}:")] == ["live_unknown"]
    assert (read_month(live.places, NEXT).stage, read_month(live.places, NEXT).reason) == ("closed", "live_unknown")
    assert (live.now_used.fingerprint, live.now_used.stage) == (new, "added") and _live_notices(live) == told * 4
    # 고쳐지면 10월의 날로 판정한다. 잃은 9월은 다시 보지 않는다.
    book.write_bytes(kept)
    live.look(november[1])
    found = read_report(live.places, "2024-10")
    assert (found.trial["first"], found.trial["second"], found.attempts) == (base, new, 1) and found.stage == "judged"
    assert read_report(live.places, NEXT) == report and _live_notices(live) == [*told * 4, "ok"]


def test_only_judgments_that_waited_for_the_live_ledger_are_closed(live: _Live) -> None:  # noqa: F811
    """다른 까닭으로 끝나지 않은 옛 보고는 앞처럼 건드리지 않는다. 실전이 없을 때의 파일이 달라지지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    waiting = Report(month=MONTH, stage="asking", slot=f"{FIRST} evening", at=_at(FIRST).isoformat(), used="a" * 64,
                     used_stage="added", trial_count=1, reason="low_memory")
    write_report(live.places, waiting)
    live.look(LATER)
    assert read_report(live.places, MONTH) == waiting and not [key for key, _ in live.notices() if key.startswith("dropped")]


def test_a_judged_change_lost_to_an_unknown_ledger_is_closed(real: _Real) -> None:
    """판정은 했는데 바꾸기 앞에 모르게 된 채 달이 지난 것도 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns.update({base: 0.02, new: 0.01})
    live.look(LATER)
    book = real.ledger / "bundles.jsonl"
    book.write_bytes(book.read_bytes()[:-3])
    live.look(LATER, NIGHT)
    assert (read_report(live.places, NEXT).stage, read_report(live.places, NEXT).reason) == ("judged", "live_unknown")
    live.look(month_days("2024-11", HOLIDAYS)[0])
    report = read_report(live.places, NEXT)
    assert (report.stage, report.reason, live.now_used.fingerprint) == ("dropped", "live_unknown", new)


@pytest.mark.parametrize("is_mended", [True, False])
def test_a_delayed_judgment_with_nothing_left_is_not_a_lost_one(real: _Real, is_mended: bool) -> None:
    """미룬 사이 사람이 모의를 되돌려 판정할 것이 없어졌으면 그 까닭으로 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, _ = _together(real)
    book = real.ledger / "bundles.jsonl"
    kept = book.read_bytes()
    book.write_bytes(kept[:-3])
    live.look(LATER)
    live.ask("p1", action="rollback", month=live.now_used.month, fingerprint=base[:16])
    if is_mended:
        book.write_bytes(kept)
    live.look(LATER, NIGHT)
    live.look(OCTOBER[1])
    report = read_report(live.places, NEXT)
    assert (report.stage, report.reason, live.now_used.fingerprint) == ("dropped", "policy_changed", base)


def test_an_unknown_ledger_holds_the_judged_change(real: _Real) -> None:
    """판정한 뒤에 장부를 모르게 되면 바꾸지 않고 기다렸다가, 알게 된 살핌에 바꾼다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns.update({base: 0.02, new: 0.01})
    live.look(LATER)
    book = real.ledger / "bundles.jsonl"
    kept = book.read_bytes()
    book.write_bytes(kept[:-3])
    live.look(LATER, NIGHT)
    assert live.now_used.fingerprint == new and read_report(live.places, NEXT).stage == "judged"
    book.write_bytes(kept)
    live.look(OCTOBER[1])
    assert live.now_used.fingerprint == base and read_report(live.places, NEXT).stage == "applied"


def test_a_live_model_changed_after_the_judgment_drops_it(real: _Real, tmp_path: Path) -> None:
    """실전의 모델로 돌아가기로 했는데 그사이 실전이 달라졌으면, 견주지 않은 모델로 바꾸지 않고 버린다. 물러났어도 같다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns.update({base: 0.02, new: 0.01})
    live.look(LATER)
    live.learn(tmp_path / "other", "2024-07")
    real.put(tmp_path / "other", _at(LATER, dt.time(19)))
    live.look(LATER, NIGHT)
    report = read_report(live.places, NEXT)
    assert (report.stage, report.reason) == ("dropped", "live_changed") and live.now_used.fingerprint == new


# ── 제안과 버튼 ───────────────────────────────────────────────────────────────


def test_the_button_puts_the_winner_in(real: _Real) -> None:
    """누르면 저녁의 고리가 이긴 모델을 실전에 넣는다. 1층과 굴리기의 첫날은 그대로고 정책만 바뀐다. 다시 학습의 폴더는 읽기만 한다.
    다음 살핌이 제안을 끝내고, 기한이 지나도 모의는 그대로다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    live = real.live  # noqa: F811
    base, new = _won(real)
    before, first = _all_bytes(live.places), read_live_pointer(real.pointer).prediction
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(_at(LATER, dt.time(12))) == [] and real.now == base
    assert real.answer(_at(LATER, dt.time(19))) == [("a", "entered")] and real.now == new, real.told
    change = live_ledger.read_ledger(real.ledger).current
    assert (change.by, change.month, change.first_day) == ("button", NEXT, OCTOBER[1])
    assert _all_bytes(live.places) == before and read_live_pointer(real.pointer).prediction == first
    copied = real.pointer / "policies" / live.now_used.policy
    assert sorted(path.name for path in copied.rglob("*") if path.is_file()) == ["deploy.json", "policy.json", "weights.safetensors"]
    # 그 밤에 모의의 판정을 옮기는 것은 달라지지 않는다.
    live.look(LATER, NIGHT)
    assert _offer(real).stage == "entered" and (live.now_used.fingerprint, live.now_used.stage) == (new, "settled")
    assert (f"live_offer:{NEXT}", "entered") in live.notices()
    live.look(MORNING_AFTER)
    assert live.now_used.fingerprint == new
    # 되돌리기는 실전만 바꾸고, 한 번뿐이고, 되돌린 모델은 그 버튼으로 다시 들어오지 않는다.
    month, start = live_buttons.rollback_button(real.env, lambda: _at(MORNING_AFTER))
    real.press("b", "rollback", month, start, at=_at(MORNING_AFTER))
    assert real.answer(_at(MORNING_AFTER, dt.time(19))) == [("b", "rolled_back")] and real.now == base
    assert live.now_used.fingerprint == new and live_buttons.rollback_button(real.env, lambda: _at(MORNING_AFTER)) is None
    real.press("c", "enter", NEXT, new[:16])
    real.press("d", "rollback", NEXT, new[:16])
    assert real.answer(_at(MORNING_AFTER, dt.time(20))) == [("c", "stale"), ("d", "stale")] and real.now == base


def test_a_model_taken_out_does_not_come_back_the_same_night(real: _Real) -> None:
    """제안이 아직 열려 있는 밤에 넣고 되돌렸으면 같은 버튼을 다시 눌러도 들어가지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    at = _at(LATER, dt.time(19))
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(at) == [("a", "entered")]
    real.press("b", "rollback", *live_buttons.rollback_button(real.env, lambda: at))
    assert real.answer(at) == [("b", "rolled_back")] and _offer(real).is_open
    real.press("c", "enter", NEXT, new[:16])
    assert real.answer(at) == [("c", "refused")] and real.now == base


def test_an_offer_ends_and_the_paper_account_goes_back(real: _Real) -> None:
    """다섯째 거래일까지는 듣고, 지나면 듣지 않으며 모의가 실전의 모델로 돌아간다. 한 번만 한다. 그 뒤 사람이 모의를 되돌리면 그대로 둔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _won(real)
    live.look(LATER, NIGHT)
    live.look(LAST)
    live.look(LAST, NIGHT)
    assert (_offer(real).stage, live.now_used.fingerprint) == ("open", new)
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(_at(MORNING_AFTER, dt.time(0, 30))) == [("a", "refused")] and real.now == base
    live.look(MORNING_AFTER)
    now = live.now_used
    assert (_offer(real).stage, now.fingerprint, now.stage, now.previous.fingerprint) == ("expired", base, "settled", new)
    assert (f"live_offer:{NEXT}", "expired") in live.notices()
    live.ask("p1", action="rollback", month=now.month, fingerprint=new[:16])
    live.look(MORNING_AFTER, NIGHT)
    live.look(OCTOBER[OFFER_DAYS + 2])
    assert live.now_used.fingerprint == new and real.now == base


def test_a_new_candidate_stays_when_the_offer_ends(real: _Real) -> None:
    """이긴 모델 뒤에 새 후보가 더해졌으면 기한이 지나도 모의는 그 후보를 돌린다. 제안된 정책의 폴더는 열려 있는 동안 남는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    offered = live.now_used.policy
    later = live.candidate(NEXT)
    live.returns.update({base: 0.01, new: 0.02, later: 0.03})
    live.look(LATER)
    live.look(LATER, NIGHT)
    assert live.now_used.fingerprint == later and (live.places.live / "policies" / offered).exists()
    # 사람이 모의를 되돌렸다가 다시 되돌려도 제안된 폴더는 남는다.
    write_pointer(live.places, replace(live.now_used, previous=live.now_used.alone, stage="settled"))
    assert (live.places.live / "policies" / offered).exists()
    live.look(MORNING_AFTER)
    assert (_offer(real).stage, live.now_used.fingerprint) == ("expired", later)


def test_leaving_closes_the_offer(real: _Real) -> None:
    """실전이 물러나면 다음 살핌부터 (가)다. 제안은 닫히고, 모의는 돌리던 모델 그대로다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    _, new = _won(real)
    live.look(LATER, NIGHT)
    real.put(None, _at(OCTOBER[1], dt.time(18)))
    live.look(OCTOBER[1])
    assert (_offer(real).stage, live.now_used.fingerprint) == ("closed", new)
    assert retrain_live.live_model(live.places, live.now_used) is None


def test_another_live_model_closes_the_offer(real: _Real, tmp_path: Path) -> None:
    """제안을 연 뒤 실전이 다른 모델로 바뀌었으면 제안을 닫고 모의는 그 실전의 모델로 돌아간다. 버튼은 듣지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    _, new = _won(real)
    live.look(LATER, NIGHT)
    other = live.learn(tmp_path / "other", "2024-07")
    real.put(tmp_path / "other", _at(OCTOBER[1], dt.time(18)))
    live.look(OCTOBER[1])
    assert (_offer(real).stage, live.now_used.fingerprint, live.now_used.stage) == ("closed", other, "settled")
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(_at(OCTOBER[1], dt.time(19))) == [("a", "stale")] and real.now == other


def test_off_neither_offers_nor_goes_back(real: _Real) -> None:
    """꺼 두면 이겨도 제안하지 않는다. 켜져 있을 때 연 제안의 기한이 꺼진 뒤에 지나도 모의를 바꾸지 않고, 다시 켜면 돌아간다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns[new] = 0.03
    places = live.places
    live.places = replace(places, is_auto=False)
    live.look(LATER)
    live.look(LATER, NIGHT)
    assert read_report(places, NEXT).stage == "held" and _offer(real) is None
    # 켜면 미뤄진 판정과 함께 제안이 열린다.
    live.places = places
    live.look(OCTOBER[1])
    assert _offer(real).until == str(OCTOBER[1 + OFFER_DAYS])
    live.look(OCTOBER[1], NIGHT)
    live.places = replace(places, is_auto=False)
    live.look(OCTOBER[9])
    assert live.now_used.fingerprint == new
    live.places = places
    live.look(OCTOBER[10])
    assert (live.now_used.fingerprint, _offer(real).stage) == (base, "expired")


def test_a_closed_gate_holds_the_way_back(real: _Real) -> None:
    """관문이 닫힌 동안에는 기한이 지나도 모의를 바꾸지 않고 제안을 열어 둔다. 실전은 기한으로 거절한다. 열리면 돌아간다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _won(real)
    live.look(LATER, NIGHT)
    gate = live.places.trade_gate_dir / "trade_gate.json"
    content = gate.read_text()
    gate.unlink()
    live.look(MORNING_AFTER)
    assert (_offer(real).stage, live.now_used.fingerprint) == ("open", new)
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(_at(MORNING_AFTER, dt.time(19))) == [("a", "refused")]
    gate.write_text(content)
    live.look(MORNING_AFTER, NIGHT)
    assert (_offer(real).stage, live.now_used.fingerprint) == ("expired", base)


@pytest.mark.parametrize("name", ["write_pointer", "tell_later", "end_offer"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_an_ending_offer_cut_anywhere(real: _Real, monkeypatch: pytest.MonkeyPatch, name: str, when: str) -> None:
    """닫다가 어디서 끊겨도 다음 살핌이 한 번만 돌아가고 마저 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _won(real)
    live.look(LATER, NIGHT)
    _cut(monkeypatch, retrain_change, name, when)
    with pytest.raises(_Dead):
        live.look(MORNING_AFTER)
    live.look(MORNING_AFTER, NIGHT)
    now = live.now_used
    assert (now.fingerprint, now.previous.fingerprint, _offer(real).stage) == (base, new, "expired")
    assert [item for item in live.notices() if item[0].startswith("live_offer")] == [(f"live_offer:{NEXT}", "expired")]


@pytest.mark.parametrize("name", ["_offer", "tell_once", "write_report"])
def test_a_winning_judgment_cut_anywhere(real: _Real, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """이긴 판정을 적다 끊겨도 제안은 하나이고, 알림이 나간 때에는 제안이 이미 있다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    live = real.live  # noqa: F811
    base, new = _together(real)
    live.returns[new] = 0.03
    owner = retrain_change.Changes if name == "_offer" else retrain_change
    calls = _cut(monkeypatch, owner, name, "after", only=lambda *args: name != "write_report" or args[1].stage == "judged")
    with pytest.raises(_Dead):
        live.look(LATER)
    assert calls and _offer(real).fingerprint == new
    live.look(LATER, NIGHT)
    live.look(OCTOBER[1])
    assert (_offer(real).stage, live.now_used.fingerprint, live.now_used.stage, real.now) == ("open", new, "settled", base)


def _cut(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, when: str, only: Any = lambda *_: True) -> list[int]:
    """이 걸음의 바로 앞이나 뒤에서 한 번 죽는다."""
    kept, calls = getattr(owner, name), []

    def die(*args: Any, **kwargs: Any) -> Any:
        if not only(*args):
            return kept(*args, **kwargs)
        monkeypatch.setattr(owner, name, kept)
        calls.append(1)
        if when == "after":
            kept(*args, **kwargs)
        raise _Dead

    monkeypatch.setattr(owner, name, die)
    return calls


@pytest.mark.parametrize("action", ["enter", "rollback"])
@pytest.mark.parametrize(("name", "when"), [(name, when) for name in ("plan_change", "write_live_pointer", "enter_change")
                                             for when in ("before", "after")])
def test_a_button_cut_anywhere_changes_once(real: _Real, monkeypatch: pytest.MonkeyPatch, action: str, name: str, when: str) -> None:
    """넣거나 되돌리다 어디서 죽어도 그동안은 모름이고, 고리가 다시 부르면 한 번만 바뀐 채 같은 답이다. 답을 적기 앞에 끊겨도 같다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    at = _at(LATER, dt.time(19))
    real.press("a", "enter", NEXT, new[:16])
    if action == "rollback":
        assert real.answer(at) == [("a", "entered")]
        real.press("a", "rollback", *live_buttons.rollback_button(real.env, lambda: at))
    lines = len(live_ledger.read_ledger(real.ledger).entered)
    _cut(monkeypatch, live_change, name, when)
    with pytest.raises(_Dead):
        real.answer(at)
    code, wanted = ("entered", new) if action == "enter" else ("rolled_back", base)
    for _ in range(2):  # 답을 남기기 앞에 또 끊긴 것처럼 요청을 지우지 않고 두 번 부른다.
        answers = live_buttons.answer_requests(real.env, lambda: at, real.requests, real.live.places.root)
        assert [item.code for item in answers] == [code]
    assert real.now == wanted and len(live_ledger.read_ledger(real.ledger).entered) == lines + 1


def _base_with(real: _Real, **changes: Any) -> None:
    """같은 모델인데 1층이나 운용 설정이 다른 것을 실전에 넣는다."""
    base = next(path for path in (real.pointer / "policies").iterdir())
    real.put(base, _at(LATER, dt.time(18, 30)), **changes)


def _refuse(name: str) -> Any:
    def refuse(*_: Any, **__: Any) -> None:
        raise live_change.NotChanged(f"no {name}")

    return lambda real: real.patch.setattr(live_buttons, name, refuse)


class _Disk:
    """장부의 폴더에 쓰는 걸음을 세어 at번째에서 한 번이나 그 뒤로 계속 실패한다. 줄 하나는 다섯 걸음이다: 줄 쓰기(반만 씀), 줄의
    fsync, 머리 파일의 fsync, 이름 바꾸기, 폴더의 fsync."""

    def __init__(self, patch: pytest.MonkeyPatch, folder: Path, at: int, is_lasting: bool) -> None:
        self.count, self.at, self.is_lasting = 0, at, is_lasting
        fsync, move, disk = os.fsync, os.replace, self
        synced_paths = (folder, folder / live_ledger.LEDGER_FILE_NAME, folder / f".{live_ledger.HEAD_FILE_NAME}.tmp")

        class File(FileIO):
            def write(self, content: bytes) -> int:
                if disk.fails():
                    super().write(content[:len(content) // 2])
                    raise OSError("disk is full")
                return super().write(content)

        def sync(descriptor: int) -> None:
            opened = os.fstat(descriptor)
            for path in synced_paths:
                try:
                    saved = path.stat()
                except FileNotFoundError:
                    continue
                if os.path.samestat(opened, saved):
                    if self.fails():
                        raise OSError("disk is full")
                    break
            fsync(descriptor)

        def rename(source: Any, target: Any, **options: Any) -> None:
            if Path(target).is_relative_to(folder) and self.fails():
                raise OSError("disk is full")
            move(source, target, **options)

        patch.setattr(live_ledger, "FileIO", File)
        patch.setattr(os, "fsync", sync)
        patch.setattr(os, "replace", rename)

    def fails(self) -> bool:
        self.count += 1
        return self.count - 1 == self.at or (self.is_lasting and self.count - 1 > self.at)


@pytest.mark.parametrize("action", ["enter", "rollback"])
@pytest.mark.parametrize("is_lasting", [False, True])
@pytest.mark.parametrize(("at", "is_cancelled"), [*((at, False) for at in range(10)), *((at, True) for at in range(5, 10))])
def test_the_answer_agrees_with_the_ledger_when_a_write_fails(
        real: _Real, monkeypatch: pytest.MonkeyPatch, action: str, is_lasting: bool, at: int, is_cancelled: bool) -> None:
    """장부의 쓰기가 어디서 실패해도 답이 장부와 어긋나지 않는다: 했다면 들어 있고, 거절이면 live repair를 쳐도 들어가지 않고, 모르면 요청을
    남겨 고친 뒤에 한 번만 끝맺는다. is_cancelled는 가리키는 파일을 바꾸지 못해 그만두는 줄(cancelled)에서 실패하는 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    when = _at(LATER, dt.time(19))
    old, wanted, code = base, new, "entered"
    real.press("a", "enter", NEXT, new[:16])
    if action == "rollback":
        assert real.answer(when) == [("a", "entered")]
        real.press("a", "rollback", *live_buttons.rollback_button(real.env, lambda: when))
        old, wanted, code = new, base, "rolled_back"
    lines = len(live_ledger.read_ledger(real.ledger).entered)
    write, calls = live_change.write_live_pointer, []

    def broken(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("no space")
        return write(*args, **kwargs)

    with monkeypatch.context() as patch:
        if is_cancelled:
            patch.setattr(live_change, "write_live_pointer", broken)
        _Disk(patch, real.ledger, at, is_lasting)
        seen = [item for _ in range(3) for item in real.answer(when)]
    codes = [item[1] for item in seen]
    assert set(codes[:-1]) <= {"failed"} and codes[-1] in ("failed", "refused", code)
    if codes[0] == "failed":
        assert "그동안 주문하지 않는다" in real.told[-len(codes)] and (codes[-1] != "failed" or real.told[-1] == real.told[-2])
    try:
        live_ledger.read_ledger(real.ledger)
    except live_ledger.LiveLedgerError:
        assert codes[-1] == "failed" and "live repair" in real.told[-1]
    try:
        live_change.repair(live_change.open_desk(real.env, lambda: when))
    except live_change.NotChanged:
        pytest.fail("the ledger cannot be repaired")
    if codes[-1] == "refused":
        assert is_cancelled and not list(real.requests.iterdir()) and real.now == old
        return
    if codes[-1] == "failed":
        assert real.answer(when) == [("a", code)]
    assert real.now == wanted and len(live_ledger.read_ledger(real.ledger).entered) == lines + 1
    assert not list(real.requests.iterdir())


def test_a_request_while_leaving_is_refused(real: _Real) -> None:
    """물러나는 중이면 현금으로 끝나므로 거절이라 답한다. 물러나기를 마친 뒤에도 들어가지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    at = _at(LATER, dt.time(19))
    desk = live_change.open_desk(real.env, lambda: _at(LATER, dt.time(12)))
    assert live_change.leave(desk, "그만") is False
    live_ledger.plan_change(real.ledger, bundle=None, first_day=OCTOBER[1], pointer="a" * 64, by="leave", reason="그만", at=at)
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(at) == [("a", "refused")] and "물러나기의 요청" in real.told[-1]
    assert live_change.finish_leave(real.env, lambda: at) is True and real.now is None


@pytest.mark.parametrize("action", ["enter", "rollback"])
@pytest.mark.parametrize("cut", ["entered", "answer"])
def test_a_finished_change_while_leaving_says_it_is_soon_cash(real: _Real, monkeypatch: pytest.MonkeyPatch, action: str, cut: str) -> None:
    """파일까지 바꾼 뒤나 답을 적기 앞에 끊긴 채 물러나기를 요청했으면, 답에 곧 현금이 된다고 덧붙인다. 물러나는 중이 아니면 말하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    at, code = _at(LATER, dt.time(19)), "entered" if action == "enter" else "rolled_back"
    real.press("a", "enter", NEXT, new[:16])
    if action == "rollback":
        assert real.answer(at) == [("a", "entered")]
        real.press("a", "rollback", *live_buttons.rollback_button(real.env, lambda: at))
    _cut(monkeypatch, live_change, "enter_change", "before" if cut == "entered" else "after")
    with pytest.raises(_Dead):
        real.answer(at)
    request, soon = real.ledger / "leave.request.json", "실전은 곧 현금이 된다"
    request.write_text("{}")
    assert real.answer(at) == [("a", "failed" if cut == "entered" else code)] and real.told[-1].endswith(soon)
    if cut == "entered":
        request.unlink()
        assert real.answer(at) == [("a", code)] and soon not in real.told[-1]


def test_a_leave_cut_at_night_is_told_too(real: _Real) -> None:
    """요청 파일 없이 끝맺지 않은 현금도 물러나는 중이다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    at = _at(LATER, dt.time(19))
    live_ledger.plan_change(real.ledger, bundle=None, first_day=OCTOBER[1], pointer="a" * 64, by="leave", reason="그만", at=at)
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(at) == [("a", "failed")] and real.told[-1].endswith("실전은 곧 현금이 된다")


@pytest.mark.parametrize(("ahead", "time", "code"), [
    (5, dt.time(23, 50), "rolled_back"), (6, dt.time(0, 10), "stale"), (12, EVENING, "stale"), (None, EVENING, "stale")])
def test_an_old_rollback_is_not_done_when_the_ledger_is_mended(real: _Real, ahead: int | None, time: dt.time, code: str) -> None:
    """장부가 끊겨 남은 되돌리기는 누른 날 뒤의 다섯째 거래일까지만 된다. 누른 때가 지금보다 뒤면 모르는 것이라 하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    at = _at(LATER, dt.time(19))
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(at) == [("a", "entered")]
    month, start = live_buttons.rollback_button(real.env, lambda: at)
    real.press("b", "rollback", month, start, at=at if ahead is not None else _at(OCTOBER[3]))
    book = real.ledger / "bundles.jsonl"
    with book.open("ab") as stream:
        stream.write(b'{"at"')
    assert real.answer(at) == [("b", "failed")]
    then = _at(OCTOBER[1 if ahead is None else ahead], time)
    live_ledger.repair_ledger(real.ledger)
    assert real.answer(then) == [("b", code)] and real.now == (base if code == "rolled_back" else new)
    if code == "stale":  # 다시 누르면 된다.
        real.press("c", "rollback", month, start, at=then)
        assert "다시 누른다" in real.told[-1] and real.answer(then) == [("c", "rolled_back")]


def test_an_old_rollback_already_begun_is_finished(real: _Real, monkeypatch: pytest.MonkeyPatch) -> None:
    """기한 앞에 파일까지 바꾼 되돌리기는 기한이 지나도 끝맺고 했다고 답한다. 거래일을 모르면 새로 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    at, late = _at(LATER, dt.time(19)), _at(OCTOBER[12])
    real.press("a", "enter", NEXT, new[:16])
    assert real.answer(at) == [("a", "entered")]
    month, start = live_buttons.rollback_button(real.env, lambda: at)
    real.press("b", "rollback", month, start, at=at)
    holidays = real.env.pop("ROBOFRAMEWORK_MARKET_HOLIDAYS")
    assert real.answer(at) == [("b", "refused")] and real.now == new
    real.env["ROBOFRAMEWORK_MARKET_HOLIDAYS"] = holidays
    real.press("b", "rollback", month, start, at=at)
    _cut(monkeypatch, live_change, "enter_change", "before")
    with pytest.raises(_Dead):
        real.answer(at)
    assert real.answer(late) == [("b", "rolled_back")] and real.now == base


@pytest.mark.parametrize("is_readable", [True, False])
def test_a_done_button_is_not_refused_when_the_pointer_is_wrong(real: _Real, is_readable: bool) -> None:
    """들어간 뒤 답을 적기 앞에 가리키는 파일이 깨지거나 다른 것이 됐으면 거절이라 하지 않고 요청을 남긴다. 고쳐지면 했다고 답한다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    at, pointer = _at(LATER, dt.time(19)), real.pointer / "current.json"
    real.press("a", "enter", NEXT, new[:16])
    assert [item.code for item in live_buttons.answer_requests(real.env, lambda: at, real.requests, real.live.places.root)] == ["entered"]
    kept = pointer.read_bytes()
    pointer.write_text(json.dumps({**json.loads(kept), "planned": "a" * 64}) if is_readable else "{")
    assert real.answer(at) == [("a", "failed")]
    pointer.write_bytes(kept)
    assert real.answer(at) == [("a", "entered")] and len(live_ledger.read_ledger(real.ledger).entered) == 2


def _locked(real: _Real) -> None:
    LiveStop(AccountPaths(real.account)).lock("x", "crashed", "탈", _at(LATER))


def _changed_policy(real: _Real) -> None:
    folder = real.live.places.live / "policies" / _offer(real).policy
    (folder / json.loads((folder / "deploy.json").read_text())["policy"] / "policy.json").write_text("{}")


def _other_live(real: _Real) -> None:
    folder = real.pointer.parent / "other"
    real.live.learn(folder, "2024-07")
    real.put(folder, _at(LATER, dt.time(18, 30)))


@pytest.mark.parametrize(("spoil", "told"), [
    (_refuse("_require_ready_account"), "no _require_ready"),
    (_refuse("require_qualified"), "no require_qualified"),
    (lambda real: _base_with(real, experiment_id="d" * 64), "1층이나 운용 설정"),
    (lambda real: _base_with(real, settings_id="d" * 64), "1층이나 운용 설정"),
    (lambda real: _base_with(real, attempt=99), "1층이나 운용 설정"),
    (lambda real: _base_with(real, setting="e" * 64), "1층이나 운용 설정"),
    (_locked, "잠겨 있어"),
    (_changed_policy, "지문과 다르다"),
    (_other_live, "실전의 모델이 달라졌다"),
    (lambda real: real.put(None, _at(LATER, dt.time(18, 30))), "든 묶음이 없다"),
    (lambda real: (real.ledger / "leave.request.json").write_text("{}"), "물러나기의 요청"),
    (lambda real: (real.live.places.root / OFFER_FILE).write_text("{"), "제안을 읽을 수 없다"),
    (lambda real: (real.pointer / "current.json").write_text("{}"), "live repair"),
    (lambda real: real.env.pop("ROBOFRAMEWORK_RESEARCH_SETTINGS"), "RESEARCH_SETTINGS"),
])
def test_an_entry_is_refused_and_told(real: _Real, spoil: Any, told: str) -> None:
    """잠겼거나, 정책이 달라졌거나, 실전이 달라졌거나, 물러나는 중이거나, 하나라도 모르면 넣지 않고 까닭을 말한다. 장부의 줄은 늘지 않고
    잠금도 풀리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    spoil(real)
    book, lock = real.ledger / "bundles.jsonl", LiveStop(AccountPaths(real.account)).refusal()
    before = book.read_bytes()
    real.press("a", "enter", NEXT, new[:16])
    (found,) = live_buttons.answer_requests(real.env, lambda: _at(LATER, dt.time(19)), real.requests, real.live.places.root)
    assert (found.code, found.is_final) == ("refused", True) and told in found.text
    assert book.read_bytes() == before and LiveStop(AccountPaths(real.account)).refusal() == lock


def test_old_and_broken_requests(real: _Real) -> None:
    """달이나 지문이 다르면 지난 버튼이고, 모양이 틀리면 읽을 수 없는 요청이다. 낯선 파일은 두고, 다른 명령이 잡고 있으면 답하지 않고
    기다린다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    base, new = _won(real)
    at = _at(LATER, dt.time(19))
    real.press("a", "enter", MONTH, new[:16])
    real.press("b", "enter", NEXT, base[:16])
    real.press("c", "rollback", NEXT, base[:16])
    (real.requests / "d.json").write_text(json.dumps({"action": "enter", "month": NEXT, "fingerprint": new[:16],
                                                    "asked_at": at.isoformat(), "x": 1}))
    (real.requests / "e.json").symlink_to(real.requests / "a.json")
    (real.requests / "not a request.json").write_text("{}")
    assert real.answer(at) == [("a", "stale"), ("b", "stale"), ("c", "stale"), ("d", "broken"), ("e", "broken")]
    assert [path.name for path in real.requests.iterdir()] == ["not a request.json"] and real.now == base
    real.press("f", "enter", NEXT, new[:16])
    desk = live_change.open_desk(real.env, lambda: at)
    with live_change._alone(desk):
        assert real.answer(at) == []
    assert real.answer(at) == [("f", "entered")] and real.now == new
    with pytest.raises(ValueError, match="wrong name"):
        live_buttons.forget_request(real.requests, "../x")


def test_an_unfinished_change_is_tried_again(real: _Real, monkeypatch: pytest.MonkeyPatch) -> None:
    """파일은 바꿨는데 장부에 끝맺지 못했으면 성공이라 하지 않는다. 요청을 남겨 두면 다음에 끝맺고, 줄은 한 번만 는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _, new = _won(real)
    at, kept = _at(LATER, dt.time(19)), live_change.enter_change
    real.press("a", "enter", NEXT, new[:16])

    def full(*_: Any, **__: Any) -> None:
        raise live_ledger.LiveLedgerError("no space")

    monkeypatch.setattr(live_change, "enter_change", full)
    assert real.answer(at) == [("a", "failed")] and real.answer(at) == [("a", "failed")]
    monkeypatch.setattr(live_change, "enter_change", kept)
    assert real.answer(at) == [("a", "entered")] and real.now == new
    assert [change.by for change in live_ledger.read_ledger(real.ledger).entered] == ["command", "button"]


def test_the_places_come_from_the_environment(tmp_path: Path) -> None:
    """실전의 두 폴더는 변수로 받고, 없으면 실전이 없는 것이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    env = {name: str(tmp_path / name[-9:]) for name in (
        "ROBOFRAMEWORK_RETRAIN_DIR", "ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_JOURNAL_DIR", "ROBOFRAMEWORK_RESEARCH_SETTINGS",
        "ROBOFRAMEWORK_AGENTS_DIR")}
    env["ROBOFRAMEWORK_JOURNAL_DIR"] = str(tmp_path / "far" / "journal")
    plain = RetrainPlaces.from_env(env)
    assert (plain.live_ledger, plain.live_pointer) == (None, None)
    found = RetrainPlaces.from_env({**env, "ROBOFRAMEWORK_LIVE_LEDGER_DIR": "/a", "ROBOFRAMEWORK_LIVE_POLICY_POINTER": "/b"})
    assert (found.live_ledger, found.live_pointer) == (Path("/a"), Path("/b"))
