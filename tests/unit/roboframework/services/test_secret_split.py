"""키 저장소 나누기의 단위 테스트. 저장소는 임시 폴더의 가짜다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import os
from pathlib import Path

import pytest

from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services.cli import main
from roboframework.services.secret_split import LIVE_ORDER_NAMES, LIVE_STORE_NAME

VALUES = {
    "KIS_APP_KEY": "real-app-key-value",
    "KIS_PAPER_APP_KEY": "paper-app-key-value",
    "TELEGRAM_BOT_TOKEN": "bot-token-value",
}


def _source(tmp_path: Path) -> dict[str, str]:
    environ = {
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "config" / "secrets.key"),
        "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "data" / "secrets.json"),
    }
    store = SecretStore(SecretPaths.from_env(environ))
    for name, value in VALUES.items():
        store.set(name, value)
    return environ


def test_split_store_holds_only_the_named_keys(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """적은 이름만 같은 열쇠로 옮기고, 없는 이름은 알리며, 있던 다른 이름과 원래 저장소에 없는 이름의 옛 값은 지운다. 값은 출력하지 않고 원래 저장소는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _source(tmp_path)
    source_file = Path(environ["ROBOFRAMEWORK_SECRETS_FILE"])
    before = source_file.read_text()
    target = tmp_path / "data" / "secrets-trading.json"
    split = SecretStore(SecretPaths(key_file=Path(environ["ROBOFRAMEWORK_SECRETS_KEY_FILE"]), store_file=target))
    split.set("TELEGRAM_BOT_TOKEN", "old")
    split.set("KIS_PAPER_ACCOUNT_NO", "stale-account-value")

    code = main(["split-secrets", "--to", str(target), "KIS_PAPER_APP_KEY", "KIS_PAPER_ACCOUNT_NO"], environ=environ)

    out = capsys.readouterr()
    assert code == 0
    assert split.names() == ("KIS_PAPER_APP_KEY",)
    assert split.get("KIS_PAPER_APP_KEY") == VALUES["KIS_PAPER_APP_KEY"]
    assert "copied KIS_PAPER_APP_KEY" in out.out
    assert "not stored KIS_PAPER_ACCOUNT_NO" in out.out
    assert "removed TELEGRAM_BOT_TOKEN" in out.out
    assert "removed KIS_PAPER_ACCOUNT_NO" in out.out
    assert "stale-account-value" not in out.out + target.read_text()
    assert not any(value in out.out + out.err for value in VALUES.values())
    assert source_file.read_text() == before
    assert oct(target.stat().st_mode & 0o777) == "0o600"


