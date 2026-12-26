"""모델 에이전트의 한 회차(믿는 쪽, LLM 없음): 부르기 바로 앞에 평가 보기를 새로 쓰고, 그 보기의 지문을 넘겨
모델 에이전트를 새 프로세스로 부른다. 보기를 쓰지 못하면 옛 보기로 부르지 않고 그 회차를 건너뛰며 까닭을 남긴다.

시도 기록과 확인 장부(이름만)를 읽는 것은 이 프로세스뿐이다. 모델 에이전트의 프로세스에는 그 자리를 넘기지 않는다
(2.2의 허락 목록 `child_environment("model")`).

@doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
"""

import argparse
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
from roboframework.agents.files import append_line
from roboframework.agents.model_view import MODEL_VIEW_NAME, write_model_view
from roboframework.agents.paths import AgentPaths
from roboframework.agents.settings import AgentSettings

# 건너뛴 회차의 기록(`runs/model/skipped.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
SKIPPED_FILE = "skipped.jsonl"
# 확인 장부 폴더의 자리(실험 실행기 설계 9.4). 이 프로세스만 받고 파일 이름만 본다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
CONFIRMATION_NAMES_ENV = "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"
_KST = dt.timezone(dt.timedelta(hours=9))

Spawn = Callable[[Sequence[str], Mapping[str, str]], int]


def _spawn(argv: Sequence[str], env: Mapping[str, str]) -> int:
    return subprocess.run(list(argv), env=dict(env), check=False).returncode


def model_round(paths: AgentPaths, settings: AgentSettings, *, journal_dir: Path, confirmation_dir: Path | None,
                now: dt.datetime, child_env: Mapping[str, str], spawn: Spawn | None = None,
                allowed: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """한 회차. 꺼져 있으면(`model_agent`) `off`, 주말(KST 토·일)이면 `weekend`로 건너뛴다(17.6: 주말에는 새 실험을
    내지 않음). 옛 보기를 먼저 지우고 새로 쓴다(write_model_view). 쓰지 못하면 `view_failed`로 건너뛰고 모델
    에이전트를 부르지 않는다. 쓰면 그 파일의 SHA-256을 `--view-sha256`으로 넘겨 child_env로 부른다. 건너뛴 회차는
    SKIPPED_FILE에 시각과 까닭을 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    reason = None
    if not settings.model_agent:
        reason = "off"
    elif now.astimezone(_KST).weekday() >= 5:
        reason = "weekend"
    view_path = paths.views_dir / f"{MODEL_VIEW_NAME}.json"
    if reason is None:
        try:
            view_path.unlink(missing_ok=True)
            if allowed is None:
                from roboframework.agents.model import allowed_choices

                allowed = allowed_choices()
            write_model_view(paths, journal_dir, confirmation_dir=confirmation_dir, now=now, allowed=allowed,
                             weekly_model_runs=settings.weekly_model_runs)
            digest = hashlib.sha256(view_path.read_bytes()).hexdigest()
        except (AgentFileError, OSError, ValueError, TypeError, KeyError) as error:
            reason = f"view_failed: {type(error).__name__}"
    if reason is not None:
        append_line(paths.runs_dir("model") / SKIPPED_FILE, {"at": now.isoformat(), "reason": reason})
        return {"skipped": reason}
    argv = [sys.executable, "-m", "roboframework.agents.model", "--view-sha256", digest]
    code = (spawn or _spawn)(argv, child_env)
    return {"view_sha256": digest, "exit_code": code}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.model_round`. 시도 기록 `ROBOFRAMEWORK_JOURNAL_DIR`과 (있으면) 확인 장부의
    이름 폴더 CONFIRMATION_NAMES_ENV를 읽는다. 모델 에이전트에게는 `child_environment("model")`만 넘긴다. 결과를
    JSON으로 찍고 0(건너뜀 포함), 거절이면 2, 자식이 실패하면 그 종료 코드.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    argparse.ArgumentParser(prog="python -m roboframework.agents.model_round").parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.env import child_environment
    from roboframework.agents.paths import agents_root, prepare_folders
    from roboframework.agents.settings import load_settings

    try:
        journal = env.get("ROBOFRAMEWORK_JOURNAL_DIR", "").strip()
        if not journal or not os.path.isabs(journal):
            raise AgentRefused("ROBOFRAMEWORK_JOURNAL_DIR must be an absolute path")
        names = env.get(CONFIRMATION_NAMES_ENV, "").strip()
        child = child_environment("model", env)
        paths = AgentPaths(agents_root(env))
        settings = load_settings(paths.settings_file)
        prepare_folders(paths)
        result = model_round(paths, settings, journal_dir=Path(journal),
                             confirmation_dir=Path(names) if names else None,
                             now=dt.datetime.now(dt.UTC), child_env=child)
    except (AgentRefused, AgentFileError, OSError, ValueError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return int(result.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
