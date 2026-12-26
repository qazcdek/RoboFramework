"""수집 서비스 설정의 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

from datetime import timedelta
from pathlib import Path

import pytest

from roboframework.secrets import (
    KEY_FILE_ENV,
    STORE_FILE_ENV,
    SecretPaths,
    SecretStore,
    create_key,
)
from roboframework.services.collection_settings import CollectionJob, CollectionSettings

# 새는지 볼 가짜 키 값. 오류에는 파일 경로가 들 수 있으므로(Mac의 임시 폴더는 `/private/…` 아래라 흔한 낱말과 겹친다)
# 경로에도 오류의 글에도 나오지 않는 두 글자로만 만들었다. 그래서 값의 어느 자리가 한 글자만 새도 드러난다.
HIDDEN = "^|^^||^|^^||^|"


def _environ(tmp_path: Path, **changes: str) -> dict[str, str]:
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(tmp_path),
        "KIS_APP_KEY": "app-key-value",
        "KIS_APP_SECRET": "app-secret-value",
        "DATA_GO_KR_API_KEY": "portal-key-value",
        "DART_API_KEY": "dart-key-value",
        **changes,
    }


def test_defaults_leave_minute_bars_off(tmp_path: Path) -> None:
    """기본은 1분봉만 끄고 공시를 켜며, repr에 키가 없다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    settings = CollectionSettings.from_env(_environ(tmp_path))

    assert settings.jobs == (
        CollectionJob.MASTER_FILES,
        CollectionJob.ETF_COMPONENTS,
        CollectionJob.DAILY_BARS,
        CollectionJob.DAILY_RAW_KIS,
        CollectionJob.DISCLOSURES,
    )
    assert settings.dart_key == "dart-key-value"
    assert settings.kis_call_interval == timedelta(milliseconds=60)
    assert settings.kis_app_key == "app-key-value"
    assert "value" not in repr(settings)


@pytest.mark.parametrize("collect", [None, "", " "])
def test_default_without_dart_key_turns_off_only_disclosures(
    tmp_path: Path, collect: str | None
) -> None:
    """ROBOFRAMEWORK_COLLECT가 없거나 비었으면 기본값이고, DART 키가 없으면 공시만 끈다(E941).

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = _environ(tmp_path) if collect is None else _environ(tmp_path, ROBOFRAMEWORK_COLLECT=collect)
    del environ["DART_API_KEY"]

    settings = CollectionSettings.from_env(environ)

    assert settings.jobs == (
        CollectionJob.MASTER_FILES,
        CollectionJob.ETF_COMPONENTS,
        CollectionJob.DAILY_BARS,
        CollectionJob.DAILY_RAW_KIS,
    )
    assert settings.keyless == (CollectionJob.DISCLOSURES,)
    assert settings.dart_key is None
    assert CollectionSettings.from_env(_environ(tmp_path)).keyless == ()


def test_chosen_disclosures_without_dart_key_is_an_error(tmp_path: Path) -> None:
    """ROBOFRAMEWORK_COLLECT에 공시를 직접 적었으면 키가 없을 때 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = _environ(tmp_path, ROBOFRAMEWORK_COLLECT="master_files,disclosures")
    del environ["DART_API_KEY"]

    with pytest.raises(ValueError, match="DART_API_KEY"):
        CollectionSettings.from_env(environ)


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
        ("ROBOFRAMEWORK_COLLECT", "daily"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "0.01"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "nan"),
        ("ROBOFRAMEWORK_KIS_CALL_INTERVAL", "fast"),
        ("KIS_APP_KEY", ""),
        ("KIS_APP_SECRET", f" {HIDDEN} "),
        ("DATA_GO_KR_API_KEY", f"{HIDDEN}\n"),
    ],
)
def test_bad_setting_names_the_variable_only(tmp_path: Path, name: str, value: str) -> None:
    """잘못된 값은 변수 이름을 담은 ValueError이고 키의 값은 담지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    with pytest.raises(ValueError, match=name) as raised:
        CollectionSettings.from_env(_environ(tmp_path, **{name: value}))
    assert not set(HIDDEN) & set(str(raised.value))


def _store(tmp_path: Path, values: dict[str, str]) -> dict[str, str]:
    """임시 폴더에 가짜 키 저장소를 만들고 그 경로 변수를 돌려준다."""
    paths = {
        KEY_FILE_ENV: str(tmp_path / "config" / "secrets.key"),
        STORE_FILE_ENV: str(tmp_path / "share" / "secrets.json"),
    }
    store = SecretStore(SecretPaths.from_env(paths))
    for name, value in values.items():
        store.set(name, value)
    return paths


def test_secret_store_comes_before_the_environment(tmp_path: Path) -> None:
    """키 저장소의 값이 같은 이름의 환경 변수보다 먼저이고, 저장소에 없는 키는 환경 변수다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    paths = _store(tmp_path, {"KIS_APP_KEY": "stored-key-value"})

    settings = CollectionSettings.from_env({**_environ(tmp_path), **paths})

    assert settings.kis_app_key == "stored-key-value"
    assert settings.kis_app_secret == "app-secret-value"
    assert settings.data_go_kr_key == "portal-key-value"


def test_keys_can_live_only_in_the_secret_store(tmp_path: Path) -> None:
    """환경 변수에 키가 하나도 없어도 키 저장소만으로 설정을 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    stored = {
        "KIS_APP_KEY": "stored-key-value",
        "KIS_APP_SECRET": "stored-secret-value",
        "DATA_GO_KR_API_KEY": "stored-portal-value",
        "DART_API_KEY": "stored-dart-value",
    }
    environ = {"ROBOFRAMEWORK_DATA_DIR": str(tmp_path), **_store(tmp_path, stored)}

    settings = CollectionSettings.from_env(environ)

    assert (settings.kis_app_key, settings.kis_app_secret, settings.data_go_kr_key) == (
        "stored-key-value",
        "stored-secret-value",
        "stored-portal-value",
    )
    assert "value" not in repr(settings)


def test_missing_key_names_the_secret_store_and_the_variable(tmp_path: Path) -> None:
    """저장소에도 환경 변수에도 없는 키는 그 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = {"ROBOFRAMEWORK_DATA_DIR": str(tmp_path), **_store(tmp_path, {"KIS_APP_KEY": "x"})}

    with pytest.raises(ValueError, match="KIS_APP_SECRET is required"):
        CollectionSettings.from_env(environ)


def test_unusable_secret_store_is_a_value_error_without_the_value(tmp_path: Path) -> None:
    """열쇠가 저장 파일과 맞지 않으면 키 이름을 담은 ValueError이고 값은 담지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    paths = _store(tmp_path, {"KIS_APP_KEY": HIDDEN})
    key_file = Path(paths[KEY_FILE_ENV])
    key_file.unlink()
    create_key(key_file)

    with pytest.raises(ValueError, match="KIS_APP_KEY") as raised:
        CollectionSettings.from_env({**_environ(tmp_path), **paths})
    assert not set(HIDDEN) & set(str(raised.value))


def test_default_store_path_is_under_the_home_folder(tmp_path: Path, fake_home: Path) -> None:
    """경로 변수가 없으면 홈 폴더 아래의 기본 키 저장소를 읽는다(테스트에서는 가짜 홈 폴더).

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    store = SecretStore(SecretPaths.from_env({}))
    store.set("KIS_APP_KEY", "home-key-value")
    assert store.paths.store_file.is_relative_to(fake_home)

    settings = CollectionSettings.from_env(_environ(tmp_path))

    assert settings.kis_app_key == "home-key-value"
