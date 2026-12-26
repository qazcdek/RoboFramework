"""자기개선 숙제: 계획 파일, 숙제 정하기와 실행, 세기, 이어 하기, 요약, 점검과 확인, 명령.

@doc: knowledge/semantic/design/ExperimentsHomework.md#13-테스트
"""

import dataclasses
import functools
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.backtest import ResearchSettings, StoredDailyMarketData
from roboframework.backtest.external import require_stored_external
from roboframework.experiments import (
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    ScreeningJournal,
    ScreeningRequest,
)
from roboframework.experiments.cli import main

from roboframework.experiments.homework import (
    HomeworkBook,
    HomeworkPlan,
    ModelProposers,
    is_booked,
    plan_week,
    review,
    round_key,
    run_week,
    slot_seed,
    week_of,
    week_seed,
)
from roboframework.features import PartChoice
from roboframework.models import experiment_from_json, write_experiment

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
WEEK = "2025-W02"
QUARTER = "2025Q1"
SHORT = PartChoice("momentum", {"days": 4, "skip_days": 1})


class FakeProposers:
    """후보 만들기를 흉내 낸다. 알파 하나와, 학습 길이를 씨앗에 따라 바꾼 변형.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#13-테스트
    """

    def __init__(self) -> None:
        self.alpha_calls: list[dict] = []

    def alpha_catalog(self) -> tuple:
        return ()

    def past_alpha(self, choice: PartChoice, t: float) -> tuple:
        return choice, t

    def propose_alphas(self, catalog, screened_keys, past_alphas, **options):  # type: ignore[no-untyped-def]
        self.alpha_calls.append(options)
        return (SimpleNamespace(choice=SHORT, origin="public_list", parents=(), change="", level=1),)

    def propose_variants(self, base, **options):  # type: ignore[no-untyped-def]
        for step in range(1, 40):
            days = base.training_days + (options["seed"] % 7) + step
            variant = dataclasses.replace(base, training_days=days)
            if variant.id not in options["known_ids"]:
                return (
                    SimpleNamespace(
                        experiment=variant,
                        kind="training",
                        width=options["width"],
                        change={"where": "training_days", "to": days},
                        tries=step,
                    ),
                )
        return ()


def _plan(fallback: Path, **changes: object) -> HomeworkPlan:
    document = {
        "format": "roboframework.homework-plan",
        "format_version": 1,
        "revision": 1,
        "weekly": {"screenings": 1, "variants": 3, "alpha_slots": 1},
        "screening": {
            "alphas": 1,
            "sources": {"public_list": 0.5, "variation": 0.5},
            "target": {"name": "forward_return", "params": {"horizon_days": 5}},
            "make_pairs": False,
            "explore_rate": 1.0,
            "level": 1,
        },
        "variants": {
            "width": "small",
            "kinds": {"hyperparameter": 0.4, "features": 0.3, "training": 0.2, "architecture": 0.1},
            "architectures": ["rank_linear_with_average"],
            "fallback": str(fallback),
        },
        "schedule": {"weekday": "saturday", "start": "01:00", "end_weekday": "sunday", "end": "22:00"},
        "budget": {"max_hours": 30, "workers": 1, "max_memory_gb": 8},
        "review_weeks": 4,
    }
    for group, values in changes.items():
        document[group] = {**document[group], **values} if isinstance(values, dict) else values
    return HomeworkPlan.from_document(document)


@pytest.fixture
def short(settings: ResearchSettings) -> ResearchSettings:
    """비교 기간이 짧아 검사 기간이 남는 연구 설정.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#13-테스트
    """
    return dataclasses.replace(settings, comparison_days=10)


@pytest.fixture
def world(data_dir: Path, short: ResearchSettings, experiment: Callable, tmp_path: Path, in_process: None) -> SimpleNamespace:
    """임시 폴더의 기록, 검사 기록, 숙제 폴더와 실행기, 바탕 실험 파일.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#13-테스트
    """
    fallback = tmp_path / "base.json"
    write_experiment(experiment(), fallback)
    journal = ExperimentJournal(tmp_path / "journal")
    screenings = ScreeningJournal(tmp_path / "screenings")
    runner = ExperimentRunner(
        journal=journal,
        settings=short,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        screenings=screenings,
    )
    book = HomeworkBook(tmp_path / "homework")
    book.save_plan(_plan(fallback))
    return SimpleNamespace(
        journal=journal, screenings=screenings, runner=runner, book=book, settings=short,
        fallback=fallback, proposers=FakeProposers(),
    )


