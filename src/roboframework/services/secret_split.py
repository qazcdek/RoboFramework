"""키 저장소를 서비스마다 나눈다: 기존 저장소에서 적은 이름만 골라 다른 저장 파일에 둔다. 값은 출력하지 않는다.

@doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from roboframework.secrets.store import SecretPaths, SecretStore, require_name


def split_secrets(
    environ: Mapping[str, str],
    target: Path,
    names: Sequence[str],
    say: Callable[[str], None] = print,
) -> None:
    """environ이 가리키는 저장소에서 names만 골라 target 저장 파일에 둔다.

    target에 있던 이름 가운데 names에 없거나 원래 저장소에 없는 것은 지운다. 같은 열쇠 파일을 쓴다. 틀리면 SecretError나 ValueError, OSError다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    wanted = [require_name(name) for name in names]
    if not wanted:
        raise ValueError("name at least one key")
    source_paths = SecretPaths.from_env(environ)
    target = Path(target).expanduser()
    if not target.is_absolute():
        raise ValueError(f"--to {target} must be an absolute path")
    if target.resolve() == source_paths.store_file.resolve():
        raise ValueError(f"--to {target} is the source store itself")
    source = SecretStore(source_paths)
    split = SecretStore(SecretPaths(key_file=source_paths.key_file, store_file=target))
    copied = set()
    for name in wanted:
        value = source.get(name)
        if value is None:
            say(f"not stored {name}")
            continue
        split.set(name, value)
        copied.add(name)
        say(f"copied {name}")
    # 적지 않은 이름과 원래 저장소에 없는 이름을 지워, 지운 키의 옛 값이 남지 않게 한다.
    for name in split.names():
        if name not in copied:
            split.delete(name)
            say(f"removed {name}")
    say(f"{target} holds only the names above. {source_paths.store_file} was not changed.")
