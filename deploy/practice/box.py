"""실전 연습의 상자: 지어낸 증권사와 텔레그램, 봇, 목표, 매매를 나가는 길이 없는 네트워크 하나에 띄우고 모두 지운다.

이미지에 들지 않는 도구다. 저장소의 폴더에서 빈 환경으로만 부른다(부르는 법은 설계의 13.16).
진짜 계좌와 만나지 않게 하는 막(EngineLive.md 8.2.3)을 띄우기 앞과 뒤에 하나씩 보고, 하나라도 아니면 띄우지 않거나 지운다.

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
"""

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.allocation import KisCostModel
from roboframework.backtest import ResearchSettings
from roboframework.market import Market
from roboframework.secrets import LIVE_ORDER_NAMES, SecretError, SecretPaths, SecretStore
from roboframework.services.live_check import _read_mounts
from roboframework.services.live_start import WATCH_FILE
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.storage import RawDailyBarStore
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_commands import read_image_release
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.practice import (
    KEY_FILE, MARK_FILE, PAPER_FOLDER, PERMIT_FOLDER, PRACTICE_ACCOUNT, PRACTICE_APP_KEY, RUNS_FOLDER, STORE_FILE, PracticeRefused,
    require_box,
)  # fmt: skip

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LIVE_FILE = ROOT / "deploy" / "compose.trading-live.yaml"
SERVERS = ROOT / "tests" / "rehearsal"
# 가짜 시계의 라이브러리. 사용자가 뿌리에 넣고, 재어 본 바로 그 파일일 때만 쓴다.
CLOCK_LIBRARY = "libfaketime.so.1"
CLOCK_SHA256 = "f38066cb0a4a0bb6a8955c7cb48704ae3aec1b28a8e1ad45ba3db3429050cc40"
CLOCK_TODO = (
    "Debian의 libfaketime 0.9.10+2024-06-05+gba9ed5b2-0.6(amd64)을 `dpkg-deb -x`로 풀어 "
    f"{CLOCK_LIBRARY}을 뿌리에 복사한다(Deploy.md 13.16)"
)
# 모의의 아침 회차가 도는 때와 그 앞의 5분. 이때는 띄우지도 줄을 돌리지도 않고, 돌던 상자는 지운다.
# @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
QUIET = (clock_time(6, 55), clock_time(9, 10))
SEOUL = ZoneInfo("Asia/Seoul")
BOT_TOKEN = "PRACTICE-bot-token"
APP_SECRET = "PRACTICE-app-secret"
CHAT = 1_000_000_001
CASH = 3_000_000
SERVICES = ("fake-kis", "fake-telegram", "telegram", "targets", "trading")
# 한 번 부르고 끝내는 것: 확인용과, 지어낸 모의의 계좌를 보는 매매.
HELPERS = ("probe", "paper")
_PROFILES = [part for name in HELPERS for part in ("--profile", name)]
# 모의 증권사의 이름은 부른 컨테이너 자신을 가리킨다. 아무도 받지 않아 바로 끊긴다.
PAPER_NAME = "openapivts.koreainvestment.com"
NAMES = {"fake-kis": "openapi.koreainvestment.com", "fake-telegram": "api.telegram.org"}
# 모든 컨테이너에 이 값 그대로 있어야 한다.
PRACTICE_ENV = {
    "LD_PRELOAD": "/practice/faketime.so", "FAKETIME_TIMESTAMP_FILE": "/practice/clock/shift", "FAKETIME_NO_CACHE": "1",
    "FAKETIME_DONT_FAKE_MONOTONIC": "1", "SSL_CERT_FILE": "/practice/certs/practice-authority.pem",
    "SSL_CERT_DIR": "/practice/certs/no-certificates",
}  # fmt: skip
# 진짜 쪽의 구성에 있으면 안 되는 글(막 7).
REAL_SIDE_WORDS = ("live_release", "/practice", "LD_PRELOAD", "SSL_CERT_", "FAKETIME")
# 도는 동안 시계를 옮기면 안 되는 명령.
BUSY = ("roboframework.trading", "roboframework.experiments")
_LIVE_FOLDERS = {
    "TRADING_DIR": "live/account", "TELEGRAM_DIR": "live/telegram", "LIVE_LEDGER_DIR": "live/ledger",
    "LIVE_POLICY_POINTER": "live/pointer", "TARGETS_DIR": "live/targets", "TARGETS_MODELS_DIR": "live/models",
    "RISK_DIR": "live/risk", "LIVE_HALT_DIR": "live/halt", "RETRAIN_DIR": "live/retrain", "LIVE_PERMIT_DIR": PERMIT_FOLDER,
    "DATA_DIR": "data", "EXPERIMENTS_DIR": "experiments", "JOURNAL_DIR": "experiments/journal",
    "ALLOCATION_DIR": "experiments/allocations", "CONFIRMATION_DIR": "experiments/confirmations",
    "PORTFOLIO_CONFIRMATION_DIR": "experiments/portfolio_confirmations", "HOLDOUT_DIR": "experiments/holdout",
}  # fmt: skip
# 실전의 한도 파일은 계좌와 모든 한도를 적어야 읽힌다(EngineRisk.md 3.3).
_LIVE_LIMITS = """account = "live"
halt_file = "halt/HALT"
max_daily_loss = "0.03"
max_total_loss = "0.15"
max_order_value = "500000"
max_daily_order_value = "3600000"
max_position_weight = "0.20"
max_daily_order_count = 100
max_price_deviation = "0.05"
max_account_value = "3600000"
"""
_PLAIN_PATH = re.compile(r"/[A-Za-z0-9._/-]+")
_RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_WAIT_SECONDS = 90.0