def _begin(world: SimpleNamespace, week: str = WEEK) -> dict:
    tasks = plan_week(
        world.book.plan(),
        journal=world.journal,
        screenings=world.screenings,
        settings=world.settings,
        week=week,
        quarter=QUARTER,
        proposers=world.proposers,
    )
    world.book.begin_week(week, tasks)
    return tasks


def _run(world: SimpleNamespace, **overrides: object) -> object:
    arguments = {
        "journal": world.journal,
        "screenings": world.screenings,
        "clock": lambda: NOW,
        "proposers": world.proposers,
    } | overrides
    return run_week(world.runner, world.book, WEEK, **arguments)


def test_plan_file_and_revisions(tmp_path: Path) -> None:
    """계획 파일을 읽고 쓰며, 판은 하나씩 오르고, 틀린 값은 거부한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#3-숙제의-계획-파일
    """
    plan = _plan(tmp_path / "base.json")
    assert HomeworkPlan.from_json(plan.to_json()) == plan
    wider = plan.changed(variants={"width": "wide"})
    assert (wider.revision, wider.variants["width"], wider.variants["kinds"]) == (
        2, "wide", plan.variants["kinds"],
    )
    book = HomeworkBook(tmp_path / "homework")
    with pytest.raises(ValueError, match="no homework plan"):
        book.plan()
    with pytest.raises(ValueError, match="must be 1"):
        book.save_plan(wider)
    book.save_plan(plan)
    book.save_plan(wider)
    assert book.revisions() == (1, 2) and book.plan() == wider and book.plan(1) == plan
    document = plan.to_document()
    for change in (
        {"extra": 1},
        {"weekly": {"screenings": 1, "variants": 1, "alpha_slots": 2}},
        {"screening": {**document["screening"], "level": 5}},
        {"screening": {**document["screening"], "explore_rate": 2}},
        {"variants": {**document["variants"], "width": "huge"}},
        {"budget": {**document["budget"], "max_hours": 0}},
    ):
        with pytest.raises(ValueError):
            HomeworkPlan.from_document(document | change)
    assert week_of(NOW) == WEEK
    assert slot_seed(week_seed(1, WEEK), 1) == slot_seed(week_seed(1, WEEK), 1) != slot_seed(week_seed(2, WEEK), 1)


def test_a_week_is_written_before_it_runs_and_everything_counts(world: SimpleNamespace) -> None:
    """할 일을 돌리기 전에 적고, 검사와 실험이 모두 M과 시도 수에 들며, 칸 1에 탐색한 알파가 들어간다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#4-시도-세기와-홀드아웃
    """
    tasks = _begin(world)
    assert [task["id"] for task in tasks["tasks"]] == ["screening-1", "variant-1", "variant-2", "variant-3"]
    assert tasks["tasks"][1]["kind"] == "alpha" and tasks["base"]["number"] is None
    assert world.proposers.alpha_calls[0]["level"] == 1
    assert world.journal.count() == 0 and world.screenings.count() == 0
    with pytest.raises(ValueError, match="already planned"):
        world.book.begin_week(WEEK, tasks)

    done = _run(world)
    assert all(done.status(task["id"]) == "done" for task in tasks["tasks"]), done.progress
    attempts = world.journal.attempts()
    assert len(attempts) == 3
    assert all(attempt.proposed_by == "homework" for attempt in attempts)
    assert all(attempt.reason.startswith(f"homework {WEEK} variant-") for attempt in attempts)
    (screening,) = world.screenings.attempts()
    assert screening.proposed_by == "homework"
    assert world.screenings.tested_count() > 0
    alphas = done.progress["variant-1"]["alphas"]
    # 가짜 시세에서는 풀에 드는 것이 없어 탐색한 것(확률 1)이 들어간다.
    assert done.progress["variant-1"]["alpha_source"] in ("pool", "explored")
    assert "return_4d_skip_1d" in [item["name"] for item in alphas]
    assert len(alphas) <= world.book.plan().screening["pool_batch"]
    summary = done.summary
    assert summary["counts"]["attempts_added"] == 3
    assert summary["experiments"][0]["variant_kind"] == "alpha"
    assert summary["screening"][0]["alpha_candidates"] == 1
    assert summary["ranking"]["end"] is not None and summary["ranking"]["changed"]
    assert summary["text"].startswith(WEEK)
    # 홀드아웃은 쓰지 않는다.
    assert not any(path.name == "holdout" for path in world.book.directory.parent.iterdir())


