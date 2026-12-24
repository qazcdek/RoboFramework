"""수집 서비스의 설정. 켤 수집과 데이터 폴더는 환경 변수에서, 시세 조회용 키는 키 저장소나 환경 변수에서 읽는다.

@doc: knowledge/semantic/design/Deploy.md#81-설정
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from pathlib import Path

from roboframework.secrets import SecretError, SecretNotFoundError, get_secret

DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
COLLECT_ENV = "ROBOFRAMEWORK_COLLECT"
KIS_APP_KEY_ENV = "KIS_APP_KEY"
KIS_APP_SECRET_ENV = "KIS_APP_SECRET"
DATA_GO_KR_KEY_ENV = "DATA_GO_KR_API_KEY"
DART_KEY_ENV = "DART_API_KEY"
KIS_CALL_INTERVAL_ENV = "ROBOFRAMEWORK_KIS_CALL_INTERVAL"
DEFAULT_KIS_CALL_INTERVAL = 0.06
# 실전 호출 한도가 1초에 20번이다.
MIN_KIS_CALL_INTERVAL = 0.05
MAX_KIS_CALL_INTERVAL = 60.0
# 기본값으로 켠 공시를 키가 없어 끌 때 시작 로그와 status에 남기는 말.
KEYLESS_NOTE = "공시: 키 없음, 꺼짐"


class CollectionJob(StrEnum):
    """수집의 종류. 적힌 순서가 먼저 하는 차례다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """

    MASTER_FILES = "master_files"
    ETF_COMPONENTS = "etf_components"
    DAILY_BARS = "daily_bars"
    DAILY_RAW_KIS = "daily_raw_kis"
    MINUTE_BARS = "minute_bars"
    # 첫 실행이 길어 다른 수집에 자리를 내주고 뒤에 잇도록 마지막에 둔다.
    DISCLOSURES = "disclosures"


DEFAULT_JOBS = (
    CollectionJob.MASTER_FILES,
    CollectionJob.ETF_COMPONENTS,
    CollectionJob.DAILY_BARS,
    CollectionJob.DAILY_RAW_KIS,
    CollectionJob.DISCLOSURES,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CollectionSettings:
    """수집 서비스의 설정. 키는 repr에 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """

    data_dir: Path
    jobs: tuple[CollectionJob, ...]
    kis_app_key: str = field(repr=False)
    kis_app_secret: str = field(repr=False)
    data_go_kr_key: str | None = field(default=None, repr=False)
    dart_key: str | None = field(default=None, repr=False)
    # 기본값으로 켰지만 키가 없어 끈 수집(E941).
    keyless: tuple[CollectionJob, ...] = ()
    kis_call_interval: timedelta = timedelta(seconds=DEFAULT_KIS_CALL_INTERVAL)

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "CollectionSettings":
        """환경 변수에서 설정을 읽는다. 키는 get_secret으로 읽는다(저장 파일, 없으면 환경 변수).

        잘못된 값과 없는 키, 쓸 수 없는 키 저장소는 이름을 담은 ValueError다.
        기본값으로 켠 공시의 키가 없기만 하면 공시를 빼고 keyless에 남긴다.

        @doc: knowledge/semantic/design/Deploy.md#81-설정
        """
        keyless = keyless_jobs(environ)
        jobs = tuple(job for job in jobs_from_env(environ) if job not in keyless)
        needs_portal = bool({CollectionJob.DAILY_BARS, CollectionJob.DAILY_RAW_KIS} & set(jobs))
        return cls(
            data_dir=data_dir_from_env(environ),
            jobs=jobs,
            kis_app_key=_secret(environ, KIS_APP_KEY_ENV),
            kis_app_secret=_secret(environ, KIS_APP_SECRET_ENV),
            data_go_kr_key=_secret(environ, DATA_GO_KR_KEY_ENV) if needs_portal else None,
            dart_key=_secret(environ, DART_KEY_ENV) if CollectionJob.DISCLOSURES in jobs else None,
            keyless=keyless,
            kis_call_interval=_call_interval(environ),
        )


def data_dir_from_env(environ: Mapping[str, str]) -> Path:
    """이미 있는 데이터 폴더의 절대 경로를 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    raw = environ.get(DATA_DIR_ENV, "")
    if not raw:
        raise ValueError(f"{DATA_DIR_ENV} is required")
    try:
        path = Path(raw).expanduser()
    except RuntimeError as error:
        raise ValueError(f"{DATA_DIR_ENV}={raw!r}: {error}") from error
    if not path.is_absolute():
        raise ValueError(f"{DATA_DIR_ENV}={raw!r} must be an absolute path")
    # 만들어 주면 경로를 잘못 적었을 때 빈 폴더에 처음부터 다시 받는다.
    if not path.is_dir():
        raise ValueError(f"{DATA_DIR_ENV}={raw!r} is not an existing folder")
    return path


def jobs_from_env(environ: Mapping[str, str]) -> tuple[CollectionJob, ...]:
    """켤 수집을 먼저 하는 차례로 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    raw = environ.get(COLLECT_ENV)
    # 컨테이너는 .env에 없으면 빈 값을 넘긴다(Deploy.md 4.1절).
    if raw is None or not raw.strip():
        return DEFAULT_JOBS
    names = {name.strip() for name in raw.split(",")}
    if names - {job.value for job in CollectionJob}:
        known = ", ".join(job.value for job in CollectionJob)
        raise ValueError(f"{COLLECT_ENV}={raw!r} must list some of {known}")
    return tuple(job for job in CollectionJob if job.value in names)


def keyless_jobs(environ: Mapping[str, str]) -> tuple[CollectionJob, ...]:
    """기본값으로 켰지만 키가 저장소에도 환경 변수에도 없어 끌 수집. 값은 돌려주지 않는다.

    사용자가 직접 적은 수집과 쓸 수 없는 키 저장소는 끄지 않는다(from_env가 오류를 낸다).

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    raw = environ.get(COLLECT_ENV)
    if raw is not None and raw.strip():
        return ()
    try:
        get_secret(DART_KEY_ENV, environ=environ)
    except SecretNotFoundError:
        return (CollectionJob.DISCLOSURES,)
    except SecretError:
        # 쓸 수 없는 저장소는 from_env가 이름을 담은 오류로 알린다.
        pass
    return ()


def _secret(environ: Mapping[str, str], name: str) -> str:
    required = (
        f"{name} is required (secret store or environment) and must not have surrounding spaces"
    )
    try:
        value = get_secret(name, environ=environ)
    except SecretNotFoundError:
        raise ValueError(required) from None
    except SecretError as error:
        # 키 보관의 메시지에는 이름과 경로만 있고 값은 없다.
        raise ValueError(f"{name}: {error}") from None
    if value != value.strip():
        raise ValueError(required)
    return value


def _call_interval(environ: Mapping[str, str]) -> timedelta:
    raw = environ.get(KIS_CALL_INTERVAL_ENV)
    if raw is None:
        return timedelta(seconds=DEFAULT_KIS_CALL_INTERVAL)
    try:
        seconds = float(raw)
    except ValueError:
        seconds = math.nan
    if not MIN_KIS_CALL_INTERVAL <= seconds <= MAX_KIS_CALL_INTERVAL:
        raise ValueError(
            f"{KIS_CALL_INTERVAL_ENV}={raw!r} must be seconds from "
            f"{MIN_KIS_CALL_INTERVAL} to {MAX_KIS_CALL_INTERVAL}"
        )
    return timedelta(seconds=seconds)
