"""실패로 끝난 에이전트 단위의 짧은 기록: 단위가 끝난 뒤 믿는 명령이 갈래만 적고, 봇의 자식 프로세스가 읽는다.

회차가 스스로 적지 못하고 끝나는 때(시간 한도, 시작하지 못함, 갑자기 죽음)가 있어 회차 밖에서 적는다. 적는 것은
시각과 갈래(시간 한도, 종료 코드, 신호)뿐이고 오류의 글, 경로, 키는 적지 않는다.

@doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
"""

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

# `<에이전트 폴더>/runs/<이름>/` 아래의 기록 파일.
# @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
FAILURES_FILE = "unit_failures.json"
# 남기는 줄의 수. 날마다 실패해도 파일이 커지지 않는다.
KEEP = 200
_MAX_BYTES = 64 * 1024
# 다시 학습 폴더의 단위 실패의 기록. 다시 학습의 코드가 쓰는 `notices.jsonl`과 줄의 모양은 같고 파일은 따로다(그 코드의
# 잠금 밖에서 덧붙이므로).
# @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
RETRAIN_FAILURES_FILE = "unit_failures.jsonl"
_RETRAIN_MAX_BYTES = 16 * 1024 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))
_KINDS = {"timeout": "시간 한도", "exit": "종료 코드", "signal": "신호", "memory": "메모리 부족", "other": "그 밖의 실패"}
_DETAIL = re.compile(r"[A-Z0-9+]{0,12}")
_JOB = re.compile(r"[a-z]{1,20}")
# 멈추라는 말을 듣고 끝난 코드(128+SIGINT, 128+SIGTERM). 실패가 아니다.
_ASKED_TO_STOP = (130, 143)
_SIGNALS = {129: "HUP", 131: "QUIT", 132: "ILL", 134: "ABRT", 135: "BUS", 136: "FPE", 137: "KILL", 139: "SEGV",
            141: "PIPE"}


def failure_kind(environ: Mapping[str, str]) -> tuple[str, str] | None:
    """systemd가 `ExecStopPost=`에 넘긴 변수에서 실패의 (갈래, 자세한 값)을 정한다. 실패가 아니면 None.

    잘 끝났거나 쉰 것(`success`)과 멈추라는 말을 듣고 끝난 것은 실패가 아니다. 시간 한도는 끝난 코드와 상관없이 실패다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    result, status = environ.get("SERVICE_RESULT", ""), environ.get("EXIT_STATUS", "")
    if result in ("", "success"):
        return None
    if result == "timeout":
        return "timeout", ""
    if result == "oom-kill":
        return "memory", ""
    if result in ("signal", "core-dump"):
        return "signal", status if _DETAIL.fullmatch(status) else ""
    if result == "exit-code" and status.isascii() and status.isdigit() and int(status) <= 255:  # noqa: PLR2004
        code = int(status)
        if code in _ASKED_TO_STOP:
            return None
        return ("signal", _SIGNALS[code]) if code in _SIGNALS else ("exit", str(code))
    return "other", ""


def note_ended(name: str, environ: Mapping[str, str], *, now: dt.datetime) -> bool:
    """끝난 단위 하나를 본다. 실패면 `<에이전트 폴더>/runs/<이름>/unit_failures.json`에 한 줄을 더하고 참을 준다.

    에이전트 폴더가 틀렸거나 없으면 예외(AgentRefused, AgentFileError, OSError)이고 폴더를 새로 만들지 않는다.
    기록이 깨져 있으면 새로 시작한다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    failure = failure_kind(environ)
    if failure is None:
        return False
    from roboframework.agents.errors import AgentFileError
    from roboframework.agents.files import write_json
    from roboframework.agents.paths import AgentPaths, agents_root, check_folders, keep_control

    paths = AgentPaths(agents_root(environ))
    if not paths.root.is_dir():
        raise FileNotFoundError("the agents folder does not exist")
    # 첫 회차가 폴더를 만들기 앞에 실패했을 수 있다. runs/만 먼저 생기면 control/이 사라진 것(멈춤)으로 보인다.
    check_folders(paths)
    keep_control(paths)
    path = paths.runs_dir(name) / FAILURES_FILE
    try:
        rows = _read(path)
    except AgentFileError:
        rows = []
    row = {"at": now.isoformat(), "kind": failure[0], "detail": failure[1]}
    write_json(path, {"failures": [*rows, row][-KEEP:]})
    return True


