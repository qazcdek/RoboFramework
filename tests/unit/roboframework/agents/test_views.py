"""4·5단계의 시험: arXiv 받기와 이어 받기(가짜 받기), 수집 한 번, 카드의 일지와 보기, 손대기, 명령줄.

@doc: knowledge/semantic/design/EngineAgents.md#156-시험
"""

import datetime as dt
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, CardStatus, CardStore, prepare_folders
from roboframework.agents.actions import decide, resume, stop
from roboframework.agents.cli import EXIT_NOT_FOUND, EXIT_OK, EXIT_REFUSED, main
from roboframework.agents.collect_run import collect_once
from roboframework.agents.errors import AgentFileError
from roboframework.agents.fetch import (
    EMPTY_RESUMES_TO_STOP,
    fetch_arxiv,
    paper_file,
    raw_dir,
    read_state,
    state_file,
    stored_items,
)
from roboframework.agents.journal import agent_status, card_journal, card_raw, list_cards, list_runs, show_run
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, Usage
from roboframework.llm.settings import LLMTier
from roboframework.marketdata.source import FailureKind
from roboframework.papers import ArxivError, Paper, PaperBatch

NOW = dt.datetime(2027, 1, 6, 19, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
UTC = dt.UTC


def _paper(number: int, version: int = 1, day: int = 1) -> Paper:
    return Paper(arxiv_id=f"2701.{number:05d}", version=version, title=f"지어낸 논문 {number}",
                 summary="하루 크게 오른 종목은 다음 달 덜 오른다는 지어낸 요약이다.",
                 published=dt.datetime(2027, 1, day, tzinfo=UTC), updated=dt.datetime(2027, 1, day, tzinfo=UTC),
                 removed_characters=0)


def _batch(category, papers, *, complete=True, since=None, next_start=None, next_since=None) -> PaperBatch:
    return PaperBatch(category=category, since=since, papers=tuple(papers), total=len(papers), complete=complete,
                      next_start=next_start, newest_updated=max((p.updated for p in papers), default=None),
                      next_since=next_since, removed_characters=0)


class FakePapers:
    """분류마다 정해 둔 묶음(또는 실패)을 차례로 돌려주고 받은 인자를 남기는 가짜 받기.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """

    def __init__(self, script: dict[str, list]) -> None:
        self.script = {key: list(value) for key, value in script.items()}
        self.asked: list[tuple[str, object, object]] = []

    def fetch(self, category, *, since=None, resume=None):
        self.asked.append((str(category), since, None if resume is None else resume.next_start))
        steps = self.script.get(str(category)) or []
        step = steps.pop(0) if steps else _batch(category, [], since=since, next_since=since)
        if isinstance(step, Exception):
            raise step
        return step(category, since, resume) if callable(step) else step


class FakeLLM(LLMClient):
    """늘 카드 하나를 답하는 가짜 LLM(비용 1원).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """

    model = "fake-free"

    @property
    def tier(self) -> LLMTier:
        return LLMTier.FREE

    def _complete(self, messages, max_output_tokens, options):
        card = {"title": "하루 크게 뛴 종목", "idea": "한 달에 하루 크게 뛴 종목은 그 뒤 덜 오른다는 생각.",
                "category": "rank", "data_needed": ["daily_bars"], "formula": "-ts_max(returns, 20)",
                "not_formula_reason": "", "horizon_days": 20, "direction": "higher_better",
                "evidence": "other_market_tested", "intraday_order": False}
        return Completion(text=json.dumps({"cards": [card]}, ensure_ascii=False),
                          usage=Usage(input_tokens=10, output_tokens=5), model=self.model,
                          cost_krw=Decimal("1"), total_cost_krw=Decimal("1"))


class ZeroSpend:
    """시험에 쓰는 것.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def _tree(root: Path) -> dict[str, tuple[int, str]]:
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            found[str(path.relative_to(root))] = (path.stat().st_mtime_ns,
                                                  hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            found[str(path.relative_to(root))] = (0, "dir")
    return found


# ---- 4단계: 받기


def test_fetch_stores_papers_and_the_next_since(paths: AgentPaths) -> None:
    """받은 논문은 없을 때만 남기고(같은 ID와 판은 다시 쓰지 않음), 다 받은 분류는 묶음의 next_since를 다음
    기준으로 적는다. 다음 실행은 그 기준으로 부른다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    since = dt.datetime(2026, 12, 20, tzinfo=UTC)
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1), _paper(2)], next_since=since)],
                         "q-fin.PM": [_batch("q-fin.PM", [_paper(1)], next_since=since)]})
    result = fetch_arxiv(papers, paths, now=lambda: NOW)
    assert (result.stored, result.known) == (2, 1) and result.stopped is None
    assert dict(result.categories) == {"q-fin.TR": "complete", "q-fin.PM": "complete", "q-fin.ST": "complete"}
    assert sorted(path.name for path in raw_dir(paths).iterdir()) == ["2701.00001v1.json", "2701.00002v1.json"]
    assert read_state(paths)["q-fin.TR"] == {"since": since, "resume": None}
    again = FakePapers({})
    fetch_arxiv(again, paths, now=lambda: NOW)
    assert again.asked[0] == ("q-fin.TR", since, None)
    items = stored_items(paths)
    assert [item.source_id for item in items] == ["2701.00001", "2701.00002"]
    assert items[0].url == "https://arxiv.org/abs/2701.00001v1" and items[0].kind == "arxiv"
    record = json.loads(paper_file(paths, "2701.00001", 1).read_text())
    assert record["summary"].startswith("하루") and len(record["text_sha256"]) == 64


