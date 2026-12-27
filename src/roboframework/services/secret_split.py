"""키 저장소를 서비스마다 나눈다: 기존 저장소에서 적은 이름만 골라 다른 저장 파일에 둔다. 값은 출력하지 않는다.

@doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from roboframework.secrets.store import SecretPaths, SecretStore, require_name

# 실전 주문용 키의 이름과, 그것만 드는 저장 파일의 이름.
# @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
LIVE_ORDER_NAMES = ("KIS_LIVE_ORDER_APP_KEY", "KIS_LIVE_ORDER_APP_SECRET", "KIS_LIVE_ORDER_ACCOUNT_NO")
# @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
LIVE_STORE_NAME = "secrets-trading-live.json"
_LIVE_ORDER_PREFIX = "KIS_LIVE_ORDER_"


def split_secrets(
    environ: Mapping[str, str],
    target: Path,
    names: Sequence[str],
    say: Callable[[str], None] = print,
) -> None:
    """environ이 가리키는 저장소에서 names만 골라 target 저장 파일에 둔다.

    target에 있던 이름 가운데 names에 없거나 원래 저장소에 없는 것은 지운다. 실전 주문용 키는 LIVE_STORE_NAME에만, 셋이 모두 있을 때만 둔다. 같은 열쇠 파일을 쓴다. 틀리면 SecretError나 ValueError, OSError다.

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
    is_live = _is_live_split(target, wanted)
    source = SecretStore(source_paths)
    split = SecretStore(SecretPaths(key_file=source_paths.key_file, store_file=target))
    if is_live:
        _split_live(source, split, say)
        return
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


def _split_live(source: SecretStore, split: SecretStore, say: Callable[[str], None]) -> None:
    """실전 주문용 키 셋을 한 번의 파일 바꾸기로 둔다. 끊겨도 옛 셋과 새 셋이 섞이지 않는다."""
    found = {name: source.get(name) for name in LIVE_ORDER_NAMES}
    values = {name: value for name, value in found.items() if value is not None}
    # 하나라도 없으면 아무것도 두지 않는다. 쓸 수 없는 짝을 만들지 않고, 옛 셋도 지운다.
    has_all = len(values) == len(LIVE_ORDER_NAMES)
    kept = values if has_all else {}
    old = split.names()
    if kept or old:
        split.replace_all(kept)
    for name in LIVE_ORDER_NAMES:
        if name not in values:
            say(f"not stored {name}")
        elif has_all:
            say(f"copied {name}")
        else:
            say(f"not copied {name} (all of the live order keys are needed)")
    for name in old:
        if name not in kept:
            say(f"removed {name}")
    holds = "only the names above" if has_all else "no live order keys"
    say(f"{split.paths.store_file} holds {holds}. {source.paths.store_file} was not changed.")


def _is_live_split(target: Path, wanted: Sequence[str]) -> bool:
    """실전 매매용 저장 파일을 만드는가. 실전 주문용 키와 다른 키가 한 파일에 섞이면 ValueError다."""
    live = [name for name in wanted if name.startswith(_LIVE_ORDER_PREFIX)]
    # 링크로 이어진 다른 이름으로도 섞지 못하게 가리키는 곳의 이름도 본다.
    is_store = LIVE_STORE_NAME in (target.name, target.resolve().name)
    if not live and not is_store:
        return False
    if target.name != LIVE_STORE_NAME or target.is_symlink():
        raise ValueError(f"the live order keys go only to a file named {LIVE_STORE_NAME} that is not a link")
    if set(wanted) != set(LIVE_ORDER_NAMES):
        raise ValueError(f"{LIVE_STORE_NAME} holds exactly {', '.join(LIVE_ORDER_NAMES)}")
    return True
