"""키 저장소의 단위 테스트. 값은 지어낸 것이다.

@doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
"""

import json
import stat
from pathlib import Path

import pytest

from roboframework.secrets import (
    SecretKeyError,
    SecretPaths,
    SecretStore,
    SecretStoreError,
    create_key,
    load_key,
)

VALUE = "fake-value-7f3a9c"


def _store(environ: dict[str, str]) -> SecretStore:
    return SecretStore(SecretPaths.from_env(environ))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_set_get_replace_delete_and_names(environ: dict[str, str]) -> None:
    """넣고 읽고 바꾸고 지운다. 이름은 정렬해 준다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    store = _store(environ)
    assert store.names() == ()
    assert store.get("KIS_APP_KEY") is None

    store.set("KIS_APP_KEY", VALUE)
    store.set("GEMINI_API_KEY", "한글 값 ok")
    assert store.get("KIS_APP_KEY") == VALUE
    assert store.get("GEMINI_API_KEY") == "한글 값 ok"
    assert store.names() == ("GEMINI_API_KEY", "KIS_APP_KEY")

    store.set("KIS_APP_KEY", "second")
    assert store.get("KIS_APP_KEY") == "second"
    assert store.delete("KIS_APP_KEY")
    assert not store.delete("KIS_APP_KEY")
    assert store.names() == ("GEMINI_API_KEY",)


def test_creates_private_files(environ: dict[str, str]) -> None:
    """처음 넣을 때 열쇠를 만든다. 열쇠·저장 파일은 600, 폴더는 700이고 저장 파일에 평문이 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#3-파일과-경로
    """
    store = _store(environ)
    store.set("TELEGRAM_BOT_TOKEN", VALUE)

    paths = store.paths
    assert _mode(paths.key_file) == 0o600
    assert _mode(paths.store_file) == 0o600
    assert _mode(paths.key_file.parent) == 0o700
    assert _mode(paths.store_file.parent) == 0o700
    text = paths.store_file.read_text(encoding="utf-8")
    assert VALUE not in text
    document = json.loads(text)
    assert document["version"] == 1
    assert set(document["entries"]) == {"TELEGRAM_BOT_TOKEN"}
    assert len(load_key(paths.key_file)) == 32
    # 임시 파일이 남지 않는다. 쓰기 잠금 파일만 옆에 있다(600).
    assert sorted(p.name for p in paths.store_file.parent.iterdir()) == ["secrets.json", "secrets.json.lock"]
    assert _mode(paths.store_file.with_name("secrets.json.lock")) == 0o600


def test_writes_from_two_processes_keep_both(environ: dict[str, str]) -> None:
    """명령줄과 엔진 API처럼 두 프로세스가 겹쳐 넣어도 앞서 넣은 이름이 사라지지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    import multiprocessing

    store = _store(environ)
    store.set("FIRST_KEY", VALUE)
    context = multiprocessing.get_context("fork")
    workers = [context.Process(target=_put_many, args=(store.paths, f"WORKER_{n}_")) for n in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert worker.exitcode == 0
    assert set(store.names()) == {"FIRST_KEY"} | {f"WORKER_{n}_{i}" for n in range(4) for i in range(15)}


def test_busy_lock_gives_up(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """잠금을 얻지 못하면 SecretStoreError이고 저장 파일은 그대로다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    import fcntl

    import roboframework.secrets.store as module

    store = _store(environ)
    store.set("FIRST_KEY", VALUE)
    monkeypatch.setattr(module, "_LOCK_SECONDS", 0.2)
    with open(store.paths.store_file.with_name("secrets.json.lock"), "a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(SecretStoreError, match="busy"):
            store.set("SECOND_KEY", VALUE)
        with pytest.raises(SecretStoreError, match="busy"):
            store.delete("FIRST_KEY")
    assert store.names() == ("FIRST_KEY",)


def _put_many(paths, prefix: str) -> None:
    store = SecretStore(paths)
    for i in range(15):
        store.set(f"{prefix}{i}", VALUE)


def test_create_key_never_overwrites(tmp_path: Path) -> None:
    """있는 열쇠를 덮어쓰지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """
    path = tmp_path / "k" / "secrets.key"
    create_key(path)
    before = path.read_bytes()

    with pytest.raises(FileExistsError):
        create_key(path)
    assert path.read_bytes() == before


def test_wide_permission_key_is_refused(environ: dict[str, str]) -> None:
    """그룹이나 다른 사용자가 읽을 수 있는 열쇠는 거부한다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """
    store = _store(environ)
    store.set("KIS_APP_KEY", VALUE)
    store.paths.key_file.chmod(0o644)

    with pytest.raises(SecretKeyError, match="chmod 600"):
        store.get("KIS_APP_KEY")
    store.paths.key_file.chmod(0o600)
    assert store.get("KIS_APP_KEY") == VALUE


def test_wrong_key(environ: dict[str, str]) -> None:
    """다른 열쇠로는 읽지도 넣지도 못하고, 오류에 이름이 있고 값은 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    store = _store(environ)
    store.set("KIS_APP_KEY", VALUE)
    store.paths.key_file.unlink()
    create_key(store.paths.key_file)

    with pytest.raises(SecretKeyError) as caught:
        store.get("KIS_APP_KEY")
    assert "KIS_APP_KEY" in str(caught.value)
    assert VALUE not in str(caught.value)
    with pytest.raises(SecretKeyError):
        store.set("OTHER_KEY", "x")


def test_missing_key_is_not_recreated(environ: dict[str, str]) -> None:
    """저장 파일이 있는데 열쇠가 없으면 새로 만들지 않는다. 이름 보기와 지우기는 된다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    store = _store(environ)
    store.set("KIS_APP_KEY", VALUE)
    store.paths.key_file.unlink()

    with pytest.raises(SecretKeyError, match="KIS_APP_KEY"):
        store.get("KIS_APP_KEY")
    with pytest.raises(SecretKeyError):
        store.set("KIS_APP_SECRET", "x")
    assert not store.paths.key_file.exists()
    assert store.names() == ("KIS_APP_KEY",)
    assert store.delete("KIS_APP_KEY")


@pytest.mark.parametrize("content", [b"not base64 !!", b"c2hvcnQ=\n"])
def test_broken_key_file(tmp_path: Path, content: bytes) -> None:
    """base64가 아니거나 32바이트가 아닌 열쇠는 SecretKeyError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#32-열쇠-파일
    """
    path = tmp_path / "secrets.key"
    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(SecretKeyError):
        load_key(path)
    with pytest.raises(SecretKeyError, match="not found"):
        load_key(tmp_path / "missing.key")


def test_swapped_ciphertexts_fail(environ: dict[str, str]) -> None:
    """두 키의 암호문을 맞바꾸면 복호화가 실패한다.

    @doc: knowledge/semantic/design/EngineSecrets.md#33-저장-파일
    """
    store = _store(environ)
    store.set("KIS_APP_KEY", "one")
    store.set("KIS_APP_SECRET", "two")
    path = store.paths.store_file
    document = json.loads(path.read_text(encoding="utf-8"))
    entries = document["entries"]
    entries["KIS_APP_KEY"], entries["KIS_APP_SECRET"] = (
        entries["KIS_APP_SECRET"],
        entries["KIS_APP_KEY"],
    )
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(SecretKeyError, match="KIS_APP_KEY"):
        store.get("KIS_APP_KEY")


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        '{"version": 2, "key_id": "x", "entries": {}}',
        '{"version": 1, "key_id": "x", "entries": {"bad name": {"nonce": "", "ciphertext": ""}}}',
        '{"version": 1, "key_id": "x", "entries": {"A": {"nonce": 1, "ciphertext": ""}}}',
        "[]",
    ],
)
def test_broken_store(environ: dict[str, str], text: str) -> None:
    """모양이 틀리거나 JSON이 아닌 저장 파일은 SecretStoreError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#33-저장-파일
    """
    store = _store(environ)
    store.paths.store_file.parent.mkdir(parents=True)
    store.paths.store_file.write_text(text, encoding="utf-8")

    with pytest.raises(SecretStoreError):
        store.names()


def test_bad_names_and_values(environ: dict[str, str]) -> None:
    """잘못된 이름은 이름을 담은 ValueError, 빈 값은 값 없이 ValueError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#4-저장소
    """
    store = _store(environ)
    with pytest.raises(ValueError, match="kis_app_key"):
        store.set("kis_app_key", VALUE)
    with pytest.raises(TypeError):
        store.get(3)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must not be empty"):
        store.set("KIS_APP_KEY", "")
    with pytest.raises(TypeError) as typed:
        store.set("KIS_APP_KEY", b"fake-bytes")  # type: ignore[arg-type]
    assert "fake-bytes" not in str(typed.value)
    with pytest.raises(TypeError):
        SecretStore("path")  # type: ignore[arg-type]


def test_value_is_not_in_repr(environ: dict[str, str]) -> None:
    """repr에는 경로만 있고 값은 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#1-원칙
    """
    store = _store(environ)
    store.set("KIS_APP_KEY", VALUE)

    assert VALUE not in repr(store)
    assert VALUE not in repr(store.paths)
    assert "secrets.json" in repr(store)


def test_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """환경 변수, XDG 폴더, 홈 폴더 순서로 정하고 상대 경로는 받지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#31-경로
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    default = SecretPaths.from_env({})
    assert default.key_file == tmp_path / "home/.config/roboframework/secrets.key"
    assert default.store_file == tmp_path / "home/.local/share/roboframework/secrets.json"
    xdg = SecretPaths.from_env(
        {"XDG_CONFIG_HOME": str(tmp_path / "c"), "XDG_DATA_HOME": str(tmp_path / "d")}
    )
    assert xdg.key_file == tmp_path / "c/roboframework/secrets.key"
    assert xdg.store_file == tmp_path / "d/roboframework/secrets.json"
    with pytest.raises(ValueError):
        SecretPaths.from_env({"ROBOFRAMEWORK_SECRETS_FILE": "relative.json"})
    with pytest.raises(ValueError):
        SecretPaths.from_env({"XDG_CONFIG_HOME": "relative"})
