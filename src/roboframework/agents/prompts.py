"""모델 에이전트의 프롬프트의 판(평가·진화 순환의 단계 4): 사람이 커밋한 판 파일을 읽고, 오늘 돌릴 판을 정한다.

판 파일을 쓰는 코드는 없다. 판을 바꾸는 것은 사람의 명령(scores의 `open`과 `choose`)뿐이다. 판의 번호, 바꾼 까닭, 성적은
LLM에게 보내지 않는다. 보내는 것은 글(`text`)뿐이다.

@doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
"""

import datetime as dt
import hashlib
import os
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json, read_lines
from roboframework.agents.model import PROBLEM_TEXTS, REPAIR_HEAD
from roboframework.agents.paths import AgentPaths

# 판 파일(`<판>.toml`)의 폴더.
# @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
PROMPTS_FOLDER = Path(__file__).with_name("model_prompts")
# 겨룸으로 고르기 앞의 지금 판.
# @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
FIRST_VERSION = 1
# 판마다의 지문. 판 파일의 글이 이것과 다르면 그 판을 돌리지 않는다. 있는 줄은 고치지 않는다. 글을 바꾸면 새 판이다.
# @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
PROMPT_PINS: Mapping[int, str] = {1: "965603baab3392fe6a7299d35b23117bcf1afc941cbdf2a60cca5829ee34cc47"}
# 옛 판에서 그 자리를 이은 새 판으로. 함께 쓰는 글을 바꿔 모든 판의 번호를 다시 매길 때 사람이 판마다 한 줄을 더해
# 커밋한다. 기록에 남은 옛 번호는 이것으로 새 번호를 찾는다. 있는 줄은 고치지 않는다.
# @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
PROMPT_SUCCESSORS: Mapping[int, int] = {}
# 답을 받은 호출의 끝. 답이 나빴거나, 보낸 것이 틀렸다고 거절당했어도 차례를 쓴다. 그 밖(연결, 서버, 한도, 키의 실패)은 답을 받지 못한 것이다.
_ANSWERED = ("ok", "llm:blocked", "llm:truncated", "llm:empty", "llm:malformed", "llm:bad_request")
# 묻지 못한 호출의 끝(돈과 부르는 수의 한도, 비용 기록, 허락).
_NOT_ASKED = ("llm:budget", "llm:ledger", "llm:not_allowed")
_KEYS = {"version", "written_at", "reason", "text"}
_MAX_BYTES = 64 * 1024
_RECORD_MAX_BYTES = 64 * 1024 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))


@dataclass(frozen=True)
class Prompt:
    """판 하나: 번호, LLM에게 보내는 글, 지문, 사람이 쓴 날(보내지 않음).

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """

    version: int
    text: str
    sha256: str
    written_at: dt.date


def latest_version(version: int) -> int:
    """기록에 적힌 판의 자리를 지금 잇는 판(PROMPT_SUCCESSORS를 끝까지 따라감). 이은 것이 없으면 그대로다. 줄이 뒤로 가면
    AgentFileError.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    while version in PROMPT_SUCCESSORS:
        following = PROMPT_SUCCESSORS[version]
        if following <= version:
            raise AgentFileError(f"the prompt version {version} is replaced by an older one")
        version = following
    return version


def known_versions() -> tuple[int, ...]:
    """돌릴 수 있는 판: 지문이 적혀 있고 판 파일이 있으며 다른 판이 자리를 잇지 않은 것.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    return tuple(version for version in sorted(PROMPT_PINS)
                 if version not in PROMPT_SUCCESSORS and (PROMPTS_FOLDER / f"{version}.toml").is_file())


