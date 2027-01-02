"""에이전트의 코드가 계산한 열: 본래 부품과 같은 검사와 실험, 기록, 없거나 바뀐 파일, 매매와 확인의 거절.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import hashlib
import importlib.util
import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.backtest import (
    HoldoutEvaluator,
    PastMarketData,
    ResearchSettings,
    StoredDailyMarketData,
    make_live_targets,
    run_screening,
    run_walk_forward,
    stored_trading_days,
    train_final_model,
)
from roboframework.backtest.alpha_screening import alpha_columns
from roboframework.backtest.base_universe import BASE_UNIVERSE
from roboframework.backtest.feature_correlation import measure_feature_correlations
from roboframework.backtest.gate_measure import predict_table
from roboframework.backtest.validation import TrainingHistory, predict_forward
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    Proposal,
    ScreeningJournal,
    ScreeningRequest,
    cli,
    gate1,
    portfolio_cli,
    prediction_cli,
    research_gate,
    shadow_targets,
    targets,
)
from roboframework.experiments.cli import main
from roboframework.experiments.combination import Combination
from roboframework.experiments.confirmation_run import require_open_model
from roboframework.experiments.full_history import require_eligible
from roboframework.experiments.column_files import newest_columns
from roboframework.experiments.screening import feature_key, given_references
from roboframework.experiments.targets import TargetsRefused, choose_policy
from roboframework.features import (
    PartChoice,
    PartKind,
    StockHistory,
    ToolColumnDay,
    ToolColumnError,
    ToolColumnInfo,
    find_part,
    read_tool_columns,
    write_tool_column,
)
from roboframework.features.history import StockTrack
from roboframework.features.series import Calendar, align_all
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Experiment,
    ReferenceAlpha,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
    write_experiment,
)

from .test_live_allocation import PORTFOLIOS, ROLL, World, _EveryDay, _setting, world  # noqa: F401 - world는 픽스처다
from .test_policy_pointer import Live, live  # noqa: F401 - live는 픽스처다
from .test_policy_test import Command

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
TODAY = date(2025, 1, 10)
SHORT = PartChoice("momentum", {"days": 4, "skip_days": 1})
LONG = PartChoice("momentum", {"days": 9, "skip_days": 1})
VALUE = PartChoice("trading_value", {"days": 5})
FIVE = PartChoice("forward_return", {"horizon_days": 5})
# 표(Experiments.md 5.9)의 세 갈래. 새 명령은 여기에 넣어야 시험이 지난다.
TAKES = {"run", "compare-calibration", "screen", "homework", "gate1-common"}
REFUSES = {
    "targets", "shadow-targets", "compare-returns", "save-model", "policy-test", "deploy-policy", "confirm",
    "holdout-prediction", "confirm-portfolio", "holdout-portfolio", "research-paper-targets",
}  # fmt: skip
READS_RECORDS = {
    "compare-predictions", "combine", "compare-strategies", "screenings", "allocate", "allocations", "ranking",
    "diagnose-allocation", "summarize-diagnosis", "choosing-values", "remeasure", "leak-ledger", "catalog", "exploration", "replay",
    "research-allocate",
}  # fmt: skip


def _column(choice: PartChoice) -> str:
    return find_part(PartKind.FEATURE, choice.name).column(choice.params)  # type: ignore[attr-defined]


def _store(
    folder: Path, data_dir: Path, choices: Sequence[PartChoice], *, universe: PartChoice = BASE_UNIVERSE, last: int | None = None
) -> tuple[PartChoice, ...]:
    """기본 부품의 값을 열 파일로 쓰고 그것을 읽는 통계량을 낸다. last를 주면 그만큼의 날만 담는다."""
    folder.mkdir(exist_ok=True)
    data = StoredDailyMarketData(data_dir, end=TODAY)
    trading_days = list(data.trading_days())
    series = PastMarketData(data, trading_days[-1]).daily_series()
    calendar = Calendar(trading_days)
    tracks = {stock: StockTrack(aligned) for stock, aligned in align_all(calendar, series).items()}
    found = []
    for number, choice in enumerate(choices):
        part: Any = find_part(PartKind.FEATURE, choice.name)
        window = part.window(choice.params)
        # 실험의 첫 학습일은 창이 차기 앞일 수 있다. 그런 날의 값은 비어 있다.
        days = trading_days[:last]
        info = ToolColumnInfo(
            # 열의 차례가 본래 통계량의 차례와 같게 툴 ID를 차례로 준다.
            tool=f"{number + 1:016x}" + "0" * 48, params=choice.params, calculation="3" * 64, universe=universe,
            universe_revision=1, market=Market.KR, window=window,
        )  # fmt: skip
        made = [
            ToolColumnDay(
                day=day,
                fingerprint=hashlib.sha256(str(day).encode()).hexdigest(),
                values={
                    stock: part.compute(StockHistory(track, calendar.position(day), window), choice.params)
                    for stock, track in tracks.items()
                },
            )
            for day in days
        ]
        found.append(info.choice(write_tool_column(folder, info, made, expected_days=days)))
    return tuple(found)


def _values(column: Any, day: date) -> dict:
    """그날 묻은 종목마다의 값."""
    stocks = [Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK) for symbol in column._days[day][1]]
    return {stock: column.value(day, stock) for stock in stocks}


def _without_fakes(result: Any) -> dict[str, Any]:
    """결과에서 견줌의 가짜 정답 쪽만 뺀다. 그 난수의 씨앗은 열 이름이라 이름이 다르면 값이 다르다."""
    found = json.loads(json.dumps(result))
    for item in found["comparisons"]:
        if item["twisted"] is not None:
            item["twisted"] = item["twisted"]["actual"]
    return found


def _path(choice: PartChoice) -> PartChoice:
    return PartChoice("tool_path", {**choice.params, "length": 3, "needs_scaling": False})


@pytest.fixture
def short(settings: ResearchSettings) -> ResearchSettings:
    """비교 기간이 짧아 검사 기간이 남는 연구 설정.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return replace(settings, comparison_days=10)


