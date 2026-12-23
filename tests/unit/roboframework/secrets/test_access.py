"""키를 읽는 한 곳의 단위 테스트.

@doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
"""

import pytest

from roboframework.secrets import (
    SecretKeyError,
    SecretNotFoundError,
    SecretPaths,
    SecretStore,
    create_key,
    get_secret,
)


def test_store_wins_over_environment(environ: dict[str, str]) -> None:
    """저장 파일에 있으면 그 값이 환경 변수보다 앞선다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    SecretStore(SecretPaths.from_env(environ)).set("KIS_APP_KEY", "from-store")

    assert get_secret("KIS_APP_KEY", environ={**environ, "KIS_APP_KEY": "from-env"}) == "from-store"


def test_falls_back_to_environment(environ: dict[str, str]) -> None:
    """저장 파일이 없거나 그 이름이 없으면 환경 변수를 읽는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    env = {**environ, "GEMINI_API_KEY": "from-env"}
    assert get_secret("GEMINI_API_KEY", environ=env) == "from-env"
    SecretStore(SecretPaths.from_env(environ)).set("KIS_APP_KEY", "x")
    assert get_secret("GEMINI_API_KEY", environ=env) == "from-env"


def test_missing_everywhere(environ: dict[str, str]) -> None:
    """둘 다 없거나 환경 변수가 비었으면 이름을 담은 SecretNotFoundError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    with pytest.raises(SecretNotFoundError, match="TELEGRAM_BOT_TOKEN"):
        get_secret("TELEGRAM_BOT_TOKEN", environ=environ)
    with pytest.raises(SecretNotFoundError):
        get_secret("TELEGRAM_BOT_TOKEN", environ={**environ, "TELEGRAM_BOT_TOKEN": ""})
    with pytest.raises(ValueError):
        get_secret("bad-name", environ=environ)


def test_wrong_key_does_not_fall_back(environ: dict[str, str]) -> None:
    """저장 파일에 있는데 열쇠가 틀리면 환경 변수로 넘어가지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    paths = SecretPaths.from_env(environ)
    SecretStore(paths).set("KIS_APP_KEY", "from-store")
    paths.key_file.unlink()
    create_key(paths.key_file)

    with pytest.raises(SecretKeyError) as caught:
        get_secret("KIS_APP_KEY", environ={**environ, "KIS_APP_KEY": "from-env"})
    assert "KIS_APP_KEY" in str(caught.value)
    assert "from-store" not in str(caught.value) and "from-env" not in str(caught.value)