def test_fetch_resumes_and_stops_when_stalled(paths: AgentPaths) -> None:
    """다 받지 못한 묶음은 그 자리부터 이어 받고(죽어도 상태 파일에 남음), 같은 next_start에서 새 논문 없이 두 번
    돌아오면 그 실행의 받기를 그친다. 남긴 자리는 다음 실행이 다시 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    first = _batch("q-fin.TR", [_paper(1)], complete=False, next_start=100)
    stuck = _batch("q-fin.TR", [], complete=False, next_start=100)
    papers = FakePapers({"q-fin.TR": [first, stuck, stuck, stuck]})
    result = fetch_arxiv(papers, paths, now=lambda: NOW)
    assert result.stopped == "stalled" and result.categories["q-fin.TR"] == "stalled"
    assert result.categories["q-fin.PM"] == "stalled"  # 그친 실행은 다른 분류를 부르지 않는다
    assert [asked[2] for asked in papers.asked] == [None, 100, 100]
    assert EMPTY_RESUMES_TO_STOP == 2
    assert read_state(paths)["q-fin.TR"]["resume"]["next_start"] == 100
    later = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(2)], next_since=NOW)]})
    fetch_arxiv(later, paths, now=lambda: NOW)
    assert later.asked[0][2] == 100 and read_state(paths)["q-fin.TR"]["resume"] is None


def test_fetch_failures_keep_the_state(paths: AgentPaths) -> None:
    """받기가 실패하면 그 분류의 기준을 그대로 두고 다음 분류로 간다. 실행의 요청 한도면 그친다. 깨진 상태
    파일이면 받지 않는다. 프로그램의 잘못은 그대로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    busy = ArxivError("busy", kind=FailureKind.TRANSIENT)
    limit = ArxivError("limit", kind=FailureKind.DAILY_LIMIT)
    result = fetch_arxiv(FakePapers({"q-fin.TR": [busy], "q-fin.PM": [limit]}), paths, now=lambda: NOW)
    assert dict(result.categories) == {"q-fin.TR": "error:TRANSIENT", "q-fin.PM": "error:DAILY_LIMIT",
                                       "q-fin.ST": "request_limit"}
    assert not state_file(paths).exists()
    with pytest.raises(ZeroDivisionError):
        fetch_arxiv(FakePapers({"q-fin.TR": [ZeroDivisionError()]}), paths, now=lambda: NOW)
    state_file(paths).write_text("{")
    with pytest.raises(AgentFileError):
        fetch_arxiv(FakePapers({}), paths, now=lambda: NOW)


