"""나 바퀴(주문 스위치를 격리 상자 안에서만 켠 연습)의 덮어 붙이기와 막 1~3.

스위치를 켠 파일은 저장소나 이미지에 두지 않는다. 연습의 뿌리 안 `box/orders/`에만 만들고 `stop`이 지운다(E3275).

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
@doc: knowledge/semantic/design/EngineLive.md#823-연습의-스위치가-진짜-키와-만나지-못하게
"""

import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from roboframework.trading.live_permit import PRACTICE_RELEASE
from roboframework.trading.practice import MARK_FILE, PracticeRefused, require_box

_CERT_FILE = "/practice/certs/practice-authority.pem"
_CERT_DIR = "/practice/certs/no-certificates"
_MARK_PATH = "/practice/run.json"
_TARGET_SUFFIX = "/roboframework/trading/live_release.py"
_PLAIN_PATH = re.compile(r"/[A-Za-z0-9._/-]+")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_PRINT_PATH = "import roboframework.trading.live_release as m; print(m.__file__)"
_DOCKER_SECONDS = 60
_ORDERS_SUBDIR = ("box", "orders")
_RELEASE_NAME = "live_release.py"
_COMPOSE_NAME = "compose.practice-orders.yaml"


@dataclass(frozen=True, slots=True, kw_only=True)
class OrdersOverlay:
    """뿌리 안에 만든 나 바퀴용 덮어 붙이기 파일들.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """

    folder: Path
    release_file: Path
    compose_file: Path
    target_path: str


def orders_folder(root: Path) -> Path:
    """나 바퀴용 덮어 붙이기를 두는 유일한 폴더(`root/box/orders`).

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    return root.joinpath(*_ORDERS_SUBDIR)


def orders_path_problem(path: Path, root: Path) -> str | None:
    """막 1: 켜는 파일이 연습 뿌리 안 `box/orders/`의 링크 없는 파일이 아니면 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    if not path.is_absolute() or not root.is_absolute():
        return "켜는 파일과 연습 뿌리는 절대 경로여야 한다"
    if path.is_symlink():
        return "켜는 파일이 링크다"
    try:
        resolved_root = root.resolve(strict=True)
        resolved_orders = orders_folder(resolved_root)
        resolved_path = path.resolve(strict=False)
    except OSError as error:
        return f"켜는 파일의 자리를 확인할 수 없다: {type(error).__name__}"
    if not resolved_path.is_relative_to(resolved_orders):
        return "켜는 파일이 연습 뿌리의 box/orders 밖에 있다"
    return None


