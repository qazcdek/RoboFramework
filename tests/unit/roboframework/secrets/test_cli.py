"""키 보관 명령줄의 단위 테스트. 값은 지어낸 것이다.

@doc: knowledge/semantic/design/EngineSecrets.md#6-명령
"""

import io
import logging
from pathlib import Path

import pytest

from roboframework.secrets import SecretPaths, SecretStore
from roboframework.secrets.cli import EXIT_ERROR, main

VALUE = "fake-cli-value-91be"


def _store(environ: dict[str, str]) -> SecretStore:
    return SecretStore(SecretPaths.from_env(environ))


def test_set_list_delete(
    environ: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """set은 표준 입력에서 읽고 끝 줄바꿈을 뗀다. 출력과 로그에 값이 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#6-명령
    """
    with caplog.at_level(logging.DEBUG):
        assert main(["set", "KIS_APP_KEY"], environ=environ, stdin=io.StringIO(VALUE + "\n")) == 0
        assert main(["list"], environ=environ) == 0
        out = capsys.readouterr()
        assert _store(environ).get("KIS_APP_KEY") == VALUE
        assert main(["delete", "KIS_APP_KEY"], environ=environ) == 0
        assert main(["delete", "KIS_APP_KEY"], environ=environ) == 0
    later = capsys.readouterr()

    assert out.out == "stored KIS_APP_KEY\nKIS_APP_KEY\n"
    assert later.out == "deleted KIS_APP_KEY\nnot stored KIS_APP_KEY\n"
    assert VALUE not in out.out + out.err + later.out + later.err + caplog.text


def test_import_env(
    environ: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """규칙에 맞는 이름만 옮기고 이름만 출력한다. .env는 그대로다.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    env_file = tmp_path / ".env"
    text = (
        f"KIS_APP_KEY={VALUE}\nTELEGRAM_BOT_TOKEN='tok-{VALUE}'\n"
        f"KIS_LIVE_ORDER_ACCOUNT_NO={VALUE}-9\n"
        "ROBOFRAMEWORK_DATA_DIR=/data\nGEMINI_API_KEY=\n"
    )
    env_file.write_text(text, encoding="utf-8")

    assert main(["import-env", str(env_file)], environ=environ) == 0

    out = capsys.readouterr().out
    assert "imported KIS_APP_KEY" in out and "imported TELEGRAM_BOT_TOKEN" in out
    assert "skipped ROBOFRAMEWORK_DATA_DIR" in out and "skipped GEMINI_API_KEY" in out
    assert "was not changed" in out and "KIS_APP_KEY, TELEGRAM_BOT_TOKEN, KIS_LIVE_ORDER_ACCOUNT_NO" in out
    assert VALUE not in out
    assert env_file.read_text(encoding="utf-8") == text
    store = _store(environ)
    assert store.names() == ("KIS_APP_KEY", "KIS_LIVE_ORDER_ACCOUNT_NO", "TELEGRAM_BOT_TOKEN")
    assert store.get("TELEGRAM_BOT_TOKEN") == f"tok-{VALUE}"


def test_import_env_chosen_names(
    environ: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--name을 주면 그 이름만 옮기고, .env에 없는 이름이면 오류다.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    env_file = tmp_path / ".env"
    env_file.write_text("KIS_APP_KEY=a\nCUSTOM_THING=b\n", encoding="utf-8")

    assert main(["import-env", str(env_file), "--name", "CUSTOM_THING"], environ=environ) == 0
    assert _store(environ).names() == ("CUSTOM_THING",)
    assert main(["import-env", str(env_file), "--name", "NOT_THERE"], environ=environ) == EXIT_ERROR
    assert "NOT_THERE" in capsys.readouterr().err


def test_errors_exit_one_without_values(
    environ: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """잘못된 이름, 빈 값, 없는 .env, 틀린 열쇠는 종료 코드 1이고 값을 내지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#6-명령
    """
    assert main(["set", "bad"], environ=environ, stdin=io.StringIO(VALUE)) == EXIT_ERROR
    assert main(["set", "KIS_APP_KEY"], environ=environ, stdin=io.StringIO("\n")) == EXIT_ERROR
    assert main(["import-env", str(tmp_path / "none.env")], environ=environ) == EXIT_ERROR
    assert main(["set", "KIS_APP_KEY"], environ=environ, stdin=io.StringIO(VALUE)) == 0
    SecretPaths.from_env(environ).key_file.chmod(0o640)
    assert main(["set", "KIS_APP_SECRET"], environ=environ, stdin=io.StringIO(VALUE)) == EXIT_ERROR
    bad_env = {"ROBOFRAMEWORK_SECRETS_FILE": "relative.json"}
    assert main(["list"], environ=bad_env) == EXIT_ERROR

    captured = capsys.readouterr()
    assert VALUE not in captured.out + captured.err
    assert captured.err.count("error:") == 5