@pytest.fixture
def make(data_dir: Path, tmp_path: Path, in_process: None) -> Callable[..., ExperimentRunner]:
    """임시 폴더에 시도와 검사를 남기는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build(settings: ResearchSettings, **changes: Any) -> ExperimentRunner:
        given: dict[str, Any] = {
            "journal": ExperimentJournal(tmp_path / "journal"), "settings": settings, "clock": lambda: NOW,
            "load_data": functools.partial(StoredDailyMarketData, data_dir, end=TODAY),
            "screenings": ScreeningJournal(tmp_path / "screenings"),
        }  # fmt: skip
        return ExperimentRunner(**(given | changes))

    return build


def test_a_screening_of_columns_is_the_screening_of_the_parts(
    make: Callable[..., ExperimentRunner], short: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """같은 값을 열에서 읽은 검사의 통계량이 비트까지 같고, 후보와 비교용 알파의 SHA-256이 기록에 남는다.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    folder = tmp_path / "tool_columns"
    stored = _store(folder, data_dir, (SHORT, LONG))
    runner = make(short)
    plain = runner.screen(
        ScreeningRequest(alphas=(SHORT,), target=FIVE), reason="t", proposed_by="t", references=(LONG,)
    )
    assert plain.result is not None, plain.error
    request = ScreeningRequest(alphas=stored[:1], target=FIVE)
    found = runner.screen(request, reason="t", proposed_by="t", references=stored[1:])
    assert found.result is not None, found.error
    # 이름만 다르다. 이름의 차례가 같아 쌍의 앞뒤도 같다.
    text = json.dumps(found.result, sort_keys=True)
    for one, other in zip(stored, (SHORT, LONG), strict=True):
        text = text.replace(_column(one), _column(other))
    assert _without_fakes(json.loads(text)) == _without_fakes(plain.result)
    assert found.result["references"][0]["day_count"] > 0 and not found.result.get("reference_errors")

    journal = ScreeningJournal(tmp_path / "screenings")
    hashes = {_column(choice): choice.params["sha256"] for choice in stored}
    assert journal.tool_columns(found.number) == hashes and journal.tool_columns(plain.number) == {}
    proposal = json.loads((tmp_path / "screenings" / f"{plain.number:06d}" / "proposal.json").read_text(encoding="utf-8"))
    assert "tool_columns" not in proposal
    # 비교용 알파의 파일만 없어도 이미 마친 검사를 돌려주지 않고, 다른 검사도 세지 않는다.
    (folder / f"{hashes[_column(stored[1])]}.jsonl").unlink()
    with pytest.raises(ToolColumnError, match="cannot read the column"):
        runner.screen(request, reason="t", proposed_by="t", references=stored[1:])
    with pytest.raises(ToolColumnError, match="cannot read the column"):
        runner.screen(ScreeningRequest(alphas=(VALUE,), target=FIVE), reason="t", proposed_by="t", references=stored[1:])
    assert journal.count() == 2


def test_an_experiment_of_columns_is_the_experiment_of_the_parts(
    make: Callable[..., ExperimentRunner], settings: ResearchSettings, experiment: Callable, data_dir: Path, tmp_path: Path
) -> None:
    """같은 값을 열에서 읽은 실험의 예측이 본래와 같고, 파일이 없거나 바뀌면 이미 성공한 시도도 돌려주지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    original = experiment()
    folder = tmp_path / "elsewhere"
    choices = _store(folder, data_dir, original.features, universe=original.universe)
    changed = experiment(features=choices)
    runner = make(settings, tool_columns_dir=folder)
    plain, found = (
        runner.run(Proposal(experiment=item, reason="t", proposed_by="t")) for item in (original, changed)
    )
    assert plain.status is found.status is AttemptStatus.SUCCEEDED, found.error
    journal = ExperimentJournal(tmp_path / "journal")
    ours, theirs = (journal.read_predictions(item.number) for item in (plain, found))
    assert ours.returns == theirs.returns and list(ours.table.days) == list(theirs.table.days)
    for day, row in ours.table.days.items():
        assert dict(theirs.table.days[day]) == pytest.approx(dict(row), rel=1e-9)

    assert journal.tool_columns(found.number) == {_column(item): item.params["sha256"] for item in choices}
    assert journal.tool_columns(plain.number) == {}
    proposal = json.loads((tmp_path / "journal" / "000001" / "proposal.json").read_text(encoding="utf-8"))
    assert "tool_columns" not in proposal

    # 같은 폴더면 다시 돌지 않고, 기본 폴더(기록의 옆)에는 파일이 없어 실패한다.
    again = Proposal(experiment=changed, reason="t", proposed_by="t")
    assert runner.run(again).number == found.number
    path = folder / f"{choices[0].params['sha256']}.jsonl"
    path.write_bytes(path.read_bytes().replace(b"0.0", b"0.1", 1))
    for broken in (runner, make(settings)):
        with pytest.raises(ToolColumnError):
            broken.run(again)
        with pytest.raises(ToolColumnError):
            broken.compare_calibration(replace(again, experiment=experiment(features=choices, training_days=60)))
    assert journal.count() == 2


def test_a_forgotten_column_stops_the_calculation(
    short: ResearchSettings, experiment: Callable, data_dir: Path, tmp_path: Path
) -> None:
    """열을 넘기지 않으면 후보, 비교용 알파, 상관, 실험이 모두 시세를 읽기 앞에 멈춘다. 옛 비교용 열은 까닭을 남긴다.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    stored = _store(tmp_path / "columns", data_dir, (SHORT, LONG))
    columns = read_tool_columns(tmp_path / "columns", stored)
    screen = functools.partial(run_screening, as_of=TODAY, target=FIVE, settings=short, make_pairs=False)
    name = _column(stored[1])
    reference: dict[str, Any] = {
        "references": (ReferenceAlpha(name=name, columns=(name,), form=None),), "reference_features": stored[1:],
    }  # fmt: skip
    only_first = {stored[0].params["sha256"]: columns[str(stored[0].params["sha256"])]}
    for given in (None, {}, only_first):
        with pytest.raises(ToolColumnError, match="was not given"):
            screen(data=_Closed(), alphas=stored[:1], tool_columns=given, **reference)  # type: ignore[arg-type]
    with pytest.raises(ToolColumnError, match="was not given"):
        run_walk_forward(data=_Closed(), as_of=TODAY, experiment=experiment(features=stored), settings=short)  # type: ignore[arg-type]

    data = StoredDailyMarketData(data_dir, end=TODAY)
    visible = PastMarketData(data, data.trading_days()[-1])
    correlate = functools.partial(
        measure_feature_correlations, visible, start=data.trading_days()[-60], end=data.trading_days()[-1]
    )
    with pytest.raises(ToolColumnError, match="was not given"):
        correlate((*stored, VALUE), tool_columns=only_first)
    plain = correlate((SHORT, LONG, VALUE))
    names = {_column(one): _column(other) for one, other in zip(stored, (SHORT, LONG), strict=True)}
    found = correlate((*stored, VALUE), tool_columns=columns)
    assert len(plain) == 3 and {tuple(names.get(item, item) for item in pair): value for pair, value in found.items()} == plain

    # 앞 분기의 열처럼 새 날이 없는 비교용 알파는 까닭을 남긴다. 후보면 멈춘다.
    old = _store(tmp_path / "columns", data_dir, (LONG,), last=150)
    columns |= read_tool_columns(tmp_path / "columns", old)
    name = _column(old[0])
    run = screen(
        data=data, alphas=(SHORT,), tool_columns=columns, reference_features=old,
        references=(ReferenceAlpha(name=name, columns=(name,), form=None),),
    )  # fmt: skip
    assert "has no day" in run.reference_errors[name] and run.reference_errors[name].startswith("ToolColumnError")
    with pytest.raises(ToolColumnError, match="has no day"):
        screen(data=data, alphas=old, tool_columns=columns)
    with pytest.raises(ToolColumnError, match="has no day"):
        correlate((*old, VALUE), tool_columns=columns)


