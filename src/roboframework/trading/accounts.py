"""계좌 하나의 폴더와 그 안의 파일 경로.

@doc: knowledge/semantic/design/EngineTrading.md#8-계좌-폴더
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from roboframework.broker import AccountMode
from roboframework.trading.journal import JOURNAL_FILE_NAME, LOCK_FILE_NAME, TRADING_DIR_ENV

SUPABASE_SESSION_ENV = "ROBOFRAMEWORK_SUPABASE_SESSION"
# @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
ACCOUNT_ENV = "ROBOFRAMEWORK_ACCOUNT"


def named_account(environ: Mapping[str, str]) -> AccountMode | None:
    """ROBOFRAMEWORK_ACCOUNT에 정한 계좌. 비었으면 None(모의로 봄), 두 이름이 아니면 ValueError다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    value = environ.get(ACCOUNT_ENV, "").strip()
    if not value:
        return None
    try:
        return AccountMode(value)
    except ValueError:
        raise ValueError(f"{ACCOUNT_ENV} must be paper or live, got {value!r}") from None


@dataclass(frozen=True, slots=True)
class AccountPaths:
    """계좌 폴더 하나. 주문 기록과 증권사 연결의 파일을 모두 이 폴더에 둔다.

    @doc: knowledge/semantic/design/EngineTrading.md#8-계좌-폴더
    """

    folder: Path

    def __post_init__(self) -> None:
        if not isinstance(self.folder, Path):
            raise TypeError(f"folder must be Path, got {type(self.folder).__name__}")
        if not self.folder.is_absolute():
            raise ValueError(f"account folder must be absolute, got {self.folder}")

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "AccountPaths":
        """ROBOFRAMEWORK_TRADING_DIR에서 계좌 폴더를 읽는다.

        @doc: knowledge/semantic/design/EngineTrading.md#8-계좌-폴더
        """
        value = environ.get(TRADING_DIR_ENV, "").strip()
        if not value:
            raise ValueError(f"{TRADING_DIR_ENV} is not set")
        return cls(Path(value).expanduser())

    @property
    def journal_file(self) -> Path:
        return self.folder / JOURNAL_FILE_NAME

    @property
    def account_file(self) -> Path:
        """실전 계좌의 짝. 첫 받아들이기가 만들고, 모의의 폴더에는 없다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        return self.folder / "account.json"

    @property
    def live_stop_file(self) -> Path:
        """실전이 스스로 잠근 것. 모의의 폴더에는 없다.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        return self.folder / "stopped.json"

    @property
    def live_clears_file(self) -> Path:
        """사람이 잠금을 푼 기록.

        @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
        """
        return self.folder / "live_clears.jsonl"

    @property
    def lock_file(self) -> Path:
        return self.folder / LOCK_FILE_NAME

    @property
    def token_file(self) -> Path:
        return self.folder / "kis_token.json"

    @property
    def broker_orders_file(self) -> Path:
        return self.folder / "kis_orders.json"

    @property
    def live_orders_file(self) -> Path:
        """실전 구현의 주문 기록. 모의의 것과 이름도 다르다.

        @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
        """
        return self.folder / "live_orders.json"

    @property
    def results_dir(self) -> Path:
        return self.folder / "results"

    @property
    def last_result_file(self) -> Path:
        return self.folder / "last_result.json"

    @property
    def service_days_dir(self) -> Path:
        return self.folder / "service" / "days"

    @property
    def service_targets_dir(self) -> Path:
        return self.folder / "service" / "targets"

    def live_request_file(self, request_id: str) -> Path:
        """실전 승인 요청 하나의 파일. 매매 서비스가 쓰고 주문 명령이 읽는다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        return self.folder / "service" / "requests" / f"{request_id}.json"

    @property
    def bundle_month_file(self) -> Path:
        return self.folder / "bundle_month.jsonl"

    @property
    def supabase_session_file(self) -> Path:
        return self.folder / "supabase_session.json"

    @property
    def owner_file(self) -> Path:
        return self.folder / "supabase_owner.json"

    @property
    def auto_trading_file(self) -> Path:
        return self.folder / "auto_trading.json"

    @property
    def auto_sign_in_file(self) -> Path:
        return self.folder / "supabase_auto_sign_in.json"

    def session_file(self, environ: Mapping[str, str]) -> Path:
        """회원 계정의 세션 파일. ROBOFRAMEWORK_SUPABASE_SESSION(절대 경로)이 있으면 그것이다.

        @doc: knowledge/semantic/design/EngineTrading.md#8-계좌-폴더
        """
        value = environ.get(SUPABASE_SESSION_ENV, "").strip()
        if not value:
            return self.supabase_session_file
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{SUPABASE_SESSION_ENV} must be an absolute path, got {value}")
        return path
