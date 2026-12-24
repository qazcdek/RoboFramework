"""키 저장소 나누기의 단위 테스트. 저장소는 임시 폴더의 가짜다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

from pathlib import Path

import pytest

from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services.cli import main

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