def test_a_sequence_is_not_screened(data_dir: Path, tmp_path: Path) -> None:
    """알파 검사는 흐름을 내는 열을 까닭과 함께 거절한다. 요청을 만들 때부터다.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    stored = _store(tmp_path / "columns", data_dir, (SHORT,))
    assert alpha_columns(stored) == (_column(stored[0]),)
    for refuse in (
        lambda: alpha_columns([_path(stored[0])]),
        lambda: ScreeningRequest(alphas=(_path(stored[0]),), target=FIVE),
    ):
        with pytest.raises(ValueError, match="by one number each, so it takes tool_column only"):
            refuse()


def test_a_longer_file_is_the_same_candidate(data_dir: Path, tmp_path: Path) -> None:
    """날을 이어 SHA-256만 바뀐 열은 같은 후보로 세고, 요청은 다르다. 다른 계산은 다른 후보다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    (new, other), (old,) = (
        _store(tmp_path / "columns", data_dir, (SHORT, LONG)),
        _store(tmp_path / "columns", data_dir, (SHORT,), last=200),
    )
    assert new.params["sha256"] != old.params["sha256"] and _column(new) == _column(old)
    assert feature_key(new, 5) == feature_key(old, 5) != feature_key(other, 5)
    one, two = (ScreeningRequest(alphas=(item,), target=FIVE) for item in (new, old))
    assert {item.key for item in one.candidates()} == {item.key for item in two.candidates()} and one.id != two.id


def _pool(journal: ScreeningJournal, folder: Path, number: int, *names: str) -> None:
    """검사의 후보를 약한 알파 풀에 든 것으로 적는다."""
    journal.explore(number, 0.0, NOW)
    path = folder / f"{number:06d}" / "explorations.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["explorations"][0]["pool"] = list(names)
    path.write_text(json.dumps(document), encoding="utf-8")


