"""Dockerfile의 층 나누기(Deploy.md 3절, I81)를 글로 본다. 이미지는 만들지 않는다.

@doc: knowledge/semantic/design/Deploy.md#3-이미지
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
DOCKERFILE = ROOT / "deploy" / "Dockerfile"


def _stages() -> dict[str, str]:
    """단계 이름에서 그 단계의 글로."""
    text = DOCKERFILE.read_text()
    found: dict[str, str] = {}
    for match in re.finditer(r"^FROM \S+ AS (\S+)\n(.*?)(?=^FROM |\Z)", text, flags=re.M | re.S):
        found[match.group(1)] = match.group(2)
    return found


@pytest.mark.parametrize("image", ["collection", "gpu"])
def test_dependencies_and_our_code_are_separate_layers(image: str) -> None:
    """실행 이미지는 의존성만 든 가상 환경과 우리 패키지를 다른 층으로 복사한다. 코드만 바뀌면 의존성 층을 다시 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    stages = _stages()
    copies = re.findall(r"^COPY --from=(\S+) (\S+) (\S+)$", stages[image], flags=re.M)
    assert copies == [(f"{image}-deps", "/opt/venv", "/opt/venv"), (f"{image}-build", "/opt/project/", "/")]
    deps = stages[f"{image}-deps"]
    assert "COPY src" not in deps and "--no-install-project" in deps
    build = stages[f"{image}-build"]
    assert "COPY src ./src" in build and "--no-editable" in build and "/build/project-files.sh" in build
    assert DOCKERFILE.read_text().count(f"FROM build-base AS {image}-deps") == 1
    assert DOCKERFILE.read_text().count(f"FROM {image}-deps AS {image}-build") == 1


def test_every_uv_sync_keeps_its_cache_out_of_the_layers() -> None:
    """모든 `uv sync`는 uv의 캐시를 층이 아니라 빌드 캐시 마운트에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    runs = re.findall(r"^RUN (.*?)(?<!\\)$", DOCKERFILE.read_text(), flags=re.M | re.S)
    syncs = [run for run in runs if "uv sync" in run]
    assert len(syncs) == 4
    for run in syncs:
        assert run.startswith("--mount=type=cache,id=roboframework-uv,target=/root/.cache/uv")


def test_project_files_copies_only_our_package() -> None:
    """도움 스크립트는 `roboframework`와 그 dist-info만 `/opt/project` 아래 같은 경로로 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    text = DOCKERFILE.read_text()
    script = text.split("<<'EOF' /build/project-files.sh\n", 1)[1].split("\nEOF\n", 1)[0]
    assert 'cp -a "$site/roboframework" "$site"/roboframework-*.dist-info "/opt/project$site/"' in script
    assert script.startswith("#!/bin/sh\nset -eu\n")
