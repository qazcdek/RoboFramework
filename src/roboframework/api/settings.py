"""엔진 API의 설정: 환경 변수에서 읽는 폴더와 파일 경로.

@doc: knowledge/semantic/design/EngineApi.md#4-켜기
"""

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from roboframework.secrets import SecretPaths
from roboframework.trading.accounts import AccountPaths

TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
RISK_SETTINGS_ENV = "ROBOFRAMEWORK_RISK_SETTINGS"
TARGETS_DIR_ENV = "ROBOFRAMEWORK_TARGETS_DIR"
DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
SUPABASE_URL_ENV = "SUPABASE_URL"
JOURNAL_DIR_ENV = "ROBOFRAMEWORK_JOURNAL_DIR"
ALLOCATION_DIR_ENV = "ROBOFRAMEWORK_ALLOCATION_DIR"
HOLDOUT_DIR_ENV = "ROBOFRAMEWORK_HOLDOUT_DIR"
ALLOCATION_TRIAL_ENV = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
AGENTS_DIR_ENV = "ROBOFRAMEWORK_AGENTS_DIR"
RESEARCH_SETTINGS_ENV = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
CONFIRMATION_DIR_ENV = "ROBOFRAMEWORK_CONFIRMATION_DIR"
PORTFOLIO_CONFIRMATION_DIR_ENV = "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR"
# `engine-api run`이 띄울 때 넘기는 환경 변수 파일의 절대 경로(2.30).
ENGINE_ENV_FILE_ENV = "ROBOFRAMEWORK_ENGINE_ENV_FILE"
LIVE_PATHS = {
    "live_trading_dir": "ROBOFRAMEWORK_LIVE_TRADING_DIR",
    "live_halt_dir": "ROBOFRAMEWORK_LIVE_HALT_DIR",
    "live_risk_settings": "ROBOFRAMEWORK_LIVE_RISK_SETTINGS",
    "live_telegram_dir": "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR",
    "live_permit_dir": "ROBOFRAMEWORK_LIVE_PERMIT_DIR",
    "live_ledger_dir": "ROBOFRAMEWORK_LIVE_LEDGER_DIR",
}
# 에이전트 폴더가 보호할 자리와 겹치지 않는지 자식 프로세스가 볼 때 넘기는 경로의 변수(값은 경로뿐이다).
AGENTS_CHECK_ENV = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", DATA_DIR_ENV, TRADING_DIR_ENV,
                    "ROBOFRAMEWORK_SUPABASE_SESSION", "ROBOFRAMEWORK_SECRETS_FILE", "ROBOFRAMEWORK_SECRETS_KEY_FILE")


@dataclass(frozen=True, slots=True, kw_only=True)
class ApiSettings:
    """계좌 폴더(꼭 필요), 위험 관리 설정, 목표 폴더, 데이터 폴더, Supabase 주소와 세션 파일, 키 보관소, 모델 관리가 읽는 기록 폴더들,
    에이전트 폴더와 그 겹침 검사에 넘길 경로 변수, 후보의 한눈 보기가 읽는 연구 설정과 확인 장부 둘, 띄울 때 쓴 환경 변수 파일.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """

    trading_dir: Path
    risk_settings: Path | None = None
    targets_dir: Path | None = None
    data_dir: Path | None = None
    supabase_url: str | None = None
    session_file: Path | None = None
    secret_paths: SecretPaths | None = None
    journal_dir: Path | None = None
    allocation_dir: Path | None = None
    holdout_dir: Path | None = None
    allocation_trial: str | None = None
    agents_dir: Path | None = None
    agents_check: tuple[tuple[str, str], ...] = ()
    research_settings: Path | None = None
    confirmation_dir: Path | None = None
    portfolio_confirmation_dir: Path | None = None
    engine_env_file: Path | None = None
    live_trading_dir: Path | None = None
    live_halt_dir: Path | None = None
    live_risk_settings: Path | None = None
    live_telegram_dir: Path | None = None
    live_permit_dir: Path | None = None
    live_ledger_dir: Path | None = None

    @property
    def has_live_settings(self) -> bool:
        return any(getattr(self, name) is not None for name in LIVE_PATHS)

    @property
    def live_path_signature(self) -> str:
        paths = [str(path) if (path := getattr(self, key)) is not None else None for key in LIVE_PATHS]
        return hashlib.sha256(json.dumps(paths).encode()).hexdigest()

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "ApiSettings":
        """환경 변수에서 읽는다. 계좌 폴더가 없거나 경로가 절대 경로가 아니면 ValueError다.

        @doc: knowledge/semantic/design/EngineApi.md#4-켜기
        """
        trading = _path(environ, TRADING_DIR_ENV)
        if trading is None:
            raise ValueError(f"{TRADING_DIR_ENV} is not set")
        return cls(
            trading_dir=trading,
            risk_settings=_path(environ, RISK_SETTINGS_ENV),
            targets_dir=_path(environ, TARGETS_DIR_ENV),
            data_dir=_path(environ, DATA_DIR_ENV),
            supabase_url=environ.get(SUPABASE_URL_ENV, "").strip() or None,
            session_file=AccountPaths(trading).session_file(environ),
            secret_paths=SecretPaths.from_env(environ),
            journal_dir=_path(environ, JOURNAL_DIR_ENV),
            allocation_dir=_path(environ, ALLOCATION_DIR_ENV),
            holdout_dir=_path(environ, HOLDOUT_DIR_ENV),
            allocation_trial=environ.get(ALLOCATION_TRIAL_ENV, "").strip() or None,
            agents_dir=_path(environ, AGENTS_DIR_ENV),
            agents_check=tuple((name, environ[name]) for name in AGENTS_CHECK_ENV if environ.get(name, "").strip()),
            research_settings=_later(environ, RESEARCH_SETTINGS_ENV),
            confirmation_dir=_later(environ, CONFIRMATION_DIR_ENV),
            portfolio_confirmation_dir=_later(environ, PORTFOLIO_CONFIRMATION_DIR_ENV),
            engine_env_file=_later(environ, ENGINE_ENV_FILE_ENV),
            **{key: _later(environ, name) for key, name in LIVE_PATHS.items()},
        )

    @property
    def supabase_session_file(self) -> Path:
        """회원 세션 파일. 정하지 않았으면 계좌 폴더의 supabase_session.json이다."""
        return self.session_file or AccountPaths(self.trading_dir).supabase_session_file

    @property
    def default_token_file(self) -> Path:
        return self.trading_dir / "api" / "token"


def _later(environ: Mapping[str, str], name: str) -> Path | None:
    """경로 하나만 읽는 자리(한눈 보기, 2.30). 절대 경로인지는 그 경로가 불릴 때 본다. 틀려도 긴급 정지를 거는 API는 떠야 한다."""
    value = environ.get(name, "").strip()
    return Path(os.path.expanduser(value)) if value else None


def _path(environ: Mapping[str, str], name: str) -> Path | None:
    value = environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path, got {value}")
    return path