def test_bad_targets_and_keys_exit_2_without_values(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """원래 저장소와 같은 파일, 상대 경로, 틀린 이름, 맞지 않는 열쇠는 `2`이고 값은 출력하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _source(tmp_path)
    same = environ["ROBOFRAMEWORK_SECRETS_FILE"]
    assert main(["split-secrets", "--to", same, "KIS_APP_KEY"], environ=environ) == 2
    assert main(["split-secrets", "--to", "relative.json", "KIS_APP_KEY"], environ=environ) == 2
    assert main(["split-secrets", "--to", str(tmp_path / "x.json"), "lower"], environ=environ) == 2
    other_key = {**environ, "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "other" / "secrets.key")}
    SecretStore(SecretPaths.from_env({**other_key, "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "o.json")})).set("A", "b")
    assert main(["split-secrets", "--to", str(tmp_path / "y.json"), "KIS_APP_KEY"], environ=other_key) == 2
    out = capsys.readouterr()
    assert not any(value in out.out + out.err for value in VALUES.values())


LIVE_VALUES = {
    "KIS_LIVE_ORDER_APP_KEY": "made-up-live-app-key",
    "KIS_LIVE_ORDER_APP_SECRET": "made-up-live-app-secret",
    "KIS_LIVE_ORDER_ACCOUNT_NO": "made-up-live-account",
}


def _live_source(tmp_path: Path, names: tuple[str, ...] = LIVE_ORDER_NAMES) -> dict[str, str]:
    environ = _source(tmp_path)
    store = SecretStore(SecretPaths.from_env(environ))
    for name in names:
        store.set(name, LIVE_VALUES[name])
    # 환경 변수의 값은 어느 때에도 쓰지 않는다.
    return environ | {name: "made-up-from-environment" for name in LIVE_ORDER_NAMES}


def _split(environ: dict[str, str], target: Path) -> SecretStore:
    return SecretStore(SecretPaths(key_file=Path(environ["ROBOFRAMEWORK_SECRETS_KEY_FILE"]), store_file=target))


def test_live_order_keys_go_only_to_the_live_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """실전 주문용 키 셋은 실전 매매용 저장 파일에만 들고, 값은 출력과 기록에 없고 원래 저장소는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _live_source(tmp_path)
    before = Path(environ["ROBOFRAMEWORK_SECRETS_FILE"]).read_bytes()
    target = tmp_path / "data" / LIVE_STORE_NAME
    assert main(["split-secrets", "--to", str(target), *LIVE_ORDER_NAMES], environ=environ) == 0
    live = _split(environ, target)
    assert {name: live.get(name) for name in live.names()} == LIVE_VALUES
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert Path(environ["ROBOFRAMEWORK_SECRETS_FILE"]).read_bytes() == before
    out = capsys.readouterr()
    told = out.out + out.err + caplog.text + target.read_text()
    assert not any(value in told for value in [*LIVE_VALUES.values(), "made-up-from-environment"])


@pytest.mark.parametrize("file", [
    "secrets-collection.json", "secrets-realtime.json", "secrets-trading.json", "secrets-telegram.json",
    "secrets-feedback.json", "secrets-trading-live.json.bak", "link.json"])
def test_live_order_keys_are_refused_elsewhere(tmp_path: Path, file: str) -> None:
    """실전 주문용 키는 하나라도, 다른 키와 함께여도 다른 저장 파일에 들지 못하고 파일도 생기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _live_source(tmp_path)
    target = tmp_path / "data" / file
    if file == "link.json":
        target.symlink_to(tmp_path / "data" / LIVE_STORE_NAME)
    for names in (LIVE_ORDER_NAMES, *((name,) for name in LIVE_ORDER_NAMES), ("KIS_APP_KEY", LIVE_ORDER_NAMES[2]),
                  ("KIS_LIVE_ORDER_OTHER",)):
        assert main(["split-secrets", "--to", str(target), *names], environ=environ) == 2
    assert not target.exists() and not (tmp_path / "data" / LIVE_STORE_NAME).exists()


def test_the_live_store_takes_nothing_else(tmp_path: Path) -> None:
    """실전 매매용 저장 파일은 실전 주문용 키 셋을 모두 적은 때만 만든다. 다른 파일로 가는 링크에도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _live_source(tmp_path)
    target = tmp_path / "data" / LIVE_STORE_NAME
    for names in (("KIS_PAPER_APP_KEY",), LIVE_ORDER_NAMES[:2], (*LIVE_ORDER_NAMES, "KIS_APP_KEY")):
        assert main(["split-secrets", "--to", str(target), *names], environ=environ) == 2
    assert not target.exists()
    target.symlink_to(tmp_path / "data" / "secrets-trading.json")
    assert main(["split-secrets", "--to", str(target), *LIVE_ORDER_NAMES], environ=environ) == 2
    assert not target.exists()


@pytest.mark.parametrize("names", [(), LIVE_ORDER_NAMES[:1], LIVE_ORDER_NAMES[:2], LIVE_ORDER_NAMES[1:]])
def test_missing_live_order_keys_make_no_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], names: tuple[str, ...]
) -> None:
    """원래 저장소에 하나라도 없으면 파일을 만들지 않고, 있던 파일에서는 옛 셋을 모두 지운다. 환경 변수로 채우지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _live_source(tmp_path, names)
    target = tmp_path / "new" / LIVE_STORE_NAME
    command = ["split-secrets", "--to", str(target), *LIVE_ORDER_NAMES]
    assert main(command, environ=environ) == 0
    assert not target.parent.exists()
    out = capsys.readouterr().out
    assert out.count("not stored KIS_LIVE_ORDER_") == 3 - len(names) and "\ncopied" not in "\n" + out
    old = _split(environ, target)
    for name in LIVE_ORDER_NAMES:
        old.set(name, "made-up-old-value")
    assert main(command, environ=environ) == 0
    assert old.names() == ()
    assert "made-up" not in out + capsys.readouterr().out


@pytest.mark.parametrize("is_missing", [False, True])
@pytest.mark.parametrize("has_old", [False, True])
def test_live_order_keys_change_in_one_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_old: bool, is_missing: bool
) -> None:
    """실전 키는 파일을 한 번만 바꿔 쓰거나 지운다. 그 바꾸기의 바로 앞에서 끊기면 옛 셋(없었으면 없음)이 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    environ = _live_source(tmp_path, LIVE_ORDER_NAMES[:2] if is_missing else LIVE_ORDER_NAMES)
    target = tmp_path / "data" / LIVE_STORE_NAME
    live = _split(environ, target)
    old = {name: f"made-up-old-{name}" for name in LIVE_ORDER_NAMES} if has_old else {}
    for name, value in old.items():
        live.set(name, value)
    before = target.read_bytes() if has_old else None
    command = ["split-secrets", "--to", str(target), *LIVE_ORDER_NAMES]
    replace, calls = os.replace, []

    def cut(source: str, to: Path) -> None:
        calls.append(to)
        raise KeyboardInterrupt

    def counted(source: str, to: Path) -> None:
        calls.append(to)
        replace(source, to)

    expected = [] if is_missing and not has_old else [target]
    monkeypatch.setattr(os, "replace", cut)
    if expected:
        with pytest.raises(KeyboardInterrupt):
            main(command, environ=environ)
    assert (target.read_bytes() if target.exists() else None) == before
    assert not list(target.parent.glob(".secrets-*"))
    calls.clear()
    monkeypatch.setattr(os, "replace", counted)
    assert main(command, environ=environ) == 0
    assert calls == expected
    assert {name: live.get(name) for name in live.names()} == ({} if is_missing else LIVE_VALUES)


def test_no_compose_file_uses_the_live_store() -> None:
    """실전 매매용 저장 파일을 말하는 구성은 실전의 것 하나뿐이고, 실전 주문용 키의 이름은 어디에도 없다.

    @doc: knowledge/semantic/design/Deploy.md#412-서비스마다-나눈-키-저장소
    """
    deploy = Path(__file__).parents[4] / "deploy"
    files = [path for path in deploy.rglob("*") if path.is_file()]
    assert any(path.name == "compose.trading.secrets.yaml" for path in files)
    for path in files:
        content = path.read_bytes()
        assert b"KIS_LIVE_ORDER" not in content
        assert (LIVE_STORE_NAME.encode() in content) == (path.name == "compose.trading-live.yaml")