def note_retrain_ended(name: str, environ: Mapping[str, str], *, now: dt.datetime) -> bool:
    """끝난 다시 학습의 단위 하나를 본다. 실패면 다시 학습 폴더의 RETRAIN_FAILURES_FILE에 한 줄을 더하고 참을 준다.
    같은 단위는 하루(한국 날짜)에 한 번만 적는다. 에이전트 폴더에는 흔적을 남기지 않는다.

    자리가 틀렸거나 켜지 않았으면 AgentRefused, 기록이 깨졌으면 AgentFileError, 쓰지 못하면 OSError다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    failure = failure_kind(environ)
    if failure is None:
        return False
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.files import append_line, read_lines, trim_unfinished_line
    from roboframework.agents.retrain_state import RetrainPlaces

    places = RetrainPlaces.from_env(environ)
    if places is None:
        raise AgentRefused("the retraining is off")
    places.root.mkdir(mode=0o700, exist_ok=True)  # 코드가 폴더를 만들기 앞에 죽었을 수 있다.
    path = places.root / RETRAIN_FAILURES_FILE
    trim_unfinished_line(path)
    key = f"unit:{name}:{now.astimezone(_KST):%Y-%m-%d}"
    if any(row.get("key") == key for row in read_lines(path, _RETRAIN_MAX_BYTES)):
        return False
    append_line(path, {"key": key, "code": ":".join(part for part in failure if part), "at": now.isoformat()})
    return True


def retrain_failure_text(name: str, code: str) -> str:
    """다시 학습의 단위의 실패를 사람에게 보일 한 줄. name은 예약의 이름, code는 `<갈래>:<자세한 값>`이다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    kind, _, detail = code.partition(":")
    what = f"{_KINDS.get(kind, kind)} {detail}".strip()
    when = {"retrain": "밤(20:55)", "retrain-evening": "저녁(18:10)"}.get(name, name)
    return (f"{when}의 살핌이 실패로 끝났다: {what}. 매매는 멈추지 않는다. 까닭은 서버에서 "
            f"journalctl --user -u roboframework-agent-{name} 로 본다.")


def failures_since(
    root: Path, names: Iterable[str], *, since: dt.datetime, now: dt.datetime
) -> dict[str, Any]:
    """since 뒤부터 now까지의 실패를 이름과 갈래로 센다. 읽기만 한다.

    `{"failures": [{"job", "kind", "detail", "count"}], "until": 가장 늦은 시각 또는 None, "unreadable": [이름]}`.
    기록이 없는 이름은 실패가 없는 것이고, 읽지 못한 이름은 `unreadable`에 넣는다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    from roboframework.agents.errors import AgentFileError
    from roboframework.agents.paths import AgentPaths

    paths, counts, unreadable = AgentPaths(root), Counter[tuple[str, str, str]](), []
    until: dt.datetime | None = None
    for name in names:
        try:
            rows = _read(paths.runs_dir(name) / FAILURES_FILE)
        except (AgentFileError, OSError):
            unreadable.append(name)
            continue
        for row in rows:
            at = dt.datetime.fromisoformat(row["at"])
            if since < at <= now:
                counts[name, row["kind"], row["detail"]] += 1
                until = at if until is None else max(until, at)
    return {
        "failures": [{"job": job, "kind": kind, "detail": detail, "count": count}
                     for (job, kind, detail), count in counts.items()],
        "until": None if until is None else until.isoformat(),
        "unreadable": unreadable,
    }


def failure_lines(rows: object, unreadable: object = ()) -> list[str] | None:
    """센 실패를 단위마다 한 줄의 글로 바꾼다. 기록을 읽지 못한 이름(unreadable)이 있으면 끝에 한 줄을 더한다.
    정한 모양(이름, 갈래, 수)이 아니면 None(그대로 보내지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    if not isinstance(rows, list) or not isinstance(unreadable, (list, tuple)):
        return None
    if not all(isinstance(name, str) and _JOB.fullmatch(name) for name in unreadable):
        return None
    shown: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("count")) is not int or row["count"] < 1:
            return None
        job = row.get("job")
        if not isinstance(job, str) or not _JOB.fullmatch(job) or not _row_ok(row):
            return None
        what = f"{_KINDS[row['kind']]} {row['detail']}".strip()
        shown.setdefault(job, []).append(f"{what} ({row['count']}번)")
    lines = [f"- roboframework-agent-{job}: {', '.join(parts)}" for job, parts in shown.items()]
    return [*lines, f"기록을 읽지 못한 회차: {', '.join(unreadable)}"] if unreadable else lines


def _row_ok(row: Mapping[str, Any]) -> bool:
    kind, detail = row.get("kind"), row.get("detail")
    return isinstance(kind, str) and kind in _KINDS and isinstance(detail, str) and bool(_DETAIL.fullmatch(detail))


def _read(path: Path) -> list[dict[str, Any]]:
    """기록의 줄들. 파일이 없으면 빈 목록, 모양이 틀리면 AgentFileError."""
    from roboframework.agents.errors import AgentFileError
    from roboframework.agents.files import read_json

    content = read_json(path, _MAX_BYTES)
    if content is None:
        return []
    rows = content.get("failures") if isinstance(content, dict) else None
    if not isinstance(rows, list):
        raise AgentFileError(f"{path.name} has another shape")
    for row in rows:
        try:
            ok = isinstance(row, dict) and _row_ok(row) and dt.datetime.fromisoformat(row["at"]).tzinfo is not None
        except (KeyError, TypeError, ValueError):
            ok = False
        if not ok:
            raise AgentFileError(f"{path.name} has another shape")
    return rows