class BoxRefused(Exception):
    """상자를 띄우지 않거나 줄을 돌리지 않는 까닭. 키의 값은 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """


class BoxTooLate(BoxRefused):
    """모의의 아침이 되었다. 도는 상자를 지우고 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """


# ---- 막 ----------------------------------------------------------------------------------


def quiet_problem(now: datetime) -> str | None:
    """모의의 아침 회차가 도는 때면 까닭. 진짜 시각으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    if QUIET[0] <= now.astimezone(SEOUL).time() < QUIET[1]:
        return f"{QUIET[0]:%H:%M}~{QUIET[1]:%H:%M}에는 모의투자가 돌므로 연습하지 않는다"
    return None


def key_problem(root: Path) -> str | None:
    """막 4: 뿌리의 열쇠로 풀리는 지어낸 실전 키 셋이 아니면 까닭. 남의 열쇠로 잠근 저장 파일이 여기서 걸린다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    store = SecretStore(SecretPaths(key_file=root / KEY_FILE, store_file=root / STORE_FILE))
    try:
        if set(store.names()) != set(LIVE_ORDER_NAMES):
            return "연습의 키 저장 파일에 실전 주문용 셋이 아닌 이름이 있거나 셋이 다 없다"
        values = store.get_together(LIVE_ORDER_NAMES)
    except (SecretError, OSError, ValueError) as error:
        return f"연습의 키 저장 파일을 이 뿌리의 열쇠로 풀 수 없다: {type(error).__name__}"
    if tuple(values[name] for name in LIVE_ORDER_NAMES) != (PRACTICE_APP_KEY, APP_SECRET, PRACTICE_ACCOUNT):
        return "연습의 키 저장 파일의 값이 지어낸 것이 아니다"
    return None


def mount_problem(root: Path, mounts: Sequence[tuple[Path, str, Path]] | None) -> str | None:
    """막 5: 뿌리나 그 안에 다른 곳을 붙인 자리가 있으면 까닭. 같은 디스크의 폴더를 붙인 것도 mountinfo에는 있다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    if mounts is None:
        return "붙인 자리의 목록을 읽을 수 없다"
    found = [place for place, _, _ in mounts if place.is_relative_to(root)]
    return f"뿌리에 다른 곳을 붙인 자리가 있다: {found[0]}" if found else None


def config_problems(config: Mapping[str, Any], root: Path) -> list[str]:
    """막 5와 6: 풀어 쓴 구성이 뿌리 밖의 것을 붙이거나, 나가는 길이 있는 네트워크를 쓰거나, 연습의 값이 빠졌으면 까닭 모두.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    problems = []
    networks = config.get("networks") or {}
    if set(networks) != {"default"} or (networks["default"] or {}).get("internal") is not True or networks["default"].get("external"):
        problems.append("나가는 길이 없는 네트워크 하나만 써야 한다")
    services = config.get("services") or {}
    if set(services) - set(HELPERS) != set(SERVICES):
        problems.append(f"서비스가 정한 것과 다르다: {', '.join(sorted(services))}")
    for name, service in services.items():
        refused = ("network_mode", "ports", "devices", "gpus", "privileged", "cap_add", "extra_hosts", "links", "external_links",
                   "dns", "env_file", "secrets", "configs", "pid", "ipc", "volumes_from", "container_name")  # fmt: skip
        if used := [key for key in refused if service.get(key)]:
            problems.append(f"{name}이 연습에서 쓰지 않는 것을 쓴다: {', '.join(used)}")
        if ((service.get("deploy") or {}).get("resources") or {}).get("reservations"):
            problems.append(f"{name}이 GPU를 쓴다")
        attached = service.get("networks") or {}
        if set(attached) != {"default"}:
            problems.append(f"{name}이 다른 네트워크에 붙는다")
        aliases = (attached.get("default") or {}).get("aliases") or []
        if aliases != ([NAMES[name]] if name in NAMES else [PAPER_NAME] if name == "paper" else []):
            problems.append(f"{name}의 네트워크 이름이 정한 것과 다르다")
        given = service.get("environment") or {}
        problems += [f"{name}의 {key}가 연습의 것이 아니다" for key, value in PRACTICE_ENV.items() if given.get(key) != value]
        for volume in service.get("volumes") or ():
            if volume.get("type") == "tmpfs":
                continue
            if volume.get("type") != "bind" or not _is_inside(volume.get("source", ""), root):
                problems.append(f"{name}의 {volume.get('target')}에 뿌리 밖의 것을 붙인다")
    return problems


