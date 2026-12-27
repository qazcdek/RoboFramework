"""구성 파일과 명령이 우리 이미지의 이름을 밖에 묻지 않는지 글로 본다(Deploy.md 3절). Docker를 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#3-이미지
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
DEPLOY = ROOT / "deploy"
COMPOSE_FILES = sorted(DEPLOY.glob("compose*.yaml"))
WITH_COMMANDS = [*COMPOSE_FILES, DEPLOY / "setup.sh", ROOT / "knowledge" / "semantic" / "design" / "Deploy.md"]


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_image_is_never_pulled(path: Path) -> None:
    """`image`를 적은 자리마다 바로 다음 줄이 같은 들여쓰기의 `pull_policy: never`다. 다른 값은 어디에도 없다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    lines = path.read_text().splitlines()
    for number, line in enumerate(lines):
        if match := re.match(r"( *)image:", line):
            assert lines[number + 1] == f"{match[1]}pull_policy: never", f"{path.name}:{number + 1}"
    policies = [line.strip() for line in lines if re.match(r" *pull_policy:", line)]
    images = [line for line in lines if re.match(r" *image:", line)]
    builds = [line for line in lines if re.match(r" *build:", line)]
    assert policies == ["pull_policy: never"] * len(images)
    assert len(builds) == len(images)


def test_the_compose_files_are_found() -> None:
    """이미지를 적은 자리가 실제로 있다. 찾는 글이 어긋나 위 시험이 빈 채로 통과하지 않게 한다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    assert sum(path.read_text().count("image: ${ROBOFRAMEWORK_") for path in COMPOSE_FILES) >= 9


@pytest.mark.parametrize("path", WITH_COMMANDS, ids=lambda path: path.name)
def test_docker_run_with_our_image_never_pulls(path: Path) -> None:
    """`docker run`과 `docker create`에 우리 이미지의 이름을 주는 명령은 `--pull never`를 함께 준다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    text = path.read_text().replace("\\\n", " ")
    for command in re.findall(r"docker (?:container )?(?:run|create) [^`\n]*", text):
        if re.search(r"\broboframework-(?:gpu|collection|sandbox|engine):", command):
            assert "--pull never" in command, command
