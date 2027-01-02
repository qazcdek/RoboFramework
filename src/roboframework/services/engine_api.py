"""엔진 API를 매매 컨테이너와 같은 폴더로 띄우는 호스트 명령: `engine-api check`와 `engine-api run`.

데스크톱 앱이 자식 프로세스로 부른다. 띄우기 전에 계좌 폴더, 위험 관리 설정, 목표 폴더가
도는 매매 컨테이너가 붙인 호스트 폴더와 같은지 보고, 다르면 띄우지 않는다. 엔진 API의 코드는
가져오지 않는다(확인에는 웹 서버 묶음이 필요 없다). 긴급 정지가 매매에 닿는지는 `mount_reach`가 본다.

@doc: knowledge/semantic/design/Deploy.md#17-엔진-api-띄우기
"""

import fcntl
import json
import os
import posixpath
import socket
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from roboframework.api.settings import LIVE_PATHS, ApiSettings
from roboframework.risk.limits import RiskSettingsError, load_settings
from roboframework.services.mount_reach import (
    NO, UNKNOWN, YES, ContainerView, HostView, InspectError, inspect_template, parse_inspected, reach_problems, WHERE,
)  # fmt: skip
from roboframework.trading.accounts import AccountPaths

if TYPE_CHECKING:
    from roboframework.api.live_accounts import LiveAccountView

DEFAULT_PORT = 8731
HOST = "127.0.0.1"
TRADING_PROJECT = "roboframework-trading"
LIVE_TRADING_PROJECT = "roboframework-trading-live"
TRADING_SERVICE = "trading"
DEFAULT_RISK_NAME = "risk.toml"
DOCKER_TIMEOUT_SECONDS = 30.0

# deploy/setup.sh가 이 글로 경고를 가린다.
UNVERIFIED_TEXT = "긴급 정지가 매매 컨테이너에 닿는지 끝까지 확인하지 못함"

EXIT_OK = 0
EXIT_BAD_SETTINGS = 2
EXIT_RUNNING = 3
EXIT_PORT_IN_USE = 4
EXIT_MISMATCH = 5

TRADING_DIR = "ROBOFRAMEWORK_TRADING_DIR"
TARGETS_DIR = "ROBOFRAMEWORK_TARGETS_DIR"
RISK_DIR = "ROBOFRAMEWORK_RISK_DIR"
RISK_NAME = "ROBOFRAMEWORK_RISK_SETTINGS_NAME"
RISK_SETTINGS = "ROBOFRAMEWORK_RISK_SETTINGS"
DATA_DIR = "ROBOFRAMEWORK_DATA_DIR"
# 경로가 아닌 값과 키 저장소의 경로. 키의 값은 넘기지 않는다.
PASSED_TEXT = ("SUPABASE_URL",)
PASSED_PATHS = (
    "ROBOFRAMEWORK_SECRETS_FILE",
    "ROBOFRAMEWORK_SECRETS_KEY_FILE",
    "ROBOFRAMEWORK_SUPABASE_SESSION",
)
# 모델 관리 화면(M4-T4, EngineApi.md 2.17)과 에이전트 화면(2.26, 끝의 폴더)만 쓰는 값. 없으면 넘기지 않는다. 틀리거나 셸과 다르면
# 엔진 API를 막지 않고 그 값만 빼고 경고한다. 막으면 앱의 긴급 정지까지 못 쓴다(17.2).
# 목표 폴더(ROBOFRAMEWORK_TARGETS_DIR)는 매매 컨테이너와 견주는 값으로 따로 넘긴다.
JOURNAL_DIR = "ROBOFRAMEWORK_JOURNAL_DIR"
ALLOCATION_TRIAL = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
# 후보의 한눈 보기(EngineApi.md 2.17.1)가 읽는 연구 설정 파일. 확인 장부 둘은 아래의 폴더들에 있다.
RESEARCH_SETTINGS = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
MODEL_FOLDERS = (
    JOURNAL_DIR,
    "ROBOFRAMEWORK_ALLOCATION_DIR",
    "ROBOFRAMEWORK_HOLDOUT_DIR",
    "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_AGENTS_DIR",
)
MODEL_NAMES = (*MODEL_FOLDERS, RESEARCH_SETTINGS, ALLOCATION_TRIAL)
# 서비스마다 나눈 키 저장 파일의 경로(4.1.2). 비밀 값이 아니다. 키 화면의 split-secrets가 서비스가 읽는
# 자리에 파일을 만들게 넘긴다. 아직 없어도 되고, 틀리면 모델 화면 값처럼 빼고 경고만 한다.
SERVICE_SECRET_FILES = tuple(
    f"ROBOFRAMEWORK_{service}_SECRETS_FILE" for service in ("COLLECTION", "TRADING", "TELEGRAM", "REALTIME")
)
OPTIONAL_NAMES = (*MODEL_NAMES, *SERVICE_SECRET_FILES)
COMPARED = (TRADING_DIR, TARGETS_DIR, RISK_DIR, RISK_NAME, DATA_DIR)
# 어느 .env로 떴는지 엔진 API에 알린다. `/v1/engine-check`가 같은 파일로 다시 견준다(19.4).
ENGINE_ENV_FILE = "ROBOFRAMEWORK_ENGINE_ENV_FILE"
# 엔진 API가 읽는, 키가 아닌 이름. `check --show-passed`는 이것의 값만 낸다(19.3).
KNOWN_NAMES = (
    *COMPARED, RISK_SETTINGS, *OPTIONAL_NAMES, *PASSED_PATHS, *PASSED_TEXT, ENGINE_ENV_FILE,
    "ROBOFRAMEWORK_ACCOUNT", "ROBOFRAMEWORK_DOCKER_CLEANUP_LOG", "ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS",
    "ROBOFRAMEWORK_LLM_DIR", "ROBOFRAMEWORK_TRADE_GATE_DIR",
)  # fmt: skip
_ENGINE_PREFIXES = ("ROBOFRAMEWORK_", "SUPABASE_", "KIS_", "TELEGRAM_", "DART_", "DATA_GO_KR_", "GEMINI_")
DAEMON_OFF_MARKS = ("Cannot connect to the Docker daemon", "Is the docker daemon running")