def test_the_pool_reads_the_newest_file_of_the_same_calculation(
    make: Callable[..., ExperimentRunner], short: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """풀에 든 옛 열은 같은 열쇠의 가장 새 파일로 읽고, 겹치는 날의 값이 다르면 세지 않고 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    folder = tmp_path / "tool_columns"
    total = len(StoredDailyMarketData(data_dir, end=TODAY).trading_days())
    old, other = _store(folder, data_dir, (SHORT, LONG))
    runner, journal = make(short), ScreeningJournal(tmp_path / "screenings")
    first = runner.screen(ScreeningRequest(alphas=(old, other), target=FIVE), reason="t", proposed_by="t")
    assert first.result is not None, first.error
    pair = next(item["name"] for item in first.result["candidates"] if (item["pair"] or {}).get("second") == _column(other))
    _pool(journal, tmp_path / "screenings", first.number, _column(old), pair)

    def request(days: int) -> ScreeningRequest:
        return ScreeningRequest(alphas=(PartChoice("trading_value", {"days": days}),), target=FIVE, make_pairs=False)

    def used(number: int) -> set[object]:
        return {
            feature["params"]["sha256"]
            for item in journal.read(number).references for feature in item["features"] if feature["name"] == "tool_column"
        }  # fmt: skip

    def replaced(changes: Callable[[int, dict], dict], fingerprint: str | None = None) -> str:
        """old와 머리가 같고 날마다의 값을 바꾼 파일."""
        column = read_tool_columns(folder, (old,))[str(old.params["sha256"])]
        days = [*column.days, TODAY]
        made = [
            ToolColumnDay(
                day=day, fingerprint=fingerprint or hashlib.sha256(str(day).encode()).hexdigest(),
                values=changes(place, _values(column, min(day, column.days[-1]))),
            )
            for place, day in enumerate(days)
        ]
        return write_tool_column(folder, column.info, made, expected_days=days)

    def screen(days: int, **changes: Any) -> Any:
        return runner.screen(request(days), reason="t", proposed_by="t", **changes)

    # 더 이른 파일은 새 파일이 아니다. 머리를 읽을 수 없는 파일과 다른 이름은 건너뛴다.
    _store(folder, data_dir, (SHORT,), last=total - 5)
    (folder / f"{'0' * 64}.jsonl").write_text("not a column", encoding="utf-8")
    (folder / "notes.jsonl").write_text("{}", encoding="utf-8")
    hashes = {choice.params["sha256"] for choice in (old, other)}
    # 검사 기간을 담지 않은 파일은 마지막 날이 늦어도 뽑히지 않는다.
    column = read_tool_columns(folder, (old,))[str(old.params["sha256"])]
    rows = [
        ToolColumnDay(day=day, fingerprint="7" * 64, values=_values(column, column.days[-1])) for day in (column.days[-1], TODAY)
    ]
    short_file = write_tool_column(folder, column.info, rows, expected_days=[row.day for row in rows])
    kept = screen(5)
    assert kept.result is not None and used(kept.number) == hashes
    # 거래일은 받은 함수에서 얻는다. 기간을 정할 수 없으면 담았는지를 보지 않는다.
    late = make(short, trading_days=lambda: ()).screen(request(10), reason="t", proposed_by="t")
    assert used(late.number) == {short_file, other.params["sha256"]}
    given_days = functools.partial(stored_trading_days, data_dir, end=TODAY)
    same = make(short, trading_days=given_days).screen(request(11), reason="t", proposed_by="t")
    assert used(same.number) == hashes
    # 검사 기간 앞의 날은 없어도 된다.
    days = [*column.days[5:], TODAY]
    rows = [ToolColumnDay(day=day, fingerprint="8" * 64, values=_values(column, min(day, column.days[-1]))) for day in days]
    enough = write_tool_column(folder, column.info, rows, expected_days=days)
    assert used(screen(12).number) == {enough, other.params["sha256"]}
    newer = replaced(lambda _, values: values)
    found = screen(6)
    assert used(found.number) == {newer, other.params["sha256"]}
    assert set(journal.tool_columns(found.number).values()) == used(found.number)
    # 값이 같으므로 비교용 알파의 결과도 같다. 풀에 넣은 검사의 기록은 그대로다.
    assert [item["day_count"] for item in found.result["references"]] == [item["day_count"] for item in kept.result["references"]]
    assert used(first.number) == set() and journal.tool_columns(first.number)[_column(old)] == old.params["sha256"]
    # 부르는 쪽이 준 비교용 알파도 같고, 후보가 같은 열이면 후보의 파일이다.
    given = replace(old, params=dict(old.params))
    assert screen(7, references=(given,)).references == found.references
    own = runner.screen(ScreeningRequest(alphas=(old,), target=FIVE, make_pairs=False), reason="t", proposed_by="t")
    assert used(own.number) == hashes

    # 시세가 바로잡혀 지문이 달라진 날의 값은 새 파일의 것을 쓴다.
    def one_day(place: int, values: dict) -> dict:
        return values if place != total // 2 else dict.fromkeys(values, 9.0)

    fixed = replaced(one_day, fingerprint="6" * 64)
    os.utime(folder / f"{fixed}.jsonl", (4e9, 4e9))
    corrected = screen(8)
    assert corrected.result is not None and used(corrected.number) == {fixed, other.params["sha256"]}
    # 지문이 같은데 값이 다르면 번호를 받지 않고 멈춘다.
    count = journal.count()
    os.utime(folder / f"{replaced(one_day)}.jsonl", (5e9, 5e9))
    with pytest.raises(ToolColumnError, match="other values from the same input"):
        screen(9)
    assert journal.count() == count


def test_which_file_is_the_newest(tmp_path: Path) -> None:
    """마지막 날, 날의 수, 쓴 때의 차례로 고르고, 지문이 같은 날의 종목과 값이 비트까지 같아야 한다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    one, two = (Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK) for symbol in ("000010", "000020"))
    made = iter(range(1, 99))

    def store(first: int, last: int, tool: str = "1", corrected: Sequence[int] = (), **changes: Any) -> PartChoice:
        info = ToolColumnInfo(
            tool=tool * 64, params={"days": 3}, calculation="3" * 64, universe=BASE_UNIVERSE, universe_revision=1,
            market=Market.KR, window=4,
        )  # fmt: skip
        written = next(made)
        days = [date(2024, 1, day) for day in range(first, last + 1)]
        rows = [
            ToolColumnDay(day=day, fingerprint=f"{written if day.day in corrected else 0:064x}", values=changes.get(f"d{day.day}", {one: 0.0, two: None}))
            for day in days
        ]
        sha256 = write_tool_column(tmp_path, info, rows, expected_days=days)
        os.utime(tmp_path / f"{sha256}.jsonl", (written, written))
        return info.choice(sha256)

    def newest(old: PartChoice, *alphas: PartChoice, period: tuple[int, int] = (1, 0)) -> object:
        definitions = given_references((old,), 5)
        (found,) = newest_columns(
            tmp_path, alphas, definitions, lambda: [date(2024, 1, day) for day in range(period[0], period[1] + 1)]
        )
        assert {key: found[key] for key in found if key != "features"} == {
            key: definitions[0][key] for key in found if key != "features"
        }
        return found["features"][0]["params"]["sha256"]  # type: ignore[index]

    def not_asked() -> list[date]:
        raise AssertionError("the days are asked with nothing to compare")

    old = store(5, 10)
    # 견줄 파일이 없으면 기간을 셈하지 않는다.
    alone = given_references((old,), 5)
    assert newest_columns(tmp_path, (), alone, not_asked) == alone
    other_key = store(5, 20, tool="2")
    # 더 이른 날까지이거나 날이 적은 파일은 나중에 써도 새 파일이 아니다.
    long = store(1, 9)
    store(6, 10)
    assert newest(old) == old.params["sha256"]
    # 같은 날까지 다시 계산한 것은 새 파일이다.
    again = store(5, 10, corrected=(8,), d8={one: 7.0, two: None})
    assert newest(old) == again.params["sha256"]
    # 기간을 담은 것이 먼저다. 여럿이면 새 것이고, 하나도 없으면 담았는지를 보지 않는다.
    tail = store(9, 11)
    for period, chosen in (((5, 10), again), ((6, 9), again), ((9, 10), tail), ((2, 8), long), ((1, 10), tail)):
        assert newest(old, period=period) == chosen.params["sha256"], period
    assert newest(old, tail, period=(5, 10)) == tail.params["sha256"]
    # 후보의 파일이 먼저다. 더 새 것이 있어도 그렇다.
    later = [store(3, 12, corrected=(12,)), store(3, 12), store(5, 12), store(7, 11)]
    # 이름의 차례가 아니라 쓴 때로 고르는지 보게, 이름이 앞선 쪽을 나중에 쓴 것으로 둔다.
    latest = min(str(choice.params["sha256"]) for choice in later[:2])
    os.utime(tmp_path / f"{latest}.jsonl", (99, 99))
    os.utime(tmp_path / f"{later[2].params['sha256']}.jsonl", (200, 200))
    assert newest(old, later[3]) == later[3].params["sha256"]
    assert newest(old, other_key) == newest(old) == latest
    for number, (day, values) in enumerate(((9, {one: -0.0, two: None}), (5, {one: 0.0}), (10, {one: 0.0, two: 0.0}))):
        changed = {f"d{day}": values}
        wrong = store(4, 13 + 2 * number, **changed)
        with pytest.raises(ToolColumnError, match=f"other values from the same input on 2024-01-{day:02}"):
            newest(old, wrong)
        with pytest.raises(ToolColumnError, match="from the same input"):
            newest(old)
        # 지문이 달라진 날이면 새 값을 쓴다. 다른 날의 지문이 달라진 것으로는 풀리지 않는다.
        with pytest.raises(ToolColumnError, match="from the same input"):
            newest(old, store(4, 14, corrected=(7,), **changed))
        fixed = store(4, 14 + 2 * number, corrected=(day,), **changed)
        assert newest(old) == newest(old, fixed) == fixed.params["sha256"]
    last = store(11, 25)
    assert newest(old) == last.params["sha256"]
    # 읽는 정의가 없으면 폴더를 보지 않는다. 옛 파일이 없으면 새 파일이 있어도 멈춘다.
    plain = given_references((VALUE,), 5)
    assert newest_columns(tmp_path / "gone", (), plain, not_asked) == plain
    path = tmp_path / f"{last.params['sha256']}.jsonl"
    path.write_bytes(path.read_bytes().replace(b"0.0", b"1.0", 1))
    with pytest.raises(ToolColumnError, match="does not match its hash"):
        newest(old)
    (tmp_path / f"{old.params['sha256']}.jsonl").unlink()
    with pytest.raises(ToolColumnError, match="cannot read the column"):
        newest(old)


