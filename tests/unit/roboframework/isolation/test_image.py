"""샌드박스 이미지의 Dockerfile과 꾸러미 목록을 글로 본다(7절 7단계). 이미지는 만들지 않는다.

@doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
"""

import re
import tomllib
from pathlib import Path

from roboframework.isolation import SANDBOX_IMAGE
from roboframework.isolation.session import SESSION_HELPER

ROOT = Path(__file__).resolve().parents[4]
DEPLOY = ROOT / "deploy"
DOCKERFILE = (DEPLOY / "sandbox.Dockerfile").read_text(encoding="utf-8")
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


def _locked() -> dict:
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (found,) = [package for package in packages if package["name"] == "numpy"]
    return found
