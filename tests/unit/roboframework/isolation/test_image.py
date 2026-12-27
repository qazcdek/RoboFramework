"""샌드박스 이미지의 Dockerfile과 꾸러미 목록을 글로 본다(7절 7단계). 이미지는 만들지 않는다.

@doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
"""

import hashlib
import re
import tomllib
from pathlib import Path

import pytest

from roboframework.isolation import (
    SANDBOX_IMAGE,
    CommandHost,
    CommandResult,
    SandboxRefused,
    SandboxUnavailable,
    image_id,
)
from roboframework.isolation.session import SESSION_HELPER

ROOT = Path(__file__).resolve().parents[4]
DEPLOY = ROOT / "deploy"
DOCKERFILE = (DEPLOY / "sandbox.Dockerfile").read_text(encoding="utf-8")
# 이미지의 판마다 든 것의 해시. 앞의 줄은 고치지 않고 새 판의 줄을 더한다.
VERSIONS = {
    "roboframework-sandbox:2": "09dbf311deef8f3e19fe1df3debef0977098782fba53546e826905cb590e1d9a",
}
LINES = [line for line in DOCKERFILE.splitlines() if line and not line.startswith("#")]


def test_the_base_is_pinned_and_its_environment_is_left_behind() -> None:
    """바탕은 다이제스트로 고정하고, 마지막 단계는 빈 이미지라 바탕의 `ENV`를 물려받지 않는다. 사용자는 65534다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    first, last = [line for line in LINES if line.startswith("FROM ")]
    assert re.fullmatch(r"FROM python:3\.12\.\d+-slim-\w+@sha256:[0-9a-f]{64} AS files", first)
    assert LINES[LINES.index(last):] == [
        "FROM scratch", "COPY --from=files / /", 'LABEL org.roboframework.project="roboframework"', "USER 65534:65534"]
    assert not any(line.lstrip().startswith(("ENV ", "ARG ")) for line in LINES)
    assert f"-t {SANDBOX_IMAGE} ." in DOCKERFILE


def test_only_two_files_of_the_repository_can_enter() -> None:
    """빌드에 보이는 파일은 꾸러미 목록과 세션 도우미뿐이고, 그대로 둘만 복사한다. 도우미의 자리는 세션의 명령과 같다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    seen = [line for line in (DEPLOY / "sandbox.Dockerfile.dockerignore").read_text().splitlines() if not line.startswith("#")]
    assert seen == ["*", "!deploy/sandbox-requirements.txt", "!src/roboframework/isolation/session_helper.py"]
    copied = [line.split()[-2:] for line in LINES if line.startswith("COPY ") and "--from" not in line]
    assert copied == [["deploy/sandbox-requirements.txt", "/tmp/requirements.txt"],
                      ["src/roboframework/isolation/session_helper.py", SESSION_HELPER]]


def test_the_packages_are_the_locked_ones() -> None:
    """꾸러미는 numpy 하나이고, 판과 해시가 `uv.lock`의 파이썬 3.12 리눅스 휠과 같다. 해시가 없으면 설치하지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    text = (DEPLOY / "sandbox-requirements.txt").read_text(encoding="utf-8")
    assert re.findall(r"^(\w[\w-]*)==(\S+)", text, flags=re.M) == [("numpy", _locked()["version"])]
    wheels = {wheel["hash"] for wheel in _locked()["wheels"] if re.search(r"-cp312-cp312-manylinux\S*_(x86_64|aarch64)\.whl$", wheel["url"])}
    assert set(re.findall(r"--hash=(\S+)", text)) == wheels and len(wheels) == 2
    assert "--require-hashes" in DOCKERFILE and "--only-binary :all:" in DOCKERFILE and "--no-deps" in DOCKERFILE


def test_the_version_is_tied_to_what_is_inside() -> None:
    """Dockerfile, 꾸러미 목록, 세션 도우미 가운데 하나라도 바뀌면 이미지의 판도 올려야 한다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    files = ("deploy/sandbox.Dockerfile", "deploy/sandbox-requirements.txt", "src/roboframework/isolation/session_helper.py")
    found = hashlib.sha256(b"".join(hashlib.sha256((ROOT / name).read_bytes()).digest() for name in files)).hexdigest()
    assert VERSIONS.get(SANDBOX_IMAGE) == found, "raise SANDBOX_IMAGE, build the new image, and add its line to VERSIONS"
    assert len(set(VERSIONS.values())) == len(VERSIONS)


class _Host(CommandHost):
    def __init__(self, result: CommandResult | None) -> None:
        self.result = result
        self.calls: list[list[str]] = []

    def run(self, args, timeout=0.0) -> CommandResult:
        self.calls.append(list(args))
        if self.result is None:
            raise FileNotFoundError(args[0])
        return self.result


def test_image_id_asks_only_the_local_docker() -> None:
    """이름표의 ID는 `docker image inspect` 하나로 얻는다. 없는 이미지, 이상한 답, docker 없음은 `SandboxUnavailable`이고, 옵션처럼 보이는 이름은 docker를 부르기 전에 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    value = "sha256:" + "0a" * 32
    host = _Host(CommandResult(0, value + "\n"))
    assert image_id(host=host) == value
    assert host.calls == [["docker", "image", "inspect", "--format", "{{.Id}}", SANDBOX_IMAGE]]
    for result in (CommandResult(1, "", "Error: No such image: x"), CommandResult(0, "0a0a\n"), CommandResult(0, f"{value}\n{value}\n"), None):
        with pytest.raises(SandboxUnavailable):
            image_id(host=_Host(result))
    host = _Host(CommandResult(0, value))
    for name in ("--format", "a b", ""):
        with pytest.raises(SandboxRefused):
            image_id(name, host=host)
    assert host.calls == []


def _locked() -> dict:
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (found,) = [package for package in packages if package["name"] == "numpy"]
    return found