def test_collect_once_reads_alpha_list_and_papers(paths: AgentPaths) -> None:
    """수집 한 번은 받은 뒤 목록의 절과 남긴 논문을 읽는다. STOP이면 받지 않는다. 이미 읽은 논문은 다시 읽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1)], next_since=NOW)]})
    settings = AgentSettings(sources=("arxiv",))
    outcome = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=papers, now=lambda: NOW)
    assert outcome.fetched is not None and outcome.fetched.stored == 1
    assert dict(outcome.run.counts) == {"done": 1}
    (card,) = CardStore(paths).scan().cards
    assert card.record["source"]["kind"] == "arxiv" and card.record["direction"] == "lower_better"
    again = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=FakePapers({}), now=lambda: NOW)
    assert dict(again.run.counts) == {}
    stop(paths)
    stopped = FakePapers({})
    halted = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=stopped, now=lambda: NOW)
    assert halted.fetched is None and stopped.asked == []


# ---- 5단계: 보기와 손대기


def _collected(paths: AgentPaths) -> str:
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1)], next_since=NOW)]})
    collect_once(FakeLLM(), ZeroSpend(), paths, AgentSettings(sources=("arxiv",)), papers=papers, now=lambda: NOW)
    return CardStore(paths).scan().cards[0].card_id


def test_journal_shows_source_formula_history_and_cost(paths: AgentPaths) -> None:
    """일지에는 출처, 식, 상태의 흐름과 까닭, 결정과 그 이력, 제안, 만든 실행과 쓴 원화가 있고, 원문은 남긴
    논문 파일에서 읽는다. 없는 카드는 None, 깨진 카드는 AgentFileError, 틀린 ID는 ValueError다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    card_id = _collected(paths)
    journal = card_journal(paths, card_id)
    assert journal["source"]["id"] == "2701.00001" and journal["calculation"]["sign"] == -1
    assert journal["history"][0]["status"] == "ready" and journal["decision"] is None
    assert journal["runs"][0]["cost_krw"] == "1" and journal["cost"] == {"cost_krw": "1", "shared": False}
    assert journal["raw"]["file"] == "collect/raw/arxiv/2701.00001v1.json"
    assert card_raw(paths, card_id)["text"].startswith("지어낸 논문 1")
    decide(paths, card_id, "hold", at=NOW, by="cli", note="더 보자")
    decide(paths, card_id, "reject", at=NOW, by="api")
    journal = card_journal(paths, card_id)
    assert journal["status"] == "rejected_by_human" and journal["stored_status"] == "ready"
    assert [entry["choice"] for entry in journal["decision_log"]] == ["hold", "reject"]
    assert card_journal(paths, "c-" + "0" * 16) is None
    with pytest.raises(ValueError):
        card_journal(paths, "../x")
    (paths.cards_dir / f"{'c-' + '1' * 16}.json").write_text("{")
    with pytest.raises(AgentFileError):
        card_journal(paths, "c-" + "1" * 16)
    listing = list_cards(paths)
    assert listing["count"] == 1 and listing["broken"] == [f"{'c-' + '1' * 16}.json"]
    assert list_cards(paths, status="rejected_by_human")["count"] == 1
    assert list_cards(paths, status="ready")["count"] == 0
    assert list_cards(paths, since=NOW + dt.timedelta(days=1))["count"] == 0
    with pytest.raises(ValueError):
        list_cards(paths, status="nonsense")


