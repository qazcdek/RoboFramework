"""실행기의 자식 프로세스에 넘기는 환경: 허락 목록, 금지한 변수, 에이전트 키 보관소의 검사.

@doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
"""

import os
import stat
from collections.abc import Collection, Mapping
from pathlib import Path

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import read_json
from roboframework.agents.paths import AGENTS_DIR_ENV, require_agent
from roboframework.secrets.store import KEY_FILE_ENV, STORE_FILE_ENV, SecretPaths

# 에이전트 키 보관소의 열쇠 파일과 저장 파일을 주는 변수(2.2).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
AGENTS_KEY_FILE_ENV = "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE"
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
AGENTS_STORE_FILE_ENV = "ROBOFRAMEWORK_AGENTS_SECRETS_FILE"
# 넘겨받은 환경에 있으면 실행기가 시작하지 않는 변수: 홀드아웃·확인 장부, 묶음의 순수익 견줌의 답, 계좌·매매·텔레그램·피드백 폴더,
# 매매에 설정한 운용 시도 번호와 굳힌 1층 시도 번호와 다시 배운 정책의 폴더, 실전의 폴더(EngineLive.md 4.5). 확인 장부의 변수 이름은 실험 실행기 설계 9.4의 것이다(아직 코드에 없음).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
FORBIDDEN_ENV = (
    "ROBOFRAMEWORK_HOLDOUT_DIR",
    "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR",
    "ROBOFRAMEWORK_TRADING_DIR",
    "ROBOFRAMEWORK_SUPABASE_SESSION",
    "ROBOFRAMEWORK_TELEGRAM_DIR",
    "ROBOFRAMEWORK_FEEDBACK_DIR",
    "ROBOFRAMEWORK_ALLOCATION_TRIAL",
    "ROBOFRAMEWORK_TARGETS_ATTEMPT",
    "ROBOFRAMEWORK_TARGETS_FULL_HISTORY",
    "ROBOFRAMEWORK_TARGETS_DIR",
    "ROBOFRAMEWORK_POLICY_POINTER",
    "ROBOFRAMEWORK_LIVE_TRADING_DIR",
    "ROBOFRAMEWORK_LIVE_PERMIT_DIR",
    "ROBOFRAMEWORK_LIVE_LEDGER_DIR",
    "ROBOFRAMEWORK_LIVE_TARGETS_DIR",
    "ROBOFRAMEWORK_LIVE_POLICY_POINTER",
)
# 믿는 회차만 받고 어떤 자식에게도 넘기지 않는 변수(허락 목록 AGENT_ENV에 넣지 않음): 확인 장부의 이름 폴더,
# 1·2층 통과 표시의 폴더, 다시 학습의 폴더와 바꾸는 값. FORBIDDEN_ENV와 달리 있어도 실행기를 막지 않는다(믿는 회차가 써야 하므로).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
TRUSTED_ONLY_ENV = ("ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR", "ROBOFRAMEWORK_TRADE_GATE_DIR", "ROBOFRAMEWORK_RETRAIN_DIR",
                    "ROBOFRAMEWORK_RETRAIN_SWAP")
