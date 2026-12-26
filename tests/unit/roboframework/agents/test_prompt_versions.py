"""프롬프트의 판(평가·진화 순환의 단계 4): 판 파일과 지문, 하루씩 번갈아 돌리기, 굳힌 답으로 하는 추천과 사람의 고르기,
판마다의 쓴 돈과 버린 비율. 가짜 LLM만 쓴다.

@doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
"""

import datetime as dt
import hashlib
import json
import random
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders, prompts, scores
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.model import PROBLEM_TEXTS, REPAIR_HEAD, model_once
from roboframework.agents.model_round import SKIPPED_FILE, model_round
from roboframework.agents.prompts import load_prompt, next_version
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue
from roboframework.agents.scores import (
    choose_version,
    close_contest,
    current_versions,
    open_contest,
    read_contests,
    recommend,
    summarize,
    todays_version,
    version_cost_rows,
    version_costs,
)
from roboframework.agents.weekly import summary_text, weekly_summary
from roboframework.llm import Completion, LLMClient, LLMTier, Spent, Usage
from roboframework.llm.client import LLMError, LLMFailure, LLMLimit

KST = dt.timezone(dt.timedelta(hours=9))
OPENED = dt.datetime(2026, 12, 30, 12, tzinfo=KST)
MONDAY = dt.datetime(2027, 1, 4, 20, 30, tzinfo=KST)  # 겨룸이 시작하는 주
SETTINGS = AgentSettings(model_agent=True)


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """빈 에이전트 폴더, 시도 기록, 장부.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    found = AgentPaths(tmp_path / "agents")
    prepare_folders(found)
    (tmp_path / "journal").mkdir()
    (tmp_path / "ledger").mkdir()
    return found


@pytest.fixture
def two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """사람이 판 2와 3을 더 커밋한 것처럼 만든 판 폴더.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    folder = tmp_path / "model_prompts"
    folder.mkdir()
    (folder / "1.toml").write_bytes((prompts.PROMPTS_FOLDER / "1.toml").read_bytes())
    pins = dict(prompts.PROMPT_PINS)
    for version in (2, 3):
        text = f"판의 글 {'가' * version}\n"
        (folder / f"{version}.toml").write_text(
            f"version = {version}\nwritten_at = \"2027-01-01\"\nreason = \"SECRETREASON\"\ntext = \'\'\'\n{text}\'\'\'\n")
        pins[version] = hashlib.sha256("\n".join([text, REPAIR_HEAD, *PROBLEM_TEXTS.values()]).encode()).hexdigest()
    monkeypatch.setattr(prompts, "PROMPTS_FOLDER", folder)
    monkeypatch.setattr(prompts, "PROMPT_PINS", pins)
    monkeypatch.setattr(scores, "MODEL_ARMS", tuple(f"model:{version}" for version in prompts.known_versions()))
    return folder


class _LLM(LLMClient):
    """모르는 바탕을 적은 제안 둘을 늘 내는 가짜 유료 LLM(모두 버려짐). 한 번에 7원이다."""

    model = "fake"
    tier = LLMTier.PAID

    def __init__(self) -> None:
        self.sent: list[list[str]] = []

    def _complete(self, messages, max_output_tokens, options):
        self.sent.append([message.content for message in messages])
        item = {"kind": "near", "base": "x", "hypothesis": "h", "changes": [{"op": "set_horizon", "days": 5}]}
        return Completion(text=json.dumps({"proposals": [item, item], "notes": ""}), model=self.model,
                          usage=Usage(input_tokens=1, output_tokens=1), cost_krw=Decimal(7), total_cost_krw=Decimal(7))


class _Spend:
    def __init__(self, day: int = 0) -> None:
        self.day = Decimal(day)

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=self.day, month_krw=self.day)


def _round(paths: AgentPaths, moment: dt.datetime, llm: _LLM | None = None, *, spend: int = 0) -> dict:
    """모델 에이전트까지 부르는 회차."""
    def spawn(argv, env) -> int:
        given = dict(zip(argv[3::2], argv[4::2], strict=True))
        model_once(llm or _LLM(), _Spend(spend), paths, SETTINGS, view_sha256=given["--view-sha256"],
                   prompt_version=int(given["--prompt-version"]), now=lambda: moment)
        return 0

    root = paths.root.parent
    return model_round(paths, SETTINGS, journal_dir=root / "journal", confirmation_dir=root / "ledger", now=moment,
                       child_env={}, spawn=spawn, allowed={})


