"""엔진 코드가 키를 읽는 한 곳. 저장 파일에 없으면 환경 변수를 읽는다.

@doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
"""

import os
from collections.abc import Mapping

from roboframework.secrets.store import (
    SecretNotFoundError,
    SecretPaths,
    SecretStore,
    require_name,
)


def get_secret(name: str, *, environ: Mapping[str, str] | None = None) -> str:
    """저장 파일의 값, 없으면 같은 이름의 환경 변수. 둘 다 없으면 SecretNotFoundError다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    require_name(name)
    env = os.environ if environ is None else environ
    stored = SecretStore(SecretPaths.from_env(env)).get(name)
    if stored is not None:
        return stored
    value = env.get(name, "")
    if value:
        return value
    raise SecretNotFoundError(f"secret {name} is neither in the secret store nor in the environment")
