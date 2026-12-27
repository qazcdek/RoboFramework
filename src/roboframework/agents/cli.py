"""에이전트의 명령줄: `stop`, `resume`(2.7)과 5단계의 보기와 결정(8.2).

    python -m roboframework.agents cards list [--status <상태>] [--since <시각>]
    python -m roboframework.agents cards show|raw <카드 ID>
    python -m roboframework.agents cards approve|hold|reject <카드 ID> [--note <글>]
    python -m roboframework.agents runs list|show <에이전트> [<번호>]
    python -m roboframework.agents status
    python -m roboframework.agents revive <에이전트> <할 일 ID>
    python -m roboframework.agents proposals left
    python -m roboframework.agents proposals close <에이전트> <번호>
    python -m roboframework.agents tools recheck <툴 ID>
    python -m roboframework.agents stop|resume

보기는 JSON을 찍고 아무것도 바꾸지 않는다. 손대기는 결정 파일, `STOP`, 다시 검사의 부탁, 사람에게 남은 제안을
닫는 표시만 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#138-실행기
@doc: knowledge/semantic/design/EngineAgents.md#155-명령줄
"""

import argparse
import datetime as dt
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.paths import AGENT_NAMES, AgentPaths, agents_root
from roboframework.agents.proposals import PROPOSING_AGENTS, left_proposals

# 성공, 설정이 틀림(시작하지 않음).
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
EXIT_OK = 0
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
EXIT_REFUSED = 2
# 찾는 카드나 실행이 없음.
# @doc: knowledge/semantic/design/EngineAgents.md#155-명령줄
EXIT_NOT_FOUND = 3


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """`stop`은 `STOP` 파일을 만들고(모든 에이전트가 다음 할 일 전에 멈춤), `resume`은 지운다. `cards`, `runs`,
    `status`는 15.5의 보기와 결정이다. 종료 코드를 돌려준다(없는 카드·실행은 EXIT_NOT_FOUND).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    args = _parser().parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    try:
        paths = AgentPaths(agents_root(env))
    except AgentRefused as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        answer = _run(args, paths, env)
    except (AgentRefused, AgentFileError, ValueError) as error:
        print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except LookupError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_NOT_FOUND
    if args.command == "stop":
        print("stopped: every agent stops before its next item")
    elif args.command == "resume":
        print("resumed")
    else:
        print(json.dumps(answer, ensure_ascii=False, indent=2, default=str))
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stop")
    commands.add_parser("resume")
    commands.add_parser("status")
    reviving = commands.add_parser("revive")
    reviving.add_argument("agent", choices=AGENT_NAMES)
    reviving.add_argument("item_id")
    proposals = commands.add_parser("proposals").add_subparsers(dest="action", required=True)
    proposals.add_parser("left")
    closing = proposals.add_parser("close")
    closing.add_argument("agent", choices=PROPOSING_AGENTS)
    closing.add_argument("number", type=int)
    tools = commands.add_parser("tools").add_subparsers(dest="action", required=True)
    tools.add_parser("recheck").add_argument("tool_id")
    cards = commands.add_parser("cards").add_subparsers(dest="action", required=True)
    listing = cards.add_parser("list")
    listing.add_argument("--status")
    listing.add_argument("--since")
    for name in ("show", "raw"):
        cards.add_parser(name).add_argument("card_id")
    for name in ("approve", "hold", "reject"):
        deciding = cards.add_parser(name)
        deciding.add_argument("card_id")
        deciding.add_argument("--note", default="")
    runs = commands.add_parser("runs").add_subparsers(dest="action", required=True)
    runs.add_parser("list").add_argument("agent", choices=AGENT_NAMES)
    showing = runs.add_parser("show")
    showing.add_argument("agent", choices=AGENT_NAMES)
    showing.add_argument("number", type=int)
    return parser


def _run(args: argparse.Namespace, paths: AgentPaths, env: Mapping[str, str]) -> Any:
    from roboframework.agents import actions, journal

    now = dt.datetime.now(dt.UTC)
    if args.command == "stop":
        return actions.stop(paths)
    if args.command == "resume":
        return actions.resume(paths)
    if args.command == "status":
        from roboframework.agents.settings import load_settings
        from roboframework.agents.trade_round import TRADE_GATE_DIR_ENV, child_dirs

        gate = env.get(TRADE_GATE_DIR_ENV, "").strip()
        settings = load_settings(paths.settings_file)
        answer = journal.agent_status(paths, settings, now=now, spent=journal.agent_spent(now, env),
                                      gate_dir=Path(gate) if gate and Path(gate).is_absolute() else None,
                                      others=child_dirs(env))
        if settings.code_tools:
            from roboframework.agents.tool_view import tools_status

            answer["tools"] = tools_status(paths, now)
        return answer
    if args.command == "revive":
        from roboframework.agents.runner import revive_item

        return revive_item(paths, args.agent, args.item_id, at=now)
    if args.command == "proposals":
        if args.action == "left":
            return left_proposals(paths, now)
        return actions.close_left(paths, args.agent, args.number, at=now)
    if args.command == "tools":
        from roboframework.agents.tool_files import request_recheck

        return request_recheck(paths, args.tool_id, at=now)
    if args.command == "runs":
        if args.action == "list":
            return journal.list_runs(paths, args.agent)
        return _found(journal.show_run(paths, args.agent, args.number), f"no run {args.number}")
    if args.action == "list":
        since = None if args.since is None else _aware(args.since)
        return journal.list_cards(paths, status=args.status, since=since)
    if args.action == "show":
        found = _found(journal.card_journal(paths, args.card_id), f"no card {args.card_id}")
        if _uses_code_tools(paths):
            from roboframework.agents.tool_view import card_tools

            found["tools"] = card_tools(paths, args.card_id)
        return found
    if args.action == "raw":
        return _found(journal.card_raw(paths, args.card_id), f"no card {args.card_id}")
    return actions.decide(paths, args.card_id, args.action, at=now, by="cli", note=args.note)


def _uses_code_tools(paths: AgentPaths) -> bool:
    # 카드의 일지는 설정 파일이 깨져도 보여야 한다.
    from roboframework.agents.settings import load_settings

    try:
        return load_settings(paths.settings_file).code_tools
    except AgentRefused:
        return False


def _found(value: Any, message: str) -> Any:
    if value is None:
        raise LookupError(message)
    return value


def _aware(text: str) -> dt.datetime:
    moment = dt.datetime.fromisoformat(text)
    return moment if moment.utcoffset() is not None else moment.replace(tzinfo=dt.UTC)
