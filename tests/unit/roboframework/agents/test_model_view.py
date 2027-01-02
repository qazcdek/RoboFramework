"""모델 에이전트의 평가 보기와 변환의 바탕(17.9) 시험: 가짜 시도 기록과 가짜 확인 장부 폴더만 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
"""

import datetime as dt
import hashlib
import json
from pathlib import Path

from roboframework.agents import AgentPaths
from roboframework.agents.convert import screening_file
from roboframework.agents.files import write_json
from roboframework.agents.model_view import (
    BASE_CHOICE_NAME,
    GATE1_FILE,
    MODEL_VIEW_NAME,
    TOOL_POWER_FILE,
    ModelViewInputs,
    build_model_view,
    confirmed_candidates,
    quarter_of,
    read_attempts,
    write_model_view,
)
from roboframework.agents.paths import prepare_folders
from roboframework.agents.proposals import (
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
)

NOW = dt.datetime(2027, 1, 4, 11, 30, tzinfo=dt.UTC)
BASE_RETURNS = [0.01 * ((day * 7) % 5 - 2) for day in range(30)]


def _experiment(name: str, *, features: tuple[str, ...] = ("rank(close)",), members: bool = False) -> dict:
    document = {"format": "roboframework.experiment", "format_version": 1, "training_days": 756,
                "validation_days": 504, "calibration": None, "holdout_note": "secret",
                "target": {"name": "forward_return", "params": {"horizon_days": 20}},
                "architecture": {"name": "boosted_trees", "params": {"seed_tag": name}},
                "features": [{"name": "formula", "params": {"text": text}} for text in features]}
    if members:
        document["members"] = [{"number": 1}, {"number": 2}]
    return document


def _attempt(journal: Path, number: int, experiment_id: str, *, status: str = "succeeded",
             start: str = "2021-03-02", early: bool = False, gate1: dict | None = None, members: bool = False,
             features: tuple[str, ...] = ("rank(close)",)) -> None:
    folder = journal / f"{number:06d}"
    folder.mkdir(parents=True)
    proposal = {"experiment_id": experiment_id, "experiment": _experiment(experiment_id, members=members,
                                                                           features=features),
                "proposed_by": "agent.model" if number % 2 else "human", "quarter": "2026Q4"}
    if early:
        proposal["early_data"] = {"start": "2016-01-04"}
    (folder / "proposal.json").write_text(json.dumps(proposal))
    (folder / "result.json").write_text(json.dumps({"status": status, "result": {
        "comparison": {"start": "2025-01-02"}, "folds": [{"validation_start": start}],
        "holdout": {"passed": True}}}))
    if gate1 is not None:
        (folder / GATE1_FILE).write_text(json.dumps({
            "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "day_count": 504, "sharpe": 0.5, "t_ic": 1.0, "t_money": 1.0,
            "annual_cost": 0.01, **gate1}))


def _id(letter: str) -> str:
    return letter * 64


def _gate(m: float, returns: list[float]) -> dict:
    return {"m": m, "excess_returns": returns}


def test_filters_2020_confirmation_early_data_and_hidden_names(tmp_path: Path) -> None:
    """2020년 검증, 2020년 앞의 날, 확인 장부의 후보(결과와 관계없이, 까닭 없이), 실패와 합친 것은 보기에 들지 않고,
    홀드아웃·확인·배포의 이름은 어디에도 없다. 확인 장부는 파일 이름만 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    journal, ledger = tmp_path / "journal", tmp_path / "confirmation"
    _attempt(journal, 1, _id("a"), gate1=_gate(2.0, BASE_RETURNS))
    _attempt(journal, 2, _id("b"), start="2020-06-01", gate1=_gate(3.0, BASE_RETURNS))
    _attempt(journal, 3, _id("c"), early=True, gate1=_gate(3.0, BASE_RETURNS))
    _attempt(journal, 4, _id("d"), gate1=_gate(4.0, BASE_RETURNS))
    _attempt(journal, 5, _id("e"), status="failed", gate1=_gate(5.0, BASE_RETURNS))
    _attempt(journal, 6, _id("f"), members=True, gate1=_gate(5.0, BASE_RETURNS))
    _attempt(journal, 7, _id("7"), gate1=_gate(4.5, BASE_RETURNS))
    ledger.mkdir()
    (ledger / f"{_id('d')}.json").write_text("not even json: the content is never opened")
    # 정답의 판이 2인 장부의 이름(sha256("answer-v2\n<실험 ID>"))도 같은 실험으로 맞춘다.
    versioned = hashlib.sha256(f"answer-v2\n{_id('7')}".encode()).hexdigest()
    (ledger / f"{versioned}.json").write_text("{}")
    (ledger / "notes.txt").write_text("x")
    confirmed = confirmed_candidates(ledger)
    assert confirmed == {_id("d"), versioned}
    view = build_model_view(ModelViewInputs(attempts=read_attempts(journal), confirmed=confirmed), created_at=NOW)
    assert [item["experiment_id"] for item in view["bases"]] == [_id("a")]
    text = json.dumps(view)
    for word in ("holdout", "confirm", "deploy", "current_models", _id("d"), _id("7"), "2020-06-01"):
        assert word not in text, word
    assert view["missing"] == ["feature_correlations"]
    assert view["state"]["remaining"] == {"near": 17, "far": 8, "near_low": 6, "far_tool": 4}
    # 이미 돈 실험 ID와 열린 날 수는 보기에 드는 시도로만 센다(확인 장부와 2020년의 것은 없음).
    assert view["checks"]["open_ids"] == [_id("a")] and view["checks"]["open_days"] == 756 + 20 + 504


def test_bases_top_five_and_low_correlation_three(tmp_path: Path) -> None:
    """`m` 상위 다섯과, 그 밖에서 m 0.5 이상이면서 1위와 상관 0.7 미만인 것을 상관이 낮은 차례로 셋. 날이 다르면
    상관을 잴 수 없어 그 자리에 들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    journal = tmp_path / "journal"
    opposite = [-value for value in BASE_RETURNS]
    shifted = BASE_RETURNS[1:] + BASE_RETURNS[:1]
    letters = "abcdefghij"
    ms = [3.0, 2.9, 2.8, 2.7, 2.6, 2.0, 1.0, 0.4, 0.9, 1.5]
    for number, (letter, m) in enumerate(zip(letters, ms, strict=True), start=1):
        returns = BASE_RETURNS if number <= 6 else opposite if number in (7, 8) else shifted
        _attempt(journal, number, _id(letter), gate1=_gate(m, returns))
    view = build_model_view(ModelViewInputs(attempts=read_attempts(journal)), created_at=NOW)
    chosen = [item["experiment_id"][0] for item in view["bases"]]
    assert chosen[:5] == ["a", "b", "c", "d", "e"]
    assert chosen[5] == "g"  # 상관 -1, m 1.0. h는 m 0.4라 빠지고 f는 상관 1이라 빠진다
    assert set(chosen[6:]) == {"i", "j"} and len(chosen) == 8
    assert view["bases"][0]["m"] == 3.0 and view["bases"][5]["correlation_to_top"] < -0.99
    assert view["bases"][0]["horizon_days"] == 20 and view["bases"][0]["training_days"] == 756


