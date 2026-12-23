"""수집 서비스 설정의 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

from datetime import timedelta
from pathlib import Path

import pytest

from roboframework.services.collection_settings import CollectionJob, CollectionSettings


def _environ(tmp_path: Path, **changes: str) -> dict[str, str]:
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(tmp_path),
        "KIS_APP_KEY": "app-key-value",
        "KIS_APP_SECRET": "app-secret-value",
        "DATA_GO_KR_API_KEY": "portal-key-value",
        **changes,
    }


def test_defaults_leave_minute_bars_off(tmp_path: Path) -> None:
    """기본은 1분봉만 끄고, repr에 키가 없다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    settings = CollectionSettings.from_env(_environ(tmp_path))

    assert settings.jobs == (
        CollectionJob.MASTER_FILES,
        CollectionJob.ETF_COMPONENTS,
        CollectionJob.DAILY_BARS,
    )
    assert settings.kis_call_interval == timedelta(milliseconds=60)
    assert settings.kis_app_key == "app-key-value"
    assert "value" not in repr(settings)


def test_jobs_keep_priority_and_portal_key_is_optional_without_daily(tmp_path: Path) -> None:
    """적은 순서와 관계없이 정한 차례이고, 일봉을 끄면 공공데이터포털 키가 없어도 된다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = _environ(tmp_path, ROBOFRAMEWORK_COLLECT="minute_bars, master_files")
    del environ["DATA_GO_KR_API_KEY"]

    settings = CollectionSettings.from_env(environ)

    assert settings.jobs == (CollectionJob.MASTER_FILES, CollectionJob.MINUTE_BARS)
    assert settings.data_go_kr_key is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ROBOFRAMEWORK_DATA_DIR", ""),
        ("ROBOFRAMEWORK_DATA_DIR", "relative/data"),
        ("ROBOFRAMEWORK_DATA_DIR", "/no/such/folder"),
        ("ROBOFRAMEWORK_COLLECT", ""),
        ("ROBOFRAMEWORK_COLLECT", "daily"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "0.01"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "nan"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "fast"),
        ("KIS_APP_KEY", ""),
        ("KIS_APP_SECRET", " private "),
        ("DATA_GO_KR_API_KEY", "private\n"),
    ],
)
def test_bad_setting_names_the_variable_only(tmp_path: Path, name: str, value: str) -> None:
    """잘못된 값은 변수 이름을 담은 ValueError이고 키의 값은 담지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    with pytest.raises(ValueError, match=name) as raised:
        CollectionSettings.from_env(_environ(tmp_path, **{name: value}))
    assert "private" not in str(raised.value)