# 모든 자식에게 넘기는 기본 변수(프로그램을 찾고 글자를 읽는 데만 씀).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR")
# 실행기마다 넘기는 변수(2.2의 표). 키 보관소는 따로 넘긴다(LLM을 부르는 넷만).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
AGENT_ENV: Mapping[str, tuple[str, ...]] = {
    "collect": ("ROBOFRAMEWORK_LLM_DIR", AGENTS_DIR_ENV, "ROBOFRAMEWORK_SCREENING_DIR"),
    "convert": ("ROBOFRAMEWORK_LLM_DIR", AGENTS_DIR_ENV, "ROBOFRAMEWORK_SCREENING_DIR"),
    "model": ("ROBOFRAMEWORK_LLM_DIR", AGENTS_DIR_ENV),
    "trade": ("ROBOFRAMEWORK_LLM_DIR", AGENTS_DIR_ENV),
    "execute": (
        AGENTS_DIR_ENV,
        "ROBOFRAMEWORK_DATA_DIR",
        "ROBOFRAMEWORK_JOURNAL_DIR",
        "ROBOFRAMEWORK_SCREENING_DIR",
        "ROBOFRAMEWORK_ALLOCATION_DIR",
        "ROBOFRAMEWORK_RESEARCH_SETTINGS",
    ),
}
# 코드 툴의 검사(tool_check)에만 더 넘기는 변수: 에이전트 폴더와, 격리의 타이머가 쓰는 systemd 사용자 단위의 자리.
# @doc: knowledge/semantic/design/EngineAgents.md#195-넘기는-자료
TOOL_CHECK_ENV = (AGENTS_DIR_ENV, "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
_STORE_MAX_BYTES = 1024 * 1024


def refuse_forbidden(environ: Mapping[str, str]) -> None:
    """넘겨받은 환경에 FORBIDDEN_ENV의 이름이 비지 않은 값으로 있으면 AgentRefused(이름만 담음).

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    found = [name for name in FORBIDDEN_ENV if environ.get(name, "").strip()]
    if found:
        raise AgentRefused(f"refusing to start with {', '.join(found)} in the environment")


def child_environment(agent: str, environ: Mapping[str, str], *,
                      key_names: Collection[str] | None = None) -> dict[str, str]:
    """그 실행기의 자식 프로세스에 넘길 새 환경. BASE_ENV와 AGENT_ENV의 이름만 옮기고, LLM을 부르는 넷에는
    check_agent_key_store를 지난 에이전트 키 보관소를 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`로
    바꿔 넘긴다. key_names는 그 보관소에 들어도 되는 키 이름이고, 주지 않으면 llm이 공개한 `agent_key_names()`다
    (Gemini 키의 이름은 llm 밖에 적지 않는다). 금지한 변수가 있으면 AgentRefused.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    require_agent(agent)
    refuse_forbidden(environ)
    child = {name: environ[name] for name in (*BASE_ENV, *AGENT_ENV[agent]) if environ.get(name, "")}
    for name in TRUSTED_ONLY_ENV:
        child.pop(name, None)
    if agent != "execute":
        if key_names is None:
            from roboframework.llm import agent_key_names

            key_names = agent_key_names()
        store = check_agent_key_store(environ, allowed_names=key_names)
        child[KEY_FILE_ENV] = str(store.key_file)
        child[STORE_FILE_ENV] = str(store.store_file)
    return child


def tool_check_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """코드 툴의 검사 프로세스에 넘길 새 환경. BASE_ENV와 TOOL_CHECK_ENV의 이름만 옮긴다. LLM 키, 데이터, 시도 기록의
    자리는 없다. 금지한 변수가 있으면 AgentRefused.

    @doc: knowledge/semantic/design/EngineAgents.md#195-넘기는-자료
    """
    refuse_forbidden(environ)
    return {name: environ[name] for name in (*BASE_ENV, *TOOL_CHECK_ENV) if environ.get(name, "")}


def check_agent_key_store(environ: Mapping[str, str], *, allowed_names: Collection[str]) -> SecretPaths:
    """에이전트 키 보관소를 검사한다(값은 풀지 않고 이름만 본다). 다음이면 AgentRefused:
    두 변수가 없거나 상대 경로, 열쇠 파일이나 저장 파일이 원래 보관소(환경 변수의 것과 기본 경로)와 같음(진짜 경로나
장치·inode가 같음, 하드 링크 포함),
    열쇠 확인값(`key_id`)이 원래 보관소의 것과 같음(원래 열쇠를 함께 쓰는 나눈 파일), 파일이 없거나 보통 파일이
    아니거나 권한이 600보다 넓음, allowed_names가 비었음, 저장 파일에 allowed_names 밖의 이름이 있거나 이름이 하나도 없음.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    allowed = frozenset(allowed_names)
    if not allowed:
        raise AgentRefused("the names allowed in the agent key store are not given")
    key_file = _absolute(environ, AGENTS_KEY_FILE_ENV)
    store_file = _absolute(environ, AGENTS_STORE_FILE_ENV)
    defaults = {name: value for name, value in environ.items() if name not in (KEY_FILE_ENV, STORE_FILE_ENV)}
    mains = (SecretPaths.from_env(environ), SecretPaths.from_env(defaults))
    for main in mains:
        for own, other in ((key_file, main.key_file), (store_file, main.store_file), (key_file, main.store_file),
                           (store_file, main.key_file)):
            if _real(own) == _real(other) or _same_file(own, other):
                raise AgentRefused("the agent key store must not be the main secret store")
    for path in (key_file, store_file):
        _require_private(path)
    names, key_id = _store_names(store_file)
    if set(names) - allowed or not names:
        raise AgentRefused("the agent key store may hold only the allowed LLM key names")
    for main in mains:
        main_id = _main_key_id(main.store_file)
        if main_id is not None and main_id == key_id:
            raise AgentRefused("the agent key store must have its own key file")
    return SecretPaths(key_file=key_file, store_file=store_file)


def _absolute(environ: Mapping[str, str], name: str) -> Path:
    value = environ.get(name, "").strip()
    if not value:
        raise AgentRefused(f"{name} is not set")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise AgentRefused(f"{name} must be an absolute path")
    return path


def _same_file(first: Path, second: Path) -> bool:
    # 하드 링크나 다른 이름으로 같은 파일을 가리키는지(장치와 inode로 견줌). 없으면 같지 않다.
    try:
        one, two = os.stat(first), os.stat(second)
    except OSError:
        return False
    return (one.st_dev, one.st_ino) == (two.st_dev, two.st_ino)


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _require_private(path: Path) -> None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        raise AgentRefused(f"{path.name} of the agent key store cannot be read") from None
    if not stat.S_ISREG(info.st_mode):
        raise AgentRefused(f"{path.name} of the agent key store is not a regular file")
    if info.st_mode & 0o077:
        raise AgentRefused(f"{path.name} of the agent key store must be readable by its owner only (600)")


def _store_names(path: Path) -> tuple[tuple[str, ...], object]:
    try:
        content = read_json(path, _STORE_MAX_BYTES)
    except AgentFileError:
        raise AgentRefused(f"{path.name} of the agent key store is broken") from None
    if not isinstance(content, dict) or not isinstance(content.get("entries"), dict):
        raise AgentRefused(f"{path.name} of the agent key store is broken")
    return tuple(content["entries"]), content.get("key_id")


def _main_key_id(path: Path) -> object | None:
    try:
        content = read_json(path, _STORE_MAX_BYTES)
    except AgentFileError:
        return None
    if not isinstance(content, dict):
        return None
    return content.get("key_id")
