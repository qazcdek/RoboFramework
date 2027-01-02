"""명령줄: `python -m roboframework.isolation reap`. 3.6의 정리 타이머가 부른다(격리 도구는 타이머를 설치하지 않는다).

@doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
"""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from .errors import SandboxError
from .reaper import ReapResult, reap_sandboxes


def main(
    argv: Sequence[str] | None = None,
    *,
    reap: Callable[..., ReapResult] = reap_sandboxes,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """`reap`: 지운 것을 `<종류> <이름>`으로 한 줄씩 쓰고, 실패하면 오류를 쓰고 1을 돌려준다.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = argparse.ArgumentParser(prog="python -m roboframework.isolation")
    commands = parser.add_subparsers(dest="command", required=True)
    reaping = commands.add_parser("reap", help="remove leftover sandbox containers, volumes and run folders")
    reaping.add_argument("--prefix", help="only names that start with <prefix>-")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=err)
    try:
        result = reap(prefix=args.prefix)
    except SandboxError as error:
        print(f"reap failed: {error}", file=err)
        return 1
    for kind, names in (("container", result.containers), ("volume", result.volumes), ("folder", result.folders)):
        for name in names:
            print(f"{kind} {name}", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
