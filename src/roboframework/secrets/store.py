"""키 값을 암호화해 두는 저장 파일과 열쇠 파일.

@doc: knowledge/semantic/design/EngineSecrets.md#3-파일과-경로
@doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
"""

import base64
import contextlib
import fcntl
import binascii
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# @doc: knowledge/semantic/design/EngineSecrets.md#31-경로
KEY_FILE_ENV = "ROBOFRAMEWORK_SECRETS_KEY_FILE"
# @doc: knowledge/semantic/design/EngineSecrets.md#31-경로
STORE_FILE_ENV = "ROBOFRAMEWORK_SECRETS_FILE"
_KEY_BYTES = 32
_NONCE_BYTES = 12
_LOCK_SECONDS = 30.0
_VERSION = 1
_KEY_ID_LABEL = b"roboframework-secrets-key-id"
_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


class SecretError(Exception):
    """키 보관 오류의 바탕. 메시지에는 키 이름만 담고 값은 담지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """


class SecretKeyError(SecretError):
    """열쇠가 없거나, 권한이 넓거나, 망가졌거나, 저장 파일과 맞지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """


class SecretStoreError(SecretError):
    """저장 파일을 읽을 수 없거나 모양이 틀렸다.

    @doc: knowledge/semantic/design/EngineSecrets.md#33-저장-파일
    """


class SecretEnvironmentError(SecretError):
    """실전 주문용 키가 환경 변수에 있다. 저장 파일에 값이 있어도 읽지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """


class SecretNotFoundError(SecretError):
    """저장 파일에도 환경 변수에도 그 이름이 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """


