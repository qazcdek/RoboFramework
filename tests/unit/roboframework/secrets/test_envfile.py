"""`.env` 읽기와 옮길 이름 규칙의 단위 테스트.

@doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
"""

import pytest

from roboframework.secrets.envfile import is_secret_name, parse_env_file


def test_parses_comments_export_quotes_and_spaces() -> None:
    """주석과 빈 줄을 건너뛰고, export와 따옴표와 줄 끝 주석을 뗀다.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    text = (
        "# comment\n\n"
        "KIS_APP_KEY=abc\n"
        "export GEMINI_API_KEY = 'q # not comment'\n"
        'TELEGRAM_BOT_TOKEN="x y" # trailing\n'
        "ROBOFRAMEWORK_DATA_DIR=/data # where\n"
        "EMPTY_KEY=\n"
        "KIS_APP_KEY=later\n"
    )

    assert parse_env_file(text) == {
        "KIS_APP_KEY": "later",
        "GEMINI_API_KEY": "q # not comment",
        "TELEGRAM_BOT_TOKEN": "x y",
        "ROBOFRAMEWORK_DATA_DIR": "/data",
        "EMPTY_KEY": "",
    }


@pytest.mark.parametrize("line", ["secret-value-without-name", "KEY='unclosed secret-value", "1A=x"])
def test_broken_line_reports_number_only(line: str) -> None:
    """틀린 줄은 줄 번호만 담은 ValueError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    with pytest.raises(ValueError, match="line 2") as caught:
        parse_env_file(f"OK=1\n{line}\n")
    assert "secret-value" not in str(caught.value)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("KIS_APP_KEY", True),
        ("KIS_APP_SECRET", True),
        ("KIS_PAPER_APP_KEY", True),
        ("KIS_PAPER_ACCOUNT_NO", True),
        ("KIS_LIVE_ORDER_APP_KEY", True),
        ("KIS_LIVE_ORDER_ACCOUNT_NO", True),
        ("KIS_LIVE_ACCOUNT_NO", False),
        ("DATA_GO_KR_API_KEY", True),
        ("GEMINI_API_KEY", True),
        ("TELEGRAM_BOT_TOKEN", True),
        ("KIS_ACCOUNT", True),
        ("DB_PASSWORD", True),
        ("ROBOFRAMEWORK_DATA_DIR", False),
        ("ROBOFRAMEWORK_API_KEY", False),
        ("KIS_CALL_INTERVAL", False),
        ("TZ", False),
    ],
)
def test_secret_name_rule(name: str, expected: bool) -> None:
    """옮길 이름의 규칙.

    @doc: knowledge/semantic/design/EngineSecrets.md#61-import-env
    """
    assert is_secret_name(name) is expected
