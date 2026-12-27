"""`.env` 파일 읽기와 옮길 이름의 규칙.

@doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
"""

import re

_LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
# 실전 주문용 키의 이름의 앞. 저장 파일에서만 읽는다.
# @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
LIVE_ORDER_PREFIX = "KIS_LIVE_ORDER_"
_SECRET_SUFFIXES = ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD", "_ACCOUNT")


def parse_env_file(text: str) -> dict[str, str]:
    """`.env` 내용을 이름과 값으로 읽는다. 틀린 줄은 줄 번호만 담은 ValueError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _LINE.fullmatch(stripped)
        if match is None:
            raise ValueError(f".env line {number} is not NAME=value")
        values[match.group(1)] = _value(match.group(2), number)
    return values


def _value(raw: str, number: int) -> str:
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)
        rest = raw[end + 1 :].strip() if end > 0 else ""
        if end < 0 or (rest and not rest.startswith("#")):
            raise ValueError(f".env line {number} has a broken quoted value")
        return raw[1:end]
    comment = raw.find(" #")
    return (raw if comment < 0 else raw[:comment]).strip()


def is_secret_name(name: str) -> bool:
    """import-env가 기본으로 옮기는 이름인지.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    if name.startswith("ROBOFRAMEWORK_"):
        return False
    return name.endswith(_SECRET_SUFFIXES) or name.startswith(("KIS_PAPER_", LIVE_ORDER_PREFIX))