def test_stopped_week_resumes(world: SimpleNamespace) -> None:
    """멈춘 뒤 다시 부르면 남은 것부터 하고, 돌던 것은 기록을 보고 끝났으면 다시 세지 않는다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#10-실행
    """
    _begin(world)
    asked = iter([False, False, True])
    first = _run(world, should_stop=lambda: next(asked, True))
    assert [first.status(name) for name in ("screening-1", "variant-1", "variant-2")] == [
        "done", "done", "pending",
    ]
    count = world.journal.count()
    # 꺼지는 동안 돌던 것처럼 끝난 칸을 running으로 되돌려 둔다.
    world.book.update(WEEK, "variant-1", status="running")
    # 시작만 하고 기록이 없는 칸은 한 번 다시 한다.
    world.book.update(WEEK, "variant-2", status="running")
    again = _run(world)
    assert again.status("variant-1") == "done"
    assert again.progress["variant-2"]["retries"] == 1
    assert all(again.status(name) == "done" for name in ("variant-2", "variant-3"))
    assert world.journal.count() == count + 2


def test_a_late_start_skips_the_rest(world: SimpleNamespace) -> None:
    """주가 지난 뒤 켜지면 남은 할 일을 건너뛰고 요약을 쓴다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#10-실행
    """
    _begin(world)
    later = _run(world, clock=lambda: NOW + timedelta(days=7))
    assert {later.status(name) for name in ("screening-1", "variant-1", "variant-2", "variant-3")} == {
        "skipped"
    }
    assert world.journal.count() == 0
    assert len(later.summary["skipped"]) == 4


def test_round_names_have_two_shapes_and_an_order(tmp_path: Path) -> None:
    """회차 이름은 주와 예약 회차 두 모양이고, 주 → 그 주의 예약 회차(n 순)로 늘어선다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#21-예약-회차
    """
    assert round_key("2026-W52") == ("2026-W52", 0) and round_key("2026-W52-B10") == ("2026-W52", 10)
    assert not is_booked("2026-W52") and is_booked("2026-W52-B1")
    for broken in ("2026-W52-B0", "2026-W52-B", "2026-W52-X1", "2026W52", "2026-W52-B01", "2026-W5"):
        with pytest.raises(ValueError):
            round_key(broken)
    book = HomeworkBook(tmp_path / "homework")
    names = ["2026-W53", "2026-W52-B10", "2026-W52-B2", "2026-W52", "2027-W01-B1", "2026-W52-B1"]
    for name in names:
        book.begin_week(name, {"week": name, "tasks": []})
    assert book.weeks() == ("2026-W52", "2026-W52-B1", "2026-W52-B2", "2026-W52-B10", "2026-W53", "2027-W01-B1")
    assert book.week("2026-W52-B2").week == "2026-W52-B2"
    with pytest.raises(ValueError):
        book.begin_week("2026-W52-B0", {"week": "x", "tasks": []})
    with pytest.raises(ValueError, match="booked"):
        book.save_review("2026-W52-B1", {})
    assert week_seed(1, "2026-W52-B1") != week_seed(1, "2026-W52") != week_seed(1, "2026-W52-B2")