def container_problems(found: Mapping[str, Any], root: Path, images: Sequence[str], network: str) -> list[str]:
    """막 5와 6: 만들어진 컨테이너 하나(`docker inspect`)의 붙임, 네트워크, 이미지, 환경이 정한 것과 다르면 까닭 모두.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    name, host, problems = str(found.get("Name", "")).lstrip("/"), found["HostConfig"], []
    for mount in found["Mounts"]:
        if mount.get("Type") != "bind" or not _is_inside(mount.get("Source", ""), root):
            problems.append(f"{name}의 {mount.get('Destination')}가 뿌리 밖의 것이다")
    if host.get("NetworkMode") != network or set(found["NetworkSettings"]["Networks"]) != {network}:
        problems.append(f"{name}이 연습의 네트워크 하나에만 붙어 있지 않다")
    if used := [key for key in ("Privileged", "Devices", "DeviceRequests", "CapAdd", "ExtraHosts", "Dns", "PortBindings",
                                "VolumesFrom")
                if host.get(key)]:  # fmt: skip
        problems.append(f"{name}이 연습에서 쓰지 않는 것을 쓴다: {', '.join(used)}")
    if found["Image"] not in images:
        problems.append(f"{name}의 이미지가 준 것이 아니다")
    given = dict(item.partition("=")[::2] for item in found["Config"]["Env"] or ())
    problems += [f"{name}의 {key}가 연습의 것이 아니다" for key, value in PRACTICE_ENV.items() if given.get(key) != value]
    return problems


def real_side_problem(files: Sequence[Path]) -> str | None:
    """막 7: 진짜 쪽의 구성 파일에 연습의 것이 있으면 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    for path in files:
        text = path.read_text(encoding="utf-8")
        if word := next((word for word in REAL_SIDE_WORDS if word in text), None):
            return f"진짜 쪽의 구성 {path.name}에 연습의 것이 있다: {word}"
    return None


def _is_inside(source: str, root: Path) -> bool:
    """링크를 푼 자리가 뿌리 안인지. 뿌리 자체를 통째로 붙이는 것도 받지 않는다."""
    real = Path(os.path.realpath(source)) if source.startswith("/") else None
    return real is not None and real != root and real.is_relative_to(root)


# ---- 상자 --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Images:
    """연습할 이미지 둘의 ID. 이름은 도중에 다른 것을 가리킬 수 있어 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """

    collection: str
    gpu: str


