"""엔진 API의 설정: 환경 변수에서 읽는 폴더와 파일 경로.

@doc: knowledge/semantic/design/EngineApi.md#4-켜기
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
RISK_SETTINGS_ENV = "ROBOFRAMEWORK_RISK_SETTINGS"
TARGETS_DIR_ENV = "ROBOFRAMEWORK_TARGETS_DIR"
DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApiSettings:
    """계좌 폴더(꼭 필요), 위험 관리 설정, 목표 폴더, 데이터 폴더.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """

    trading_dir: Path
    risk_settings: Path | None = None
    targets_dir: Path | None = None
    data_dir: Path | None = None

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
        )

    @property
    def default_token_file(self) -> Path:
        return self.trading_dir / "api" / "token"


def _path(environ: Mapping[str, str], name: str) -> Path | None:
    value = environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path, got {value}")
    return path
