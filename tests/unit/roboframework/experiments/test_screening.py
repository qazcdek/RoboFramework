"""알파 검사: 재기 전에 적기, 서로 다른 후보의 수 M, 다시 세지 않기, 검사하지 않은 통계량 표시, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.backtest import (
    MissingIndexError,
    ResearchSettings,
    StoredDailyMarketData,
    require_stored_indexes,
)
from roboframework.backtest.external import require_stored_external
from roboframework.experiments import (
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    Proposal,
    ScreeningJournal,
    ScreeningRequest,
    read_request,
)
from roboframework.experiments.cli import main

from roboframework.experiments.screening import (
    experiment_keys,
    exploration_seed,
    explore,
    feature_key,
    given_references,
    judge,
    merge_references,
    pair_key,
    rebuild_screening,
    reference_inputs,
)
from roboframework.features import PairForm, PartChoice, PartKind
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS
from roboframework.models import ReferenceAlpha, weak_pool, write_experiment

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
MOMENTUM = PartChoice("momentum", {"days": 9, "skip_days": 1})
SHORT = PartChoice("momentum", {"days": 4, "skip_days": 1})
FIVE = PartChoice("forward_return", {"horizon_days": 5})


@pytest.fixture
def short(settings: ResearchSettings) -> ResearchSettings:
    """비교 기간이 짧아 검사 기간이 남는 연구 설정.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return replace(settings, comparison_days=10)


@pytest.fixture
def make(data_dir: Path, short: ResearchSettings, tmp_path: Path, in_process: None) -> Callable:
    """임시 폴더에 시도와 검사를 남기는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build(folder: Path = data_dir) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=short,
            load_data=functools.partial(StoredDailyMarketData, folder, end=date(2025, 1, 10)),
            clock=lambda: NOW,
            screenings=ScreeningJournal(tmp_path / "screenings"),
        )

    return build


def test_screening_counts_every_candidate_once(make: Callable, tmp_path: Path) -> None:
    """재기 전에 쌍까지 모든 후보를 적고, M은 서로 다른 후보의 수이며, 다시 검사하면 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")
    request = ScreeningRequest(alphas=(MOMENTUM,), target=FIVE)
    first = make().screen(request, reason="첫 검사", proposed_by="user")
    assert first.status is AttemptStatus.SUCCEEDED, first.error
    # 알파 하나와 기본 지표 넷, 그 다섯의 쌍 10개마다 후보 셋.
    assert len(first.candidates) == 5 + 10 * 3
    assert journal.tested_count() == 35
    result = first.result
    assert date.fromisoformat(result["period"]["last_day"]) < date.fromisoformat(
        result["period"]["comparison_start"]
    )
    assert [item["name"] for item in result["candidates"]] == [
        item["name"] for item in first.candidates
    ]
    judged = judge(result, 35)
    assert all(item["required_t"] > 0 for item in judged)

    again = make().screen(request, reason="다시", proposed_by="user")
    assert again.number == first.number
    assert journal.count() == 1

    # 새 알파와 그 쌍만 더 센다. 실패한 검사도 센다.
    other = ScreeningRequest(alphas=(SHORT,), target=FIVE)
    failed = make(tmp_path / "empty").screen(other, reason="빈 시세", proposed_by="user")
    assert failed.status is AttemptStatus.FAILED
    assert journal.tested_count() == 35 + 1 + 4 * 3
    assert feature_key(SHORT, 5) not in journal.screened_keys()


