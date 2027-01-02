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


# `image:`나 `"image":`인 열쇠. 줄의 처음에도, 한 줄 꼴(`extra: {image: …}`)의 중괄호 안에도 있을 수 있다.
_KEY = r"""(?:^|[\s{{,])["']?{}["']?\s*:(?=\s|$)"""


def _keys(line: str, key: str) -> int:
    """주석을 뺀 줄에 그 열쇠가 몇 번 있는지."""
    return len(re.findall(_KEY.format(key), re.sub(r"(^|\s)#.*", "", line)))


def _problems(text: str) -> list[str]:
    """이미지를 적고도 밖에 물을 수 있는 자리. 블록 꼴은 바로 다음 줄이, 한 줄 꼴은 같은 중괄호 안이 `pull_policy: never`여야 한다."""
    found = []
    lines = text.splitlines()
    for number, line in enumerate(lines):
        following = lines[number + 1] if number + 1 < len(lines) else ""
        block = re.match(r"( *)image:\s", line)
        if block and following != f"{block[1]}pull_policy: never":
            found.append(f"{number + 1}: {line.strip()}")
        if not block and _keys(line, "image"):
            # 중괄호를 쓰는 변수(`${…}`)를 지운 뒤 image가 든 가장 안쪽 중괄호를 본다. 여러 줄에 걸친 것은 받지 않는다.
            inner = re.findall(r"\{([^{}]*)\}", re.sub(r"\$\{[^}]*\}", "VALUE", line))
            holders = [part for part in inner if _keys(part, "image")]
            if len(holders) != _keys(line, "image") or not all(re.search(r"\bpull_policy: never\s*(,|$)", part) for part in holders):
                found.append(f"{number + 1}: {line.strip()}")
        if _keys(line, "pull_policy") and not re.search(r"\bpull_policy: never\s*(,|\}|$)", line):
            found.append(f"{number + 1}: {line.strip()}")
    return found


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_image_is_never_pulled(path: Path) -> None:
    """`image`를 적은 자리마다 `pull_policy: never`가 있고, 다른 값은 어디에도 없다. 만드는 이미지에는 이름이 있다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    text = path.read_text()
    assert _problems(text) == []
    lines = text.splitlines()
    assert sum(_keys(line, "build") for line in lines) == sum(_keys(line, "image") for line in lines)


@pytest.mark.parametrize(
    ("text", "fine"),
    [
        ("  a:\n    image: x:1\n    pull_policy: never", True),
        ("  a:\n    image: x:1", False),
        ("  a:\n    image: x:1\n    pull_policy: missing", False),
        ("  a:\n    image: x:1\n  b:\n    pull_policy: never", False),
        ("  extra: {image: x:1, pull_policy: never}", True),
        ("  extra: {image: x:1}", False),
        ("  extra: {image: x:1, pull_policy: always}", False),
        ("  extra: {command: [run], image: '${ROBOFRAMEWORK_GPU_IMAGE:-x:1}'}", False),
        ("  extra: {image: '${ROBOFRAMEWORK_GPU_IMAGE:-x:1}', pull_policy: never}", True),
        ('  extra: {"image": x:1}', False),
        ("services: {a: {image: x:1, pull_policy: never}, b: {image: y:1}}", False),
        ("  extra: {\n    image: x:1,\n  }", False),
        ("  # image: x:1", True),
    ],
)
def test_the_check_sees_both_ways_of_writing(text: str, fine: bool) -> None:
    """위 시험의 눈이 블록 꼴과 한 줄 꼴에서 빠진 자리를 모두 본다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    assert (_problems(text) == []) is fine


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
