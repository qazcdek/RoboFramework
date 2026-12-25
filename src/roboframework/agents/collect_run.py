"""수집 한 번(4단계의 이음): arXiv의 새 논문을 받아 남기고, 공개 알파 목록의 절과 남긴 논문을 수집 실행기로 읽는다.

    python -m roboframework.agents.collect_run [--list <공개 알파 목록>]

7단계의 예약이 이 명령을 저녁에 부른다. 시험은 가짜 받기와 가짜 LLM으로 collect_once만 부른다.

@doc: knowledge/semantic/design/EngineAgents.md#152-수집-한-번
"""

import argparse
import datetime as dt
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from roboframework.agents.collect import CollectTask, KnownKeys, known_from_catalog
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.fetch import (
    FetchResult,
    PaperClient,
    fetch_arxiv,
    pace_file,
    reading_order,
)
from roboframework.agents.paths import AgentPaths, agents_root, prepare_folders
from roboframework.agents.runner import AgentRunner, RunResult, SpendSource
from roboframework.agents.settings import AgentSettings, free_options, load_settings
from roboframework.agents.sources import SourceItem, split_alpha_list
from roboframework.llm.client import LLMClient


@dataclass(frozen=True)
class CollectOutcome:
    """수집 한 번의 결과: 받기의 결과(받지 않았으면 None), 받지 못한 까닭(없으면 None), 실행기의 결과.

    @doc: knowledge/semantic/design/EngineAgents.md#152-수집-한-번
    """

    fetched: FetchResult | None
    fetch_problem: str | None
    run: RunResult


def collect_once(client: LLMClient, spend: SpendSource, paths: AgentPaths, settings: AgentSettings, *,
                 papers: PaperClient | None = None, alpha_list: str | None = None,
                 known: KnownKeys | None = None, now: Callable[[], dt.datetime] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> CollectOutcome:
    """설정의 `sources`에 `arxiv`가 있고 papers를 주었으면 먼저 받는다(`STOP`이면 받지 않음). 받기가 거절되거나
    상태 파일이 깨졌으면 받지 않고 까닭을 남긴 채 이미 남긴 것으로 읽는다. 할 일은 공개 알파 목록의 절(글을 주었고
    `alpha_list`가 켜졌을 때)과 남긴 논문 모두이고(논문은 reading_order의 차례), 끝난 할 일은 실행기가 거른다.
    sleep은 받기의 분류 사이에 쉬는 함수다(시험은 쉬지 않게 넘긴다).

    @doc: knowledge/semantic/design/EngineAgents.md#152-수집-한-번
    """
    clock = now or (lambda: dt.datetime.now(dt.UTC))
    prepare_folders(paths)
    fetched, problem = None, None
    if "arxiv" in settings.sources and papers is not None and not paths.stop_file.exists():
        try:
            fetched = fetch_arxiv(papers, paths, now=clock, stopped=paths.stop_file.exists, sleep=sleep)
        except (AgentRefused, AgentFileError) as error:
            problem = f"{type(error).__name__}: {error}"[:200]
    items: list[SourceItem] = []
    if "alpha_list" in settings.sources and alpha_list is not None:
        items.extend(split_alpha_list(alpha_list, clock()))
    if "arxiv" in settings.sources:
        items.extend(reading_order(paths, clock()))
    task = CollectTask(client, items, settings, known)
    return CollectOutcome(fetched, problem, AgentRunner(paths, settings, spend, clock=clock).run(task))


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄. 에이전트 폴더의 설정을 읽고, LLM(`agent.collect.read`, 설정의 등급)과 비용 기록을 llm의 공개 함수로,
    받기를 `roboframework.papers.ArxivClient`로 연다. 결과를 JSON으로 찍고 0, 거절이면 2.

    @doc: knowledge/semantic/design/EngineAgents.md#152-수집-한-번
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.collect_run")
    parser.add_argument("--list", type=Path)
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.llm import LLMError, create_llm, open_spend_source
    from roboframework.papers import ArxivClient

    try:
        paths = AgentPaths(agents_root(env))
        settings = load_settings(paths.settings_file)
        tier = "paid" if settings.reading_tier == "paid" else "free"
        client = create_llm("agent.collect.read", tier=tier, **free_options(tier))
        spend = open_spend_source()
        prepare_folders(paths)
        pace_file(paths).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        papers = ArxivClient(pace_file=pace_file(paths))
        text = args.list.read_text(encoding="utf-8") if args.list is not None else None
        known = KnownKeys()
        known.merge(known_from_catalog())
        outcome = collect_once(client, spend, paths, settings, papers=papers, alpha_list=text, known=known)
    except (AgentRefused, LLMError, OSError, ValueError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    fetched = outcome.fetched
    print(json.dumps({
        "fetch": None if fetched is None else {"stored": fetched.stored, "known": fetched.known,
                                               "categories": dict(fetched.categories), "stopped": fetched.stopped},
        "fetch_problem": outcome.fetch_problem, "run": outcome.run.run, "reason": str(outcome.run.reason),
        "counts": dict(outcome.run.counts)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