def _end(paths: AgentPaths, answers: Mapping[str, str], *, moment: dt.datetime = MONDAY) -> None:
    """마지막 겨룸이 첫 분기 끝에 이 답으로 판정된 기록."""
    contest = read_contests(paths)[-1]
    file = paths.runs_dir("execute") / "contests" / f"{contest['number']:06d}-check-1.json"
    side = {"missing": 0.0, "missing_control": 0.0}
    file.write_text(json.dumps({"decision": "judged", "at": moment.isoformat(), "answers": dict(answers),
                                "reasons": {
                                    arm: "few" if answer == "undecided" else None for arm, answer in answers.items()}, "arms": dict.fromkeys(answers, side)}))


def test_a_version_is_a_file_that_a_person_fixed(two: Path, paths: AgentPaths) -> None:
    """판은 지문을 코드에 적은 파일뿐이다. 글이 다르거나, 번호가 다르거나, 모르는 칸이 있거나, 없으면 읽지 않는다. 지문이
    없는 파일은 돌릴 수 있는 판이 아니다. 판 파일을 쓰는 코드는 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    assert load_prompt(2).text == "판의 글 가가\n" and prompts.known_versions() == (1, 2, 3)
    good = (two / "2.toml").read_text()
    for wrong in (good.replace("가가", "가나"), good.replace("version = 2", "version = 3"), good + "more = 1\n", "{", ""):
        (two / "2.toml").write_text(wrong)
        with pytest.raises(AgentFileError):
            load_prompt(2)
    (two / "2.toml").unlink()
    (two / "4.toml").write_text(good.replace("version = 2", "version = 4"))
    assert prompts.known_versions() == (1, 3)
    for version in (2, 4):
        with pytest.raises(AgentFileError):
            load_prompt(version)
    code = Path(prompts.__file__).parent
    assert [file.name for file in code.glob("*.py") if "PROMPTS_FOLDER" in file.read_text()] == ["prompts.py"]
    assert not any(word in Path(prompts.__file__).read_text() for word in ("write_", "append_line", "create_json", "mkdir"))


@pytest.mark.parametrize("rests", [
    lambda day, luck: False, lambda day, luck: day.weekday() == 2, lambda day, luck: day.weekday() in (0, 4),
    lambda day, luck: day.toordinal() % 2 == 0, lambda day, luck: day.day % 2 == 1,
    lambda day, luck: day.isocalendar()[1] % 2 == 1 and day.weekday() == 4, lambda day, luck: luck.random() < 0.3],
    ids=["none", "wednesdays", "two days", "every other day", "odd dates", "every other friday", "random"])
def test_two_versions_take_turns_whatever_the_rest_days(rests: Callable[[dt.date, random.Random], bool]) -> None:
    """어떤 날을 쉬어도 두 판이 물은 날의 수는 하나 넘게 차이 나지 않고, 한 주에 두 번 넘게 물으면 두 판이 모두 있으며, 주를
    먼저 시작한 수도 비슷하다. 같은 날 다시 불러도 같은 판이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    luck, asked = random.Random(5), []
    for number in range(52 * 7):
        day = MONDAY.date() + dt.timedelta(days=number)
        if day.weekday() >= 5 or rests(day, luck):
            continue
        version = next_version((1, 2), asked, day)
        asked.append((day, version))
        assert next_version((1, 2), asked, day) == version
        counts = Counter(item for _, item in asked)
        assert abs(counts[1] - counts[2]) <= 1
    weeks: dict[tuple, list[int]] = {}
    for day, version in asked:
        weeks.setdefault(day.isocalendar()[:2], []).append(version)
    assert all(set(found) == {1, 2} for found in weeks.values() if len(found) > 1)
    first = Counter(found[0] for found in weeks.values())
    assert abs(first[1] - first[2]) <= 8, first
    assert next_version((2,), asked, MONDAY.date()) == 2


