"""모델 에이전트의 한 회차(믿는 쪽, LLM 없음): 부르기 바로 앞에 평가 보기를 새로 쓰고, 그 보기의 지문을 넘겨
모델 에이전트를 새 프로세스로 부른다. 보기를 쓰지 못하면 옛 보기로 부르지 않고 그 회차를 건너뛰며 까닭을 남긴다.

시도 기록과 확인 장부(이름만)를 읽는 것은 이 프로세스뿐이다. 모델 에이전트의 프로세스에는 그 자리를 넘기지 않는다
(2.2의 허락 목록 `child_environment("model")`).

@doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
"""

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, file_lock, trim_unfinished_line
from roboframework.agents.model_view import (
    MODEL_VIEW_NAME,
    ConfirmationNamesError,
    confirmed_candidates,
    is_open_attempt,
    ledger_names,
    read_attempts,
    write_model_view,
)
from roboframework.agents.paths import RANDOM_PROPOSER, AgentPaths
from roboframework.agents.rounds import child_problem, note_refusal, round_exit_code, run_folders
from roboframework.agents.settings import AgentSettings

# 건너뛴 회차의 기록(`runs/model/skipped.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
SKIPPED_FILE = "skipped.jsonl"
# 회차마다 보인 바탕의 실험 ID와 돌린 판(`runs/model/shown.jsonl`). 비트 장부의 명령(experiments)이 읽는다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
# @doc: knowledge/semantic/design/EngineEvolution.md#34-비트-장부와-표시
SHOWN_FILE = "shown.jsonl"
# 판의 기록이나 판 파일을 읽지 못했거나 지문이 달라 모델 에이전트를 부르지 않은 까닭.
# @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
VERSION_BROKEN = "version_broken"
# 확인 장부 폴더의 자리(실험 실행기 설계 9.4). 이 프로세스만 받고 파일 이름만 본다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
CONFIRMATION_NAMES_ENV = "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"
# 한 회차가 자식이 끝날 때까지 쥐는 잠금의 이름. 자식의 실행기가 쥐는 `model`과 다르다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
MODEL_ROUND_LOCK = "model-round"
_KST = dt.timezone(dt.timedelta(hours=9))

Spawn = Callable[[Sequence[str], Mapping[str, str]], int]


def _spawn(argv: Sequence[str], env: Mapping[str, str]) -> int:
    return subprocess.run(list(argv), env=dict(env), check=False).returncode


class _JournalMissing(Exception):
    pass


def _list_journal(journal_dir: Path) -> None:
    # `exists()`는 위 폴더에 권한이 없을 때 파이썬의 판에 따라 예외이거나 거짓이다. 거짓을 "없음"으로 보지 않게 직접 읽는다.
    try:
        os.listdir(journal_dir)
    except FileNotFoundError:
        raise _JournalMissing from None