def test_correlations_leave_out_columns_that_do_not_fit(
    data_dir: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """기본 종목군의 것이 아니거나 기간을 다 담지 않은 열은 알리고 빼며, 넘기지 않은 열은 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    folder = tmp_path / "columns"
    six = PartChoice("momentum", {"days": 6, "skip_days": 1})
    (good,), (old,), (other,) = (
        _store(folder, data_dir, (SHORT,)),
        _store(folder, data_dir, (LONG,), last=200),
        _store(folder, data_dir, (six,), universe=PartChoice("top_trading_value", {"days": 5, "size": 20})),
    )
    features = (good, old, other, VALUE)
    data = StoredDailyMarketData(data_dir, end=TODAY)
    correlate = functools.partial(
        gate1.feature_correlations, data=PastMarketData(data, data.trading_days()[-1]), features=features, days=60
    )
    found = correlate(tool_columns=read_tool_columns(folder, features))
    assert found is not None
    assert [{pair["first"]["name"], pair["second"]["name"]} for pair in found["pairs"]] == [{"tool_column", "trading_value"}]
    assert "has no day" in caplog.text and "another universe" in caplog.text
    with pytest.raises(ToolColumnError, match="was not given"):
        correlate()


class _Closed:
    """열면 안 되는 시세."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the market data is read: {name}")


