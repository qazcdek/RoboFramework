"""실전 주문용 키 셋을 한 번의 파일 읽기로 함께 얻는다.

@doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from roboframework.secrets.access import refuse_live_order_environment
from roboframework.secrets.store import SecretNotFoundError, SecretPaths, SecretStore

# @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
LIVE_ORDER_NAMES = ("KIS_LIVE_ORDER_APP_KEY", "KIS_LIVE_ORDER_APP_SECRET", "KIS_LIVE_ORDER_ACCOUNT_NO")


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveOrderKeys:
    """함께 읽은 키 셋. repr에 값이 없다.

    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """

    values: Mapping[str, str] = field(repr=False)

    @property
    def account_number(self) -> str:
        return self.values[LIVE_ORDER_NAMES[2]]


def read_live_order_keys(environ: Mapping[str, str]) -> LiveOrderKeys:
    """키 셋을 저장 파일에서만 함께 읽는다. 하나라도 없으면 셋 다 없는 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    @doc: knowledge/semantic/design/EngineLive.md#45-키
    @doc: knowledge/semantic/design/EngineSecrets.md#5-키를-읽는-한-곳
    """
    refuse_live_order_environment(environ)
    values = SecretStore(SecretPaths.from_env(environ)).get_together(LIVE_ORDER_NAMES)
    missing = [name for name in LIVE_ORDER_NAMES if not values.get(name, "").strip()]
    if missing:
        raise SecretNotFoundError(f"secret {', '.join(missing)} is not in the secret store")
    return LiveOrderKeys(values=values)
