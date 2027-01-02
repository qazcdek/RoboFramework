"""그날 사람에게 보인 목표의 해시. 그날의 상태 파일을 치우고 목표를 다시 만들어도 남아, 앞의 답을 새 목표에 쓰지 않게 한다.

@doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path


class AskedTargetsError(Exception):
    """기록이 있는데 읽지 못했다. 무엇을 보였는지 모르므로 그날은 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """


# 써 보는 크기. 요청과 목록 한 벌보다 크게 잡는다.
_PROBE_BYTES = 256 * 1024


@dataclass(frozen=True, slots=True)
class Asked:
    """보낸 요청이나 목록 하나의 이름과, 그것이 보인 목표 사본의 SHA-256.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """

    request_id: str
    targets_sha256: str


class AskedTargets:
    """`<계좌 폴더>/service/asked/<날짜>.json`. 보낸 차례대로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """

    def __init__(self, trading_dir: Path) -> None:
        self._folder = Path(trading_dir) / "service" / "asked"

    def is_writable(self) -> bool:
        """지금 이 폴더에 쓸 수 있는가."""
        return is_writable(self._folder)

    def path(self, day: date) -> Path:
        return self._folder / f"{day.isoformat()}.json"

    def read(self, day: date) -> tuple[Asked, ...]:
        """그날 보낸 것들. 없으면 비었고, 읽지 못하면 AskedTargetsError다."""
        path = self.path(day)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            asked = tuple(Asked(item["request_id"], item["targets_sha256"]) for item in data["requests"])
            if data["day"] != day.isoformat() or not asked:
                raise ValueError("wrong day or no request")
            if not all(isinstance(value, str) and value for item in asked for value in asdict(item).values()):
                raise ValueError("a name or hash is not text")
        except FileNotFoundError:
            return ()
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            raise AskedTargetsError(f"{path.name}: {type(error).__name__}") from None
        return asked

    def add(self, day: date, request_id: str, targets_sha256: str) -> None:
        """보내기 전에 적는다(보낸 뒤 적기 전에 죽으면 막지 못하므로). 마지막 것과 같으면 다시 쓰지 않는다."""
        asked, new = self.read(day), Asked(request_id, targets_sha256)
        if asked and asked[-1] == new:
            return
        path = self.path(day)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".asked-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"day": day.isoformat(), "requests": [asdict(item) for item in (*asked, new)]}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def is_writable(folder: Path) -> bool:
    """폴더에 작은 파일을 써 보고 지운다. 자리가 다시 생겼는지 볼 때 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder) as stream:
            stream.write(b"0" * _PROBE_BYTES)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        return False
    return True