def release_file_path(
    image: str,
    *,
    call: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """이미지 안의 `roboframework/trading/live_release.py` 경로. 네트워크, 키, 붙인 폴더 없이 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    if not image or image.startswith("-"):
        raise PracticeRefused("이미지 이름이 잘못되었다")

    def docker(*args: str) -> str:
        try:
            done = call(
                ["docker", *args],
                capture_output=True,
                text=True,
                timeout=_DOCKER_SECONDS,
                check=True,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
            raise PracticeRefused(f"이미지에서 live_release.py 경로를 읽지 못했다: {type(error).__name__}") from None
        return done.stdout.strip()

    found_id = docker("image", "inspect", "--format", "{{.Id}}", image)
    if not _IMAGE_ID.fullmatch(found_id):
        raise PracticeRefused("이미지의 ID를 확인하지 못했다")
    path = docker(
        "run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--entrypoint", "python", found_id, "-c", _PRINT_PATH,
    )  # fmt: skip
    _validate_target_path(path)
    return path


def _validate_target_path(target_path: str) -> None:
    if (
        not _PLAIN_PATH.fullmatch(target_path)
        or ".." in target_path.split("/")
        or not target_path.endswith(_TARGET_SUFFIX)
    ):
        raise PracticeRefused(f"이미지 안의 live_release.py 경로가 잘못되었다: {target_path!r}")


def render_orders_release(
    box_id: str,
    account_check: str,
    *,
    mark_path: str = _MARK_PATH,
    cert_file: str = _CERT_FILE,
    cert_dir: str = _CERT_DIR,
) -> str:
    """막 2·3이 든 나 바퀴용 `live_release.py` 본문을 만든다.

    가져올 때 연습 표시와 연습 인증서 환경 변수를 스스로 확인하고, 하나라도 다르면 예외를 낸다.
    `kis_live._is_released()`는 예외를 거짓으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    if not box_id or not isinstance(box_id, str):
        raise PracticeRefused("연습 표시의 id가 비었다")
    if not re.fullmatch(r"[0-9a-f]{64}", account_check):
        raise PracticeRefused("연습 표시의 account_check가 잘못되었다")
    header = (
        '"""격리 연습 상자(나 바퀴) 전용 live_release.py. 저장소와 이미지에 두지 않는다."""\n\n'
        "import json\n"
        "import os\n"
        "import stat\n\n"
        f"_MARK_PATH = {mark_path!r}\n"
        f"_EXPECTED_ID = {box_id!r}\n"
        f"_EXPECTED_CHECK = {account_check!r}\n"
        f"_CERT_FILE = {cert_file!r}\n"
        f"_CERT_DIR = {cert_dir!r}\n\n"
        "def _require_practice_box() -> None:\n"
        '    if os.environ.get("SSL_CERT_FILE") != _CERT_FILE or os.environ.get("SSL_CERT_DIR") != _CERT_DIR:\n'
        '        raise RuntimeError("practice live_release requires the practice certificate environment")\n'
        "    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)\n"
        "    with os.fdopen(os.open(_MARK_PATH, flags), 'rb') as stream:\n"
        "        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):\n"
        '            raise RuntimeError("practice mark must be a regular file")\n'
        "        mark = json.loads(stream.read().decode('utf-8'))\n"
        "    if (\n"
        '        mark.get("format") != "roboframework.practice"\n'
        '        or mark.get("format_version") != 1\n'
        '        or mark.get("id") != _EXPECTED_ID\n'
        '        or mark.get("account_check") != _EXPECTED_CHECK\n'
        "    ):\n"
        '        raise RuntimeError("practice mark does not match this practice box")\n\n'
        "_require_practice_box()\n\n"
    )
    released = "LIVE_ORDERS_RELEASED" + " = " + "True\n"
    release_no = f"LIVE_RELEASE = {PRACTICE_RELEASE}\n"
    return header + released + release_no


def write_orders_overlay(
    root: Path,
    *,
    target_path: str,
    environ: Mapping[str, str] | None = None,
) -> OrdersOverlay:
    """연습 뿌리 안 `box/orders/`에 나 바퀴용 `live_release.py`와 Compose 덮어 붙이기를 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    require_box(root, {} if environ is None else environ)
    _validate_target_path(target_path)
    mark = _read_mark(root)
    folder = orders_folder(root)
    if folder.is_symlink():
        raise PracticeRefused("box/orders 폴더가 링크다")
    if folder.exists():
        remove_orders_overlay(root)
    folder.mkdir(mode=0o700, parents=True)
    release_file = folder / _RELEASE_NAME
    compose_file = folder / _COMPOSE_NAME
    if problem := orders_path_problem(release_file, root):
        raise PracticeRefused(problem)
    content = render_orders_release(str(mark["id"]), str(mark["account_check"]))
    _write_readonly(release_file, content)
    compose = (
        "services:\n"
        "  trading:\n"
        "    volumes:\n"
        "      - type: bind\n"
        f"        source: {release_file}\n"
        f"        target: {target_path}\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
    )
    _write_readonly(compose_file, compose)
    return OrdersOverlay(
        folder=folder,
        release_file=release_file,
        compose_file=compose_file,
        target_path=target_path,
    )


def remove_orders_overlay(root: Path) -> bool:
    """연습 뿌리 안 `box/orders/`를 지운다. 링크면 가리키는 곳을 건드리지 않고 링크만 지운다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    folder = orders_folder(root)
    if folder.is_symlink():
        folder.unlink()
        return True
    if not folder.exists():
        return False
    # 읽기 전용(0o444) 파일이 있어도 폴더가 우리 것이면 지울 수 있도록 쓰기 권한을 복구한다.
    for entry in folder.iterdir():
        if not entry.is_symlink():
            mode = os.lstat(entry).st_mode
            if stat.S_ISREG(mode):
                os.chmod(entry, 0o600)
    shutil.rmtree(folder)
    return True


def _read_mark(root: Path) -> dict[str, object]:
    mark_file = root / MARK_FILE
    try:
        with os.fdopen(os.open(mark_file, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            data = json.loads(stream.read().decode("utf-8"))
    except (OSError, ValueError) as error:
        raise PracticeRefused(f"연습 표시({MARK_FILE})를 읽을 수 없다: {type(error).__name__}") from None
    if not isinstance(data, dict):
        raise PracticeRefused(f"연습 표시({MARK_FILE})의 모양이 틀렸다")
    return data


def _write_readonly(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o444)
