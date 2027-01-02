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

from roboframework.agents import (
    AgentPaths,
    AgentSettings,
    CardStatus,
    CardStore,
    prepare_folders,
)
from roboframework.agents.actions import decide, resume, stop
from roboframework.agents.cli import EXIT_NOT_FOUND, EXIT_OK, EXIT_REFUSED, main
from roboframework.agents.collect_run import collect_once
from roboframework.agents.errors import AgentFileError
from roboframework.agents.fetch import (
    CATEGORY_PAUSE_SECONDS,
    EMPTY_RESUMES_TO_STOP,
    RESTARTS_TO_SKIP,
    SKIP_PAPERS,
    STALLS_TO_RESTART,
    fetch_arxiv,
    is_relevant,
    paper_file,
    raw_dir,
    read_start,
    read_state,
    reading_order,
    state_file,
    stored_items,
)
from roboframework.agents.journal import (
    agent_spent,
    agent_status,
    card_journal,
    card_raw,
    list_cards,
    list_runs,
    show_run,
)
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, Usage
from roboframework.llm.settings import LLMTier
from roboframework.marketdata.source import FailureKind
from roboframework.papers import ArxivError, Paper, PaperBatch

NOW = dt.datetime(2027, 1, 6, 19, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
UTC = dt.UTC


def _NO_SLEEP(seconds: float) -> None:
    return None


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
    result = fetch_arxiv(papers, paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert (result.stored, result.known) == (2, 1) and result.stopped is None
    assert dict(result.categories) == {"q-fin.TR": "complete", "q-fin.PM": "complete", "q-fin.ST": "complete"}
    assert sorted(path.name for path in raw_dir(paths).iterdir()) == ["2701.00001v1.json", "2701.00002v1.json"]
    assert read_state(paths)["q-fin.TR"] == {"since": since, "resume": None, "stalls": 0, "restarts": 0,
                                             "repeat_at": None, "repeats": 0, "skipped": []}
    again = FakePapers({})
    fetch_arxiv(again, paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert again.asked[0] == ("q-fin.TR", since, None)
    items = stored_items(paths)
    assert [item.source_id for item in items] == ["2701.00001", "2701.00002"]
    assert items[0].url == "https://arxiv.org/abs/2701.00001v1" and items[0].kind == "arxiv"
    record = json.loads(paper_file(paths, "2701.00001", 1).read_text())
    assert record["summary"].startswith("하루") and len(record["text_sha256"]) == 64


def test_fetch_resumes_and_stops_when_stalled(paths: AgentPaths) -> None:
    """다 받지 못한 묶음은 그 자리부터 이어 받고(죽어도 상태 파일에 남음), 같은 next_start에서 새 논문 없이 두 번
    돌아오면 그 분류를 그치고 남은 분류는 받는다. 남긴 자리는 다음 실행이 다시 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    first = _batch("q-fin.TR", [_paper(1)], complete=False, next_start=100)
    stuck = _batch("q-fin.TR", [], complete=False, next_start=100)
    papers = FakePapers({"q-fin.TR": [first, stuck, stuck, stuck]})
    result = fetch_arxiv(papers, paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert result.stopped is None and result.categories["q-fin.TR"] == "stalled"
    assert result.categories["q-fin.PM"] == "complete"  # 한 분류가 그쳐도 남은 분류는 받는다
    assert read_state(paths)["q-fin.TR"]["stalls"] == 1
    assert [asked[2] for asked in papers.asked if asked[0] == "q-fin.TR"] == [None, 100, 100]
    assert EMPTY_RESUMES_TO_STOP == 2
    assert read_state(paths)["q-fin.TR"]["resume"]["next_start"] == 100
    later = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(2)], next_since=NOW)]})
    fetch_arxiv(later, paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert later.asked[0][2] == 100 and read_state(paths)["q-fin.TR"]["resume"] is None


def test_fetch_failures_keep_the_state(paths: AgentPaths) -> None:
    """받기가 실패하면 그 분류의 기준을 그대로 두고 다음 분류로 간다. 실행의 요청 한도면 그친다. 깨진 상태
    파일이면 받지 않는다. 프로그램의 잘못은 그대로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    busy = ArxivError("busy", kind=FailureKind.TRANSIENT)
    limit = ArxivError("limit", kind=FailureKind.DAILY_LIMIT)
    result = fetch_arxiv(FakePapers({"q-fin.TR": [busy], "q-fin.PM": [limit]}), paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert dict(result.categories) == {"q-fin.TR": "error:TRANSIENT", "q-fin.PM": "error:DAILY_LIMIT",
                                       "q-fin.ST": "request_limit"}
    assert all(entry["since"] is None and entry["resume"] is None for entry in read_state(paths).values())
    assert read_start(paths) == "q-fin.PM"  # 다음 실행은 막힌 분류부터 받는다
    with pytest.raises(ZeroDivisionError):
        fetch_arxiv(FakePapers({"q-fin.TR": [ZeroDivisionError()]}), paths, now=lambda: NOW, sleep=_NO_SLEEP)
    state_file(paths).write_text("{")
    with pytest.raises(AgentFileError):
        fetch_arxiv(FakePapers({}), paths, now=lambda: NOW, sleep=_NO_SLEEP)


def test_fetch_rate_limit_halts_and_the_next_run_starts_there(paths: AgentPaths) -> None:
    """arXiv가 막으면(`RATE_LIMIT`) 같은 실행에서 거듭 두드리지 않고 받기를 그치며, 다음 실행은 막힌 분류부터
    받는다. 분류 사이에는 정한 초를 쉰다. 막힌 분류를 받고 나면 차례는 처음으로 돌아간다(평가 다섯째 판 (1)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    slept: list[float] = []
    since = dt.datetime(2026, 12, 20, tzinfo=UTC)
    blocked = ArxivError("slow down", kind=FailureKind.RATE_LIMIT)
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1)], next_since=since)], "q-fin.PM": [blocked]})
    result = fetch_arxiv(papers, paths, now=lambda: NOW, sleep=slept.append)
    assert result.stopped == "rate_limit" and result.categories["q-fin.ST"] == "rate_limit"
    assert [asked[0] for asked in papers.asked] == ["q-fin.TR", "q-fin.PM"]  # PM을 거듭 부르지 않고 ST도 부르지 않음
    assert slept == [CATEGORY_PAUSE_SECONDS] and CATEGORY_PAUSE_SECONDS >= 30
    assert read_start(paths) == "q-fin.PM"
    later = FakePapers({})
    fetch_arxiv(later, paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert [asked[0] for asked in later.asked] == ["q-fin.PM", "q-fin.ST", "q-fin.TR"]
    assert read_start(paths) is None
    assert agent_status(paths, AgentSettings(), now=NOW)["arxiv"]["start_with"] is None


def test_fetch_restarts_a_category_that_keeps_stalling(paths: AgentPaths) -> None:
    """한 분류가 여러 실행에 걸쳐 STALLS_TO_RESTART번 이어 그치면 이어 받을 자리를 버리고 그 묶음의 since부터 다시
    받는다. 상태 보기에 그친 수와 버린 수가 보인다(평가 다섯째 판 (2)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    since = dt.datetime(2026, 12, 1, tzinfo=UTC)
    stuck = _batch("q-fin.TR", [], complete=False, since=since, next_start=100)
    first = _batch("q-fin.TR", [_paper(1)], complete=False, since=since, next_start=100)
    fetch_arxiv(FakePapers({"q-fin.TR": [first, stuck, stuck]}), paths, now=lambda: NOW, sleep=_NO_SLEEP,
                categories=("q-fin.TR",))
    ends = []
    for _ in range(STALLS_TO_RESTART - 1):
        ends.append(fetch_arxiv(FakePapers({"q-fin.TR": [stuck, stuck]}), paths, now=lambda: NOW,
                                sleep=_NO_SLEEP, categories=("q-fin.TR",)).categories["q-fin.TR"])
    assert ends == ["stalled"] * (STALLS_TO_RESTART - 2) + ["restarted"]
    entry = read_state(paths)["q-fin.TR"]
    assert entry["resume"] is None and entry["since"] == since and entry["restarts"] == 1 and entry["stalls"] == 0
    shown = agent_status(paths, AgentSettings(), now=NOW)["arxiv"]["categories"]["q-fin.TR"]
    assert shown == {"since": since.isoformat(), "resume_start": None, "stalls": 0, "restarts": 1, "repeats": 1,
                     "skipped": []}
    again = FakePapers({})
    fetch_arxiv(again, paths, now=lambda: NOW, sleep=_NO_SLEEP, categories=("q-fin.TR",))
    assert again.asked[0] == ("q-fin.TR", since, None)


def test_fetch_skips_a_page_after_repeated_restarts(paths: AgentPaths) -> None:
    """같은 자리에서 다시 받기가 RESTARTS_TO_SKIP번 이어 되풀이되면 그 자리의 한 쪽을 건너뛰고 받으며, 건너뛴
    분류와 자리가 상태 파일에 남고 `status`에 사람이 볼 것으로 보인다(M5-T4 (나)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    since = dt.datetime(2026, 12, 1, tzinfo=UTC)
    stuck = _batch("q-fin.TR", [], complete=False, since=since, next_start=100)
    ends = []
    for _ in range(STALLS_TO_RESTART * RESTARTS_TO_SKIP + 2):
        ends.append(fetch_arxiv(FakePapers({"q-fin.TR": [stuck] * 12}), paths, now=lambda: NOW, sleep=_NO_SLEEP,
                                categories=("q-fin.TR",)).categories["q-fin.TR"])
        if ends[-1] == "skipped":
            break
    assert ends.count("restarted") == RESTARTS_TO_SKIP - 1 and ends[-1] == "skipped"
    entry = read_state(paths)["q-fin.TR"]
    assert entry["resume"]["next_start"] == 100 + SKIP_PAPERS and entry["repeats"] == 0
    assert entry["skipped"] == [{"next_start": 100, "since": since.isoformat(), "at": NOW.isoformat()}]
    later = FakePapers({})
    fetch_arxiv(later, paths, now=lambda: NOW, sleep=_NO_SLEEP, categories=("q-fin.TR",))
    assert later.asked[0] == ("q-fin.TR", None, 100 + SKIP_PAPERS)
    status = agent_status(paths, AgentSettings(), now=NOW)["arxiv"]
    assert status["needs_person"] == [{"category": "q-fin.TR", "next_start": 100, "since": since.isoformat(),
                                       "at": NOW.isoformat()}]


def test_fetch_removes_temporaries(paths: AgentPaths) -> None:
    """받는 자리(`collect/raw/arxiv/`, `collect/arxiv/`)에 쓰다 죽어 남은 임시 파일을 지운다(평가 다섯째 판 (4)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    for folder in (raw_dir(paths), state_file(paths).parent):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".tmp-dead.part").write_text("x")
    fetch_arxiv(FakePapers({}), paths, now=lambda: NOW, sleep=_NO_SLEEP)
    assert not any(path.name.endswith(".part") for path in raw_dir(paths).iterdir())
    assert not any(path.name.endswith(".part") for path in state_file(paths).parent.iterdir())


def test_reading_order_puts_new_and_relevant_papers_first(paths: AgentPaths) -> None:
    """읽는 차례: 새 논문(30일 안)이 먼저, 그 안팎에서 주식의 단면·수익률 예측·매매 규칙의 낱말이 있는 것이
    먼저, 그다음 늦게 낸 것. 버리는 것은 없고, 같은 목록이면 늘 같은 차례다(평가 다섯째 판 (3)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    def paper(number: int, title: str, published: dt.datetime) -> Paper:
        return Paper(arxiv_id=f"2701.{number:05d}", version=1, title=title, summary="지어낸 요약이다.",
                     published=published, updated=published, removed_characters=0)

    old = dt.datetime(2020, 1, 1, tzinfo=UTC)
    fresh = dt.datetime(2027, 1, 2, tzinfo=UTC)
    batch = [paper(1, "Option pricing with rough volatility", old),
             paper(2, "Cross-sectional momentum in equities", old),
             paper(3, "Crypto market microstructure", fresh),
             paper(4, "Predicting stock returns with trading rules", fresh),
             paper(5, "A factor model of stock returns", dt.datetime(2021, 1, 1, tzinfo=UTC))]
    fetch_arxiv(FakePapers({"q-fin.TR": [_batch("q-fin.TR", batch, next_since=NOW)]}), paths, now=lambda: NOW,
                sleep=_NO_SLEEP, categories=("q-fin.TR",))
    order = [item.source_id for item in reading_order(paths, NOW)]
    assert order == ["2701.00004", "2701.00003", "2701.00005", "2701.00002", "2701.00001"]
    assert order == [item.source_id for item in reading_order(paths, NOW)]
    assert is_relevant("Mean-reversion of Stock Returns", "") and not is_relevant("Option pricing", "volatility")
    # LSTM의 long short-term memory는 long short 포트폴리오가 아니다(M5-T4 (다)).
    assert not is_relevant("Bitcoin price with Long Short-Term Memory networks", "")
    assert is_relevant("A long-short portfolio", "") and is_relevant("LSTM (long short-term memory) for long short", "")


def test_collect_once_reads_alpha_list_and_papers(paths: AgentPaths) -> None:
    """수집 한 번은 받은 뒤 목록의 절과 남긴 논문을 읽는다. STOP이면 받지 않는다. 이미 읽은 논문은 다시 읽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1)], next_since=NOW)]})
    settings = AgentSettings(sources=("arxiv",))
    outcome = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=papers, now=lambda: NOW, sleep=_NO_SLEEP)
    assert outcome.fetched is not None and outcome.fetched.stored == 1
    assert dict(outcome.run.counts) == {"done": 1}
    (card,) = CardStore(paths).scan().cards
    assert card.record["source"]["kind"] == "arxiv" and card.record["direction"] == "lower_better"
    again = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=FakePapers({}), now=lambda: NOW, sleep=_NO_SLEEP)
    assert dict(again.run.counts) == {}
    stop(paths)
    stopped = FakePapers({})
    halted = collect_once(FakeLLM(), ZeroSpend(), paths, settings, papers=stopped, now=lambda: NOW, sleep=_NO_SLEEP)
    assert halted.fetched is None and stopped.asked == []


