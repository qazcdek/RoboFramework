"""엔진 코드가 키를 읽는 한 곳. 저장 파일에 없으면 환경 변수를 읽는다.

@doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
"""

import os
from collections.abc import Mapping

from roboframework.secrets.envfile import LIVE_ORDER_PREFIX
from roboframework.secrets.store import (
    SecretEnvironmentError,
    SecretNotFoundError,
    SecretPaths,
    SecretStore,
    require_name,
)


def refuse_live_order_environment(environ: Mapping[str, str]) -> None:
    """환경에 실전 주문용 키가 하나라도 있으면 SecretEnvironmentError다. 글에는 이름만 있다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    leaked = sorted(key for key, value in environ.items() if key.startswith(LIVE_ORDER_PREFIX) and value)
    if leaked:
        raise SecretEnvironmentError(f"live order keys must not be in the environment: {', '.join(leaked)}")


def get_secret(name: str, *, environ: Mapping[str, str] | None = None) -> str:
    """저장 파일의 값, 없으면 같은 이름의 환경 변수. 둘 다 없으면 SecretNotFoundError다.

    실전 주문용 키(`KIS_LIVE_ORDER_*`)는 저장 파일에서만 읽고, 환경 변수에 하나라도 있으면 SecretEnvironmentError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    require_name(name)
    env = os.environ if environ is None else environ
    live_order = name.startswith(LIVE_ORDER_PREFIX)
    if live_order:
        refuse_live_order_environment(env)
    stored = SecretStore(SecretPaths.from_env(env)).get(name)
    if stored is not None:
        return stored
    if live_order:
        raise SecretNotFoundError(f"secret {name} is not in the secret store")
    value = env.get(name, "")
    if value:
        return value
    raise SecretNotFoundError(f"secret {name} is neither in the secret store nor in the environment")
