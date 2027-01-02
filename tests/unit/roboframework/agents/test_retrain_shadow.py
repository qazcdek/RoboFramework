"""함께 굴리기: 무엇을 언제 굴리는지, 명령의 인자, 끝마다의 다룸, 바꾸기와의 차례. 끝의 시험 하나는 진짜 명령만으로 한 달을 처음부터
끝까지 잇는다.

@doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
"""

import datetime as dt
import functools
import hashlib
import json
import random
import shutil
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.agents import retrain, retrain_change
from roboframework.agents.execute import ChildResult
from roboframework.agents.retrain import MEMORY_TO_COMPARE, run_evening, run_night
from roboframework.agents.retrain_change import ask_rollback, register
from roboframework.agents.retrain_judge import read_report
from roboframework.agents.retrain_pointer import read_pointer
from roboframework.agents.retrain_shadow import MODEL_SECONDS, models_to_roll, shadow_command
from roboframework.agents.retrain_state import SHADOW_MODELS, RetrainPlaces, read_month, tidy_months, write_month

pytest.importorskip("torch")  # 아래 모듈도 PyTorch가 없으면 건너뛴다. 반쯤 읽힌 그 모듈에서 가져오지 않게 먼저 본다.

from tests.unit.roboframework.agents.test_retrain_change import (  # noqa: E402, F401 - 픽스처다
    FIRST,
    KST,
    MONTH,
    NEXT,
    EVENING,
    NIGHT,
    SECOND,
    SEPTEMBER,
    _added,
    _at,
    _Live,
    data_dir,
    experiment,
    in_process,
    live,
    research,
    settings,
    stay_here,
    world,
)


def _policies(argv: list[str]) -> list[tuple[str, str]]:
    return [(argv[at + 1], argv[at + 2]) for at, item in enumerate(argv) if item == "--policy"]