def require_name(name: object) -> str:
    """키 이름을 검사한다. 이름은 비밀이 아니므로 메시지에 담는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    if not isinstance(name, str):
        raise TypeError(f"secret name must be str, got {type(name).__name__}")
    if not _NAME.fullmatch(name):
        raise ValueError(f"secret name must match [A-Z][A-Z0-9_]*, got {name!r}")
    return name


def _require_value(value: object) -> str:
    # 값은 메시지에 담지 않는다.
    if not isinstance(value, str):
        raise TypeError(f"secret value must be str, got {type(value).__name__}")
    if not value:
        raise ValueError("secret value must not be empty")
    return value


def _absolute(text: str, name: str) -> Path:
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path, got {text!r}")
    return path


def _xdg(environ: Mapping[str, str], variable: str, fallback: str) -> Path:
    base = environ.get(variable, "").strip()
    folder = _absolute(base, variable) if base else Path.home() / fallback
    return folder / "roboframework"


@dataclass(frozen=True, slots=True, kw_only=True)
class SecretPaths:
    """열쇠 파일과 저장 파일의 경로.

    @doc: knowledge/semantic/design/EngineSecrets.md#31-경로
    """

    key_file: Path
    store_file: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "SecretPaths":
        """환경 변수에서 경로를 정한다. 없으면 XDG 기본 경로다.

        @doc: knowledge/semantic/design/EngineSecrets.md#31-경로
        """
        key_text = environ.get(KEY_FILE_ENV, "").strip()
        store_text = environ.get(STORE_FILE_ENV, "").strip()
        key_file = (
            _absolute(key_text, KEY_FILE_ENV)
            if key_text
            else _xdg(environ, "XDG_CONFIG_HOME", ".config") / "secrets.key"
        )
        store_file = (
            _absolute(store_text, STORE_FILE_ENV)
            if store_text
            else _xdg(environ, "XDG_DATA_HOME", ".local/share") / "secrets.json"
        )
        return cls(key_file=key_file, store_file=store_file)


def _make_private_folder(folder: Path) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)


def create_key(path: Path) -> None:
    """무작위 열쇠를 권한 600의 새 파일로 만든다. 이미 있으면 FileExistsError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """
    path = Path(path)
    _make_private_folder(path.parent)
    text = base64.b64encode(os.urandom(_KEY_BYTES)) + b"\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(text)


def load_key(path: Path) -> bytes:
    """열쇠를 읽는다. 없거나, 권한이 넓거나, 망가졌으면 SecretKeyError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """
    path = Path(path)
    try:
        mode = path.stat().st_mode
        raw = path.read_bytes()
    except FileNotFoundError:
        raise SecretKeyError(f"secret key file not found: {path}") from None
    except OSError as error:
        raise SecretKeyError(f"cannot read secret key file {path}: {error.strerror}") from None
    if os.name == "posix" and stat.S_IMODE(mode) & 0o077:
        raise SecretKeyError(
            f"secret key file {path} is readable by others "
            f"(mode {stat.S_IMODE(mode):o}); run chmod 600"
        )
    try:
        key = base64.b64decode(raw.strip(), validate=True)
    except binascii.Error:
        raise SecretKeyError(f"secret key file {path} is not base64") from None
    if len(key) != _KEY_BYTES:
        raise SecretKeyError(f"secret key file {path} must hold {_KEY_BYTES} bytes")
    return key


def _key_id(key: bytes) -> str:
    return hashlib.sha256(_KEY_ID_LABEL + key).digest()[:16].hex()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class SecretStore:
    """저장 파일 하나. 부를 때마다 파일을 새로 읽는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """

    def __init__(self, paths: SecretPaths) -> None:
        if not isinstance(paths, SecretPaths):
            raise TypeError(f"paths must be SecretPaths, got {type(paths).__name__}")
        self._paths = paths

    def __repr__(self) -> str:
        return (
            f"SecretStore(key_file={str(self._paths.key_file)!r}, "
            f"store_file={str(self._paths.store_file)!r})"
        )

    @property
    def paths(self) -> SecretPaths:
        return self._paths

    def names(self) -> tuple[str, ...]:
        """저장된 이름을 정렬해 돌려준다. 열쇠를 읽지 않는다.

        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        document = self._read()
        return () if document is None else tuple(sorted(document["entries"]))

    def get(self, name: str) -> str | None:
        """값을 풀어 돌려준다. 이름이 없으면 None이다.

        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        return self.get_together((name,)).get(name)

    def get_together(self, names: Iterable[str]) -> dict[str, str]:
        """이름 여럿을 파일을 한 번만 읽어 푼다. 없는 이름은 빠진다. 짝이 맞아야 하는 키의 옛것과 새것이 섞이지 않는다.

        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        wanted = [require_name(name) for name in names]
        document = self._read()
        if document is None:
            return {}
        return {name: self._decrypt(document, name) for name in wanted if name in document["entries"]}

    def _decrypt(self, document: dict, name: str) -> str:
        key = self._matching_key(document, name)
        entry = document["entries"][name]
        try:
            plain = AESGCM(key).decrypt(
                base64.b64decode(entry["nonce"], validate=True),
                base64.b64decode(entry["ciphertext"], validate=True),
                name.encode("ascii"),
            )
        except binascii.Error:
            raise SecretStoreError(f"broken entry {name} in {self._paths.store_file}") from None
        except InvalidTag:
            raise SecretKeyError(f"cannot decrypt secret {name}: wrong key or tampered entry") from None
        try:
            return plain.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretStoreError(f"secret {name} is not UTF-8 text") from None

    def set(self, name: str, value: str) -> None:
        """값을 넣거나 바꾼다. 처음이면 열쇠를 만든다.

        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        require_name(name)
        _require_value(value)
        with self._write_lock():
            self._set_locked(name, value)

    def replace_all(self, values: Mapping[str, str]) -> None:
        """든 것을 모두 values로 바꾼다. 파일을 한 번만 바꾸므로 끊겨도 옛것과 새것이 섞이지 않는다. 비었으면 모두 지운다.

        @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        for name, value in values.items():
            require_name(name)
            _require_value(value)
        with self._write_lock():
            document = self._read()
            if document is not None:
                document["entries"] = {}
            for name, value in values.items():
                document = self._with_entry(document, name, value)
            if document is not None:
                self._write(document)

    def _set_locked(self, name: str, value: str) -> None:
        self._write(self._with_entry(self._read(), name, value))

    def _with_entry(self, document: dict | None, name: str, value: str) -> dict:
        if document is None:
            if not self._paths.key_file.exists():
                create_key(self._paths.key_file)
            key = load_key(self._paths.key_file)
            document = {"version": _VERSION, "key_id": _key_id(key), "entries": {}}
        else:
            key = self._matching_key(document, name)
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), name.encode("ascii"))
        document["entries"][name] = {"nonce": _b64(nonce), "ciphertext": _b64(ciphertext)}
        return document

    def delete(self, name: str) -> bool:
        """지우고 참을, 없었으면 거짓을 돌려준다. 열쇠를 읽지 않는다.

        @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
        """
        require_name(name)
        with self._write_lock():
            document = self._read()
            if document is None or name not in document["entries"]:
                return False
            del document["entries"][name]
            self._write(document)
            return True

    @contextlib.contextmanager
    def _write_lock(self) -> Iterator[None]:
        # 명령줄과 엔진 API가 겹쳐 읽고 고쳐 써도 한쪽이 사라지지 않게 한다.
        path = self._paths.store_file.with_name(self._paths.store_file.name + ".lock")
        try:
            _make_private_folder(path.parent)
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            raise SecretStoreError(f"cannot open the lock {path.name}: {type(error).__name__}") from None
        try:
            deadline = time.monotonic() + _LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise SecretStoreError(f"the secret store is busy: {path.name} is held") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(descriptor)

    def _matching_key(self, document: dict, name: str) -> bytes:
        try:
            key = load_key(self._paths.key_file)
        except SecretKeyError as error:
            raise SecretKeyError(f"cannot use secret {name}: {error}") from None
        if _key_id(key) != document["key_id"]:
            raise SecretKeyError(
                f"cannot use secret {name}: key file {self._paths.key_file} "
                f"does not match {self._paths.store_file}"
            )
        return key

    def _read(self) -> dict | None:
        path = self._paths.store_file
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as error:
            raise SecretStoreError(f"cannot read secret store {path}: {type(error).__name__}") from None
        try:
            document = json.loads(text)
        except json.JSONDecodeError:
            raise SecretStoreError(f"secret store {path} is not JSON") from None
        if not _well_formed(document):
            raise SecretStoreError(f"secret store {path} has an unknown shape or version")
        return document

    def _write(self, document: dict) -> None:
        path = self._paths.store_file
        _make_private_folder(path.parent)
        # 이름 바꾸기로 저장해, 쓰다 멈춰도 반쯤 쓴 파일이 남지 않게 한다.
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".secrets-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(document, stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _well_formed(document: object) -> bool:
    if not isinstance(document, dict) or document.get("version") != _VERSION:
        return False
    if not isinstance(document.get("key_id"), str) or not isinstance(document.get("entries"), dict):
        return False
    for name, entry in document["entries"].items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return False
        if not isinstance(entry, dict) or set(entry) != {"nonce", "ciphertext"}:
            return False
        if not all(isinstance(entry[field], str) for field in entry):
            return False
    return True