def test_a_day_without_a_question_does_not_use_a_turn(two: Path, paths: AgentPaths) -> None:
    """겨룸이 시작하는 주부터 번갈아 돈다. 밀림이나 돈의 한도로 묻지 못한 날은 차례를 쓰지 않아, 하루 걸러 막혀도 늘 같은 판만
    막히지 않는다. 제안과 실행 기록에 판이 남는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    assert _round(paths, OPENED)["prompt_version"] == 1  # 겨룸을 열기 앞
    assert open_contest(paths, ["model:2"], now=OPENED) == 1
    assert read_contests(paths)[0]["arms"] == ["model:1", "model:2"]  # 판정한 적이 없는 지금 판도 함께 든다
    assert _round(paths, OPENED + dt.timedelta(days=1))["prompt_version"] == 1  # 시작하는 주 앞
    queue, ran = ProposalQueue(paths), []
    for number in range(12):
        moment = MONDAY + dt.timedelta(days=number)
        if moment.weekday() >= 5:
            continue
        blocked = []
        if number % 4 == 1:  # 하루 걸러, 밀리거나 돈의 한도에 닿는다
            blocked = [queue.submit("model", Proposal(kind=ProposalKind.EXPERIMENT, file={"n": place}, reason="near near [x y]",
                                                      proposed_by="agent.model", submitted_at=moment)) for place in range(3)]
        found = _round(paths, moment, spend=0 if number % 4 != 3 else 10_000)
        for item in blocked:
            queue.write_mark("model", item, MarkState.REFUSED, at=moment)
        if number % 2 == 0:
            ran.append(found["prompt_version"])
    assert len(ran) == 5 and all(one != other for one, other in zip(ran, ran[1:], strict=False)), ran


def test_one_version_runs_as_before(paths: AgentPaths) -> None:
    """지금까지 판이 하나뿐이면 겨룸의 기록이 어떻든 판 1이고, 보내는 글의 지문이 앞과 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    (paths.runs_dir("execute") / "contests").mkdir(parents=True)
    (paths.runs_dir("execute") / "contests" / "000001.json").write_text("{")
    assert _round(paths, MONDAY)["prompt_version"] == 1
    record = json.loads((paths.runs_dir("model") / "000001" / "run.json").read_text())
    assert record["prompt_sha256"] == "965603baab3392fe6a7299d35b23117bcf1afc941cbdf2a60cca5829ee34cc47"


@pytest.mark.parametrize(("answers", "wanted"), [
    ({"model:1": "not_passed", "model:2": "not_passed"}, 1), ({"model:1": "not_passed", "model:2": "passed"}, 2),
    ({"model:1": "passed", "model:2": "not_passed"}, 1), ({"model:1": "passed", "model:2": "passed"}, 1),
    ({"model:1": "worse", "model:2": "not_passed"}, 1), ({"model:1": "worse", "model:2": "passed"}, 2),
    ({"model:1": "undecided", "model:2": "passed"}, 2), ({"model:1": "passed", "model:2": "undecided"}, 1), (None, 1)])