def test_experiments_show_what_was_not_screened(
    make: Callable, experiment: Callable, tmp_path: Path
) -> None:
    """실험의 통계량 가운데 성공한 검사를 거치지 않은 것을 열 이름으로 보인다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")
    chosen = experiment()
    keys = experiment_keys(chosen)
    assert set(keys) == {"return_9d_skip_1d", "trading_value_5d"}
    make().screen(ScreeningRequest(alphas=(MOMENTUM,), target=FIVE), reason="r", proposed_by="u")
    screened = journal.screened_keys()
    assert keys["return_9d_skip_1d"] in screened
    assert keys["trading_value_5d"] not in screened
    # 쌍의 열쇠는 부모의 순서와 관계없고, 검사가 적은 쌍 후보의 열쇠와 같다.
    volume = PartChoice("trading_value", {"days": 5})
    forward = pair_key(MOMENTUM, volume, PairForm.TARGET_DISTANCE, 5)
    assert forward == pair_key(volume, MOMENTUM, PairForm.TARGET_DISTANCE, 5)
    request = ScreeningRequest(alphas=(MOMENTUM, volume), target=FIVE)
    named = {item.name: item.key for item in request.candidates()}
    assert named["pair_target_distance_return_9d_skip_1d_vs_trading_value_5d"] == forward


def test_request_file(tmp_path: Path) -> None:
    """검사 파일을 읽고, 틀린 파일은 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    document = {
        "format": "roboframework.screening",
        "format_version": 1,
        "alphas": [{"name": "momentum", "params": {"days": 9, "skip_days": 1}}],
        "target": {"name": "forward_return", "params": {"horizon_days": 5}},
        "make_pairs": False,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    request = read_request(path)
    assert request.horizon_days == 5
    assert len(request.candidates()) == 5
    assert request.id != ScreeningRequest(alphas=(MOMENTUM,), target=FIVE).id
    for change in (
        {"alphas": []},
        {"alphas": [{"name": "momentum"}]},
        {"alphas": [{"name": "unknown", "params": {}}]},
        {"target": {"name": "forward_return", "params": {}}},
        {"make_pairs": 1},
        {"format_version": 2},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):
            ScreeningRequest.from_document(document | change)


def test_commands(
    make: Callable,
    experiment: Callable,
    short: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """검사, 검사 목록과 결과, 순위의 M과 검사하지 않은 통계량.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(short.to_json(), encoding="utf-8")
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(ScreeningRequest(alphas=(MOMENTUM,), target=FIVE).to_document()),
        encoding="utf-8",
    )
    write_experiment(experiment(), tmp_path / "experiment.json")
    common = [
        "--journal-dir", str(tmp_path / "journal"),
        "--settings", str(settings_path),
    ]  # fmt: skip
    running = [*common, "--data-dir", str(data_dir), "--reason", "명령"]
    assert main(["screen", str(request_path), *running]) == 0
    screened = json.loads(capsys.readouterr().out)
    assert screened["number"] == 1 and screened["tested_count"] == 35
    assert len(screened["judged"]) == 35
    assert screened["exploration"]["rate"] == 0.05
    assert screened["explored"] == screened["exploration"]["explored"]
    # 검사 기록은 기본으로 기록 폴더 옆의 screenings에 둔다.
    assert (tmp_path / "screenings" / "000001" / "proposal.json").exists()

    assert main(["screenings", *common]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["tested_count"] == 35 and listed["screenings"][0]["candidate_count"] == 35
    assert main(["screenings", "1", *common]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["day_count"] > 0

    assert main(["run", str(tmp_path / "experiment.json"), *running]) == 0
    ran = json.loads(capsys.readouterr().out)
    assert ran["screening"] == {
        "tested_count": 35,
        "unscreened": ["trading_value_5d"],
        "explored": [],
    }
    assert main(["ranking", *common]) == 0
    ranked = json.loads(capsys.readouterr().out)
    assert ranked["screening_tested_count"] == 35
    assert ranked["attempts"][0]["unscreened"] == ["trading_value_5d"]
    request_path.write_text("{}", encoding="utf-8")
    assert main(["screen", str(request_path), *running]) == 2


def test_proposal_is_written_before_measuring(
    make: Callable, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """재다가 멈춰도 검사는 끝나지 않은 채 남아 M에 든다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    runner = make()

    def stop(work: object) -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_run_process", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.screen(ScreeningRequest(alphas=(MOMENTUM,), target=FIVE), reason="r", proposed_by="u")
    journal = ScreeningJournal(tmp_path / "screenings")
    (attempt,) = journal.attempts()
    assert attempt.status is AttemptStatus.UNFINISHED
    assert journal.tested_count() == 35
    assert journal.screened_keys() == frozenset()
    runner_without = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=runner._settings,
        load_data=runner._load_data,
    )
    with pytest.raises(ValueError, match="no screening journal"):
        runner_without.screen(
            ScreeningRequest(alphas=(MOMENTUM,), target=FIVE), reason="r", proposed_by="u"
        )


REGIME = PartChoice("volatility_x_return", {"market_days": 5, "days": 5, "index": "KOSPI200"})


def test_missing_index_is_found_before_counting(
    make: Callable,
    experiment: Callable,
    short: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """실험이나 검사가 쓰는 지수의 종가가 저장소에 없으면 시도와 검사로 세지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#51-실험-하나-돌리기
    """
    runner = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=short,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        screenings=ScreeningJournal(tmp_path / "screenings"),
        require_indexes=functools.partial(require_stored_indexes, data_dir, end=date(2025, 1, 10)),
    )
    chosen = experiment(
        features=(MOMENTUM, PartChoice("trading_value", {"days": 5}), REGIME)
    )
    with pytest.raises(MissingIndexError, match="KOSPI200"):
        runner.run(Proposal(experiment=chosen, reason="r", proposed_by="u"))
    with pytest.raises(MissingIndexError, match="KOSPI200"):
        runner.screen(ScreeningRequest(alphas=(REGIME,), target=FIVE), reason="r", proposed_by="u")
    assert ExperimentJournal(tmp_path / "journal").count() == 0
    assert ScreeningJournal(tmp_path / "screenings").count() == 0

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(short.to_json(), encoding="utf-8")
    write_experiment(chosen, tmp_path / "regime.json")
    arguments = [
        "run", str(tmp_path / "regime.json"),
        "--journal-dir", str(tmp_path / "journal"),
        "--settings", str(settings_path),
        "--data-dir", str(data_dir),
        "--reason", "r",
    ]  # fmt: skip
    assert main(arguments) == 2
    assert "KOSPI200" in capsys.readouterr().err
    assert ExperimentJournal(tmp_path / "journal").count() == 0


def test_exploration_is_recorded_and_marked(
    make: Callable, experiment: Callable, short: ResearchSettings, data_dir: Path, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """탐색으로 고른 후보를 씨앗, 확률, 그때의 M과 함께 남기고, 다시 보아도 같으며, 실험에 표시한다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")
    attempt = make().screen(
        ScreeningRequest(alphas=(MOMENTUM,), target=FIVE), reason="r", proposed_by="u"
    )
    everything = journal.explore(attempt.number, 1.0, NOW)
    # 확률 1이면 강한 알파도 풀도 아닌 후보가 모두 골린다. 기본 지표와 부모에 든 쌍은 고르지 않는다.
    strong = {item["name"] for item in judge(attempt.result, 35) if item["strong"]}
    assert set(everything["strong"]) == strong - {
        item["name"] for item in attempt.candidates if item["is_base"]
    }
    skipped = strong | set(everything["pool"]) | {
        item["name"] for item in attempt.candidates if item["is_base"]
    } | {
        item["name"]
        for item in attempt.result["candidates"]
        if item["pair"] is not None and item["pair"]["form"] == "prediction_gap"
    }
    expected = [item["name"] for item in attempt.candidates if item["name"] not in skipped]
    assert everything["explored"] == expected
    # 검사 결과에는 기본 지표를 뺀 예측력의 앞뒤 두 쪽이 적힌다.
    assert all(
        item["adjusted_halves"] is None or len(item["adjusted_halves"]) == 2
        for item in attempt.result["candidates"]
    )
    assert [entry["name"] for entry in journal.pool()] == everything["pool"]
    assert everything["seed"] == exploration_seed(attempt.request_id, attempt.number)
    assert everything["tested_count"] == 35
    assert journal.explore(attempt.number, 1.0, NOW) == everything
    none = journal.explore(attempt.number, 0.0, NOW)
    assert none["explored"] == [] and none["seed"] == everything["seed"]
    assert [record["rate"] for record in journal.explorations(attempt.number)] == [1.0, 0.0]
    assert explore(attempt.result, 35, rate=1.0, seed=1) == tuple(expected)
    with pytest.raises(ValueError, match="rate"):
        journal.explore(attempt.number, 1.5, NOW)
    # 탐색으로 고른 알파를 쓴 실험에 표시한다. 탐색해도 M은 그대로다.
    assert feature_key(MOMENTUM.normalized(PartKind.FEATURE), 5) in journal.explored_keys()
    assert journal.tested_count() == 35

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(short.to_json(), encoding="utf-8")
    write_experiment(experiment(), tmp_path / "experiment.json")
    common = [
        "--journal-dir", str(tmp_path / "journal"),
        "--settings", str(settings_path),
    ]  # fmt: skip
    assert main(["run", str(tmp_path / "experiment.json"), *common, "--data-dir", str(data_dir), "--reason", "r"]) == 0
    ran = json.loads(capsys.readouterr().out)
    assert ran["screening"]["explored"] == ["return_9d_skip_1d"]
    assert main(["ranking", *common]) == 0
    assert json.loads(capsys.readouterr().out)["attempts"][0]["explored"] == ["return_9d_skip_1d"]
    assert main(["screenings", "1", *common, "--explore-rate", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["explored"] == expected
    assert main(["screenings", "1", *common, "--explore-rate", "2"]) == 2


VOLUME = PartChoice("trading_value", {"days": 7})


def test_strong_alphas_and_the_weak_pool(
    tmp_path: Path, short: ResearchSettings, screening_result: Callable
) -> None:
    """강한 알파와 약한 알파 풀을 따로 적고, 풀은 검사마다 쌓이며 이미 풀에 든 것과 겹치면 넘기고,
    탐색은 둘 다 아닌 것에서 고른다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")

    def screened(alphas: tuple, result: dict) -> int:
        number = journal.begin(
            ScreeningRequest(alphas=alphas, target=FIVE, make_pairs=False), short, NOW,
            reason="r", proposed_by="u",
        )
        journal.finish(number, finished_at=NOW, seconds=1.0, result=result)
        return number

    # 후보 7개(M=7)라 강한 알파의 문턱은 약 2.69다. 9d: 강함. 4d: 풀(FDR)만. 7d: 앞뒤 방향이 달라 풀에 못 듦.
    first = screened(
        (MOMENTUM, SHORT, VOLUME),
        screening_result({
            "return_9d_skip_1d": (6.0, (0.02, 0.01)),
            "return_4d_skip_1d": (2.4, (0.01, 0.02)),
            "trading_value_7d": (2.5, (0.02, -0.01)),
        }),
    )
    record = journal.explore(first, 1.0, NOW)
    assert record["strong"] == ["return_9d_skip_1d"]
    assert record["pool"] == ["return_9d_skip_1d", "return_4d_skip_1d"]
    assert record["explored"] == ["trading_value_7d"]
    assert [entry["name"] for entry in journal.pool()] == ["return_9d_skip_1d", "return_4d_skip_1d"]
    # 다른 확률로 다시 보아도 판정은 처음 것 그대로이고 탐색만 새로 고른다.
    assert journal.explore(first, 0.0, NOW)["pool"] == record["pool"]

    # 다음 검사의 거래대금은 이번에는 방향이 같지만 풀의 9d와 겹친다(0.8).
    second = screened(
        (MOMENTUM, VOLUME),
        screening_result(
            {"return_9d_skip_1d": (6.0, (0.02, 0.01)), "trading_value_7d": (2.5, (0.02, 0.01))},
            {("return_9d_skip_1d", "trading_value_7d"): 0.8},
        ),
    )
    again = journal.explore(second, 1.0, NOW)
    assert again["pool"] == []
    # 9d는 이미 풀에 있어 다시 넣지 않는다.
    assert [entry["name"] for entry in journal.pool()] == ["return_9d_skip_1d", "return_4d_skip_1d"]
    assert "trading_value_7d" in again["explored"] and "return_9d_skip_1d" not in again["explored"]
    judged = {item["name"]: item for item in judge(journal.read(first).result, 3)}
    assert judged["return_9d_skip_1d"]["t"] == 6.0 and judged["return_9d_skip_1d"]["power_t"] == 7.0
    assert judged["volatility_60d"]["t"] == 5.0


def _reference(name: str, correlations: dict | None) -> dict:
    """검사 결과에 적힌 비교용 알파 하나."""
    return {
        "name": name, "columns": [name], "form": None, "day_count": 0 if correlations is None else 100,
        "correlations": correlations, "is_computed": correlations is not None,
    }  # fmt: skip


def test_pool_alphas_of_earlier_screenings_are_references(
    tmp_path: Path,
    short: ResearchSettings,
    screening_result: Callable,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """앞 검사의 풀 알파를 비교용 알파로 적고, 그 값과 같은 후보는 다음 검사에서 풀에 들지 않으며,
    비교용 알파는 M에 들지 않고, 계산할 수 없던 것은 기록과 출력에 남고 후보는 풀에 든다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")

    def screened(alphas: tuple, result: dict) -> int:
        number = journal.begin(
            ScreeningRequest(alphas=alphas, target=FIVE, make_pairs=False), short, NOW,
            reason="r", proposed_by="u", references=journal.reference_definitions(),
        )  # fmt: skip
        journal.finish(number, finished_at=NOW, seconds=1.0, result=result)
        return number

    # 첫 검사에는 풀이 없어 비교용 알파도 없다(옛 기록과 같은 모양).
    first = screened((SHORT,), screening_result({"return_4d_skip_1d": (3.0, (0.01, 0.02))}))
    assert journal.read(first).references == ()
    assert journal.explore(first, 0.0, NOW)["pool"] == ["return_4d_skip_1d"]
    assert journal.explore(first, 0.0, NOW)["uncomputed_references"] == []
    tested = journal.tested_count()

    # 둘째 검사의 9d는 첫 검사의 풀 알파 4d와 값이 같다. 두 알파는 같은 검사에 없어 검사 2로는 모른다.
    second_result = screening_result(
        {"return_9d_skip_1d": (3.0, (0.01, 0.02)), "trading_value_7d": (2.9, (0.01, 0.02))}
    )
    plain = rebuild_screening(second_result)
    assert set(weak_pool(plain, tested + 2)) == {"return_9d_skip_1d", "trading_value_7d"}
    second_result["references"] = [
        _reference("return_4d_skip_1d", {"return_9d_skip_1d": 1.0, "trading_value_7d": 0.1})
    ]
    second = screened((MOMENTUM, VOLUME), second_result)
    recorded = journal.read(second).references
    assert recorded == (
        {
            "name": "return_4d_skip_1d",
            "key": feature_key(SHORT, 5),
            "screening": first,
            "columns": ["return_4d_skip_1d"],
            "form": None,
            "features": [{"name": "momentum", "params": dict(SHORT.params)}],
        },
    )
    references, features = reference_inputs(recorded)
    assert references == (ReferenceAlpha(name="return_4d_skip_1d", columns=("return_4d_skip_1d",)),)
    assert features == (SHORT.normalized(PartKind.FEATURE),)
    record = journal.explore(second, 0.0, NOW)
    assert record["pool"] == ["trading_value_7d"]
    assert record["uncomputed_references"] == []
    # 비교용 알파는 후보가 아니라 M에 들지 않는다: 새 후보 둘만 더 센다.
    assert journal.tested_count() == tested + 2
    assert record["tested_count"] == tested + 2

    # 셋째 검사에서 4d를 계산할 수 없었다. 겹침을 모르므로 후보는 풀에 들고 그 이름이 남는다.
    third_result = screening_result({"trading_value_5d": (3.0, (0.01, 0.02))})
    third_result["references"] = [
        _reference("return_4d_skip_1d", None),
        _reference("trading_value_7d", {"trading_value_5d": 0.2}),
    ]
    third = screened((PartChoice("trading_value", {"days": 5}),), third_result)
    assert [item["name"] for item in journal.read(third).references] == [
        "return_4d_skip_1d",
        "trading_value_7d",
    ]
    record = journal.explore(third, 0.0, NOW)
    assert record["pool"] == ["trading_value_5d"]
    assert record["uncomputed_references"] == ["return_4d_skip_1d"]
    rebuilt = {item.name: item for item in rebuild_screening(journal.read(third).result).references}
    assert not rebuilt["return_4d_skip_1d"].is_computed and rebuilt["trading_value_7d"].is_computed

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(short.to_json(), encoding="utf-8")
    common = ["--journal-dir", str(tmp_path / "journal"), "--settings", str(settings_path)]
    assert main(["screenings", *common]) == 0
    listed = json.loads(capsys.readouterr().out)["screenings"]
    assert [item["reference_count"] for item in listed] == [0, 1, 2]
    assert [item["uncomputed_references"] for item in listed] == [[], [], ["return_4d_skip_1d"]]
    assert main(["screenings", str(third), *common, "--explore-rate", "0"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["uncomputed_references"] == ["return_4d_skip_1d"]
    assert len(shown["references"]) == 2


def test_screen_passes_the_pool_as_references(
    make: Callable, tmp_path: Path, short: ResearchSettings, screening_result: Callable
) -> None:
    """검사가 풀의 알파(쌍 포함)를 비교용 알파로 새 프로세스에 넘겨 재고, M에는 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    journal = ScreeningJournal(tmp_path / "screenings")
    first = journal.begin(
        ScreeningRequest(alphas=(MOMENTUM,), target=FIVE), short, NOW, reason="r", proposed_by="u"
    )
    result = screening_result({"return_9d_skip_1d": (6.0, (0.02, 0.01))})
    pair = "pair_target_distance_return_9d_skip_1d_vs_volatility_60d"
    result["candidates"].append(
        result["candidates"][0]
        | {
            "name": pair,
            "pair": {
                "first": "return_9d_skip_1d", "second": "volatility_60d", "form": "target_distance",
                "first_slope": result["candidates"][0]["power"],
                "second_slope": result["candidates"][0]["power"], "is_unstable": False,
            },
            "adjusted_power": result["candidates"][0]["power"],
        }
    )  # fmt: skip
    journal.finish(first, finished_at=NOW, seconds=1.0, result=result)
    # 쌍의 판정 t값(7)이 커서 먼저 든다.
    assert journal.explore(first, 0.0, NOW)["pool"] == [pair, "return_9d_skip_1d"]
    definitions = journal.reference_definitions()
    assert definitions[0]["columns"] == ["return_9d_skip_1d", "volatility_60d"]
    assert definitions[0]["form"] == "target_distance"
    assert len(definitions[0]["features"]) == 2

    second = make().screen(
        ScreeningRequest(alphas=(SHORT,), target=FIVE), reason="r", proposed_by="u"
    )
    assert second.status is AttemptStatus.SUCCEEDED, second.error
    assert second.references == tuple(json.loads(json.dumps(definitions)))
    measured = {item["name"]: item for item in second.result["references"]}
    assert set(measured) == {"return_9d_skip_1d", pair}
    assert all(item["is_computed"] and item["errors"] == {} for item in measured.values())
    assert set(measured["return_9d_skip_1d"]["correlations"]) == {
        item["name"] for item in second.result["candidates"]
    }
    # 새 알파와 그 쌍만 더 센다. 비교용 알파는 세지 않는다.
    assert journal.tested_count() == 35 + 1 + 4 * 3


FLOW = PartChoice("formula", {"text": "sum(foreign_net,5)/sum(delay(volume,1),5)"})


def test_given_references_are_measured_but_do_not_judge_the_pool(
    make: Callable, tmp_path: Path, short: ResearchSettings, screening_result: Callable
) -> None:
    """부르는 쪽이 준 알파(다른 요청의 알파, 기본 통계량)는 겹침만 재고 M과 풀의 판정에 들지 않는다.
    풀의 비교용 알파와 이름이 같거나 이 요청의 후보인 것은 더하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    volume = PartChoice("trading_value", {"days": 7})
    volatility = PartChoice("volatility", {"days": 60})
    given = given_references([SHORT, volume, SHORT], 5)
    assert [item["name"] for item in given] == ["return_4d_skip_1d", "trading_value_7d"]
    assert given[0] == {
        "name": "return_4d_skip_1d",
        "key": feature_key(SHORT, 5),
        "screening": None,
        "columns": ["return_4d_skip_1d"],
        "form": None,
        "features": [{"name": "momentum", "params": dict(SHORT.params)}],
        "given": True,
    }
    with pytest.raises(ValueError, match="one number per stock"):
        given_references([PartChoice("universe_return", {"days": 20})], 5)
    with pytest.raises(TypeError):
        given_references(["momentum"], 5)
    request = ScreeningRequest(alphas=(MOMENTUM,), target=FIVE, make_pairs=False)
    pool = [{"name": "trading_value_7d", "screening": 1}]
    merged = merge_references(pool, [*given, *given_references([MOMENTUM, volatility], 5)], request)
    # 풀의 것이 먼저이고, 풀과 같은 이름(trading_value_7d), 후보(9d)와 기본 지표(변동성)는 빠진다.
    assert [item["name"] for item in merged] == ["trading_value_7d", "return_4d_skip_1d"]
    assert merged[0] == pool[0]

    # 실제 검사: 준 알파와의 상관이 결과에 남고 M은 후보만 센다.
    attempt = make().screen(request, reason="r", proposed_by="u", references=[SHORT, volatility])
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    assert attempt.references == (json.loads(json.dumps(given[0])),)
    (measured,) = attempt.result["references"]
    assert measured["name"] == "return_4d_skip_1d" and measured["is_computed"]
    journal = ScreeningJournal(tmp_path / "screenings")
    assert journal.tested_count() == len(request.candidates())
    plain = ScreeningJournal(tmp_path / "plain")
    plain.begin(request, short, NOW, reason="r", proposed_by="u")
    assert plain.tested_count() == journal.tested_count()

    # 풀의 판정: 후보 9d가 준 알파와 값이 같아도(|ρ| = 1) 풀에 든다. 풀에서 온 비교용 알파였다면 빠진다.
    result = screening_result({"return_9d_skip_1d": (3.0, (0.01, 0.02))})
    result["references"] = [_reference("return_4d_skip_1d", {"return_9d_skip_1d": 1.0})]
    for folder, references, pooled in (("given", [given[0]], ["return_9d_skip_1d"]), ("pooled", [given[0] | {"given": False}], [])):
        book = ScreeningJournal(tmp_path / folder)
        number = book.begin(request, short, NOW, reason="r", proposed_by="u", references=references)
        book.finish(number, finished_at=NOW, seconds=1.0, result=result)
        assert book.explore(number, 0.0, NOW)["pool"] == pooled


def test_missing_external_data_is_found_before_counting(
    data_dir: Path, short: ResearchSettings, tmp_path: Path
) -> None:
    """시세 밖의 입력을 읽는 알파인데 그 자료를 모은 적이 없으면 검사 번호를 받기 전에 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    asked: list[tuple[str, ...]] = []

    def build(require: Callable | None) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=short,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: NOW,
            screenings=ScreeningJournal(tmp_path / "screenings"),
            require_external=require,
        )

    runner = build(functools.partial(require_stored_external, data_dir))
    with pytest.raises(ValueError, match="no .* data is stored"):
        runner.screen(ScreeningRequest(alphas=(FLOW,), target=FIVE), reason="r", proposed_by="u")
    assert ScreeningJournal(tmp_path / "screenings").count() == 0
    with pytest.raises(ValueError, match="not read yet"):
        require_stored_external(data_dir, [sorted(FUNDAMENTAL_INPUTS)[0]])
    with pytest.raises(ValueError, match="unknown external inputs"):
        require_stored_external(data_dir, ["nothing"])
    # 그 입력을 읽지 않는 검사는 묻지 않는다. 준 비교용 알파가 읽는 것도 묻지 않는다(그 알파만 계산하지 못한다).
    recording = build(lambda names: asked.append(tuple(names)))
    attempt = recording.screen(
        ScreeningRequest(alphas=(MOMENTUM,), target=FIVE, make_pairs=False),
        reason="r", proposed_by="u", references=[FLOW],
    )  # fmt: skip
    assert asked == []
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    (measured,) = attempt.result["references"]
    assert not measured["is_computed"] and list(measured["errors"].values())[0].startswith("ValueError")