def _given(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def _wait(live: _Live) -> str:  # noqa: F811
    """지난달의 후보도 더해진 모델도 없고, 이번 달의 후보가 셋째 거래일부터 굴려지기를 기다리는 자리. 후보의 지문을 준다."""
    fingerprint = live.candidate(NEXT, check={"fingerprint": "", "on": str(SECOND)})
    state = read_month(live.places, NEXT)
    write_month(live.places, replace(state, check={**state.check, "fingerprint": fingerprint}))
    shutil.rmtree(live.places.root / "shadow")
    return fingerprint


def test_the_candidate_is_rolled_from_the_day_after_its_check(live: _Live) -> None:  # noqa: F811
    """개장일의 저녁마다 한 번, 검사한 다음 거래일부터, 검사 때 적은 지문으로 부른다. 휴장일과 밤에는 부르지 않는다. 기록과 1층
    모델은 다시 학습의 폴더에만 둔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    fingerprint = _wait(live)
    live.look(SECOND)
    assert live.rolled == []
    for day in (SEPTEMBER[2], SEPTEMBER[3]):
        live.look(day)
        live.look(day, NIGHT)
    live.look(dt.date(2024, 9, 16))  # 휴장일
    live.look(dt.date(2024, 9, 7))  # 토요일
    assert [_given(argv, "--date") for argv in live.rolled] == [str(SEPTEMBER[2]), str(SEPTEMBER[3])]
    argv, root = live.rolled[0], live.places.root
    assert _policies(argv) == [(str(live.places.work(NEXT) / "deploy"), fingerprint)]
    assert _given(argv, "--policy-pointer") == str(live.places.live) and _given(argv, "--shadow-dir") == str(root / "shadow")
    assert _given(argv, "--models-dir") == str(live.places.work(NEXT) / SHADOW_MODELS)
    assert "--full-history" not in argv and "--retrain-days" not in argv
    assert live.notices() == []


def test_the_model_before_the_added_one_is_rolled_too(live: _Live) -> None:  # noqa: F811
    """더해진 모델이 있는 달에는 이전 모델도 굴린다. 바꾼 그날에는 이미 다음 날의 모델이라 굴리지 않는다. 다른 시험의 후보, 끝난
    후보는 굴리지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    before, _ = _added(live)
    assert live.rolled == []
    live.look(FIRST)  # 같은 날 저녁에 다시 불려도 다음 날부터 쓰일 모델을 오늘 것으로 적지 않는다
    assert live.rolled == []
    live.look(SECOND)
    previous = live.now_used.previous
    assert _policies(live.rolled[-1]) == [(str(live.places.live / "policies" / previous.policy), before)]
    new = _wait(live)
    live.look(SEPTEMBER[2])
    assert [item for _, item in _policies(live.rolled[-1])] == [new, before]
    state, pointer = read_month(live.places, NEXT), live.now_used
    for changes in ({"test_id": "other"}, {"stage": "trained"}):
        assert [item for _, item in models_to_roll(live.places, pointer, replace(state, **changes), SEPTEMBER[2])] == [before]
    assert models_to_roll(live.places, replace(pointer, stage="settled"), None, SEPTEMBER[2]) == []


def test_the_day_is_rolled_before_the_change(live: _Live) -> None:  # noqa: F811
    """되돌리기를 누른 날에도 그날 아침의 모델로 먼저 굴리고 그다음에 되돌린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#52-함께-굴리기
    """
    before, new = _added(live)
    ask_rollback(live.places, "command-1")
    seen = []
    real = live.learner

    def learner(argv: Any, *given: Any) -> ChildResult:
        seen.append((argv[3], live.now_used.fingerprint))
        return real(argv, *given)

    live.learner = learner
    live.look(SECOND)
    assert seen == [("shadow-targets", new)] and live.now_used.fingerprint == before


def test_the_command_follows_the_targets_of_the_day(live: _Live, tmp_path: Path) -> None:  # noqa: F811
    """그날 목표의 사본에서 모든 날로 배운 1층을 썼을 때만 `--full-history`를 준다. 다시 배우는 간격도 그 파일의 것이다. 장부의 폴더를
    모르면 부르지 않는다. 사본이 없거나 다른 날의 것이거나 깨졌으면 둘 다 주지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    from roboframework.trading.accounts import AccountPaths

    _wait(live)
    folder = AccountPaths(tmp_path / "account").service_targets_dir
    folder.mkdir(parents=True)
    live.places = replace(live.places, trading_dir=tmp_path / "account", confirmation_dir=tmp_path / "c", holdout_dir=tmp_path / "h")

    def rolled(number: int, content: object) -> list[str]:
        day = SEPTEMBER[number]
        (folder / f"{day}.json").write_text(content if isinstance(content, str) else json.dumps({"day": str(day), **content}))
        live.look(day)
        return live.rolled[-1]

    deployed = {"source": "deployed", "retrain_days": 15}
    full = rolled(2, {"allocation": deployed, "full_history": {"used": "full"}})
    assert "--full-history" in full and _given(full, "--retrain-days") == "15"
    assert (_given(full, "--confirmation-dir"), _given(full, "--holdout-dir")) == (str(tmp_path / "c"), str(tmp_path / "h"))
    for number, content in ((3, {"allocation": deployed, "full_history": {"used": "tested"}}), (4, "{"), (6, {"full_history": {"used": None}}),
                            (5, {"day": "2024-09-02", "allocation": deployed, "full_history": {"used": "full"}})):
        argv = rolled(number, content)
        assert "--full-history" not in argv and "--holdout-dir" not in argv
        assert _given(argv, "--retrain-days") == ("15" if number == 3 else None)
    places = replace(live.places, holdout_dir=None)
    assert shadow_command(places, SECOND, [], {"full_history": {"used": "full"}}) == "ledgers_missing"


@pytest.mark.parametrize(("answer", "code"), [
    (ChildResult(1), "crashed"), (ChildResult(-9), "crashed"), (ChildResult(-9, "memory"), "memory"),
    (ChildResult(-9, "overrun"), "overrun"), (ChildResult(2), "refused"),
    (ChildResult(3, output='{"shadow": null, "reason": "stale_quotes", "message": "x"}'), "stale_quotes"),
    (ChildResult(4, output='{"shadow": null, "reason": "no_policy", "message": "x"}'), "no_policy"), (ChildResult(3, output="x"), "crashed"),
    (ChildResult(4, output='{"reason": "1 <b>"}'), "crashed"),
])
def test_a_missed_day_is_told_once_and_stops_nothing(live: _Live, answer: ChildResult, code: str) -> None:  # noqa: F811
    """어느 끝이든 바꾸기는 그대로 하고, 까닭이 달라질 때만 알린다. 틀린 파일(2)이면 1층 모델의 폴더를 지워 다음 날 새로 배운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    before, _ = _added(live)
    models = live.places.work(NEXT) / SHADOW_MODELS
    models.mkdir(parents=True)
    count = len(live.notices())
    live.learner = lambda argv, *_: answer
    assert live.look(SECOND).problem == f"shadow:{code}" and models.exists() == (code != "refused")
    ask_rollback(live.places, "command-1")
    assert live.look(SEPTEMBER[2]).problem == f"shadow:{code}" and live.now_used.fingerprint == before
    ask_rollback(live.places, "command-2")
    live.look(SEPTEMBER[2], NIGHT)
    assert [item for item in live.notices()[count:] if item[0] == "shadow"] == [("shadow", code)]


def test_it_waits_for_homework_and_leaves_time_for_the_rest(live: _Live) -> None:  # noqa: F811
    """숙제에 비켜 주면 다시 기다려 잇는다. 19:25까지 잠금을 얻지 못하거나, 메모리나 시간이 모자라면 그날은 빠진 날이다. 늦게 불려도
    20:25를 넘지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    import fcntl
    import os

    _added(live)
    ends = []

    def learner(argv: Any, env: Any, fds: Any, deadline: dt.datetime, *_: Any) -> ChildResult:
        ends.append(deadline)
        live.clock += dt.timedelta(minutes=5)
        return ChildResult(-9, "stopped") if len(ends) == 1 else ChildResult(0)

    live.learner = learner
    assert live.look(SECOND).problem is None and ends == [_at(SECOND, dt.time(19, 25))] * 2

    def late(time: dt.time, memory: int = 30 * 10**9) -> str | None:
        live.clock = _at(SEPTEMBER[2], time)

        def sleep(seconds: float) -> None:
            live.clock += dt.timedelta(seconds=seconds)

        return run_evening(live.places, holidays={2024: frozenset()}, environ={}, now=lambda: live.clock, sleep=sleep,
                           learner=learner, memory=lambda: memory).problem

    assert late(dt.time(19, 40)) is None and ends[-1] == _at(SEPTEMBER[2], dt.time(20, 10))
    assert late(dt.time(20, 10)) is None and ends[-1] == _at(SEPTEMBER[2], dt.time(20, 25))
    count = len(ends)
    assert MODEL_SECONDS == 300 and late(dt.time(20, 16)) == "shadow:no_time"
    assert late(dt.time(18, 10), MEMORY_TO_COMPARE - 1) == "shadow:low_memory"
    held = os.open(live.places.homework_lock, os.O_RDWR)
    fcntl.flock(held, fcntl.LOCK_EX)
    assert late(dt.time(18, 10)) == "shadow:no_compute_lock" and _at(SEPTEMBER[2], dt.time(19, 25)) <= live.clock
    os.close(held)
    assert len(ends) == count


def test_a_closed_gate_rolls_nothing_and_closes_the_candidate(live: _Live) -> None:  # noqa: F811
    """굴리기 앞에 관문을 보고, 닫혔으면 굴리지 않고 그달의 후보를 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#7-관문을-보는-때
    """
    _wait(live)
    (live.places.trade_gate_dir / "trade_gate.json").unlink()
    live.look(SEPTEMBER[2])
    assert live.rolled == [] and read_month(live.places, NEXT).reason == "gate_missing"


def test_an_error_while_rolling_does_not_stop_the_change(live: _Live, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """굴리기에서 뜻밖의 탈이 나도 되돌리기는 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    before, _ = _added(live)

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(retrain, "roll_models", broken)
    ask_rollback(live.places, "command-1")
    assert live.look(SECOND).problem == "error:RuntimeError" and live.now_used.fingerprint == before


def test_the_next_month_drops_the_first_layers(live: _Live) -> None:  # noqa: F811
    """함께 굴리기의 1층 모델은 다음 달의 정리가 지운다. 판정을 기다리는 후보와 기록은 남는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    live.candidate()
    work = live.places.work(MONTH)
    (work / SHADOW_MODELS).mkdir()
    tidy_months(live.places, NEXT, _at(FIRST))
    assert not (work / SHADOW_MODELS).exists() and (work / "deploy").exists() and (live.places.root / "shadow" / MONTH).exists()


# ── 진짜 명령으로 처음부터 끝까지 ─────────────────────────────────────────────


CLOSED = {2019: frozenset(), 2020: frozenset(), 2021: frozenset({dt.date(2021, 3, 1), dt.date(2021, 5, 5), dt.date(2021, 5, 19)})}


def _open_days(first: dt.date, last: dt.date) -> list[dt.date]:
    days = [first + dt.timedelta(days=number) for number in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5 and day not in CLOSED[day.year]]


def _store_prices(folder: Path, days: list[dt.date]) -> None:
    """저마다 다르게 흔들리는 여덟 종목의 진짜 모양의 저장소."""
    from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
    from roboframework.storage import (
        AdjustedDailyBarStore,
        AdjustedDay,
        IndexCloseStore,
        RawDailyBarStore,
        SecurityGroupStore,
    )

    items = [Instrument(market=Market.KR, symbol=f"{number + 1:06d}", asset_class=AssetClass.STOCK) for number in range(8)]
    bars: dict[Any, list[Any]] = {}
    for number, item in enumerate(items):
        chance, price, bars[item] = random.Random(number), 10_000 * (number + 1), []
        for day in days:
            price = round(price * (1 + chance.gauss(0, 0.02)))
            value = Decimal(price)
            bars[item].append(Bar(instrument=item, interval=BarInterval.DAY, open=value, high=value, low=value, close=value,
                                  start=dt.datetime.combine(day, dt.time(0), Market.KR.timezone), volume=Decimal(1000)))
    raw = RawDailyBarStore(folder)
    for at, day in enumerate(days):
        raw.replace_day(Market.KR, day, [bars[item][at] for item in items], [], listed_shares=dict.fromkeys(items, 1000))
    AdjustedDailyBarStore(folder).replace(Market.KR, {
        item: [AdjustedDay(day=day, bar=bar) for day, bar in zip(days, series, strict=True)] for item, series in bars.items()})
    index = IndexCloseStore(folder)
    for name in ("KOSPI", "KOSPI200"):
        index.update(Market.KR, name, {day: Decimal(round(300 * (1.01 if at % 3 else 0.985) ** (at % 40))) for at, day in enumerate(days)})
    index.update(Market.KR, "CD91", dict.fromkeys(days, Decimal("0.7")))
    SecurityGroupStore(folder).update(Market.KR, {item.symbol: "ST" for item in items})


def test_a_whole_month_with_the_real_commands(tmp_path: Path, research: Any, experiment: Callable,  # noqa: F811
                                              monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """진짜 `deploy-policy`로 배우고, 진짜 검사를 지나고, 진짜 `shadow-targets`로 날마다 굴리고, 진짜 `compare-returns`로 견줘 이긴
    후보를 알리고, 다음 살핌에 더하고, 사람이 되돌린다. 시세, 시계, 매매 기록만 지어낸 것이다. 관문의 층은 통과한 것으로 둔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    from roboframework.agents import retrain_check
    from roboframework.experiments import cli, policy_test, shadow_targets, targets
    from roboframework.market import Market
    from roboframework.storage.backfill import BackfillStatus, BackfillStatusLog
    from tests.unit.roboframework.experiments.test_deploy_steps import Nights
    from tests.unit.roboframework.trading.test_bundle_month import _Account

    root = tmp_path / "real"
    root.mkdir()
    nights = Nights(root, research, experiment, monkeypatch)
    (root / "settings.json").write_text(nights.command.research.to_json())
    (root / "holidays.json").write_text(json.dumps({str(year): [str(day) for day in days] for year, days in CLOSED.items()}))
    (root / "homework").mkdir()
    (root / "homework/compute.lock").write_text("")

    def add(name: str, part: str, value: object) -> None:
        """지어낸 시도의 결과에 진짜 시도라면 있을 칸을 채운다."""
        file = next(root.glob(f"{name}/*1/result.json"))
        document = json.loads(file.read_text())
        found = document.get("result") or document
        found[part] = {**(found.get(part) or {}), **value}
        file.write_text(json.dumps(document))

    add("journal", "split", {"holdout_end": "2021-02-26"})
    add("allocations", "allocation", {"folds": [{"number": 1, "training": {"end": "2020-12-30"}, "validation": {"end": "2021-02-26"}}]})
    data = root / "data"
    _store_prices(data, _open_days(dt.date(2019, 8, 1), dt.date(2021, 6, 4)))
    BackfillStatusLog(data).write(Market.KR, BackfillStatus(first_day=dt.date(2019, 8, 1), survivors_only=False, delisted_count=1))
    layer = {"passed": True, "evidence": "x"}
    (root / "gate").mkdir()
    (root / "gate/trade_gate.json").write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer, "checked_at": "2021-02-01T00:00:00+09:00"}))
    here = lambda works, limit, name: [work() for work in works]  # noqa: E731
    for module in (policy_test, shadow_targets):
        monkeypatch.setattr(module, "run_in_processes", here)
    monkeypatch.setattr(targets, "_run_process", lambda work: work())

    def command(*argv: object) -> dict[str, Any]:
        capsys.readouterr()
        code = cli.main([str(item) for item in argv])
        out = capsys.readouterr()
        assert code == 0, (argv, out)
        return json.loads(out.out)

    folders = ("--data-dir", data, "--journal-dir", root / "journal", "--settings", root / "settings.json")
    command("deploy-policy", nights.command.trial, "--rounds", 3, "--seed-count", 2, *folders, "--policy-dir", root / "policy_tests",
            "--holdout-dir", root / "none", "--trade-gate-dir", root / "gate", "--early-start", "2019-08-01", "--output-dir", root / "base",
            "--models-dir", root / "base-models", "--data-end", "2021-02-26", "--trial-count", 1)
    shutil.copytree(root / "base/seeds/7/policy", next(root.glob("allocations/*1")) / "folds/1/policy")
    account = _Account(root / "account")
    account.paths.journal_file.write_text(account.paths.journal_file.read_text().replace("2027-01-04", "2021-03-02"))
    places = RetrainPlaces(root=root / "trusted", data_dir=data, journal_dir=root / "journal", allocation_dir=root / "allocations",
                           settings_file=root / "settings.json", agents_dir=root / "agents", trade_gate_dir=root / "gate",
                           holidays_file=root / "holidays.json", trading_dir=account.paths.folder, is_auto=True)
    places.root.mkdir()
    monkeypatch.setattr(retrain_change, "_DEFAULT_ROLL_START", dt.date(2021, 3, 2))
    clock = SimpleNamespace(now=dt.datetime(2021, 3, 12, 12, tzinfo=KST))

    def check(argv: list[str]) -> str:
        capsys.readouterr()
        assert retrain_check.main(argv) == 0
        return capsys.readouterr().out

    shown = functools.partial(register, places, root / "base", holidays=CLOSED, now=clock.now,
                              load=lambda folder: json.loads(check(["load", str(folder)]))["problem"])
    assert shown(confirm=shown(confirm=None)["confirm"])["result"] == "registered"
    base, called, failed = read_pointer(places), [], []

    def learner(argv: Any, *_: Any) -> ChildResult:
        argv = list(argv)
        called.append(argv[3])
        if argv[2] == "roboframework.agents.retrain_check":
            return ChildResult(0, output=check(argv[3:]))
        if "--stop-at" in argv:  # 지어낸 시계의 밤은 지난 때다.
            argv[argv.index("--stop-at") + 1] = "2999-01-01T00:00:00+00:00"
        capsys.readouterr()
        code = cli.main(argv[3:])
        out = capsys.readouterr()
        failed.extend([] if code == 0 else [(argv, code, out)])
        return ChildResult(code, output=out.out)

    def look(day: dt.date, time: dt.time) -> Any:
        clock.now = dt.datetime.combine(day, time, KST)
        done = dt.datetime.combine(day, dt.time(20, 30), KST).astimezone(dt.UTC)
        (data / "services/collection").mkdir(parents=True, exist_ok=True)
        (data / "services/collection/state.json").write_text(json.dumps({"jobs": {"daily_raw_kis": {"completed_slot": done.isoformat()}}}))

        def sleep(seconds: float) -> None:
            clock.now += dt.timedelta(seconds=seconds)

        run = run_evening if time == EVENING else run_night
        report = run(places, holidays=CLOSED, environ={}, now=lambda: clock.now, sleep=sleep, learner=learner, memory=lambda: 30 * 10**9)
        assert report.problem is None and not failed, (report, failed)
        return report

    def morning(day: dt.date) -> None:
        """그날의 진짜 목표와, 그것으로 매매를 마친 기록."""
        file = account.paths.service_targets_dir / f"{day}.json"
        made = command("targets", "--date", day, *folders, "--policy-pointer", places.live, "--allocation-dir", root / "allocations",
                       "--market-holidays", root / "holidays.json", "--targets-dir", root / "targets", "--models-dir", root / "models")
        file.write_text(json.dumps(made))
        account.state(day, targets={"status": "done", "sha256": hashlib.sha256(file.read_bytes()).hexdigest()})
        account.run(day)

    may = _open_days(dt.date(2021, 5, 3), dt.date(2021, 5, 31))
    look(may[0], NIGHT)
    new = read_month(places, "2021-05").check["fingerprint"]
    assert called == ["deploy-policy", "roll"] and read_month(places, "2021-05").stage == "checked"
    for day in may[1:]:
        morning(day)
        look(day, EVENING)
        look(day, NIGHT)
    assert called[2:] == ["shadow-targets"] * (len(may) - 1)
    for day in may[1:]:
        record = json.loads((places.root / f"shadow/2021-05/{day}.json").read_text())
        assert [item["fingerprint"] for item in record["models"]] == [base.fingerprint, new]
        assert all(item["refused"] is None and item["weights"] for item in record["models"])
    first, second, third = dt.date(2021, 6, 1), dt.date(2021, 6, 2), dt.date(2021, 6, 3)
    look(first, EVENING)
    report = read_report(places, "2021-05")
    assert (report.stage, report.action, report.next, report.reason) == ("judged", "add", new, None)
    assert report.candidate["won"] and report.candidate["difference"] > 0 and report.candidate["days"] == len(may) - 1
    assert called[-1] == "compare-returns" and called.count("compare-returns") == 1

    def told() -> list[tuple[str, str]]:
        lines = [json.loads(line) for line in (places.root / "notices.jsonl").read_text().splitlines()]
        return [(line["key"], line["code"]) for line in lines]

    # 알린 살핌에서는 바꾸지 않고, 다음 살핌에 바꾼다. 되돌린 날에도 그날 아침의 두 모델을 먼저 굴린다.
    assert told() == [("judged:2021-05:2021-06-01 evening", "add")] and read_pointer(places).fingerprint == base.fingerprint
    look(first, NIGHT)
    now = read_pointer(places)
    assert (now.fingerprint, now.stage, now.used_from, now.previous.fingerprint) == (new, "added", str(second), base.fingerprint)
    ask_rollback(places, "command-1")
    morning(second)
    look(second, EVENING)
    record = json.loads((places.root / f"shadow/2021-06/{second}.json").read_text())
    # 첫 밤에 6월의 후보도 배웠다. 쓰는 모델, 그 후보, 이전 모델의 셋이다.
    latest = read_month(places, "2021-06").check["fingerprint"]
    assert [item["fingerprint"] for item in record["models"]] == [new, latest, base.fingerprint] and record["used"] == new
    back = read_pointer(places)
    assert (back.fingerprint, back.stage, back.changed_by, back.used_from) == (base.fingerprint, "settled", "rollback", str(third))
    morning(third)
    assert json.loads((root / f"targets/{third}.json").read_text())["allocation"]["fingerprint"] == base.fingerprint
    assert told()[1:] == [("applied:2021-05:2021-06-01 evening", "add"), ("request:command-1", f"rolled_back:{base.policy}")]