def test_a_booked_round_plans_runs_and_ends(world: SimpleNamespace) -> None:
    """예약 회차는 같은 방식으로 할 일을 정하되 씨앗이 다르고, 주가 지나도 이어 하며, 끝 뒤에는 건너뛴다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#21-예약-회차
    """
    weekly = _begin(world)
    booked = f"{WEEK}-B1"
    tasks = _begin(world, booked)
    assert tasks["seed"] == week_seed(1, booked) != weekly["seed"]
    assert [task["id"] for task in tasks["tasks"]] == [task["id"] for task in weekly["tasks"]]
    assert world.book.weeks() == (WEEK, booked)
    later = NOW + timedelta(days=7)
    arguments = {"journal": world.journal, "screenings": world.screenings, "proposers": world.proposers}
    done = run_week(
        world.runner, world.book, booked, clock=lambda: later, ends_at=later + timedelta(hours=1), **arguments
    )
    assert all(done.status(task["id"]) == "done" for task in tasks["tasks"]), done.progress
    assert done.summary["week"] == booked and done.summary["counts"]["attempts_added"] == 3
    assert all(item.reason.startswith(f"homework {booked} ") for item in world.journal.attempts())
    assert world.screenings.count() == 1
    # 주 회차는 그 주가 지났으므로 건너뛴다.
    weekly_done = run_week(world.runner, world.book, WEEK, clock=lambda: later, **arguments)
    assert {weekly_done.status(task["id"]) for task in weekly["tasks"]} == {"skipped"}
    # 서비스가 정한 끝이 지난 예약 회차는 남은 할 일을 건너뛴다.
    second = f"{WEEK}-B2"
    _begin(world, second)
    over = run_week(world.runner, world.book, second, clock=lambda: later, ends_at=later, **arguments)
    assert {item["reason"] for item in over.progress.values()} == {"the booking is over"}
    assert world.journal.count() == 3


def _summary(week: str, *, top: int, difference: float, passed: int, kind: str, t: float) -> dict:
    return {
        "week": week,
        "plan_revision": 1,
        "screening": [
            {
                "id": "screening-1", "number": 1, "level": 1, "alphas": {"variation": 10},
                "alpha_count": 10, "candidate_count": 14, "tested_before": 0, "tested_after": 14,
                "passed": [], "explored": [], "alpha_passed": passed, "alpha_candidates": 10,
                "max_alpha_t": t, "parents": [{"name": "momentum"}] * 10, "changes": ["window"] * 10,
            }
        ],
        "experiments": [
            {
                "id": f"variant-{slot}", "slot_kind": "variant", "number": slot, "variant_kind": kind,
                "width": "small", "change": {"where": "training_days"}, "alpha": None,
                "adjusted_sharpe": 0.5 + difference, "difference": difference, "explored": [],
            }
            for slot in (1, 2, 3)
        ],
        "ranking": {
            "start": {"number": top, "adjusted_sharpe": 0.5},
            "end": {"number": top, "adjusted_sharpe": 0.5, "beats_chance": False},
            "changed": False,
            "by_homework": False,
        },
        "counts": {"attempts_added": 3, "tested_added": 14, "attempts": 3, "tested": 14},
        "compute": [{"id": "variant-1", "status": "done", "seconds": 600, "retries": 0}],
        "skipped": [],
    }


def test_review_proposes_and_a_person_accepts(tmp_path: Path) -> None:
    """정체한 4주는 모델 쪽과 알파 쪽을 하나씩 고칠 안을 내고, 확인해야 새 판이 된다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#9-4주-점검
    """
    book = HomeworkBook(tmp_path / "homework")
    book.save_plan(_plan(tmp_path / "base.json"))
    weeks = ["2025-W01", "2025-W02", "2025-W03", "2025-W04"]
    for position, week in enumerate(weeks):
        book.begin_week(week, {"week": week, "tasks": []})
        book.save_summary(
            week, _summary(week, top=7, difference=0.4 / (position + 1) ** 2, passed=0, kind="training", t=1.0)
        )
    # 예약 회차는 4주 점검에 세지 않는다.
    for booked in ("2025-W03-B1", "2025-W04-B1"):
        book.begin_week(booked, {"week": booked, "tasks": []})
        book.save_summary(booked, _summary(booked, top=9, difference=0.5, passed=3, kind="architecture", t=9.0))
    found = review(book, catalog_left=30)
    assert found["weeks"] == weeks
    with pytest.raises(ValueError, match="booked"):
        review(book, ["2025-W03", "2025-W03-B1"])
    assert found["model"]["verdict"] == "stalled"
    assert found["model"]["signals"] == {
        "top_unchanged": True, "effects_shrinking": True, "repeating": True,
    }
    assert found["alpha"]["signals"]["no_passes"] and found["alpha"]["signals"]["variation_repeating"]
    assert found["alpha"]["verdict"] == "alpha_stalled"
    proposed = found["proposed_plan"]
    assert proposed["revision"] == 2
    assert proposed["variants"]["width"] == "wide" and proposed["variants"]["kinds"]["architecture"] == 0.3
    assert proposed["screening"]["level"] == 2
    assert [note["side"] for note in found["changes"]] == ["model", "alpha"]
    # 점검은 계획을 바꾸지 않는다.
    book.save_review(weeks[-1], found)
    assert book.plan().revision == 1
    with pytest.raises(ValueError, match="revision 3"):
        book.accept(3)
    assert book.accept(2).revision == 2 and book.plan().screening["level"] == 2
    # 공개 목록이 바닥나도 단계는 내려가지 않고 오른다.
    exhausted = review(book, catalog_left=3)
    assert exhausted["alpha"]["public_list_exhausted"]
    assert exhausted["proposed_plan"]["screening"]["level"] == 3