def test_the_frozen_answers_recommend_and_a_person_chooses_once(two: Path, paths: AgentPaths,
                                                                answers: dict | None, wanted: int) -> None:
    """지난 판이 없거나 판정 없이 닫았으면 지금 판, 하나면 그 판, 둘이면 지금 판이다. 못해도 알리기만 한다. 사람이 고르기 앞에는
    추천만 하고 지금 판만 돈다. 추천되지 않은 새 판은 고를 수 없고, 한 겨룸에 한 번만 고른다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:2"], now=OPENED)
    assert current_versions(paths) == (1, (1, 2), "2027-W01")
    for arm in ("model:1", "model:2"):
        with pytest.raises(AgentRefused, match="no ended contest"):
            choose_version(paths, arm, now=MONDAY)
    if answers is None:
        close_contest(paths, now=MONDAY)
    else:
        _end(paths, answers)
    assert recommend(read_contests(paths)) == wanted and current_versions(paths) == (1, (1,), None)
    assert {todays_version(paths, MONDAY + dt.timedelta(days=day)) for day in range(4)} == {1}
    text = summary_text(weekly_summary(paths, now=MONDAY + dt.timedelta(days=7)))
    assert "판 추천: " in text and f"scores choose model:{wanted}`" in text
    assert "판 추천: " in summary_text(weekly_summary(paths, now=MONDAY + dt.timedelta(days=70)))  # 고를 때까지 주마다
    assert ("지금 판을 그대로 둠" in text) == (wanted == 1)
    assert ("무작위보다 못함(사람이 볼 것)" in text) == ("worse" in (answers or {}).values())
    with pytest.raises(AgentRefused, match="choose a version"):
        open_contest(paths, ["model:3"], now=MONDAY + dt.timedelta(weeks=20))
    for arm in ["model:3"] + ["model:2"] * (wanted == 1):
        with pytest.raises(AgentRefused, match="can be chosen"):
            choose_version(paths, arm, now=MONDAY)
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(paths.root)}
    assert scores.main(["choose", f"model:{wanted}"], environ=env) == 0
    assert scores.main(["choose", f"model:{wanted}"], environ=env) == 2
    assert current_versions(paths) == (wanted, (wanted,), None) and recommend(read_contests(paths)) is None
    assert {todays_version(paths, MONDAY + dt.timedelta(days=day)) for day in range(4)} == {wanted}
    assert "판 추천" not in summary_text(weekly_summary(paths, now=MONDAY + dt.timedelta(days=7)))


def test_the_current_version_can_always_be_kept_and_novelty_is_shown(two: Path, paths: AgentPaths) -> None:
    """새 판이 추천되어도 사람은 지금 판을 그대로 둘 수 있고, 그 뒤에 다음 겨룸을 연다. 추천을 알리는 글과 `show`에 겨룸
    동안의 두 판의 새로움이 있고, 새 판이 더 나쁘면 그렇다고 적는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:2"], now=OPENED)
    row = {"agent": "model", "week": "2027-W01", "status": "measured", "m": 1.0, "sharpe": 1.0, "passed": True,
           "base": "b", "kind": "near", "first_day": "2025-01-02", "last_day": "2026-12-24", "cpu_seconds": 1.0}
    lines = [{**row, "number": number, "arm": f"model:{version}", "experiment_id": f"{number:064d}", "attempt": number,
              "nearest": near, "nearest_passed": near, **extra}
             for number, (version, near, extra) in enumerate([
                 (1, 0.1, {}), (1, 0.9, {}), (2, 0.9, {}), (2, 0.9, {}),
                 (2, 0.1, {"week": "2027-W40"})], start=1)]  # 마지막 줄은 판정한 분기 끝 뒤의 것
    (paths.runs_dir("execute") / "scores.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    _end(paths, {"model:1": "not_passed", "model:2": "passed"})
    assert summarize(paths)["last"]["novelty"] == {"model:1": {"n": 2, "new": 1, "new_share": 0.5},
                                                   "model:2": {"n": 2, "new": 0, "new_share": 0.0}}
    text = summary_text(weekly_summary(paths, now=MONDAY + dt.timedelta(days=7)))
    assert "model:1 50%(1/2), model:2 0%(0/2). 새 판의 새로움이 더 나쁩니다" in text
    assert "choose model:2`" in text and "choose model:1`" in text
    choose_version(paths, "model:1", now=MONDAY)
    assert current_versions(paths) == (1, (1,), None)
    assert open_contest(paths, ["model:3"], now=MONDAY + dt.timedelta(weeks=14)) == 2


def test_a_judged_version_keeps_its_answer_in_the_next_contest(two: Path, paths: AgentPaths) -> None:
    """이미 판정한 지금 판은 새 겨룸에 들지 않고(K = 1) 굳힌 답을 쓴다: 지난 판이면 새 판이 지나도 그대로다. 진 판으로
    돌아가려면 새 겨룸을 열어야 한다. 새 판은 하나씩만 돌린다. 무작위 제안기가 바뀌면 앞의 답은 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    with pytest.raises(AgentRefused, match="only one new"):
        open_contest(paths, ["model:2", "model:3"], now=OPENED)
    open_contest(paths, ["model:2"], now=OPENED)
    _end(paths, {"model:1": "not_passed", "model:2": "passed"})
    choose_version(paths, "model:2", now=MONDAY)
    with pytest.raises(AgentRefused):
        choose_version(paths, "model:1", now=MONDAY)
    later = MONDAY + dt.timedelta(weeks=14)
    open_contest(paths, ["model:1"], now=later)
    contest = read_contests(paths)[-1]
    assert (contest["arms"], contest["versions"]) == (["model:1"], [2, 1])
    _end(paths, {"model:1": "passed"})
    assert recommend(read_contests(paths)) == 2  # 지금 판이 앞 겨룸에서 지났다
    choose_version(paths, "model:2", now=later)
    contests = [{**item, "control": "random:1"} for item in read_contests(paths)[:1]]
    assert scores._frozen_answer(contests, 2, scores.CONTROL_ARM) is None


def test_a_broken_record_or_prompt_rests_only_the_model_agent(two: Path, paths: AgentPaths) -> None:
    """겨룸이나 고른 기록이 깨지거나, 판의 글이 지문과 다르면 다른 판으로 바꾸지 않고 `version_broken`으로 쉰다. 무작위
    제안기는 돈다. 고른 기록이 답보다 먼저 깨져도 앞의 판으로 되돌아가지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:2"], now=OPENED)
    _end(paths, {"model:1": "not_passed", "model:2": "passed"})
    choose_version(paths, "model:2", now=MONDAY)
    folder = paths.runs_dir("execute") / "contests"
    prompt, chosen, opened = two / "2.toml", folder / "000001-chosen.json", folder / "000001.json"
    answer = folder / "000001-check-1.json"
    for file, text in ((prompt, prompt.read_text().replace("가가", "가나")), (chosen, "{"), (chosen, "{}"),
                       (chosen, '{"version": 3}'), (opened, "[]"), (opened, "{"),
                       (answer, "{"), (answer, "{}")):
        kept = file.read_text()
        file.write_text(text)
        found = _round(paths, MONDAY)
        assert found["skipped"] == "version_broken" and isinstance(found["random"], dict), text
        file.write_text(kept)
    assert not paths.runs_dir("model").joinpath("000001").exists()
    assert len((paths.runs_dir("model") / SKIPPED_FILE).read_text().splitlines()) == 8
    assert "프롬프트의 판을 읽지 못함 8번" in summary_text(weekly_summary(paths, now=MONDAY + dt.timedelta(days=7)))
    assert _round(paths, MONDAY)["prompt_version"] == 2


@pytest.mark.parametrize("missing", ["1.toml", "2.toml"])
def test_a_missing_prompt_never_lets_another_version_run(two: Path, paths: AgentPaths, monkeypatch: pytest.MonkeyPatch,
                                                         missing: str) -> None:
    """고른 판이나 열린 겨룸의 판의 파일이 없으면 남은 판이 하나여도 쉰다. 지금 판의 파일이 없으면 겨룸을 열 수 없고, 추천된
    새 판의 파일이 없으면 고를 수 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    def left() -> None:  # 새로 뜬 프로세스가 보는 판
        monkeypatch.setattr(scores, "MODEL_ARMS", tuple(f"model:{version}" for version in prompts.known_versions()))

    (two / "3.toml").unlink()
    open_contest(paths, ["model:2"], now=OPENED)
    kept = (two / missing).read_bytes()
    (two / missing).unlink()
    left()
    assert len(scores.MODEL_ARMS) == 1
    for day in range(4):
        assert _round(paths, MONDAY + dt.timedelta(days=day))["skipped"] == "version_broken"
    _end(paths, {"model:1": "not_passed", "model:2": "passed"})
    if missing == "2.toml":
        with pytest.raises(AgentRefused):
            choose_version(paths, "model:2", now=MONDAY)
    (two / missing).write_bytes(kept)
    left()
    choose_version(paths, "model:2", now=MONDAY)
    assert _round(paths, MONDAY)["prompt_version"] == 2
    (two / "2.toml").unlink()
    left()
    assert _round(paths, MONDAY)["skipped"] == "version_broken"
    with pytest.raises(AgentRefused, match="cannot be read"):
        open_contest(paths, ["model:1"], now=MONDAY + dt.timedelta(weeks=14))


@pytest.mark.parametrize("state", ["never", "open", "ended", "chosen"])
def test_every_version_can_be_renumbered(two: Path, paths: AgentPaths, monkeypatch: pytest.MonkeyPatch,
                                         state: str) -> None:
    """함께 쓰는 글을 바꿔 모든 판의 번호를 다시 매기는 2.3의 차례를 그대로 따른다: 새 번호의 파일과 지문, 옛 판에서 새 판으로
    잇는 줄을 더하고 옛 파일을 지운다. 지금 판을 이은 판이 돌고 다음 겨룸을 연다. 옛 답은 새 판의 답이 아니다. 열린 겨룸은
    닫아야 풀린다. 잇는 줄이 없으면 쉰다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    (two / "3.toml").unlink()
    if state != "never":
        open_contest(paths, ["model:2"], now=OPENED)
    if state in ("ended", "chosen"):
        _end(paths, {"model:1": "passed", "model:2": "passed"})
    if state == "chosen":
        choose_version(paths, "model:1", now=MONDAY)
    pins, texts = dict(prompts.PROMPT_PINS), {1: load_prompt(1).text, 2: load_prompt(2).text}
    monkeypatch.setattr(prompts, "REPAIR_HEAD", "바뀐 함께 쓰는 글")
    for old, new in ((1, 4), (2, 5)):
        file = (two / f"{old}.toml").read_text().replace(f"version = {old}", f"version = {new}")
        (two / f"{new}.toml").write_text(file)
        (two / f"{old}.toml").unlink()
        pins[new] = hashlib.sha256("\n".join([texts[old], prompts.REPAIR_HEAD, *PROBLEM_TEXTS.values()]).encode()).hexdigest()
    monkeypatch.setattr(prompts, "PROMPT_PINS", pins)
    monkeypatch.setattr(scores, "MODEL_ARMS", ("model:4", "model:5"))
    assert _round(paths, MONDAY)["skipped"] == "version_broken"  # 잇는 줄을 빠뜨림
    monkeypatch.setattr(prompts, "PROMPT_SUCCESSORS", {1: 4, 2: 5})
    assert prompts.known_versions() == (4, 5)
    if state == "open":
        assert _round(paths, MONDAY)["skipped"] == "version_broken"
        close_contest(paths, now=MONDAY)
    assert _round(paths, MONDAY)["prompt_version"] == 4
    if state in ("open", "ended"):
        with pytest.raises(AgentRefused, match="can be chosen"):
            choose_version(paths, "model:5", now=MONDAY)
        choose_version(paths, "model:4", now=MONDAY)
    assert current_versions(paths) == (4, (4,), None)
    later = MONDAY + dt.timedelta(weeks=30)
    open_contest(paths, ["model:5"], now=later)
    contest = read_contests(paths)[-1]
    assert (contest["arms"], contest["versions"]) == (["model:4", "model:5"], [4, 5])
    assert _round(paths, later + dt.timedelta(days=7))["prompt_version"] in (4, 5)


def test_a_replaced_version_is_not_run_even_if_its_file_was_left(two: Path, paths: AgentPaths,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """다른 판이 자리를 이은 판은 파일이 남아 있어도 돌릴 수 있는 판이 아니다. 판 하나의 겨룸도 열려 있으면 닫을 때까지 쉰다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:1"], now=OPENED)
    monkeypatch.setattr(prompts, "PROMPT_SUCCESSORS", {1: 3})
    assert prompts.known_versions() == (2, 3)
    assert _round(paths, MONDAY)["skipped"] == "version_broken"
    close_contest(paths, now=MONDAY)
    assert _round(paths, MONDAY)["prompt_version"] == 3
    monkeypatch.setattr(prompts, "PROMPT_SUCCESSORS", {1: 3, 3: 1})
    assert _round(paths, MONDAY)["skipped"] == "version_broken"


@pytest.mark.parametrize("answers", [{"model:1": "passed", "model:2": "passed"}, {"model:1": "not_passed",
                                                                                "model:2": "passed"}])
def test_a_new_random_version_does_not_turn_the_recommendation(two: Path, paths: AgentPaths, answers: dict,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """판정한 뒤 무작위 제안기의 판이 바뀌어도 같은 겨룸의 두 답을 함께 써 추천이 같다. 다음 겨룸에서는 지금 판을 새 무작위
    제안기와 다시 견준다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:2"], now=OPENED)
    _end(paths, answers)
    before = recommend(read_contests(paths))
    monkeypatch.setattr(scores, "CONTROL_ARM", "random:99")
    assert recommend(read_contests(paths)) == before == (1 if answers["model:1"] == "passed" else 2)
    choose_version(paths, "model:1", now=MONDAY)
    open_contest(paths, ["model:3"], now=MONDAY + dt.timedelta(weeks=14), control="random:99")
    assert read_contests(paths)[-1]["arms"] == ["model:1", "model:3"]


@pytest.mark.parametrize(("kind", "uses"), [("network", False), ("server", False), ("auth", False), ("rate_limit", False),
                                           ("bad_request", True),
                                           ("malformed", True), ("blocked", True), ("truncated", True), ("empty", True)])
def test_a_failed_connection_gives_the_turn_back(two: Path, paths: AgentPaths, kind: str, uses: bool) -> None:
    """LLM이 답하지 못한 날은 차례를 돌려주고, 답을 받은 뒤의 실패는 차례를 쓴다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    class Failing(_LLM):
        def _complete(self, messages, max_output_tokens, options):
            raise LLMError("x", kind=LLMFailure(kind))

    open_contest(paths, ["model:2"], now=OPENED)
    ran = [_round(paths, MONDAY)["prompt_version"]]
    ran.append(_round(paths, MONDAY + dt.timedelta(days=1), Failing())["prompt_version"])
    ran.append(_round(paths, MONDAY + dt.timedelta(days=2))["prompt_version"])
    assert ran[1] != ran[0] and (ran[2] == ran[0]) == uses


def test_days_that_could_not_ask_are_not_given_up(two: Path, paths: AgentPaths) -> None:
    """돈의 한도로 묻지 못한 날은 이어서 몇 번이든 답을 받지 못한 날로 세지 않아 차례가 그대로다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    class Failing(_LLM):
        def _complete(self, messages, max_output_tokens, options):
            raise LLMError("x", kind=LLMFailure.BUDGET)

    open_contest(paths, ["model:2"], now=OPENED)
    first = _round(paths, MONDAY)["prompt_version"]
    ran = [_round(paths, MONDAY + dt.timedelta(days=number), Failing())["prompt_version"] for number in range(1, 4)]
    assert ran == [3 - first] * 3 and scores.todays_version(paths, MONDAY + dt.timedelta(days=4)) == 3 - first
    assert prompts.asked_days(paths, (1, 2), MONDAY.date()) == ([(MONDAY.date(), first)], False)


@pytest.mark.parametrize("start", range(5))
def test_a_version_that_never_gets_an_answer_does_not_starve_the_other(two: Path, paths: AgentPaths, start: int) -> None:
    """한 판만 늘 답을 받지 못하면 이어서 두 번까지만 맡고 다음 날은 다른 판이다. 주가 바뀌어도, 사이에 돈의 한도로 묻지 못한
    날이 있어도 같다. 같은 날 다시 돌면 같은 판이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    class Failing(_LLM):
        def _complete(self, messages, max_output_tokens, options):
            raise LLMError("x", kind=LLMFailure.SERVER)

    open_contest(paths, ["model:2"], now=OPENED)
    days = [day for day in (MONDAY + dt.timedelta(days=start + number) for number in range(28)) if day.weekday() < 5]
    ran: list[int] = []
    for number, day in enumerate(days):
        version = scores.todays_version(paths, day)
        if number == 4:
            assert _round(paths, day, spend=10_000)["prompt_version"] == version
            continue
        assert _round(paths, day, Failing() if version == 2 else None)["prompt_version"] == version
        assert scores.todays_version(paths, day) == version
        ran.append(version)
    text = "".join(map(str, ran))
    assert "222" not in text and "11" not in text and text.count("1") >= len(ran) // 3, text


@pytest.mark.parametrize("ending", ["bad_answer", "network", "limit", "no_answer"])
def test_a_run_that_ended_normally_has_a_whole_cost_record(paths: AgentPaths, ending: str) -> None:
    """실행기가 스스로 끝낸 실행의 기록은 어떻게 끝났어도 `ok`다: 답의 모양이 틀림, 다시 묻기가 연결에서 실패함, 다시 묻기가
    한도에 걸려 실행이 끝남, 답을 하나도 받지 못함.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    class Ending(_LLM):
        def _complete(self, messages, max_output_tokens, options):
            found = super()._complete(messages, max_output_tokens, options)
            if ending == "bad_answer":
                return replace(found, text="not json")
            if ending == "no_answer" or (ending == "network" and len(self.sent) > 1):
                raise LLMError("down", kind=LLMFailure.NETWORK)
            if ending == "limit" and len(self.sent) > 1:
                raise LLMError("cap", kind=LLMFailure.BUDGET, limit=LLMLimit.MONEY)
            return found

    llm = Ending()
    _round(paths, MONDAY, llm)
    assert llm.sent
    result = json.loads((paths.runs_dir("model") / "000001" / "result.json").read_text())
    row = version_cost_rows(paths)[0]
    answers = sum(result["calls"].values())
    assert (row["state"], row["spent_krw"]) == ("ok", 7.0 * answers)
    assert (answers, row["checked"]) == {"bad_answer": (2, 2), "network": (1, 2), "limit": (1, 2), "no_answer": (0, 0)}[ending]


def test_costs_and_dropped_proposals_are_split_by_version(two: Path, paths: AgentPaths) -> None:
    """쓴 돈과 버린 비율을 판마다 나눈다. 다시 물은 것도 든다. 보내는 자료는 두 판이 같고 판정과 고르기의 앞뒤에도 같으며, 판의 번호와 바꾼 까닭, 겨룸과 성적은
    보내는 글에 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    open_contest(paths, ["model:2"], now=OPENED)
    llms = []
    for day in range(3):
        llms.append(_LLM())
        _round(paths, MONDAY + dt.timedelta(days=day), llms[-1])
    costs = version_costs(paths)
    assert sorted(item["spent_krw"] for item in costs.values()) == [14.0, 28.0]  # 한 번에 두 번 물음(다시 묻기)
    assert sorted((item["checked"], item["dropped"]) for item in costs.values()) == [(4, 4), (8, 8)]
    shown = summarize(paths)["arms"]
    assert {arm: item["drop_rate"] for arm, item in shown.items()} == {"model:1": 1.0, "model:2": 1.0}
    summary = weekly_summary(paths, now=MONDAY + dt.timedelta(days=7))
    assert "버린 제안 4/4개(100%), 쓴 돈 14원" in summary_text({**summary, "runs": {**summary["runs"], "experiments": 1}})
    _end(paths, {"model:1": "worse", "model:2": "passed"}, moment=MONDAY + dt.timedelta(days=2))
    for day in (3, 4):  # 판정 뒤, 사람이 고른 뒤
        llms.append(_LLM())
        _round(paths, MONDAY + dt.timedelta(days=day), llms[-1])
        if day == 3:
            choose_version(paths, "model:2", now=MONDAY + dt.timedelta(days=day))
    systems = {llm.sent[0][0] for llm in llms}
    assert systems == {load_prompt(1).text, load_prompt(2).text}
    data = {line for llm in llms for line in llm.sent[0][1].splitlines() if line.startswith("{")}
    assert len(data) == 1
    for word in ("SECRETREASON", "model:1", "model:2", "contest", "version", "passed", "worse", "2027-W01", "random"):
        assert word not in json.dumps([llm.sent for llm in llms]), word
    assert {row["arm"]: row["state"] for row in version_cost_rows(paths)} == {
        "model:1": "ok", "model:2": "ok", "model:3": "none"}
    (paths.runs_dir("model") / "000001" / "calls.jsonl").write_text("{\n{}\n")
    assert len(version_costs(paths)) == 1  # 읽지 못한 실행이 든 판은 모자란 합을 보이지 않는다