@pytest.fixture(scope="module")
def tool_model(tmp_path_factory: pytest.TempPathFactory, data_dir: Path, plain_experiment: Experiment) -> Path:
    """열을 읽어 배운 저장 모델의 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("tool-model")
    stored = _store(folder / "columns", data_dir, plain_experiment.features, universe=plain_experiment.universe)
    experiment = replace(plain_experiment, features=stored)
    data = StoredDailyMarketData(data_dir, end=TODAY)
    days = data.trading_days()[:80]
    past = PastMarketData(data, days[-1])
    model = train_experiment(
        experiment, days, past.daily_series(), start=days[-experiment.training_days], end=days[-1], version="1.0.0",
        tool_columns=read_tool_columns(folder / "columns", stored),
    )  # fmt: skip
    save_experiment_model(model, folder / "model")
    return folder / "model"


def test_trading_and_confirmation_refuse_before_reading(
    tool_model: Path, settings: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """매매와 확인의 바탕 함수가 열을 읽는 실험을 시세와 장부 앞에서 거절한다.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    model = load_experiment_model(tool_model)
    experiment, closed = model.experiment, _Closed()
    assert experiment.uses_tool_columns
    history = TrainingHistory(data=closed, first_day=TODAY)  # type: ignore[arg-type]
    given: dict[str, Any] = {"data": closed, "experiment": experiment}
    evaluator = HoldoutEvaluator(
        data=StoredDailyMarketData(data_dir, end=TODAY), settings=settings, directory=tmp_path / "ledger",
        judge=lambda _: True, report=lambda *_: None, clock=lambda: NOW,
    )  # fmt: skip
    evaluator._data = closed  # type: ignore[assignment]
    works: list[Callable[[], object]] = [
        lambda: train_final_model(as_of=TODAY, settings=settings, folder=tmp_path / "saved", version="1.0.0", **given),
        lambda: make_live_targets(close_day=TODAY, settings=settings, **given),
        lambda: make_live_targets(close_day=TODAY, settings=settings, history=history, **given),
        lambda: predict_forward(first=TODAY, last=TODAY, **given),
        lambda: predict_forward(first=TODAY, last=TODAY, history=history, **given),
        lambda: predict_table(model, closed, [TODAY]),  # type: ignore[arg-type]
        lambda: evaluator.evaluate(tool_model),
        lambda: require_open_model(model, settings, TODAY),
        lambda: require_eligible(SimpleNamespace(), experiment, settings),  # type: ignore[arg-type]
    ]
    for work in works:
        with pytest.raises(ValueError, match="tool columns"):
            work()
    assert not (tmp_path / "saved").exists() and not (tmp_path / "ledger").exists()


def _help(capsys: pytest.CaptureFixture[str], *arguments: str) -> str:
    with pytest.raises(SystemExit):
        main([*arguments, "--help"])
    return capsys.readouterr().out


def test_every_command_has_a_policy(capsys: pytest.CaptureFixture[str]) -> None:
    """명령줄의 모든 명령이 표의 한 갈래에 있고, 열 폴더의 인자는 받는 명령에만 있다. 거절할 명령은 모두 시험이 부른다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    listed = re.search(r"\{([a-z0-9,\s-]+)\}", _help(capsys))
    assert listed is not None
    commands = {name.strip() for name in listed.group(1).split(",")}
    assert commands == TAKES | REFUSES | READS_RECORDS
    assert len(commands) == len(TAKES) + len(REFUSES) + len(READS_RECORDS)
    assert {name for name in commands if "--tool-columns-dir" in _help(capsys, name)} == TAKES
    assert set(MODEL_COMMANDS) | set(ATTEMPT_COMMANDS) | set(POLICY_COMMANDS) | set(POINTER_COMMANDS) | {
        "research-paper-targets",
    } == REFUSES


def _close_market(monkeypatch: pytest.MonkeyPatch) -> None:
    def closed(*_: object, **__: object) -> Any:
        raise AssertionError("the market data is opened")

    for module in (cli, portfolio_cli, prediction_cli):
        monkeypatch.setattr(module, "StoredDailyMarketData", closed)
    for module in (cli, portfolio_cli):
        monkeypatch.setattr(module, "read_backfill_status", closed)


def _refused(capsys: pytest.CaptureFixture[str], arguments: Sequence[str]) -> int:
    code = main(list(arguments))
    assert "reads tool columns" in capsys.readouterr().err
    return code


def _dirs(root: Path, *names: str) -> list[str]:
    return [item for name in names for item in (f"--{name}", str(root / name))]


MODEL_COMMANDS: dict[str, Callable[[str, Path], list[str]]] = {
    "confirm": lambda model, root: [
        "confirm", model, "--incumbent", model, *_dirs(root, "settings", "data-dir", "confirmation-dir", "journal-dir"),
    ],
    "holdout-prediction": lambda model, root: [
        "holdout-prediction", model, "--incumbent", model,
        *_dirs(root, "settings", "data-dir", "confirmation-dir", "journal-dir", "portfolio-confirmation-dir", "holdout-dir"),
    ],
    "confirm-portfolio": lambda model, root: [
        "confirm-portfolio", model, str(root / "choice"), "--name", "x", "--chosen-on", "2024-01-02",
        *_dirs(root, "settings", "data-dir", "confirmation-dir", "journal-dir", "layer1-dir", "holdout-dir"),
    ],
    "holdout-portfolio": lambda model, root: [
        "holdout-portfolio", model, "0" * 64,
        *_dirs(root, "settings", "data-dir", "confirmation-dir", "journal-dir", "layer1-dir", "holdout-dir"),
    ],
}  # fmt: skip


@pytest.mark.parametrize("command", MODEL_COMMANDS)
def test_the_commands_on_a_model_refuse(
    command: str, tool_model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """저장 모델을 받는 확인과 잠근 시험의 명령이 시세를 열기 앞에 2로 끝나고 장부를 만들지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    _close_market(monkeypatch)
    if command == "holdout-portfolio":
        # 앞서 통과한 확인과 줄이 있는 것처럼 둔다.
        monkeypatch.setattr(portfolio_cli, "_places", lambda options: (None, 1, None))
        monkeypatch.setattr(portfolio_cli, "open_slot", lambda *_: None)
        monkeypatch.setattr(portfolio_cli, "read_passed_portfolio", lambda *_, **__: SimpleNamespace(portfolio={}))
        monkeypatch.setattr(portfolio_cli, "require_line", lambda *_: None)
    assert _refused(capsys, MODEL_COMMANDS[command](str(tool_model), tmp_path)) == 2
    assert not list(tmp_path.iterdir())


