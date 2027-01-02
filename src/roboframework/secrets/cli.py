"""키 보관 명령줄: `set`, `list`, `delete`, `import-env`. 값을 출력하는 명령은 없다.

@doc: knowledge/semantic/design/EngineSecrets.md#6-명령
"""

import argparse
import getpass
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from roboframework.secrets.envfile import is_secret_name, parse_env_file
from roboframework.secrets.store import SecretError, SecretPaths, SecretStore, require_name

EXIT_OK = 0
# @doc: knowledge/semantic/design/EngineSecrets.md#6-명령
EXIT_ERROR = 1


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineSecrets.md#6-명령
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    try:
        store = SecretStore(SecretPaths.from_env(env))
        if args.command == "set":
            return _set(store, args.name, sys.stdin if stdin is None else stdin)
        if args.command == "list":
            for name in store.names():
                print(name)
            return EXIT_OK
        if args.command == "delete":
            print(f"deleted {args.name}" if store.delete(args.name) else f"not stored {args.name}")
            return EXIT_OK
        return _import_env(store, Path(args.path), args.names)
    except (SecretError, ValueError, TypeError, OSError) as error:
        # 예외 메시지에는 이름과 경로만 있고 값은 없다.
        print(f"error: {_describe(error)}", file=sys.stderr)
        return EXIT_ERROR


def _describe(error: BaseException) -> str:
    if isinstance(error, OSError):
        return f"{error.strerror or type(error).__name__}: {error.filename}"
    return str(error)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.secrets")
    commands = parser.add_subparsers(dest="command", required=True)
    set_parser = commands.add_parser("set", help="store a value read from a hidden prompt or stdin")
    set_parser.add_argument("name")
    commands.add_parser("list", help="show stored names only")
    delete_parser = commands.add_parser("delete", help="delete a stored value")
    delete_parser.add_argument("name")
    import_parser = commands.add_parser("import-env", help="move keys from a .env file")
    import_parser.add_argument("path", nargs="?", default=".env")
    import_parser.add_argument("--name", dest="names", action="append", default=[])
    return parser


def _set(store: SecretStore, name: str, stdin: TextIO) -> int:
    require_name(name)
    if stdin.isatty():
        value = getpass.getpass(f"{name}: ")
    else:
        value = stdin.read()
        value = value[:-1] if value.endswith("\n") else value
        value = value[:-1] if value.endswith("\r") else value
    store.set(name, value)
    print(f"stored {name}")
    return EXIT_OK


def _import_env(store: SecretStore, path: Path, chosen: Sequence[str]) -> int:
    values = parse_env_file(path.read_text(encoding="utf-8"))
    for name in chosen:
        require_name(name)
        if name not in values:
            raise ValueError(f"{name} is not in {path}")
    imported = []
    for name, value in values.items():
        wanted = name in chosen if chosen else is_secret_name(name)
        if not wanted or not value:
            print(f"skipped {name}")
            continue
        store.set(require_name(name), value)
        imported.append(name)
        print(f"imported {name}")
    print(f"{path} was not changed.")
    if imported:
        print(f"After checking the engine runs, delete these lines from {path}: {', '.join(imported)}")
    return EXIT_OK
