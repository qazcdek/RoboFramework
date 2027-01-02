"""연결들이 함께 쓰는 주인만 읽는 파일 쓰기.

@doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
"""

import contextlib
import os
import tempfile
from pathlib import Path


def write_private_file(path: Path, text: str) -> None:
    """사용자만 읽고 쓰는 파일에 글을 통째로 바꿔 쓴다. 실패하면 OSError를 낸다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    directory = path.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # mkstemp은 사용자만 읽고 쓰는 권한으로 만든다. 그래서 내용이 다른 사용자에게 보이는 순간이 없다.
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
