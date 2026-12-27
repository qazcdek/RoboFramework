"""키를 읽는 한 곳의 단위 테스트.

@doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
"""

import pytest

from roboframework.secrets import (
    SecretEnvironmentError,
    SecretKeyError,
    SecretNotFoundError,
    SecretPaths,
    SecretStore,
    create_key,
    get_secret,
    read_live_order_keys,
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


LIVE = ("KIS_LIVE_ORDER_APP_KEY", "KIS_LIVE_ORDER_APP_SECRET", "KIS_LIVE_ORDER_ACCOUNT_NO")


@pytest.mark.parametrize("name", LIVE)
def test_live_order_keys_come_from_the_store_only(environ: dict[str, str], name: str) -> None:
    """실전 주문용 키는 저장 파일에서만 읽는다. 환경에 그 이름이 하나라도 있으면 저장 파일에 있어도 거절한다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    with pytest.raises(SecretNotFoundError, match=name):
        get_secret(name, environ=environ)
    for stored in (False, True):
        if stored:
            SecretStore(SecretPaths.from_env(environ)).set(name, "from-store")
        for leaked in (*LIVE, "KIS_LIVE_ORDER_LATER"):
            with pytest.raises(SecretEnvironmentError, match=leaked) as caught:
                get_secret(name, environ={**environ, leaked: "from-env"})
            assert "from-" not in str(caught.value) + repr(caught.value)
    assert get_secret(name, environ={**environ, LIVE[0]: ""}) == "from-store"


def test_other_keys_do_not_look_at_live_names(environ: dict[str, str]) -> None:
    """지금 있는 이름의 읽기는 바뀌지 않는다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    env = {**environ, LIVE[0]: "x", "KIS_APP_KEY": "from-env"}
    assert get_secret("KIS_APP_KEY", environ=env) == "from-env"


def test_live_order_keys_are_read_together(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """셋을 파일을 한 번만 읽어 얻는다. 하나라도 없으면 셋 다 없는 것이고, 값은 repr과 글에 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    store = SecretStore(SecretPaths.from_env(environ))
    values = {name: f"value-{number}" for number, name in enumerate(LIVE)}
    store.replace_all(values)
    reads = []
    read = SecretStore._read
    monkeypatch.setattr(SecretStore, "_read", lambda self: reads.append(1) or read(self))
    keys = read_live_order_keys(environ)
    assert keys.values == values and keys.account_number == "value-2" and len(reads) == 1
    assert "value" not in repr(keys).replace("values", "")
    with pytest.raises(SecretEnvironmentError):
        read_live_order_keys({**environ, "KIS_LIVE_ORDER_LATER": "x"})
    for name in LIVE:
        store.replace_all({**values, name: " "})
        with pytest.raises(SecretNotFoundError, match=name) as caught:
            read_live_order_keys(environ)
        assert "value" not in str(caught.value)