class SettingsError(ValueError):
    """띄울 수 없는 설정(종료 코드 2).

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """


def read_env_file(path: Path) -> dict[str, str]:
    """환경 변수 파일을 실행하지 않고 읽는다. setup.sh의 `env_value`와 같은 규칙, 같은 이름은 마지막 줄.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    return parse_env(path.read_text(encoding="utf-8"))


def parse_env(text: str, wanted: Callable[[str], bool] | None = None) -> dict[str, str]:
    """환경 변수 파일의 글을 읽는다. wanted를 주면 이름마다 먼저 물어, 거짓인 줄은 값을 읽지 않고 버린다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.rstrip("\r").lstrip(" \t")
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[len("export") :].lstrip(" \t")
        name, sep, value = line.partition("=")
        if not sep or not name or not (name[0].isalpha() or name[0] == "_"):
            continue
        if not all(char.isalnum() or char == "_" for char in name):
            continue
        if wanted is not None and not wanted(name):
            continue
        if value[:1] in ("'", '"'):
            mark, rest = value[0], value[1:]
            end = rest.find(mark)
            value = rest if end < 0 else rest[:end]
        else:
            if value.startswith("#"):
                value = ""
            for cut in (" #", "\t#"):
                index = value.find(cut)
                if index >= 0:
                    value = value[:index]
            value = value.rstrip(" \t")
        values[name] = value
    return values


