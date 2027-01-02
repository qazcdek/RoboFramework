"""사람이 실제 LLM으로 공개 알파 목록의 절 몇 개를 수집해 보는 시험용 길. 카드는 새 임시 폴더에만 쓴다.

    python -m roboframework.agents.collect_trial --out /tmp/collect-trial --sections C1,B2,5:1

시험(작업자)은 이 길을 가짜 LLM으로만 부른다. 명령줄만 실제 클라이언트와 비용 기록을 llm의 공개 함수로 연다.

@doc: knowledge/semantic/design/EngineAgents.md#146-시험용-길
"""

import argparse
import datetime as dt
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.agents.cards import CardStore
from roboframework.agents.collect import CollectTask, KnownKeys, known_from_catalog, known_from_screenings
from roboframework.agents.errors import AgentRefused
from roboframework.agents.files import read_json, read_lines
from roboframework.agents.paths import AgentPaths, check_agents_root, prepare_folders
from roboframework.agents.runner import AgentRunner, RunResult, SpendSource
from roboframework.agents.settings import AgentSettings
from roboframework.agents.sources import split_alpha_list
from roboframework.llm.client import LLMClient

# 공개 알파 목록의 처음 자리(저장소 안의 조사 노트).
# @doc: knowledge/semantic/design/EngineAgents.md#146-시험용-길
DEFAULT_LIST = Path(__file__).resolve().parents[3] / "reference" / "research" / "공개알파목록.md"
_LINE_MAX_BYTES = 1 << 20


def trial_collect(client: LLMClient, spend: SpendSource, *, out_dir: Path, sections: Sequence[str],
                  list_path: Path = DEFAULT_LIST, screening_dir: Path | None = None,
                  environ: Mapping[str, str] | None = None, now: dt.datetime | None = None) -> RunResult:
    """sections(출처 ID, 예: `C1`, `1.3:101`, `5:1`)만 한 번 수집한다. out_dir은 없거나 빈 폴더여야 하고
    저장소·데이터 폴더와 겹치면 AgentRefused다. 설정은 처음 값에서 reading_tier를 클라이언트의 등급에 맞추고,
    할 일 수를 절의 수로 둔다. 겹침은 숙제의 카탈로그, 검사 기록(주면), out_dir의 카드와 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#146-시험용-길
    """
    if not sections:
        raise AgentRefused("give at least one section")
    root = check_agents_root(out_dir, dict(os.environ if environ is None else environ))
    if root.exists() and any(root.iterdir()):
        raise AgentRefused("the trial folder must be new or empty")
    clock = (lambda: now) if now is not None else (lambda: dt.datetime.now(dt.UTC))
    items = {item.source_id: item for item in split_alpha_list(list_path.read_text(encoding="utf-8"), clock())}
    unknown = [section for section in sections if section not in items]
    if unknown:
        raise AgentRefused(f"unknown sections: {', '.join(unknown)}")
    paths = AgentPaths(root)
    prepare_folders(paths)
    base = AgentSettings()
    settings = replace(base, reading_tier=str(client.tier), sources=("alpha_list",),
                       items_per_run={**base.items_per_run, "collect": len(sections)})
    known = KnownKeys()
    known.merge(known_from_catalog())
    if screening_dir is not None:
        known.merge(known_from_screenings(screening_dir))
    task = CollectTask(client, [items[section] for section in sections], settings, known)
    return AgentRunner(paths, settings, spend, clock=clock).run(task)


def summary(out_dir: Path, result: RunResult) -> dict[str, Any]:
    """실행의 끝, 걸린 초와 쓴 비용(실행 전체와 항목마다), 쓴 카드(ID, 상태, 제목, 식, 방향, 출처 ID, 다시 물었는지)를
    JSON으로 낼 것. 항목마다의 초와 비용은 실행 폴더의 `items.jsonl`과 `calls.jsonl`에서 더한다.

    @doc: knowledge/semantic/design/EngineAgents.md#146-시험용-길
    """
    paths = AgentPaths(out_dir)
    run_dir = paths.runs_dir("collect") / f"{result.run:06d}"
    calls: dict[str, dict[str, Any]] = {}
    for line in read_lines(run_dir / "calls.jsonl", _LINE_MAX_BYTES):
        entry = calls.setdefault(str(line.get("item_id")), {"calls": 0, "seconds": 0.0, "cost_krw": Decimal(0),
                                                            "input_tokens": 0, "output_tokens": 0})
        entry["calls"] += 1
        entry["seconds"] += float(line.get("seconds") or 0)
        entry["cost_krw"] += Decimal(line.get("cost_krw") or 0)
        entry["input_tokens"] += int(line.get("input_tokens") or 0)
        entry["output_tokens"] += int(line.get("output_tokens") or 0)
    items = []
    for line in read_lines(run_dir / "items.jsonl", _LINE_MAX_BYTES):
        used = calls.get(str(line.get("item_id")), {"calls": 0, "seconds": 0.0, "cost_krw": Decimal(0),
                                                     "input_tokens": 0, "output_tokens": 0})
        items.append({"item_id": line.get("item_id"), "status": line.get("status"), "seconds": line.get("seconds"),
                      "calls": used["calls"], "call_seconds": round(used["seconds"], 3),
                      "cost_krw": str(used["cost_krw"]), "input_tokens": used["input_tokens"],
                      "output_tokens": used["output_tokens"]})
    finished = read_json(run_dir / "result.json", _LINE_MAX_BYTES) or {}
    cards = [{"card_id": card.card_id, "status": str(card.status), "title": card.record.get("title"),
              "formula": (card.record.get("calculation") or {}).get("formula"),
              "direction": card.record.get("direction"),
              "source": (card.record.get("source") or {}).get("id"),
              "asked_again": (card.record.get("created_by") or {}).get("asked_again", False)}
             for card in CardStore(paths).scan().cards]
    return {"run": result.run, "reason": str(result.reason), "counts": dict(result.counts),
            "seconds": finished.get("seconds"), "spent_after": finished.get("spent"),
            "cost_krw": str(sum((Decimal(item["cost_krw"]) for item in items), Decimal(0))),
            "items": items, "cards": cards}


def main(argv: Sequence[str] | None = None) -> int:
    """명령줄. 실제 LLM(`agent.collect.read`)을 llm의 `create_llm`으로, 비용 기록을 `open_spend_source`로 연다.
    끝나면 summary를 찍고 0, 거절이나 LLM을 열지 못하면 까닭을 찍고 2.

    @doc: knowledge/semantic/design/EngineAgents.md#146-시험용-길
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.collect_trial")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--sections", required=True)
    parser.add_argument("--list", type=Path, default=DEFAULT_LIST)
    parser.add_argument("--tier", choices=("free", "paid"), default="free")
    parser.add_argument("--screening-dir", type=Path)
    args = parser.parse_args(argv)
    from roboframework.llm import LLMError, create_llm, open_spend_source

    try:
        client = create_llm("agent.collect.read", tier=args.tier)
        spend = open_spend_source()
        sections = [part.strip() for part in args.sections.split(",") if part.strip()]
        result = trial_collect(client, spend, out_dir=args.out, sections=sections, list_path=args.list,
                               screening_dir=args.screening_dir)
    except (AgentRefused, LLMError, OSError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(summary(args.out.resolve(), result), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