def model_round(paths: AgentPaths, settings: AgentSettings, *, journal_dir: Path, confirmation_dir: Path | None,
                now: dt.datetime, child_env: Mapping[str, str], spawn: Spawn | None = None,
                allowed: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """한 회차. 꺼져 있으면(`model_agent`) `off`, 주말(KST 토·일)이면 `weekend`로 건너뛴다(17.6: 주말에는 새 실험을
    내지 않음), 앞 회차가 아직 돌면(MODEL_ROUND_LOCK) `busy`, 시도 기록 폴더가 없으면 `journal_missing`으로 건너뛴다. 확인 장부의 이름을 읽을 수 없으면(자리가 없음, 폴더가 없음, 읽지 못함) 숨길 실험을 모르므로 까닭
    `confirmation_names_<not_given·missing·unreadable>`로 쉰다. 빈 폴더면 확인한 것이 없는 것으로 보고 돈다. 옛 보기를 먼저 지우고 새로 쓴다(write_model_view). 쓰지 못하면(시도 기록이나 그 위
    폴더의 권한이 없는 것도) `view_failed`로 건너뛰고 모델
    에이전트를 부르지 않는다. 쓰면 그 파일의 SHA-256을 `--view-sha256`으로 넘겨 child_env로 부른다. 그 바로 앞에 같은
    보기로 무작위 제안기를 부른다(propose_random). 부를 판은 todays_version이 정하고, 정하지 못하면 VERSION_BROKEN으로
    모델 에이전트만 쉰다. 부르기 바로 앞에 보인 바탕과 판을 SHOWN_FILE에 적는다. 건너뛴 회차는
    SKIPPED_FILE에 시각과 까닭을 적는다(잠금 파일을 만들지 못하면 `lock_failed: <예외>`). 부른 자식이 답을 받지 못했으면
    그 까닭(child_problem)도 적고 `problem`에 싣는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    reason = None
    if not settings.model_agent:
        reason = "off"
    elif now.astimezone(_KST).weekday() >= 5:
        reason = "weekend"
    if reason is not None:
        return _skip(paths, now, reason)
    with contextlib.ExitStack() as stack:
        try:
            held = stack.enter_context(file_lock(paths.lock_file(MODEL_ROUND_LOCK), wait=False))
        except OSError as error:
            return _skip(paths, now, f"lock_failed: {type(error).__name__}")
        if not held:
            return _skip(paths, now, "busy")
        return _locked_round(paths, settings, journal_dir, confirmation_dir, now, child_env, spawn or _spawn, allowed)


def _skip(paths: AgentPaths, now: dt.datetime, reason: str) -> dict[str, Any]:
    append_line(paths.runs_dir("model") / SKIPPED_FILE, {"at": now.isoformat(), "reason": reason})
    return {"skipped": reason}


def _locked_round(paths: AgentPaths, settings: AgentSettings, journal_dir: Path, confirmation_dir: Path | None,
                  now: dt.datetime, child_env: Mapping[str, str], spawn: Spawn,
                  allowed: Mapping[str, Any] | None) -> dict[str, Any]:
    reason = None
    view_path = paths.views_dir / f"{MODEL_VIEW_NAME}.json"
    try:
        view_path.unlink(missing_ok=True)
        _list_journal(journal_dir)
        if allowed is None:
            from roboframework.agents.model import allowed_choices

            allowed = allowed_choices()
        view = write_model_view(paths, journal_dir, confirmation_dir=confirmation_dir, now=now, allowed=allowed,
                                weekly_model_runs=settings.model_share)
        digest = hashlib.sha256(view_path.read_bytes()).hexdigest()
    except _JournalMissing:
        reason = "journal_missing"
    except ConfirmationNamesError as error:
        reason = f"confirmation_names_{error.code}"
    except (AgentFileError, OSError, ValueError, TypeError, KeyError) as error:
        reason = f"view_failed: {type(error).__name__}"
    if reason is not None:
        return _skip(paths, now, reason)
    # 모델 에이전트가 돈의 한도로 쉬거나 실패해도 무작위 제안기는 돌고, 거꾸로도 그렇다.
    try:
        from roboframework.agents.random_model import propose_random

        proposed: Any = propose_random(paths, settings, view, journal_dir=journal_dir,
                                       confirmation_dir=confirmation_dir, now=now)
    except Exception as error:  # 무엇이 틀려도 모델 에이전트의 회차는 돈다.
        proposed = f"failed: {type(error).__name__}"
        append_line(paths.runs_dir(RANDOM_PROPOSER) / SKIPPED_FILE, {"at": now.isoformat(), "reason": proposed})
    from roboframework.agents.prompts import load_prompt
    from roboframework.agents.scores import todays_version

    try:
        version = todays_version(paths, now)
        prompt = load_prompt(version)
    except (AgentFileError, OSError):  # 다른 판으로 바꿔 가지 않는다. 고칠 때까지 모델 에이전트만 쉰다.
        append_line(paths.runs_dir("model") / SKIPPED_FILE, {"at": now.isoformat(), "reason": VERSION_BROKEN})
        return {"view_sha256": digest, "random": proposed, "skipped": VERSION_BROKEN}
    shown = paths.runs_dir("model") / SHOWN_FILE
    trim_unfinished_line(shown)
    append_line(shown, {"at": now.isoformat(), "bases": [base["experiment_id"] for base in view["bases"]],
                        "prompt": {"version": version, "written_at": prompt.written_at.isoformat()}})
    argv = [sys.executable, "-m", "roboframework.agents.model", "--prompt-version", str(version),
            "--view-sha256", digest]
    before = run_folders(paths, "model")
    code = spawn(argv, child_env)
    result = {"view_sha256": digest, "prompt_version": version, "random": proposed, "exit_code": code}
    problem = child_problem(paths, "model", before, code)
    if problem is not None:
        _skip(paths, now, problem)
        result["problem"] = problem
    return result


def check_round(*, enabled: bool, journal_dir: Path, confirmation_dir: Path | None) -> dict[str, Any]:
    """사람이 켜기 앞에 보는 점검. 시도 기록 폴더가 없으면 `journal`이 `missing`, 읽을 수
    없으면(위 폴더의 권한 따위) `unreadable`과 예외의 이름이고 준비되지 않은 것이다. 아무것도 쓰지 않고 모델 에이전트를 부르지 않는다. `confirmation_names`(`ok`, 비었으면
    `empty`, 읽을 수 없으면 ConfirmationNamesError의 code), 장부의 기록 수(`confirmed`), 그 가운데 시도 기록에 있는
    실험의 수(`confirmed_in_journal`), 시도 수와 보이는 시도 수. 이미 확인한 것이 있는데 `empty`이거나
    `confirmed_in_journal`이 0이면 폴더가 틀린 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    try:
        _list_journal(journal_dir)
        attempts = read_attempts(journal_dir)
    except _JournalMissing:
        return {"model_agent": enabled, "ready": False, "journal": "missing"}
    except OSError as error:
        return {"model_agent": enabled, "ready": False, "journal": "unreadable", "reason": type(error).__name__}
    found: dict[str, Any] = {"model_agent": enabled, "journal": "ok", "attempts": len(attempts)}
    try:
        names = confirmed_candidates(confirmation_dir)
    except ConfirmationNamesError as error:
        return {**found, "ready": False, "confirmation_names": error.code}
    known = frozenset().union(*(ledger_names(item.experiment_id) for item in attempts))
    return {**found, "ready": True, "confirmation_names": "ok" if names else "empty", "confirmed": len(names),
            "confirmed_in_journal": len(names & known),
            "visible_attempts": sum(is_open_attempt(item, names) for item in attempts)}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.model_round`. 시도 기록 `ROBOFRAMEWORK_JOURNAL_DIR`과 (있으면) 확인 장부의
    이름 폴더 CONFIRMATION_NAMES_ENV를 읽는다. 모델 에이전트에게는 `child_environment("model")`만 넘긴다. 결과를
    JSON으로 찍고 0(건너뜀 포함), 거절이면 2, 자식이 실패하면 그 종료 코드. `--check`면 check_round만 찍고, 돌 수
    있으면 0, 시도 기록 폴더가 없거나 읽을 수 없거나 확인 장부의 이름을 읽을 수 없으면 1이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.model_round")
    parser.add_argument("--check", action="store_true", help="show whether a round could run; writes nothing")
    options = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.env import child_environment, refuse_forbidden
    from roboframework.agents.paths import agents_root, prepare_folders
    from roboframework.agents.settings import load_settings

    now = dt.datetime.now(dt.UTC)
    paths = None  # 켜진 회차일 때만 채운다(거절의 까닭을 남길 자리).
    try:
        journal = env.get("ROBOFRAMEWORK_JOURNAL_DIR", "").strip()
        if not journal or not os.path.isabs(journal):
            raise AgentRefused("ROBOFRAMEWORK_JOURNAL_DIR must be an absolute path")
        names = env.get(CONFIRMATION_NAMES_ENV, "").strip()
        if options.check:
            refuse_forbidden(env)
            shown = check_round(enabled=load_settings(AgentPaths(agents_root(env)).settings_file).model_agent,
                                journal_dir=Path(journal), confirmation_dir=Path(names) if names else None)
            print(json.dumps(shown, ensure_ascii=False))
            return 0 if shown["ready"] else 1
        refuse_forbidden(env)
        root = AgentPaths(agents_root(env))
        settings = load_settings(root.settings_file)
        paths = root if settings.model_agent else None
        child = child_environment("model", env)
        prepare_folders(root)
        result = model_round(root, settings, journal_dir=Path(journal),
                             confirmation_dir=Path(names) if names else None,
                             now=now, child_env=child)
    except (AgentRefused, AgentFileError, OSError, ValueError) as error:
        note_refusal(paths, "model", now, error)
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return round_exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