class Box:
    """연습의 뿌리 하나와 그것으로 띄우는 컨테이너들. overlay는 시험이 뿌리 안에 만들어 더하는 구성이다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """

    def __init__(self, root: Path, *, overlay: Path | None = None) -> None:
        if not _PLAIN_PATH.fullmatch(str(root)):
            raise BoxRefused("뿌리의 경로에는 영문, 숫자, `.`, `_`, `-`만 쓴다")
        self.root, self.inner, self._overlay = root, root / "box", overlay
        self._orders_overlay: Path | None = None
        # 뿌리가 상해도 끝낼 수 있게 이름은 뿌리의 자리에서만 정한다.
        self.name = f"roboframework-practice-{hashlib.sha256(str(root).encode()).hexdigest()[:10]}"
        self.account = AccountPaths(root / _LIVE_FOLDERS["TRADING_DIR"])
        self.telegram = root / _LIVE_FOLDERS["TELEGRAM_DIR"]
        self.shift_file = self.inner / "shared" / "clock" / "shift"

    # 도커를 부르는 곳은 여기 하나다. 셸의 값(DOCKER_HOST, COMPOSE_PROJECT_NAME 등)을 물려주지 않는다.
    def _call(self, command: Sequence[str], **more: Any) -> subprocess.CompletedProcess[str]:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.inner), "COMPOSE_DISABLE_ENV_FILE": "1"}
        env |= more.pop("env", {})
        return subprocess.run(command, env=env, **more)

    def docker(self, *args: str, check: bool = True, timeout: float = 180) -> subprocess.CompletedProcess[str]:
        """docker 명령 하나. 실패하면 BoxRefused다."""
        env: dict[str, str] = {}
        settings = self.inner / "box.env.json"
        if args[0] == "compose" and settings.exists():
            env = json.loads(settings.read_text(encoding="utf-8"))
        done = self._call(["docker", *args], capture_output=True, text=True, env=env, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL)  # fmt: skip
        if check and done.returncode != 0:
            raise BoxRefused(f"docker {args[0]}이 실패했다: {done.stderr.strip()[-800:]}")
        return done

    def compose(self, *args: str, check: bool = True, timeout: float = 180) -> subprocess.CompletedProcess[str]:
        """이 상자의 docker compose. 이름은 늘 -p로 준다."""
        deploy = self.inner / "deploy"
        files = [
            str(deploy / LIVE_FILE.name),
            str(deploy / "compose.yaml"),
            *([str(self._overlay)] if self._overlay else []),
            *([str(self._orders_overlay)] if self._orders_overlay else []),
        ]
        given = [part for file in files for part in ("-f", file)]
        return self.docker(
            "compose", "-p", self.name, "--env-file", str(self.inner / "live.env"), *given, *args, check=check, timeout=timeout
        )

    def ids(self, kind: str = "container") -> list[str]:
        """이 상자의 이름표가 붙은 컨테이너, 네트워크, 볼륨의 ID."""
        command = {"container": ("ps", "--all"), "network": ("network", "ls"), "volume": ("volume", "ls")}[kind]
        label = f"label=com.docker.compose.project={self.name}"
        return self.docker(*command, "--quiet", "--filter", label).stdout.split()

    def container(self, service: str) -> str:
        """서비스 하나의 도는 컨테이너의 ID."""
        labels = (
            f"com.docker.compose.project={self.name}",
            f"com.docker.compose.service={service}",
            "com.docker.compose.oneoff=False",
        )
        found = self.docker(
            "ps", "--quiet", "--no-trunc", *(part for label in labels for part in ("--filter", f"label={label}"))
        ).stdout.split()
        if len(found) != 1:
            raise BoxRefused(f"{service}가 돌지 않는다")
        return found[0]

    def execute(self, service: str, *command: str, timeout: float = 300) -> subprocess.CompletedProcess[str]:
        """도는 컨테이너 안에서 명령 하나를 돌리고 끝나기를 기다린다. 종료 코드는 부르는 쪽이 본다."""
        return self.docker("exec", self.container(service), *command, check=False, timeout=timeout)

    def once(self, service: str, *command: str, options: Sequence[str] = (), overlay: Path | None = None,
             seconds: int = 60) -> subprocess.CompletedProcess[str]:  # fmt: skip
        """서비스 하나의 컨테이너를 새로 띄워 명령 하나를 돌리고 지운다. seconds 안에 끝나지 않으면 끊고 종료 코드가 124다."""
        box = self if overlay is None else Box(self.root, overlay=overlay)
        config = json.loads(box.compose(*_PROFILES, "config", "--format", "json").stdout)
        if problems := config_problems(config, self.root):
            raise BoxRefused("; ".join(problems))
        return box.compose("run", "--rm", "--no-deps", "--no-TTY", "--use-aliases", "--pull", "never", *options,
                           "--entrypoint", "timeout",
                           service, "--kill-after", "5", str(seconds), *command, check=False, timeout=seconds + 60)  # fmt: skip

    @contextlib.contextmanager
    def hold(self) -> Iterator[None]:
        """한 뿌리에서 한 번에 명령 하나만 돈다. 죽으면 저절로 풀린다."""
        if not self.root.is_dir():
            raise BoxRefused(f"뿌리가 없다: {self.root}")
        self.inner.mkdir(mode=0o700, exist_ok=True)
        with open(self.inner / "lock", "w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BoxRefused("이 뿌리에서 다른 연습 명령이 돌고 있다") from None
            yield

    # ---- 뜨기 앞 ----

    def check(self, environ: Mapping[str, str], *, now: datetime) -> None:
        """Docker를 부르기 앞에 보는 막 모두. 하나라도 걸리면 아무것도 만들지 않는다."""
        try:
            require_box(self.root, environ)
        except PracticeRefused as error:
            raise BoxRefused(str(error)) from None
        problems = (
            quiet_problem(now), key_problem(self.root), mount_problem(self.root, _read_mounts()),
            real_side_problem(sorted((ROOT / "deploy").glob("compose*.yaml"))),
        )  # fmt: skip
        if found := [problem for problem in problems if problem]:
            raise BoxRefused("; ".join(found))

    def images(self, collection: str, gpu: str) -> Images:
        """이미지 둘의 ID. 이름을 밖에 묻지 않는다."""
        found = [self.docker("image", "inspect", "--format", "{{.Id}}", "--", name).stdout.strip() for name in (collection, gpu)]
        if not all(_IMAGE.fullmatch(item) for item in found):
            raise BoxRefused("이미지의 ID를 읽을 수 없다")
        return Images(collection=found[0], gpu=found[1])

    def release(self, image: str) -> tuple[str, int]:
        """이미지의 ID와 그 안의 주문 코드 번호. 읽는 docker에도 셸의 값을 주지 않는다."""
        return read_image_release(image, call=self._call)

    def running_image(self, service: str = "trading") -> str:
        """지금 도는 컨테이너의 이미지 ID."""
        return self.docker("inspect", "--format", "{{.Image}}", self.container(service)).stdout.strip()

    def prepare(self, run: str, images: Images, *, at: datetime, faults: Mapping[str, Sequence[Mapping[str, Any]]],
                kis: Mapping[str, Any] | None = None) -> bool:  # fmt: skip
        """뿌리 안에 띄울 것을 모두 만든다. 새 바퀴면 참이고, 앞 바퀴의 토큰과 봇의 자리를 지운다."""
        if not _RUN_NAME.fullmatch(run):
            raise BoxRefused("바퀴의 이름에는 영문, 숫자, `-`, `_`만 쓴다")
        library = self.root / CLOCK_LIBRARY
        if not library.is_file() or hashlib.sha256(library.read_bytes()).hexdigest() != CLOCK_SHA256:
            raise BoxRefused(f"가짜 시계의 라이브러리가 없거나 재어 본 것이 아니다 -> {CLOCK_TODO}")
        for folder in (*_LIVE_FOLDERS.values(), "live/risk/halt", "data/services", "box/bot/telegram", "box/bot/risk",
                       "box/shared/clock", "box/kis", "box/telegram", "box/stranger", "box/servers",
                       "box/deploy/live-project", "box/paper"):  # fmt: skip
            (self.root / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
        record = self.root / RUNS_FOLDER / run
        is_new = not (record / "kis-state.json").exists()
        record.mkdir(mode=0o700, exist_ok=True)
        if is_new:
            # 새 서버는 앞 바퀴의 토큰을 준 적이 없고 글의 번호도 처음부터 센다(Connectors.md 5.7).
            self.account.token_file.unlink(missing_ok=True)
            TelegramFolder(self.inner / "bot" / "telegram").state_file.unlink(missing_ok=True)
            self._write_configs(at, faults, kis or {})
        self._write_defaults()
        self._write_certificates(at)
        shutil.copyfile(library, self.inner / "shared" / "faketime.so")
        shutil.copyfile(self.root / MARK_FILE, self.inner / "shared" / MARK_FILE)
        for path in (SERVERS / "fake_kis.py", SERVERS / "fake_telegram.py", SERVERS / "practice_http.py", HERE / "probe.py"):
            shutil.copyfile(path, self.inner / "servers" / path.name)
        shutil.copyfile(LIVE_FILE, self.inner / "deploy" / LIVE_FILE.name)
        shutil.copyfile(HERE / "compose.yaml", self.inner / "deploy" / "compose.yaml")
        # 실전의 구성은 제 이름의 파일이 있어야 읽힌다(13.15.1). 사본의 옆에 연습의 이름을 둔다.
        _write(self.inner / "deploy" / "live-project" / f"{self.name}.yaml", "services: {}\n")
        self._write_environment(record, images)
        self.set_clock(at, is_first=is_new)
        return is_new

    def _write_defaults(self) -> None:
        """없는 것만 만든다: 두 한도 파일, 휴장일, 연구 설정, 봇의 키. 이미 있는 자료(연습의 자료 도구가 만든 것)는 그대로 쓴다."""
        texts = {
            "live/risk/risk.toml": _LIVE_LIMITS,
            "box/bot/risk/risk.toml": "",
            "holidays.json": (ROOT / "deploy" / "market-days-kr.json").read_text(encoding="utf-8"),
        }
        for name, text in texts.items():
            if not (self.root / name).exists():
                _write(self.root / name, text)
        settings = self.root / "experiments" / "settings.json"
        if not settings.exists():
            made = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal(CASH), calibrated_architectures=())
            _write(settings, made.to_json())
        store = self.inner / "bot" / "secrets.json"
        if not store.exists():
            SecretStore(SecretPaths(key_file=self.root / KEY_FILE, store_file=store)).set("TELEGRAM_BOT_TOKEN", BOT_TOKEN)

    def _write_configs(self, at: datetime, faults: Mapping[str, Sequence[Mapping[str, Any]]], more: Mapping[str, Any]) -> None:
        number, _, product = PRACTICE_ACCOUNT.partition("-")
        bars = RawDailyBarStore(self.root / "data").read_bars(
            Market.KR, at.date() - timedelta(days=14), at.date() + timedelta(days=200)
        )
        prices = {
            instrument.symbol: {bar.start.astimezone(SEOUL).date().isoformat(): max(1, round(bar.close)) for bar in series}
            for instrument, series in bars.items() if series
        }  # fmt: skip
        kis = {
            "app_key": PRACTICE_APP_KEY, "app_secret": APP_SECRET, "account_number": number, "product_code": product,
            "order_codes": _setup().order_codes(), "cash": CASH, "prices": prices, "faults": list(faults.get("kis", ())),
        } | dict(more)  # fmt: skip
        telegram = {"bot_token": BOT_TOKEN, "chat_id": CHAT, "faults": list(faults.get("telegram", ()))}
        for name, config in (("kis", kis), ("telegram", telegram)):
            _write(self.inner / name / "config.json", json.dumps(config, ensure_ascii=False))

    def _write_certificates(self, at: datetime) -> None:
        """띄울 때마다 새로 만든다. 서버의 개인 키는 서버에만, 믿지 않아야 할 남의 것은 확인용 컨테이너에만 준다."""
        shared = self.inner / "shared" / "certs"
        shutil.rmtree(shared, ignore_errors=True)
        with tempfile.TemporaryDirectory(dir=self.inner) as made:
            ours = _setup().make_certificates(Path(made) / "ours", around=at)
            others = _setup().make_certificates(Path(made) / "others", around=at)
            shared.mkdir(mode=0o700)
            ours["authority"].replace(shared / "practice-authority.pem")
            ours["empty"].replace(shared / "no-certificates")
            for folder, pair in (("kis", ours), ("telegram", ours), ("stranger", others)):
                for name in ("certificate", "key"):
                    place = self.inner / folder / f"practice-server.{'pem' if name == 'certificate' else 'key'}"
                    _write(place, pair[name].read_text(encoding="utf-8"))

    def _write_environment(self, record: Path, images: Images) -> None:
        """실전의 환경 변수 파일(live.env)과, 연습만의 값(box.env.json). 앞의 것에는 연습의 말이 없다(막 7)."""
        live = {f"ROBOFRAMEWORK_{name}": str(self.root / folder) for name, folder in _LIVE_FOLDERS.items()} | {
            "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(self.root / "holidays.json"),
            "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(self.root / "experiments" / "settings.json"),
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(self.root / KEY_FILE), "ROBOFRAMEWORK_SECRETS_FILE": str(self.root / STORE_FILE),
            "ROBOFRAMEWORK_COLLECTION_USER": f"{os.getuid()}:{os.getgid()}", "ROBOFRAMEWORK_DEVICE": "cpu",
            "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": "1", "ROBOFRAMEWORK_LIVE_COLLECTION_IMAGE": images.collection,
            "ROBOFRAMEWORK_LIVE_GPU_IMAGE": images.gpu,
        }  # fmt: skip
        _write(self.inner / "live.env", "".join(f"{name}={value}\n" for name, value in live.items()))
        paper = self.root / PAPER_FOLDER
        _write(self.inner / "box.env.json", json.dumps({
            "ROBOFRAMEWORK_PRACTICE_BOX": str(self.inner), "ROBOFRAMEWORK_PRACTICE_RECORD": str(record),
            "ROBOFRAMEWORK_PRACTICE_CHAT": str(CHAT),
            "ROBOFRAMEWORK_PRACTICE_PAPER": str(paper if paper.is_dir() else self.inner / "paper"),
        }))  # fmt: skip

    # ---- 띄우기와 끝내기 ----

    def start(
        self, run: str, collection: str, gpu: str, *, at: datetime, environ: Mapping[str, str],
        faults: Mapping[str, Sequence[Mapping[str, Any]]] | None = None, kis: Mapping[str, Any] | None = None,
        orders: bool = False,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> bool:  # fmt: skip
        """막을 보고 모두 띄운다. 새 바퀴면 참이다. orders=True면 나 바퀴용 덮어 붙이기를 뿌리 안에만 만든다.
        도중에 하나라도 아니면 띄운 것과 덮어 붙이기를 모두 지우고 BoxRefused다."""
        self.check(environ, now=now())
        with self.hold():
            if any(self.ids(kind) for kind in ("container", "network")):
                raise BoxRefused("이 뿌리의 연습이 이미 떠 있거나 도중에 끝났다. 먼저 stop으로 지운다")
            images = self.images(collection, gpu)
            try:
                is_new = self.prepare(run, images, at=at, faults=faults or {}, kis=kis)
                if orders:
                    import orders as practice_orders

                    target_path = practice_orders.release_file_path(images.collection, call=self._call)
                    made = practice_orders.write_orders_overlay(self.root, target_path=target_path, environ=environ)
                    self._orders_overlay = made.compose_file
                config = json.loads(self.compose(*_PROFILES, "config", "--format", "json").stdout)
                if problems := config_problems(config, self.root):
                    raise BoxRefused("; ".join(problems))
                self._keep_watch()
                self._up(images)
            except BaseException:
                self.stop()
                raise
        return is_new

    def _up(self, images: Images) -> None:
        self.compose("create", "--no-build", "--pull", "never")
        network = f"{self.name}_default"
        if self.docker("network", "inspect", "--format", "{{.Internal}}", network).stdout.strip() != "true":
            raise BoxRefused("연습의 네트워크에 나가는 길이 있다")
        found = json.loads(self.docker("inspect", *self.ids()).stdout)
        problems = [
            problem for item in found for problem in container_problems(item, self.root, (images.collection, images.gpu), network)
        ]
        if len(found) != len(SERVICES) or problems:
            raise BoxRefused("; ".join(problems) or "만들어진 컨테이너의 수가 다르다")
        self.compose("start", "fake-kis", "fake-telegram")
        for name in NAMES:
            self._wait_server(name)
        self._probe(network)
        self.compose("start", "telegram")
        self.wait((self.telegram / WATCH_FILE).exists, "봇이 실전의 폴더를 보고 있다고 적지 않았다")
        rest = SERVICES[2:]
        up = ("up", "--no-build", "--no-recreate", "--no-deps", "--detach", "--wait", "--wait-timeout", "60")
        if self.compose(*up, *rest, check=False).returncode != 0:
            # 서비스가 스스로 뜨지 않은 까닭은 그 로그에 있다. 곧 지우므로 여기서 옮긴다.
            raise BoxRefused(
                f"서비스가 뜨지 않았다: {self.compose('logs', '--no-color', '--tail', '5', *rest).stdout.strip()[-1500:]}"
            )

    def _wait_server(self, name: str) -> None:
        """가짜 서버가 준비되었다고 적을 때까지. 스스로 끝났거나 늦으면 그 로그의 끝을 까닭으로 옮긴다."""
        said = ""

        def is_settled() -> bool:
            nonlocal said
            said = self.compose("logs", "--no-color", "--no-log-prefix", "--tail", "15", name).stdout.strip()
            return '"ready": true' in said or not self.compose("ps", "--quiet", name).stdout.strip()

        problem = f"가짜 {name}가 준비되지 않았다"
        with contextlib.suppress(BoxRefused):
            self.wait(is_settled, problem)
        if '"ready": true' not in said:
            raise BoxRefused(f"{problem}: {said[-1500:] or '로그가 비었다'}")

    def _probe(self, network: str) -> None:
        addresses = []
        for name in NAMES:
            shown = self.docker(
                "inspect", "--format", f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}', self.container(name)
            )
            addresses.append(shown.stdout.strip())
        done = self.compose("run", "--rm", "--no-deps", "--no-TTY", "--pull", "never", "probe", *addresses, check=False)
        try:
            problems = json.loads(done.stdout.strip().splitlines()[-1])["problems"]
        except (IndexError, ValueError, KeyError):
            raise BoxRefused(f"확인용 컨테이너가 답하지 못했다: {done.stderr.strip()[-500:]}") from None
        if problems or done.returncode != 0:
            raise BoxRefused("; ".join(problems) or "확인용 컨테이너가 실패했다")

    def _keep_watch(self) -> None:
        """지키는 프로세스 하나를 따로 띄운다. 부른 명령이 끝나거나 죽어도 남아, 06:55가 되면 상자를 지운다."""
        env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ} | {"PYTHONDONTWRITEBYTECODE": "1"}
        self._watch_file.unlink(missing_ok=True)
        with open(self.inner / "watch.log", "ab") as log:
            subprocess.Popen([sys.executable, str(HERE / "box.py"), "watch", "--root", str(self.root)], env=env, cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)  # fmt: skip
        self.wait(self._watch_file.exists, "상자를 지키는 프로세스가 뜨지 않았다", 30)

    @property
    def _watch_file(self) -> Path:
        return self.inner / "watch.pid"

    def watch(self, *, now: Callable[[], datetime] = lambda: datetime.now(UTC), pause: float = 5) -> None:
        """모의의 아침이 되면 상자를 지우고 끝낸다. `stop`이 자기의 번호를 지우면 그냥 끝낸다."""
        _write(self._watch_file, str(os.getpid()))
        while self._watch_file.exists() and self._watch_file.read_text(encoding="utf-8") == str(os.getpid()):
            if (problem := quiet_problem(now())) is not None:
                print(f"{now().astimezone(SEOUL):%H:%M:%S} {problem}. 상자를 지운다", flush=True)
                self.stop()
                return
            time.sleep(pause)

    def _end_watch(self) -> None:
        """지키는 프로세스에게 끝내라고 한다. 자기 자신이면 표시만 지운다."""
        try:
            pid = int(self._watch_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._watch_file.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            # 번호가 다른 프로그램의 것이 되었을 수 있어, 이 뿌리를 지키는 명령일 때만 끝낸다.
            if pid != os.getpid() and b"watch" in command and str(self.root).encode() in command:
                os.kill(pid, signal.SIGTERM)

    def stop(self) -> bool:
        """이 상자의 컨테이너, 네트워크, 볼륨을 모두 지운다. 지운 것이 있으면 참이다. 구성이나 뿌리가 상했어도 이름표로 찾아 지운다.
        뿌리의 파일은 남긴다."""
        self._end_watch()
        is_found = False
        if found := self.ids():
            is_found = True
            paused = [
                item
                for item in found
                if self.docker("inspect", "--format", "{{.State.Paused}}", item, check=False).stdout.strip() == "true"
            ]
            if paused:
                self.docker("unpause", *paused, check=False)
            self.docker("stop", "--timeout", "10", *found, check=False)
            self.docker("rm", "--force", "--volumes", *found, check=False)
        if found := self.ids("network"):
            is_found = True
            self.docker("network", "rm", *found, check=False)
        if found := self.ids("volume"):
            is_found = True
            self.docker("volume", "rm", *found, check=False)
        if left := [item for kind in ("container", "network", "volume") for item in self.ids(kind)]:
            raise BoxRefused(f"지우지 못한 것이 있다: {', '.join(left)}. 다시 stop을 부른다")
        import orders as practice_orders

        self._orders_overlay = None
        practice_orders.remove_orders_overlay(self.root)
        return is_found

    def wait(self, what: Callable[[], object], problem: str, seconds: float = _WAIT_SECONDS) -> None:
        """참이 될 때까지 기다린다. 시간이 지나면 BoxRefused다."""
        end = time.monotonic() + seconds
        while not what():
            self._mind_the_morning()
            if time.monotonic() >= end:
                raise BoxRefused(problem)
            time.sleep(0.3)

    def _mind_the_morning(self) -> None:
        """기다리거나 시계를 옮기는 사이에 모의의 아침이 되었으면 BoxTooLate다."""
        if (problem := quiet_problem(datetime.now(UTC))) is not None:
            raise BoxTooLate(problem)

    # ---- 시계 ----

    def now(self) -> datetime:
        """연습의 지금."""
        return datetime.now(UTC).astimezone(SEOUL) + timedelta(seconds=int(self.shift_file.read_text(encoding="utf-8")))

    def set_clock(self, at: datetime, *, is_first: bool = False) -> None:
        """시계의 파일을 at으로 옮긴다. 처음이 아니면 앞으로만 간다. 돌고 있는 것은 보지 않으므로 advance로 부른다."""
        shift = int((at - datetime.now(UTC)).total_seconds())
        if not is_first and self.shift_file.exists() and shift < int(self.shift_file.read_text(encoding="utf-8")):
            raise BoxRefused("연습의 시계는 앞으로만 옮긴다")
        _write(self.shift_file, f"{shift:+d}")

    def busy(self) -> list[str]:
        """매매와 목표의 컨테이너에서 지금 도는 회차, fills, 목표 만들기의 명령."""
        lines = [
            line
            for service in ("trading", "targets")
            for line in self.docker("top", self.container(service), "-eo", "pid,args").stdout.splitlines()
        ]
        return [line for line in lines if any(word in line for word in BUSY)]

    def advance(self, at: datetime, *, seconds: float = 300) -> None:
        """시계를 at으로 옮긴다. 회차나 fills가 돌면 끝나기를 기다린다. 보는 것과 옮기는 것 사이에 새로 뜨지 않게 둘을 잠깐 멈춘다."""
        if not self.shift_file.exists():
            raise BoxRefused("이 뿌리에서 시작한 연습이 없다. 먼저 start를 부른다")
        end = time.monotonic() + seconds
        held = [self.container("trading"), self.container("targets")]
        while True:
            self._mind_the_morning()
            try:
                self.docker("pause", *held)
                if not self.busy():
                    self.set_clock(at)
                    return
            finally:
                self.docker("unpause", *held)
            if time.monotonic() >= end:
                raise BoxRefused("회차가 끝나지 않아 시계를 옮기지 않았다")
            time.sleep(0.5)


def _write(path: Path, text: str) -> None:
    """주인만 읽는 파일을 임시 파일에 써서 이름을 바꾼다. 도는 프로세스가 반쪽짜리를 읽지 않는다."""
    part = path.with_name(f".{path.name}.part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(text)
    part.replace(path)


def _setup() -> Any:
    """가짜 서버의 폴더에 있는 준비 도구(인증서, 거래 코드). 패키지가 아니라 파일에서 가져온다."""
    spec = importlib.util.spec_from_file_location("practice_setup", SERVERS / "practice_setup.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- 명령 --------------------------------------------------------------------------------


def _moment(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    return at if at.tzinfo else at.replace(tzinfo=SEOUL)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """`box.py start|rows|clock|stop`. 거절이면 까닭을 적고 1, 사람이 칠 차례에서 멈췄으면 5다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    import rows  # 같은 폴더의 줄을 돌리는 틀

    parser = argparse.ArgumentParser(prog="box.py", description="the practice box of the live account, with a made up broker")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("start", "check every barrier and start the box"), ("rows", "run the rows of the round in their order"),
                       ("clock", "move the clock of the box forward"), ("stop", "remove everything of the box"),
                       ("watch", "remove the box when the morning of the paper account comes (started by start)")):  # fmt: skip
        command = commands.add_parser(name, help=text)
        command.add_argument("--root", type=Path, required=True, help="the folder made by `practice box`")
        if name in ("start", "rows"):
            command.add_argument("--run", required=True, help="the name of this round")
            command.add_argument("--image", required=True, help="the collection image to rehearse")
        if name == "start":
            command.add_argument("--gpu-image", required=True, help="the image of the targets service")
            command.add_argument("--rows", help="comma separated names (default: every row of the round)")
            command.add_argument("--round", choices=("off", "on"), default="off", help="practice round (off=A, on=B)")
        if name in ("start", "clock"):
            command.add_argument("--at", type=_moment, required=True, help="the time of the box, Korean time without a zone")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        box = Box(args.root)
        if args.command == "stop":
            is_found = box.stop()
            print("연습의 상자를 지웠다. 뿌리의 파일은 남아 있다." if is_found else
                  "이 뿌리의 상자는 없었다. 지운 것이 없다. 뿌리의 자리가 맞는지 본다.")  # fmt: skip
        elif args.command == "watch":
            box.watch()
        elif args.command == "start":
            from roboframework.trading.rehearsal_rows import Round

            wanted = args.rows.split(",") if args.rows else None
            rows.start(box, args.run, args.image, args.gpu_image, at=args.at, environ=env, wanted=wanted, round_=Round(args.round))
            print(f"연습의 상자를 띄웠다({box.name}). 연습의 때는 {box.now():%Y-%m-%d %H:%M}이다.")
        elif args.command == "clock":
            with box.hold():
                box.advance(args.at)
            print(f"연습의 때는 {box.now():%Y-%m-%d %H:%M}이다.")
        else:
            with box.hold():
                return rows.run(box, args.run, args.image, environ=env)
    except BoxTooLate as error:
        box.stop()
        print(f"멈춤: {error}. 돌던 상자는 지웠다", file=sys.stderr)
        return 1
    except (BoxRefused, LivePermitError, PracticeRefused, ValueError) as error:
        print(f"멈춤: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired) as error:
        place = getattr(error, "filename", None)
        print(f"멈춤: {type(error).__name__}" + (f" ({place})" if place else ""), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # rows가 같은 모듈의 이름으로 가져오게 한다.
    sys.modules["box"] = sys.modules["__main__"]
    sys.exit(main())