def test_commands(world: SimpleNamespace, data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """명령: 처음 계획 파일 넣기, 숙제 정하기, 확인할 판이 없으면 2.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#11-역할-나누기
    """
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(world.settings.to_json(), encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(_plan(world.fallback).to_json(), encoding="utf-8")
    common = [
        "--journal-dir", str(tmp_path / "journal"),
        "--settings", str(settings_path),
        "--homework-dir", str(tmp_path / "fresh"),
    ]  # fmt: skip
    assert main(["homework", "accept", *common]) == 2
    assert main(["homework", "summary", *common, "--week", "2025-W09"]) == 2
    assert main(["homework", "run", *common, "--plan-file", str(plan_path), "--week", "2025-W09"]) == 2
    capsys.readouterr()
    assert HomeworkBook(tmp_path / "fresh").revisions() == (1,)
    assert "2025-W09" in HomeworkBook(tmp_path / "fresh").weeks()
    # 예약 회차 이름도 받고, 모르는 모양은 2다.
    assert main(["homework", "plan", *common, "--week", "2025-W09-B1"]) == 0
    assert json.loads(capsys.readouterr().out)["week"] == "2025-W09-B1"
    assert HomeworkBook(tmp_path / "fresh").weeks() == ("2025-W09", "2025-W09-B1")
    assert main(["homework", "plan", *common, "--week", "2025-W09-C1"]) == 2
    assert ExperimentJournal(tmp_path / "journal").count() == 0


def test_a_task_that_stopped_twice_fails(world: SimpleNamespace) -> None:
    """한 번 다시 한 뒤에도 기록 없이 멈춰 있던 할 일은 세 번째로 돌리지 않고 실패로 둔다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#10-실행
    """
    _begin(world)
    world.book.update(WEEK, "screening-1", status="skipped")
    world.book.update(WEEK, "variant-1", status="skipped")
    world.book.update(WEEK, "variant-3", status="skipped")
    world.book.update(WEEK, "variant-2", status="running", retries=1)
    done = _run(world)
    assert done.status("variant-2") == "failed"
    assert world.journal.count() == 0


def test_plan_week_with_the_real_proposers(world: SimpleNamespace) -> None:
    """실제 후보 만들기(ModelProposers)로 정해도 알파 후보와 모델 변형이 계획에 들어간다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#11-역할-나누기
    """
    plan = world.book.plan().changed(screening={"alphas": 4})
    world.book.save_plan(plan)
    tasks = plan_week(
        plan,
        journal=world.journal,
        screenings=world.screenings,
        settings=world.settings,
        week=WEEK,
        quarter=QUARTER,
        proposers=ModelProposers(),
    )
    screening, alpha, *variants = tasks["tasks"]
    request = ScreeningRequest.from_document(screening["request"])
    assert len(request.alphas) == len(screening["alphas"]) == 4
    assert {item["origin"] for item in screening["alphas"]} == {"public_list"}
    assert alpha["kind"] == "alpha"
    assert [task["kind"] for task in variants] == ["variant", "variant"]
    base = tasks["base"]["experiment_id"]
    made = [experiment_from_json(json.dumps(task["experiment"])) for task in variants]
    assert all(task["variant_kind"] in plan.variants["kinds"] for task in variants)
    assert len({item.id for item in made} | {base}) == 3
    # 같은 계획과 기록이면 같은 숙제다.
    again = plan_week(
        plan,
        journal=world.journal,
        screenings=world.screenings,
        settings=world.settings,
        week=WEEK,
        quarter=QUARTER,
        proposers=ModelProposers(),
    )
    assert again == tasks


def test_alpha_slot_takes_several_from_the_pool(
    world: SimpleNamespace, screening_result: Callable
) -> None:
    """알파 칸은 약한 알파 풀에서 아직 넣지 않은 알파를 겹침이 작은 순서로 여러 개 한꺼번에 더한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#54-검사-뒤-실험에-넣는-규칙
    """
    from roboframework.experiments.homework import _decide_experiment, alpha_candidates

    volume = PartChoice("trading_value", {"days": 7})
    request = ScreeningRequest(alphas=(SHORT, volume), target=PartChoice("forward_return", {"horizon_days": 5}), make_pairs=False)
    number = world.screenings.begin(request, world.settings, NOW, reason="r", proposed_by="u")
    world.screenings.finish(
        number,
        finished_at=NOW,
        seconds=1.0,
        result=screening_result(
            {"return_4d_skip_1d": (6.0, (0.02, 0.01)), "trading_value_7d": (2.4, (0.01, 0.02))},
            {("return_4d_skip_1d", "return_9d_skip_1d"): 0.5},
        ),
    )
    world.screenings.explore(number, 0.0, NOW)
    assert [entry["name"] for entry in world.screenings.pool()] == ["return_4d_skip_1d", "trading_value_7d"]
    _begin(world)
    base = experiment_from_json(json.dumps(world.book.week(WEEK).tasks["base"]["experiment"]))
    pooled, explored = alpha_candidates(world.book, WEEK, world.screenings, base=base)
    # 바탕의 9d와 0.5 겹치는 4d가 겹침이 없는 7d보다 뒤다.
    assert [item["name"] for item in pooled] == ["trading_value_7d", "return_4d_skip_1d"]
    assert explored == []
    task = world.book.week(WEEK).tasks["tasks"][1]
    experiment, why, fields = _decide_experiment(
        world.book, WEEK, task, world.book.plan(), world.journal, world.screenings, world.proposers
    )
    assert [item["name"] for item in fields["alphas"]] == ["trading_value_7d", "return_4d_skip_1d"]
    assert fields["alpha_source"] == "pool" and why.startswith("alphas from the pool")
    assert len(experiment.features) == len(base.features) + 2
    # 한꺼번에 넣는 수는 계획의 pool_batch까지다.
    one = world.book.plan().changed(screening={"pool_batch": 1})
    _, _, fields = _decide_experiment(
        world.book, WEEK, task, one, world.journal, world.screenings, world.proposers
    )
    assert [item["name"] for item in fields["alphas"]] == ["trading_value_7d"]
    # 실험에 넣은 것은 다시 넣지 않는다.
    world.book.update(WEEK, "variant-1", **fields)
    left, _ = alpha_candidates(world.book, WEEK, world.screenings, base=base)
    assert [item["name"] for item in left] == ["return_4d_skip_1d"]


_FAMILIES = [
    {
        "family": "new_data",
        "alphas": 11,
        "sources": {"public_list": 1, "variation": 0},
        "level": 1,
        "make_pairs": False,
        "references": ["fundamentals", "base"],
    },
    {
        "family": "fundamentals",
        "alphas": 5,
        "sources": {"public_list": 1, "variation": 0},
        "level": 1,
        "make_pairs": False,
        "references": ["new_data", "base"],
    },
]


def test_family_screenings_are_off_until_the_plan_names_them(world: SimpleNamespace) -> None:
    """계획의 screening.families가 없으면 앞과 같은 계획과 숙제이고, 틀린 계열 설정은 거부한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#55-계열-검사
    """
    plain = world.book.plan()
    assert plain.families == ()
    assert "families" not in plain.to_document()["screening"]
    assert [task["id"] for task in _begin(world)["tasks"]][:2] == ["screening-1", "variant-1"]
    plan = plain.changed(screening={"families": _FAMILIES})
    assert HomeworkPlan.from_json(plan.to_json()) == plan
    assert [item["family"] for item in plan.families] == ["new_data", "fundamentals"]
    wrong = [
        "new_data",
        [{**_FAMILIES[0], "extra": 1}],
        [{**_FAMILIES[0], "family": "base"}],
        [{**_FAMILIES[0], "alphas": 0}],
        [{**_FAMILIES[0], "level": 5}],
        [{**_FAMILIES[0], "make_pairs": 1}],
        [{**_FAMILIES[0], "sources": {"public_list": 0, "variation": 0}}],
        [{**_FAMILIES[0], "references": ["nowhere"]}],
        [{**_FAMILIES[0], "references": ["new_data"]}],
        [{**_FAMILIES[0], "references": ["base", "base"]}],
        [{**_FAMILIES[0], "references": []}, {**_FAMILIES[0], "references": []}],
    ]
    for families in wrong:
        with pytest.raises(ValueError):
            plain.changed(screening={"families": families})
    with pytest.raises(ValueError, match="unknown alpha family"):
        ModelProposers().family_catalog("nowhere")


def test_a_family_screening_proposes_its_catalog_and_gives_references(
    world: SimpleNamespace, data_dir: Path
) -> None:
    """계열 검사는 그 계열의 카탈로그에서 막지 않은 알파만 내고(새 자료 11개, 변형 없음), 서로의 알파와
    바탕 실험의 통계량을 겹침만 잴 알파로 넘긴다. 낼 것이 없는 계열은 건너뛰고, 자료가 없으면 세기 전에 실패한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#55-계열-검사
    """
    plan = world.book.plan().changed(screening={"families": _FAMILIES}, weekly={"variants": 0, "alpha_slots": 0})
    world.book.save_plan(plan)
    world.proposers = ModelProposers()
    tasks = _begin(world)
    assert [task["id"] for task in tasks["tasks"]] == [
        "screening-1", "screening-new_data", "screening-fundamentals",
    ]  # fmt: skip
    main_task, new_data, fundamentals = tasks["tasks"]
    request = ScreeningRequest.from_document(new_data["request"])
    assert len(request.alphas) == 11 and not request.make_pairs
    assert {item["origin"] for item in new_data["alphas"]} == {"public_list"}
    texts = [choice.params["text"] for choice in request.alphas]
    assert not any("short_volume" in text for text in texts)
    assert new_data["family"] == "new_data" and new_data["level"] == 1
    # 공개 목록의 검사는 그대로다: 계열의 알파가 섞이지 않고 넘기는 비교용 알파도 없다.
    assert "references" not in main_task and "family" not in main_task
    assert not any("foreign_net" in json.dumps(item) for item in main_task["alphas"])
    # 분기 재무는 모두 막혀 낼 것이 없다.
    assert fundamentals["request"] is None and "no alpha left" in fundamentals["skip_reason"]
    base = experiment_from_json(json.dumps(tasks["base"]["experiment"]))
    stock = [{"name": choice.name, "params": dict(choice.params)} for choice in base.computed_features]
    assert new_data["references"] == stock
    assert fundamentals["references"] == [*new_data["request"]["alphas"], *stock]
    assert plan_week(
        plan, journal=world.journal, screenings=world.screenings, settings=world.settings,
        week=WEEK, quarter=QUARTER, proposers=ModelProposers(),
    ) == tasks  # fmt: skip

    calls: list[tuple[ScreeningRequest, dict]] = []

    inner = ExperimentRunner(
        journal=world.journal,
        settings=world.settings,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        screenings=world.screenings,
        require_external=functools.partial(require_stored_external, data_dir),
    )

    def screen(request: ScreeningRequest, **options: object) -> object:
        calls.append((request, options))
        return inner.screen(request, **options)

    world.runner = SimpleNamespace(screen=screen)
    done = _run(world)
    assert done.status("screening-1") == "done"
    assert "references" not in calls[0][1]
    assert [choice.name for choice in calls[1][1]["references"]] == [item["name"] for item in stock]
    # 가짜 저장소에는 시세 밖의 자료가 없다: 검사 번호를 받지 않고 할 일만 실패한다.
    assert done.status("screening-new_data") == "failed"
    assert "data is stored" in done.progress["screening-new_data"]["error"]
    assert done.status("screening-fundamentals") == "skipped"
    assert world.screenings.count() == 1
    assert [item["id"] for item in done.summary["screening"]] == [task["id"] for task in tasks["tasks"]]