def load_prompt(version: int) -> Prompt:
    """판 파일을 읽는다. 없거나, 모양이 틀리거나, 지문이 PROMPT_PINS와 다르면 AgentFileError. 지문은 글과, 모든 판이 함께
    쓰는 다시 묻는 글(REPAIR_HEAD, PROBLEM_TEXTS)의 것이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    try:
        raw = (PROMPTS_FOLDER / f"{int(version)}.toml").read_bytes()
        found = tomllib.loads(raw[:_MAX_BYTES + 1].decode("utf-8"))
        written_at = dt.date.fromisoformat(str(found.get("written_at")))
    except (OSError, ValueError) as error:
        raise AgentFileError(f"the prompt version {version} cannot be read: {type(error).__name__}") from None
    if len(raw) > _MAX_BYTES or set(found) != _KEYS or found["version"] != version or \
            not all(isinstance(found[key], str) and found[key].strip() for key in _KEYS - {"version"}):
        raise AgentFileError(f"the prompt version {version} has a wrong shape")
    digest = hashlib.sha256("\n".join([found["text"], REPAIR_HEAD, *PROBLEM_TEXTS.values()])
                            .encode("utf-8")).hexdigest()
    if PROMPT_PINS.get(version) != digest:
        raise AgentFileError(f"the prompt version {version} is not the text that was fixed for it")
    return Prompt(version, found["text"], digest, written_at)


def model_runs(paths: AgentPaths, since: dt.date = dt.date.min) -> list[tuple[Path, dt.date, int]]:
    """모델 에이전트의 실행 폴더(번호 차례), 시작한 날(KST), 판. since 앞의 것과, 읽지 못하거나 모르는 글로 돈 것은 뺀다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    versions = {digest: version for version, digest in PROMPT_PINS.items()}
    try:
        names = sorted((name for name in os.listdir(paths.runs_dir("model")) if name.isdigit()), reverse=True)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        folder = paths.runs_dir("model") / name
        try:
            record = read_json(folder / "run.json", _MAX_BYTES)
            day = dt.datetime.fromisoformat(record["started_at"]).astimezone(_KST).date()
            version = versions[record["prompt_sha256"]]
        except (AgentFileError, KeyError, TypeError, ValueError):
            continue
        if day < since:
            break
        found.append((folder, day, version))
    return found[::-1]


def asked_days(paths: AgentPaths, versions: Sequence[int], since: dt.date) -> tuple[list[tuple[dt.date, int]], bool]:
    """since부터 차례를 쓴 날과 그날의 판, 그리고 마지막 차례가 답 없이 넘긴 것인지. LLM에게 물어 답을 받은 날이 차례를 쓴
    날이다. 답을 받지 못한 날(연결이나 서버의 실패)은 차례를 쓰지 않지만, 같은 판이 이어서 두 날 받지 못하면 둘째 날을 쓴
    것으로 쳐 다른 판에 넘긴다. 묻지 못한 날(밀림, `STOP`, 돈이나 부르는 수의 한도)은 세지도, 이어짐을 끊지도 않는다. 받은
    답의 좋고 나쁨은 보지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    days: dict[dt.date, tuple[int, bool]] = {}
    for folder, day, version in model_runs(paths, since):
        if version not in versions or days.get(day, (version, False))[1]:
            continue
        try:
            outcomes = {call.get("outcome") for call in read_lines(folder / "calls.jsonl", _RECORD_MAX_BYTES)}
        except AgentFileError:
            continue
        if outcomes - set(_NOT_ASKED):
            days[day] = version, bool(outcomes & set(_ANSWERED))
    turns: list[tuple[dt.date, int]] = []
    waiting, given_up = None, False  # 바로 앞에 답을 받지 못한 판, 마지막 차례가 넘긴 것인지
    for day, (version, answered) in sorted(days.items()):
        if answered or waiting == version:
            turns.append((day, version))
            waiting, given_up = None, not answered
        else:
            waiting = version
    return turns, given_up


def next_version(versions: Sequence[int], asked: Sequence[tuple[dt.date, int]], today: dt.date, *,
                 given_up: bool = False) -> int:
    """오늘 돌릴 판. 하나면 그것이다. 둘이면 겨룸이 시작한 뒤 덜 물은 쪽이고, 수가 같으면 번갈아 쓴다: 한 주 안에서는
    바로 앞에 묻지 않은 쪽, 새 주의 처음에는 지난번 주를 시작하지 않은 쪽. 오늘 이미 물었으면 같은 판이다.
    마지막 차례를 답 없이 넘겼으면(given_up) 늘 다른 판이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    if len(versions) == 1:
        return versions[0]
    one, other = versions
    if not asked:
        return versions[today.toordinal() % 2]
    last_day, last = asked[-1]
    if last_day == today:
        return last
    if given_up:
        return other if last == one else one
    counts = Counter(version for _, version in asked)
    if counts[one] != counts[other]:
        return one if counts[one] < counts[other] else other
    week = last_day.isocalendar()[:2]
    if week != today.isocalendar()[:2]:
        last = next(version for day, version in asked if day.isocalendar()[:2] == week)
    return other if last == one else one