def test_views_change_nothing(paths: AgentPaths) -> None:
    """보기(목록, 일지, 원문, 실행, 상태)는 파일도 폴더도 바꾸지 않는다. 빈 폴더에서도 만들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    card_id = _collected(paths)
    before = _tree(paths.root)
    list_cards(paths)
    card_journal(paths, card_id)
    card_raw(paths, card_id)
    list_runs(paths, "collect")
    show_run(paths, "collect", 1)
    status = agent_status(paths, AgentSettings(), now=NOW)
    assert _tree(paths.root) == before
    assert status["cards"]["waiting"] == 1 and status["last_runs"]["collect"]["reason"] == "idle"
    assert show_run(paths, "collect", 99) is None
    empty = AgentPaths(paths.root.parent / "empty")
    assert list_cards(empty)["count"] == 0 and list_runs(empty, "collect")["count"] == 0
    agent_status(empty, AgentSettings(), now=NOW)
    assert not empty.root.exists()


def test_actions_write_only_decisions_and_stop(paths: AgentPaths) -> None:
    """손대기는 결정 파일과 그 이력, STOP만 쓰고 카드 파일은 그대로다. 없는 카드는 LookupError, 틀린 값은 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    card_id = _collected(paths)
    card_bytes = (paths.cards_dir / f"{card_id}.json").read_bytes()
    before = set(_tree(paths.root))
    decide(paths, card_id, "approve", at=NOW, by="telegram")
    stop(paths)
    after = set(_tree(paths.root))
    assert after - before == {f"decisions/{card_id}.json", f"decisions/{card_id}.log.jsonl", "STOP",
                              "locks/cards.lock"} - before
    assert (paths.cards_dir / f"{card_id}.json").read_bytes() == card_bytes
    assert CardStore(paths).scan().status_of(CardStore(paths).read(card_id)) is CardStatus.APPROVED
    resume(paths)
    assert not paths.stop_file.exists()
    with pytest.raises(LookupError):
        decide(paths, "c-" + "2" * 16, "reject", at=NOW, by="cli")
    for card, choice, by in ((card_id, "delete", "cli"), (card_id, "reject", "bot"), ("x", "reject", "cli")):
        with pytest.raises(ValueError):
            decide(paths, card, choice, at=NOW, by=by)


def test_cli_cards_runs_and_status(paths: AgentPaths, tmp_path: Path, capsys) -> None:
    """명령줄의 cards list·show·raw·approve·hold·reject, runs list·show, status. 없는 카드는 3, 틀린 ID는 2.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    card_id = _collected(paths)
    environ = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_AGENTS_DIR": str(paths.root)}

    def run(*argv: str) -> tuple[int, str]:
        code = main(list(argv), environ=environ)
        return code, capsys.readouterr().out

    code, out = run("cards", "list")
    assert code == EXIT_OK and json.loads(out)["cards"][0]["card_id"] == card_id
    code, out = run("cards", "show", card_id)
    assert code == EXIT_OK and json.loads(out)["card_id"] == card_id
    code, out = run("cards", "raw", card_id)
    assert json.loads(out)["text"].startswith("지어낸")
    code, out = run("cards", "reject", card_id, "--note", "아니다")
    assert code == EXIT_OK and json.loads(out)["choice"] == "reject"
    assert json.loads(run("cards", "list", "--status", "rejected_by_human")[1])["count"] == 1
    assert json.loads(run("runs", "list", "collect")[1])["count"] == 1
    assert json.loads(run("runs", "show", "collect", "1")[1])["items"][0]["status"] == "done"
    assert json.loads(run("status")[1])["stopped"] is False
    assert run("cards", "show", "c-" + "3" * 16)[0] == EXIT_NOT_FOUND
    assert run("runs", "show", "collect", "9")[0] == EXIT_NOT_FOUND
    assert run("cards", "show", "nope")[0] == EXIT_REFUSED
    assert run("stop")[0] == EXIT_OK and paths.stop_file.exists()
    assert os.stat(paths.stop_file).st_mode & 0o777 == 0o600