@dataclass
class ApiPlan:
    """엔진 API에 넘길 값과 확인 결과.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """

    trading_dir: Path | None = None
    risk_dir: Path | None = None
    risk_name: str = DEFAULT_RISK_NAME
    targets_dir: Path | None = None
    data_dir: Path | None = None
    passed: dict[str, str] = field(default_factory=dict)
    container: str = "not_running"
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 까닭의 이름과 그 뜻(17.5). 글을 읽어 가르지 않게 한다.
    findings: dict[str, str | None] = field(default_factory=dict)
    compared: int = 0
    accounts: dict[str, Any] | None = None
    live_signature: str | None = None
    paper_auto: dict[str, str | None] | None = None
    live_check_failed: bool = False

    def find(self, code: str, reach: str | None, problem: str | None = None, *, warning: str | None = None) -> None:
        """까닭 하나를 적는다. problem은 띄우지 않는 까닭, warning은 띄우되 알릴 것이다."""
        self.findings.setdefault(code, reach)
        if problem is not None:
            self.problems.append(problem)
        if warning is not None and warning not in self.warnings:
            self.warnings.append(warning)

    @property
    def stop_reach(self) -> str:
        """긴급 정지가 매매에 닿는가: `yes`, `no`, `unknown`. 끝까지 본 컨테이너가 있을 때만 `yes`다."""
        found = set(self.findings.values())
        if NO in found:
            return NO
        return UNKNOWN if UNKNOWN in found or not self.compared else YES

    @property
    def risk_settings(self) -> Path | None:
        return None if self.risk_dir is None else self.risk_dir / self.risk_name

    def api_environment(self) -> dict[str, str]:
        """엔진 API에 더할 환경 변수."""
        found = dict(self.passed)
        for name, value in (
            (TRADING_DIR, self.trading_dir),
            (RISK_SETTINGS, self.risk_settings),
            (TARGETS_DIR, self.targets_dir),
            (DATA_DIR, self.data_dir),
        ):
            if value is not None:
                found[name] = str(value)
        return found

    def settings_mapping(self) -> dict[str, str | None]:
        def text(path: Path | None) -> str | None:
            return None if path is None else str(path)

        return {
            "trading_dir": text(self.trading_dir),
            "risk_settings": text(self.risk_settings),
            "targets_dir": text(self.targets_dir),
            "data_dir": text(self.data_dir),
        }


Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def run_docker(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """docker를 셸 없이 부른다. 없으면 FileNotFoundError.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    return subprocess.run(  # 인자 목록으로 부르고 셸을 쓰지 않는다
        ["docker", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=DOCKER_TIMEOUT_SECONDS,
    )


def plan_api(
    file_values: Mapping[str, str], shell: Mapping[str, str], *, home: Path, docker: Runner, proc: Path = Path("/proc")
) -> ApiPlan:
    """값을 정하고 도는 매매 컨테이너와 견준다. 설정 오류는 SettingsError다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    plan = ApiPlan()

    def value(name: str) -> str:
        from_shell = shell.get(name, "").strip()
        from_file = file_values.get(name, "").strip()
        if from_shell and from_file and from_shell != from_file:
            plan.find(
                "shell_conflict", UNKNOWN,
                f"셸의 {name}({from_shell})와 환경 변수 파일의 값({from_file})이 다르다. "
                "매매 컨테이너가 어느 값으로 떴는지 알 수 없으니 한쪽을 지운다."
            )
        return from_shell or from_file

    def path(name: str) -> Path | None:
        text = value(name)
        if not text:
            return None
        found = Path(home / text[2:]) if text.startswith("~/") else Path(text)
        if text == "~":
            found = home
        if not found.is_absolute():
            raise SettingsError(f"{name} must be an absolute path, got {text}")
        return found

    plan.trading_dir = path(TRADING_DIR)
    if plan.trading_dir is None:
        raise SettingsError(f"{TRADING_DIR} is not set")
    if not plan.trading_dir.is_dir():
        raise SettingsError(f"{TRADING_DIR} {plan.trading_dir} is not a folder")
    plan.targets_dir = path(TARGETS_DIR)
    plan.risk_dir = path(RISK_DIR)
    plan.risk_name = value(RISK_NAME) or DEFAULT_RISK_NAME
    plan.data_dir = path(DATA_DIR)
    for name in PASSED_TEXT:
        if text := value(name):
            plan.passed[name] = text
    for name in PASSED_PATHS:
        if (found := path(name)) is not None:
            plan.passed[name] = str(found)
    _plan_model_values(plan, file_values, shell, home)
    shell_risk = shell.get(RISK_SETTINGS, "").strip()
    if shell_risk and (plan.risk_settings is None or Path(shell_risk) != plan.risk_settings):
        plan.find(
            "shell_conflict", UNKNOWN,
            f"셸의 {RISK_SETTINGS}({shell_risk})가 {RISK_DIR}/{RISK_NAME}의 파일"
            f"({plan.risk_settings})과 다르다. 셸의 값을 지운다."
        )
    if plan.risk_dir is None:
        plan.find(
            "no_risk_settings", UNKNOWN, warning=f"{RISK_DIR}가 없어 엔진 API의 긴급 정지가 매매 서비스에 닿지 않는다."
        )
    if JOURNAL_DIR not in plan.passed:
        plan.warnings.append(f"{JOURNAL_DIR}를 넘기지 않아 모델 관리 화면이 실험 기록을 읽지 못한다.")
    _compare_container(plan, docker, proc)
    _compare_live(plan, file_values, shell, home, docker, proc)
    return plan


def _plan_model_values(
    plan: ApiPlan, file_values: Mapping[str, str], shell: Mapping[str, str], home: Path
) -> None:
    """모델 화면만 쓰는 값과 나눈 키 파일의 경로를 넘길지 정한다. 틀린 값은 빼고 경고만 한다."""
    for name in OPTIONAL_NAMES:
        from_shell = shell.get(name, "").strip()
        from_file = file_values.get(name, "").strip()
        if from_shell and from_file and from_shell != from_file:
            plan.warnings.append(
                f"셸의 {name}({from_shell})와 환경 변수 파일의 값({from_file})이 달라 넘기지 않는다. "
                "엔진 API는 그대로 띄운다."
            )
            continue
        text = from_shell or from_file
        if not text:
            continue
        if name == ALLOCATION_TRIAL:
            if text.isascii() and text.isdigit() and int(text) > 0:
                plan.passed[name] = text
            else:
                plan.warnings.append(f"{name}={text!r}가 양의 정수가 아니어서 넘기지 않는다.")
            continue
        found = home if text == "~" else Path(home / text[2:]) if text.startswith("~/") else Path(text)
        if not found.is_absolute():
            plan.warnings.append(f"{name}={text!r}가 절대 경로가 아니어서 넘기지 않는다.")
        elif name in SERVICE_SECRET_FILES:
            plan.passed[name] = str(found)  # 아직 없어도 된다. split-secrets가 만든다.
        elif name == RESEARCH_SETTINGS:
            if found.is_file():
                plan.passed[name] = str(found)
            else:
                plan.warnings.append(f"{name}의 파일 {found}가 없어 넘기지 않는다.")
        elif not found.is_dir():
            plan.warnings.append(f"{name}의 폴더 {found}가 없어 넘기지 않는다.")
        else:
            plan.passed[name] = str(found)


def _compare_container(plan: ApiPlan, docker: Runner, proc: Path) -> None:
    labels = [
        "--filter",
        f"label=com.docker.compose.project={TRADING_PROJECT}",
        "--filter",
        f"label=com.docker.compose.service={TRADING_SERVICE}",
    ]
    host = _host_view(plan)
    try:
        # 멈췄거나 만들어지기만 한 것도 찾는다. 되살아나면 만들 때의 폴더를 그대로 본다(17.2).
        listed = docker(["container", "ls", "--all", "--quiet", "--no-trunc", *labels])
    except FileNotFoundError:
        plan.container = "no_docker"
        _nothing_to_compare(plan, host, "no_docker")
        return
    except (OSError, subprocess.TimeoutExpired) as error:
        _unreachable(plan, f"매매 컨테이너를 볼 수 없다: {error}")
        return
    if listed.returncode != 0:
        if any(mark in listed.stderr for mark in DAEMON_OFF_MARKS):
            plan.container = "daemon_off"
            plan.warnings.append(
                "Docker가 꺼져 있어 매매 컨테이너와 폴더를 견주지 못했다. Docker가 켜지면 옛 폴더로 "
                "만든 매매 컨테이너가 되살아날 수 있으니 켜진 뒤 다시 확인한다."
            )
            _nothing_to_compare(plan, host, "daemon_off")
            return
        _unreachable(plan, f"매매 컨테이너를 볼 수 없다: {_last_line(listed.stderr)}")
        return
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not ids:
        plan.container = "not_running"
        _nothing_to_compare(plan, host, "no_container")
        return
    states = []
    for container in ids:
        try:
            states.append(_compare_one(plan, host, docker, container, proc))
        except InspectError as error:
            _unreachable(plan, str(error))
            return
        plan.compared += 1
    plan.container = "running" if "running" in states else "stopped"
    if plan.stop_reach == UNKNOWN and not plan.problems:
        # 컨테이너는 있으나 끝까지 보지 못했다. 앱은 running과 stopped만 "같다"로 본다(17.5).
        plan.container = "unverified"


def _host_view(plan: ApiPlan) -> HostView | None:
    """엔진 API가 쓸 폴더와, 한도 파일이 정한 정지 파일. 위험 관리 폴더가 없으면 None이다."""
    if plan.risk_settings is None or plan.risk_dir is None:
        return None
    try:
        halt_file = load_settings(plan.risk_settings).halt_file
        # 절대 경로로 적었는지는 합친 경로로 알 수 없어 적힌 글을 본다.
        written = tomllib.loads(plan.risk_settings.read_text(encoding="utf-8")).get("halt_file")
        host = HostView(plan.risk_dir, plan.risk_name, halt_file, None if written is None else str(written))
        host.own_problems()  # 정지 파일의 자리를 볼 권한이 없으면 여기서 드러난다
    except (RiskSettingsError, OSError, ValueError):
        plan.find(
            "risk_settings_unreadable", UNKNOWN,
            warning=f"위험 관리 설정 {plan.risk_settings}를 읽지 못해 긴급 정지가 매매에 닿는지 모른다.",
        )
        return HostView(plan.risk_dir, plan.risk_name)
    return host


def _nothing_to_compare(plan: ApiPlan, host: HostView | None, code: str) -> None:
    plan.find(code, UNKNOWN)
    if host is not None:
        # 막지 않는다. 컨테이너를 만들면 닿지 않을 설정이라고만 알린다.
        plan.warnings.extend(text for _, text in host.own_problems())


def _unreachable(plan: ApiPlan, problem: str) -> None:
    plan.container = "unreachable"
    plan.find("docker_unreachable", UNKNOWN, problem)


def _inspect(docker: Runner, container: str) -> ContainerView:
    try:
        inspected = docker(["container", "inspect", "--format", inspect_template(), container])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InspectError(f"매매 컨테이너를 볼 수 없다: {error}") from None
    if inspected.returncode != 0:
        raise InspectError(f"매매 컨테이너를 볼 수 없다: {_last_line(inspected.stderr)}")
    return parse_inspected(container, inspected.stdout)


def _compare_one(plan: ApiPlan, host: HostView | None, docker: Runner, container: str, proc: Path) -> str:
    """컨테이너 하나를 견주고 상태를 돌려준다. 읽지 못했으면 InspectError다."""
    view = _inspect(docker, container)
    assert plan.trading_dir is not None
    problems = reach_problems(view, host, plan.trading_dir, proc)
    if view.pid:
        # 보는 사이에 다시 뜬 컨테이너의 옛 프로세스를 본 것이면 한 번 다시 한다.
        after = _inspect(docker, container)
        if after.life != view.life:
            view = after
            problems = reach_problems(view, host, plan.trading_dir, proc)
            if _inspect(docker, container).life != view.life:
                problems.append(("mounts_unreadable", UNKNOWN, f"보는 사이에 {WHERE}가 거듭 바뀌어 확인하지 못했다."))
    where = "매매 컨테이너" if view.state == "running" else f"멈춘 매매 컨테이너({view.state or '상태 모름'})"
    for code, reach, text in problems:
        text = text.replace(WHERE, where)
        if reach == NO:
            plan.find(code, reach, text)
        else:
            plan.find(code, reach, warning=text)
    targets = view.source("/targets")
    if targets is not None and (plan.targets_dir is None or not _same(plan.targets_dir, Path(targets))):
        # 목표 폴더는 긴급 정지와 상관없으므로 reach를 바꾸지 않는다.
        plan.find(
            "targets_differs", None,
            f"{where}의 /targets는 {targets}인데 엔진 API의 {TARGETS_DIR}는 {plan.targets_dir}다.",
        )
    data = view.source("/data")
    if data is not None and (plan.data_dir is None or not _same(plan.data_dir, Path(data))):
        plan.warnings.append(f"{where}의 /data는 {data}인데 엔진 API는 {plan.data_dir}다.")
    seen = _check_live_mount(view, plan.trading_dir, "/trading", "auto_trading.json", "paper_trading", proc)
    if plan.paper_auto is None or _REACH_ORDER[seen["status"]] > _REACH_ORDER[plan.paper_auto["status"]]:
        plan.paper_auto = seen
    return "running" if view.state == "running" else "stopped"


_REACH_ORDER = {"same": 0, "unknown": 1, "different": 2}


def _reach(status: str, code: str | None = None) -> dict[str, Any]:
    return {"status": status, "code": code}


def _compare_live(
    plan: ApiPlan, file_values: Mapping[str, str], shell: Mapping[str, str], home: Path, docker: Runner, proc: Path,
) -> None:
    """실전의 접속 정보는 읽지 않고, 정지와 스위치가 쓰는 파일의 위치만 견준다."""
    assert plan.trading_dir is not None
    values: dict[str, Path] = {}
    for field_name, variable in LIVE_PATHS.items():
        text = shell.get(variable, "").strip() or file_values.get(variable, "").strip()
        if text:
            values[field_name] = (home / text[2:] if text.startswith("~/") else home if text == "~" else Path(text))
            plan.passed[variable] = str(values[field_name])
    settings = ApiSettings(trading_dir=plan.trading_dir, risk_settings=plan.risk_settings, **values)
    ids = _live_containers(docker)
    if not values:
        if ids:
            plan.find("live_not_given", NO, warning="실전 매매 컨테이너가 있으나 엔진 API에 실전의 자리를 주지 않았다.")
            plan.live_check_failed = True
        return

    from roboframework.api.live_accounts import LiveAccountView

    live = LiveAccountView(settings)
    halt, auto = _live_reaches(live, ids, docker, proc)
    reach = {YES: "same", NO: "different", UNKNOWN: "unknown"}[plan.stop_reach]
    cause = next((code for code, value in plan.findings.items() if value == plan.stop_reach), None)
    plan.accounts = {
        "paper": {"halt": _reach(reach, cause), "auto_trading": plan.paper_auto or _reach("unknown", "no_container")},
        "live": {"halt": halt, "auto_trading": auto},
    }
    plan.live_signature = settings.live_path_signature
    if halt["code"] is not None:
        plan.find(halt["code"], NO if halt["status"] == "different" else UNKNOWN,
                  warning="실전 긴급 정지의 도달을 확인하지 못했다. ROBOFRAMEWORK_LIVE_HALT_DIR와 매매 컨테이너를 확인한다.")
    if auto["code"] is not None:
        plan.find(auto["code"], None,
                  warning="실전 자동 투자 끄기의 도달을 확인하지 못했다. ROBOFRAMEWORK_LIVE_TRADING_DIR를 확인한다.")
    plan.live_check_failed = (
        halt["status"] == "different" or auto["status"] == "different" or auto["code"] == "live_trading_missing"
    )


def _live_containers(docker: Runner) -> list[str] | None:
    try:
        listed = docker(["container", "ls", "--all", "--quiet", "--no-trunc",
                         "--filter", f"label=com.docker.compose.project={LIVE_TRADING_PROJECT}",
                         "--filter", f"label=com.docker.compose.service={TRADING_SERVICE}"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    return listed.stdout.split() if listed.returncode == 0 else None


def _live_reaches(live: "LiveAccountView", ids: list[str] | None, docker: Runner, proc: Path) -> tuple[dict, dict]:
    place = live.halt_path()
    paths, _ = live.switch_paths()
    halt = _reach("different", "live_halt_missing") if place is None else None
    if live.halt_shared():
        halt = _reach("different", "live_halt_shared")
    auto = _reach("unknown", "live_trading_missing") if paths is None else None
    if not ids or (halt is not None and auto is not None):
        missing = "live_trading_missing" if ids == [] else "live_container_unreadable"
        return halt or _reach("unknown", missing), auto or _reach("unknown", missing)
    halts, switches = [], []
    for container in ids:
        try:
            view = _inspect(docker, container)
            seen_halt, seen_auto = _live_view(view, place, paths, proc, halt, auto)
            if view.pid and _inspect(docker, container).life != view.life:
                seen_halt = halt or _reach("unknown", "live_container_changed")
                seen_auto = auto or _reach("unknown", "live_container_changed")
        except InspectError:
            seen_halt = halt or _reach("unknown", "live_container_unreadable")
            seen_auto = auto or _reach("unknown", "live_container_unreadable")
        halts.append(seen_halt)
        switches.append(seen_auto)
    def least_confirmed(results: list[dict]) -> dict:
        return max(results, key=lambda item: _REACH_ORDER[item["status"]])

    return least_confirmed(halts), least_confirmed(switches)


def _live_view(
    view: ContainerView, place: Path | None, paths: AccountPaths | None, proc: Path,
    halt: dict | None, auto: dict | None,
) -> tuple[dict, dict]:
    if halt is None:
        assert place is not None
        try:
            inside = view.environ["ROBOFRAMEWORK_RISK_SETTINGS"]
            risk = view.source("/risk")
            if risk is None or posixpath.dirname(inside) != "/risk" or view.deepest(inside) != "/risk":
                raise ValueError("risk settings are not mounted as expected")
            written = tomllib.loads((Path(risk) / posixpath.basename(inside)).read_text(encoding="utf-8")).get("halt_file", "HALT")
            if not isinstance(written, str) or posixpath.normpath(posixpath.join("/risk", written)) != "/risk/halt/HALT":
                halt = _reach("different", "live_halt_differs")
            else:
                halt = _check_live_mount(view, place.parent, "/risk/halt", "HALT", "live_halt", proc)
        except (KeyError, ValueError, OSError):
            halt = _reach("unknown", "live_risk_unreadable")
    if auto is None:
        assert paths is not None
        auto = _check_live_mount(view, paths.folder, "/trading", "auto_trading.json", "live_trading", proc)
    return halt, auto


def _check_live_mount(
    view: ContainerView, folder: Path, inside: str, filename: str, code: str, proc: Path,
) -> dict[str, Any]:
    source = view.source(inside)
    file_inside = f"{inside}/{filename}"
    if source is None or not _same(folder, Path(source)) or view.deepest(file_inside) != inside:
        return _reach("different", f"{code}_differs")
    if inside == "/trading" and view.environ.get(TRADING_DIR) != inside:
        return _reach("different", f"{code}_differs")
    try:
        if (folder / filename).is_symlink():
            return _reach("different", f"{code}_differs")
        if view.pid or view.state == "running":
            process = proc / str(view.pid)
            if not view.pid or view.number not in (process / "cgroup").read_text(encoding="utf-8", errors="replace"):
                return _reach("unknown", f"{code}_unreadable")
            mounted = process / "root" / inside.lstrip("/")
            if not folder.samefile(mounted):
                return _reach("different", f"{code}_differs")
    except OSError:
        return _reach("unknown", f"{code}_unreadable")
    return _reach("same")


def _same(left: Path, right: Path) -> bool:
    return os.path.realpath(left) == os.path.realpath(right)


def _settled_python(python: str) -> str:
    """`<엔진 폴더>/current/bin/python`이면 current만 푼 경로. 업데이트로 링크가 바뀌어도 처음의 환경을 쓴다(19.2).

    파이썬 자신의 링크는 풀지 않는다. 풀면 가상 환경을 잃는다.
    """
    path = Path(python)
    if len(path.parents) > 2 and path.parents[1].name == "current" and path.parents[1].is_symlink():
        return str(path.parents[1].resolve() / path.parent.name / path.name)
    return python


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no message"


def api_running(token_file: Path) -> bool:
    """같은 토큰 파일의 엔진 API가 떠 있는지 잠금 파일로 본다. 잠금 파일을 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    lock = token_file.with_name(token_file.name + ".lock")
    try:
        handle = open(lock, "rb")  # noqa: SIM115
    except FileNotFoundError:
        return False
    with handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return False


def port_free(port: int, host: str = HOST) -> bool:
    """그 주소와 포트에 지금 묶을 수 있는지 본다(엔진 API처럼 SO_REUSEADDR).

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


Execute = Callable[[list[str], dict[str, str]], None]


def exec_api(argv: list[str], environment: dict[str, str]) -> None:
    """엔진 API를 이 프로세스에서 실행한다(돌아오지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    os.execve(argv[0], argv, environment)


def run_cli(
    action: str,
    *,
    env_file: Path | None,
    port: int,
    as_json: bool,
    environ: Mapping[str, str],
    docker: Runner = run_docker,
    execute: Execute = exec_api,
    is_running: Callable[[Path], bool] = api_running,
    is_port_free: Callable[[int], bool] = port_free,
    python: str = sys.executable,
    proc: Path = Path("/proc"),
    show_passed: bool = False,
    out: TextIO | None = None,
) -> int:
    """`engine-api check|run`을 돌려 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    stream = sys.stdout if out is None else out
    body: dict[str, Any] = {"state": "bad_settings", "port": port, "token_file": None,
                            "settings": None, "container": None, "problems": [], "warnings": [],
                            "stop_reach": UNKNOWN, "findings": []}
    home = Path(environ.get("HOME") or Path.home())
    try:
        file_values = read_env_file(env_file) if env_file is not None else {}
    except (OSError, UnicodeDecodeError) as error:
        body["problems"] = [f"환경 변수 파일 {env_file}을 읽을 수 없다: {error}"]
        return _emit(stream, as_json, body, EXIT_BAD_SETTINGS)
    try:
        plan = plan_api(file_values, environ, home=home, docker=docker, proc=proc)
    except SettingsError as error:
        body["problems"] = [str(error)]
        return _emit(stream, as_json, body, EXIT_BAD_SETTINGS)
    assert plan.trading_dir is not None
    token_file = plan.trading_dir / "api" / "token"
    body.update(
        token_file=str(token_file),
        settings=plan.settings_mapping(),
        container=plan.container,
        problems=plan.problems,
        warnings=plan.warnings,
        stop_reach=plan.stop_reach,
        findings=[{"code": code, "reach": reach} for code, reach in plan.findings.items()],
    )
    # 셸의 모델 화면 값과 나눈 키 파일 경로는 확인한 것(api_environment)만 넘긴다.
    if plan.accounts is not None:
        body["accounts"] = plan.accounts
        body["live_signature"] = plan.live_signature
    inherited = {name: text for name, text in environ.items() if name not in (*OPTIONAL_NAMES, *LIVE_PATHS.values(), ENGINE_ENV_FILE)}
    environment = {**inherited, **plan.api_environment()}
    if env_file is not None:
        environment[ENGINE_ENV_FILE] = os.path.abspath(env_file)
    if show_passed:
        body["passed"] = _passed(environment, plan.trading_dir)
    if plan.problems or (action == "check" and plan.live_check_failed):
        body["state"] = "mismatch"
        return _emit(stream, as_json, body, EXIT_MISMATCH)
    if is_running(token_file):
        body["state"] = "running"
        return _emit(stream, as_json, body, EXIT_OK if action == "check" else EXIT_RUNNING)
    if not is_port_free(port):
        body["state"] = "port_in_use"
        body["problems"] = [f"{HOST}:{port}을 다른 프로그램이 쓴다."]
        return _emit(stream, as_json, body, EXIT_PORT_IN_USE)
    body["state"] = "ready"
    _emit(stream, as_json, body, EXIT_OK)
    if action == "check":
        return EXIT_OK
    stream.flush()
    argv = [_settled_python(python), "-m", "roboframework.api", "--host", HOST, "--port", str(port)]
    execute(argv, environment)
    return EXIT_OK


def _passed(environment: Mapping[str, str], trading_dir: Path) -> dict[str, str]:
    """엔진 API가 받을 값과 기본 자리로 정해지는 경로. 까는 도구가 두 환경을 견준다(19.3).

    모르는 이름은 키일 수 있어 값을 내지 않는다.
    """
    from roboframework.secrets import SecretPaths
    from roboframework.services.docker_cleanup import CleanupPaths

    found = {
        name: value if name in KNOWN_NAMES else "(있음)"
        for name, value in environment.items()
        if name.startswith(_ENGINE_PREFIXES) and value.strip()
    }
    cleanup, account = CleanupPaths.from_env(environment), AccountPaths(trading_dir)
    session = account.session_file(environment) or account.supabase_session_file
    places = {"세션 파일": session, "Docker 정리 설정": cleanup.settings_file, "Docker 정리 기록": cleanup.log_file,
              "단위 폴더": cleanup.unit_dir}  # fmt: skip
    try:
        secrets = SecretPaths.from_env(environment)
        places |= {"키 저장소": secrets.store_file, "열쇠 파일": secrets.key_file}
    except ValueError:
        found["키 저장소"] = "(틀린 경로)"
    return found | {name: str(path) for name, path in places.items()}


def _emit(stream: TextIO, as_json: bool, body: Mapping[str, Any], code: int) -> int:
    if as_json:
        stream.write(json.dumps(body, ensure_ascii=False) + "\n")
        return code
    detail, action = _text(body)
    stream.write(detail + "\n")
    if action:
        stream.write(f"-> {action}\n")
    return code


def _text(body: Mapping[str, Any]) -> tuple[str, str]:
    warnings = " ".join(body["warnings"])
    state = body["state"]
    if state == "running":
        unsure = f", {UNVERIFIED_TEXT}" if body["container"] == "unverified" else ""
        return f"떠 있음 ({HOST}, 토큰 파일 {body['token_file']}{unsure})", warnings
    if state == "ready":
        where = {
            "running": "매매 컨테이너와 같은 폴더",
            "stopped": "멈춘 매매 컨테이너와 같은 폴더",
            "not_running": "매매 컨테이너가 돌지 않음",
            "no_docker": "docker가 없음",
            "daemon_off": "Docker가 꺼져 있음",
            "unverified": UNVERIFIED_TEXT,
        }.get(body["container"], body["container"])
        return f"떠 있지 않음. 앱이 띄운다({where}, 포트 {body['port']})", warnings
    if state == "port_in_use":
        return f"포트 {body['port']}을 다른 프로그램이 씀", "그 프로그램을 끄거나 다른 포트로 띄운다."
    if state == "mismatch":
        return "매매 컨테이너와 폴더가 달라 띄우지 않음", " ".join(body["problems"])
    return "설정이 틀려 띄울 수 없음", " ".join(body["problems"])