def test_missing_gate1_is_written_and_the_view_still_runs(tmp_path: Path) -> None:
    """1단계의 값이 하나도 없으면 최근 성공한 실험 여덟을 `m` 없이 번호 차례로 두고 `missing`에 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    journal = tmp_path / "journal"
    for number in range(1, 11):
        _attempt(journal, number, f"{number:064x}")
    view = build_model_view(ModelViewInputs(attempts=read_attempts(journal)), created_at=NOW)
    assert view["missing"] == ["gate1_common", "feature_correlations"]
    assert [item["attempt"] for item in view["bases"]] == [10, 9, 8, 7, 6, 5, 4, 3]
    assert all(item["m"] is None for item in view["bases"])


def _paths(tmp_path: Path) -> AgentPaths:
    paths = AgentPaths(tmp_path / "agents")
    prepare_folders(paths)
    return paths


def test_convert_base_changes_once_per_quarter(tmp_path: Path) -> None:
    """분기가 바뀐 뒤 처음 보기를 만들 때 `m` 1위의 실험 파일로 변환의 바탕을 바꾸고, 같은 분기에는 다시 바꾸지
    않는다. `m`이 없으면 바탕을 두고 까닭을 적는다. 툴은 쓸 만하다고 본 식 가운데 아직 쓰지 않은 것만 보인다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    paths, journal, ledger = _paths(tmp_path), tmp_path / "journal", tmp_path / "ledger"
    ledger.mkdir()
    _attempt(journal, 1, _id("a"))
    write_model_view(paths, journal, confirmation_dir=ledger, now=NOW)
    choice = json.loads((paths.root / "convert" / BASE_CHOICE_NAME).read_text())
    assert choice["reason"] == "no_gate1_common" and not (paths.root / "convert" / "base_experiment.json").exists()
    _attempt(journal, 2, _id("b"), gate1=_gate(1.0, BASE_RETURNS))
    write_model_view(paths, journal, confirmation_dir=ledger, now=NOW + dt.timedelta(days=1))
    assert not (paths.root / "convert" / "base_experiment.json").exists()  # 같은 분기
    spring = NOW + dt.timedelta(days=90)
    assert quarter_of(spring) == "2027Q2"
    view = write_model_view(paths, journal, confirmation_dir=ledger, now=spring)
    base = json.loads((paths.root / "convert" / "base_experiment.json").read_text())
    assert base["architecture"]["params"]["seed_tag"] == _id("b")
    assert json.loads((paths.root / "convert" / BASE_CHOICE_NAME).read_text())["experiment_id"] == _id("b")
    assert json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text()) == view

    queue = ProposalQueue(paths)
    for tool_id, text in (("1" * 64, "rank(volume)"), ("2" * 64, "rank(close)")):
        write_json(paths.tools_dir / tool_id / "tool.json", {
            "kind": "formula", "part": {"name": "formula", "params": {"text": text}}, "horizon_days": 20})
        number = queue.submit("convert", Proposal(
            kind=ProposalKind.SCREENING, file=screening_file(text, 20),
            reason="r", proposed_by="agent.convert", submitted_at=NOW, tool_ids=(tool_id,)))
        queue.write_mark("convert", number, MarkState.DONE, at=NOW, result={"promising": True})
    write_json(paths.tools_dir / ("1" * 64) / TOOL_POWER_FILE, {"t": 2.4, "first_day": "2021-01-04"})
    write_json(paths.tools_dir / ("2" * 64) / TOOL_POWER_FILE, {"t": 9.9, "first_day": "2020-01-02"})
    view = write_model_view(paths, journal, confirmation_dir=ledger, now=spring)
    assert view["tools"] == [{"tool_id": "1" * 64, "formula": "rank(volume)", "horizon_days": 20,
                              "power_t_open": 2.4, "title": None}]