def _use_column(journal: ExperimentJournal, number: int, choice: PartChoice) -> None:
    """시도의 통계량 하나를 열로 바꾼다. 나머지 기록은 그대로다."""
    path = journal.directory / f"{number:06d}" / "proposal.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["experiment"]["features"][0] = {"name": choice.name, "params": dict(choice.params)}
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.fixture
def column(data_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> PartChoice:
    """열을 읽는 통계량 하나.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return _store(tmp_path_factory.mktemp("column") / "columns", data_dir, (SHORT,))[0]


# 시도 번호로 고르는 명령과 그 종료 코드.
ATTEMPT_COMMANDS = {"targets": 4, "save-model": 2}


@pytest.mark.parametrize("command", ATTEMPT_COMMANDS)
def test_the_commands_on_an_attempt_refuse(
    command: str, world: World, column: PartChoice, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    """목표와 모델 저장이 그 시도를 번호로 골라도, 순위 1위여도 시세를 열기 앞에 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    _use_column(world.journal, world.attempt, column)
    _close_market(monkeypatch)
    monkeypatch.setattr(cli, "_market_holidays", lambda _: _EveryDay())
    settings = world.folder / "settings.json"
    settings.write_text(world.settings.to_json(), encoding="utf-8")
    common = ["--journal-dir", str(world.folder / "journal"), "--settings", str(settings), "--data-dir", str(world.data_dir)]
    if command == "targets":
        choices = [["targets", "--date", "2024-09-02", *more] for more in ([], ["--attempt", str(world.attempt)])]
    else:
        choices = [["save-model", str(world.attempt), str(world.folder / "model")]]
    for arguments in choices:
        assert _refused(capsys, [*arguments, *common]) == ATTEMPT_COMMANDS[command]
    assert not (world.folder / "targets").exists() and not (world.folder / "model").exists()


POLICY_COMMANDS = {"policy-test": ([], ["--early-only"]), "deploy-policy": (["--rounds", "2"],)}


def test_research_targets_refuse_tool_columns_before_loading_market(
    world: World, column: PartChoice, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],  # noqa: F811
) -> None:
    """동결된 연구 시도가 도구 열로 예측했으면 모의 목표도 시세를 열기 전에 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    _use_column(world.journal, world.attempt, column)
    root = world.folder / "research"
    root.mkdir()
    settings = world.folder / "settings.json"
    settings.write_text(world.settings.to_json(), encoding="utf-8")
    proof = {"settings_id": world.settings.id, "prediction_attempt": world.attempt}
    frozen = research_gate._VerifiedResearch(proof, {}, world.journal, _setting(), 0)
    _close_market(monkeypatch)
    monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "paper")
    monkeypatch.setattr(research_gate, "_verify_research", lambda *_: frozen)
    monkeypatch.setattr(research_gate, "read_market_holidays", lambda _: _EveryDay())
    monkeypatch.setattr(cli, "_kospi_days", lambda *_: pytest.fail("the market data is opened"))
    assert _refused(capsys, [
        "research-paper-targets", "1", "--research-dir", str(root), "--data-dir", str(world.data_dir),
        "--settings", str(settings), "--date", "2024-09-02", "--roll-start", "2024-08-30",
        "--market-holidays", str(world.folder / "holidays.json"),
    ]) == 2
    assert not (root / "paper-targets").exists()


@pytest.mark.parametrize("command", POLICY_COMMANDS)
def test_the_commands_on_a_policy_refuse(
    command: str, tmp_path: Path, settings: ResearchSettings, experiment: Callable, column: PartChoice,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """운용 시도가 배운 예측이 그런 실험의 것이면 두 구간 시험과 운용할 정책이 시세와 장부 앞에서 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    made = Command(tmp_path, settings, experiment)
    _use_column(made.journal, 1, column)
    _close_market(monkeypatch)
    (tmp_path / "settings.json").write_text(made.research.to_json(), encoding="utf-8")
    for more in POLICY_COMMANDS[command]:
        arguments = [
            command, str(made.trial), *more, "--journal-dir", str(tmp_path / "journal"), "--settings",
            str(tmp_path / "settings.json"), *_dirs(tmp_path, "data-dir", "holdout-dir"),
        ]  # fmt: skip
        assert _refused(capsys, arguments) == 2
    assert not (tmp_path / "holdout-dir").exists() and not (tmp_path / "policy_tests").exists()