# ---- 5단계: 보기와 손대기


def _collected(paths: AgentPaths) -> str:
    papers = FakePapers({"q-fin.TR": [_batch("q-fin.TR", [_paper(1)], next_since=NOW)]})
    collect_once(FakeLLM(), ZeroSpend(), paths, AgentSettings(sources=("arxiv",)), papers=papers, now=lambda: NOW, sleep=_NO_SLEEP)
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
    assert after - before == {f"control/{name}" for name in (
        f"decisions/{card_id}.json", f"decisions/{card_id}.log.jsonl", "STOP", "cards.lock")} - before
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


def test_decision_log_is_written_first(paths: AgentPaths, monkeypatch) -> None:
    """결정의 이력은 결정 파일보다 먼저 쓴다. 결정 파일을 쓰다 죽으면 이력의 마지막 줄이 일지에 "들지 않음"으로
    보이고, 결정 파일만 바뀌고 이력이 빠지는 일은 없다(평가 다섯째 판 (6)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    card_id = _collected(paths)
    decide(paths, card_id, "hold", at=NOW, by="cli")
    assert card_journal(paths, card_id)["decision_log"][-1]["applied"] is True

    def dies(self, decision):
        raise OSError("disk full")

    monkeypatch.setattr(CardStore, "write_decision", dies)
    with pytest.raises(OSError):
        decide(paths, card_id, "reject", at=NOW + dt.timedelta(minutes=1), by="cli")
    log = card_journal(paths, card_id)["decision_log"]
    assert [line["choice"] for line in log] == ["hold", "reject"] and log[-1]["applied"] is False
    assert card_journal(paths, card_id)["decision"]["choice"] == "hold"
    monkeypatch.undo()
    decide(paths, card_id, "approve", at=NOW + dt.timedelta(minutes=2), by="cli")
    decide(paths, card_id, "hold", at=NOW + dt.timedelta(minutes=3), by="cli")
    log = card_journal(paths, card_id)["decision_log"]
    # 다음 decide가 들지 않은 거절을 표시해 두므로, 마지막 줄이 아니게 되어도 들지 않은 것으로 보인다(M5-T4 (가)).
    assert [(line["choice"], line.get("applied")) for line in log] == [
        ("hold", None), ("reject", False), ("approve", None), ("hold", True)]


def test_status_shows_agent_spending(paths: AgentPaths, tmp_path: Path, capsys) -> None:
    """status(명령줄)는 `agent.` 무리가 오늘과 이번 달에 쓴 원화를 llm의 비용 기록에서 읽어 보인다. 비용 기록을
    열 수 없으면 오류의 종류만 보이고 상태는 그대로 보인다(평가 다섯째 판 (5)).

    @doc: knowledge/semantic/design/EngineAgents.md#156-시험
    """
    llm_dir = tmp_path / "llm"
    llm_dir.mkdir()
    spent = agent_spent(NOW, {"ROBOFRAMEWORK_LLM_DIR": str(llm_dir)})
    assert spent == {"today_krw": "0", "month_krw": "0", "free_shadow_today_krw": "0"}
    assert agent_spent(NOW, {}) == {"error": "LLMBudgetError"}
    environ = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_AGENTS_DIR": str(paths.root),
               "ROBOFRAMEWORK_LLM_DIR": str(llm_dir)}
    assert main(["status"], environ=environ) == EXIT_OK
    shown = json.loads(capsys.readouterr().out)
    assert shown["spent"]["month_krw"] == "0" and shown["arxiv"]["broken"] is False