POINTER_COMMANDS = ("shadow-targets", "compare-returns")


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
@pytest.mark.parametrize("command", POINTER_COMMANDS)
def test_the_commands_on_a_bundle_refuse(
    command: str, live: Live, column: PartChoice, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    """함께 굴리기와 묶음의 견줌이 1층이 그런 실험이면 시세를 열기 앞에 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    world = live.world  # noqa: F811
    settings = world.folder / "settings.json"
    settings.write_text(world.settings.to_json(), encoding="utf-8")
    day = date(2024, 8, 31)
    world.make(day, world.trial(_setting()))
    _use_column(world.journal, world.attempt, column)
    _close_market(monkeypatch)
    monkeypatch.setattr(cli, "_market_holidays", lambda _: _EveryDay())
    monkeypatch.setattr(shadow_targets, "run_in_processes", lambda *_, **__: pytest.fail("a model is rolled"))
    common = ["--journal-dir", str(world.folder / "journal"), "--settings", str(settings), "--data-dir", str(world.data_dir)]
    file = str(world.folder / "targets" / f"{day}.json")
    arguments = {
        "shadow-targets": ["--date", "2024-09-02", "--policy-pointer", str(live.folder), *_dirs(world.folder, "shadow-dir", "models-dir")],
        "compare-returns": [
            "--first", file, "--second", file, "--month", "2024-08", "--used-from", "2024-08-25", "--roll-start",
            ROLL.isoformat(), "--retrain-days", "10", *_dirs(world.folder, "answers-dir"),
        ],
    }[command]  # fmt: skip
    assert _refused(capsys, [command, *arguments, *common]) == 4


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_a_policy_that_learned_from_columns_does_not_trade(
    world: World, experiment: Callable, column: PartChoice, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    """1층이 보통 실험이어도 열을 읽는 예측(합친 시도의 구성원까지)에서 배운 정책이면 시세를 열기 앞에 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    settings = world.folder / "settings.json"
    settings.write_text(world.settings.to_json(), encoding="utf-8")
    learned = _finished(world, experiment(training_days=31))
    plain = _finished(world, experiment(training_days=32))
    ids = {number: world.journal.read(number).experiment_id for number in (plain, learned)}
    combined = _finished(world, Combination(members=ids))
    trials = [world.trial(_setting(hidden), learned_on=number) for hidden, number in ((8, learned), (6, combined))]
    simple = _equal_weight(world, learned)
    day = date(2024, 8, 31)
    load = functools.partial(cli._stored_quotes, world.data_dir)
    files = {}
    for trial in (*trials, simple):
        world.make(day, trial, number=world.attempt, book=f"t{trial}")
        files[trial] = str(world.folder / f"t{trial}" / f"{day}.json")
    _use_column(world.journal, learned, column)
    opened = cli.StoredDailyMarketData
    _close_market(monkeypatch)
    monkeypatch.setattr(cli, "_market_holidays", lambda _: _EveryDay())
    common = ["--journal-dir", str(world.folder / "journal"), "--settings", str(settings), "--data-dir", str(world.data_dir)]
    for trial in trials:
        make = ["--date", "2024-09-02", "--attempt", str(world.attempt), "--allocation", str(trial), "--roll-start", ROLL.isoformat()]
        compare = [
            "--first", files[simple], "--second", files[trial], "--month", "2024-08", "--used-from", "2024-08-25",
            "--roll-start", ROLL.isoformat(), "--retrain-days", "10", *_dirs(world.folder, "answers-dir"),
        ]  # fmt: skip
        assert _refused(capsys, ["targets", *make, *common]) == 4
        assert _refused(capsys, ["compare-returns", *compare, *common]) == 4
        # 연구인 진단은 기록을 주지 않고 고른다.
        assert choose_policy(world.allocations, trial).learned_on is not None
    assert not (world.folder / "targets").exists()
    # 배우지 않는 규칙은 그 시도가 어느 예측으로 돌았든 받는다.
    monkeypatch.setattr(cli, "StoredDailyMarketData", opened)
    made = world.make(date(2024, 9, 2), simple, number=world.attempt, book="simple", load_data=load)
    assert made["allocation"]["rule"] == "equal_weight"
    monkeypatch.setattr(targets, "_run_process", lambda _: pytest.fail("the targets are made"))
    # 무엇에서 배웠는지 모르면 쓰지 않는다.
    path = world.journal.directory / f"{learned:06d}"
    path.rename(world.folder / "gone")
    with pytest.raises(TargetsRefused, match="is not in the journal"):
        world.make(date(2024, 9, 2), trials[0], number=world.attempt)
    path_of_plain = world.journal.directory / f"{plain:06d}"
    path_of_plain.rename(path)
    with pytest.raises(TargetsRefused, match="another experiment"):
        world.make(date(2024, 9, 2), trials[0], number=world.attempt)


def _finished(world: World, experiment: Any) -> int:  # noqa: F811
    """성공한 예측 시도."""
    number = world.journal.begin(Proposal(experiment=experiment, reason="t", proposed_by="t"), world.settings, NOW)
    result = {"comparison": {"adjusted_sharpe": 0.1}, "folds": [], "split": {"holdout_end": "2024-07-31"}}
    world.journal.finish(number, finished_at=NOW, seconds=1.0, result=result)
    return number


def _equal_weight(world: World, number: int) -> int:  # noqa: F811
    """그 예측으로 돈 equal_weight 운용 시도."""
    setting = AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS)
    trial = AllocationTrial(number=number, experiment_id=world.journal.read(number).experiment_id, setting=setting)
    found = world.allocations.begin(Proposal(experiment=trial, reason="t", proposed_by="t"), world.settings, NOW)
    world.allocations.finish(
        found, finished_at=NOW, seconds=1.0, result={"comparison": None, "folds": [], "allocation": {"folds": []}}
    )
    return found


def test_the_commands_that_take_columns(
    settings: ResearchSettings, experiment: Callable, data_dir: Path, tmp_path: Path, in_process: None,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """run이 준 폴더의 열로 돌고, gate1-common은 앞 시도의 파일이 없으면 시세를 열기 앞에 2로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    original = experiment()
    stored = _store(tmp_path / "columns", data_dir, original.features, universe=original.universe)
    write_experiment(experiment(features=stored), tmp_path / "experiment.json")
    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    common = [
        "--journal-dir", str(tmp_path / "journal"), "--settings", str(tmp_path / "settings.json"), "--data-dir", str(data_dir),
    ]  # fmt: skip
    run = ["run", str(tmp_path / "experiment.json"), "--reason", "t", *common]
    assert main(run) == 2 and "cannot read the column" in capsys.readouterr().err
    assert main([*run, "--tool-columns-dir", str(tmp_path / "columns")]) == 0
    capsys.readouterr()
    _close_market(monkeypatch)
    assert main(["gate1-common", "1", *common]) == 2 and "cannot read the column" in capsys.readouterr().err
    with pytest.raises(AssertionError, match="is opened"):
        main(["gate1-common", "1", *common, "--tool-columns-dir", str(tmp_path / "columns")])
