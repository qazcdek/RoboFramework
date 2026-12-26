"""서비스 실행기 명령줄 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import signal
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.services.cli import install_stop_handlers, main
from roboframework.services.collection_state import DataFolderLock
from roboframework.services.runner import (
    HEARTBEAT_FILE_ENV,
    HEARTBEAT_INTERVAL_ENV,
    write_heartbeat,
)


def _environ(tmp_path: Path, interval: str = "1") -> dict[str, str]:
    return {HEARTBEAT_INTERVAL_ENV: interval, HEARTBEAT_FILE_ENV: str(tmp_path / "heartbeat")}


def _stopped() -> threading.Event:
    stop = threading.Event()
    stop.set()
    return stop


@pytest.mark.parametrize("role", ["training", "inference"])
def test_run_returns_zero_and_leaves_fresh_heartbeat(tmp_path: Path, role: str) -> None:
    """run은 0으로 끝나고 healthcheck가 통과하는 heartbeat를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _environ(tmp_path)

    assert main(["run", role], environ=environ, stop=_stopped()) == 0
    assert main(["healthcheck"], environ=environ) == 0


def test_run_with_bad_settings_returns_two(tmp_path: Path) -> None:
    """run은 설정이 잘못되면 2로 끝나고 heartbeat를 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _environ(tmp_path, interval="soon")

    assert main(["run", "training"], environ=environ, stop=_stopped()) == 2
    assert not (tmp_path / "heartbeat").exists()


def test_healthcheck_without_heartbeat_returns_one(tmp_path: Path) -> None:
    """heartbeat 파일이 없으면 healthcheck는 1이다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    assert main(["healthcheck"], environ=_environ(tmp_path)) == 1


def test_healthcheck_with_stale_heartbeat_returns_one(tmp_path: Path) -> None:
    """heartbeat가 최대 나이보다 오래되면 healthcheck는 1이다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    write_heartbeat(tmp_path / "heartbeat", datetime.now(UTC) - timedelta(seconds=10))

    assert main(["healthcheck"], environ=_environ(tmp_path, interval="1")) == 1


def test_healthcheck_with_bad_settings_returns_two(tmp_path: Path) -> None:
    """healthcheck는 설정이 잘못되면 2다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    assert main(["healthcheck"], environ=_environ(tmp_path, interval="-5")) == 2


@pytest.mark.parametrize("argv", [[], ["serve"], ["run"], ["run", "backtest"]])
def test_unknown_command_or_role_exits_two(tmp_path: Path, argv: list[str]) -> None:
    """명령이 없거나 모르는 명령·서비스면 SystemExit(2)다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    with pytest.raises(SystemExit) as raised:
        main(argv, environ=_environ(tmp_path), stop=_stopped())
    assert raised.value.code == 2


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_stop_handlers_set_event(signum: signal.Signals) -> None:
    """SIGTERM과 SIGINT를 받으면 stop이 설정된다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    stop = threading.Event()
    try:
        install_stop_handlers(stop)
        signal.raise_signal(signum)
        assert stop.is_set()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def test_stop_handlers_require_main_thread() -> None:
    """주 스레드가 아니면 처리기를 달 수 없다(ValueError).

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    errors: list[ValueError] = []

    def _install() -> None:
        try:
            install_stop_handlers(threading.Event())
        except ValueError as error:
            errors.append(error)

    thread = threading.Thread(target=_install)
    thread.start()
    thread.join()

    assert len(errors) == 1


def _collection_environ(tmp_path: Path) -> dict[str, str]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return {
        **_environ(tmp_path),
        "ROBOFRAMEWORK_DATA_DIR": str(data_dir),
        "KIS_APP_KEY": "app-key-value",
        "KIS_APP_SECRET": "app-secret-value",
        "DATA_GO_KR_API_KEY": "portal-key-value",
        "DART_API_KEY": "d" * 40,
    }


def test_run_collection_stops_cleanly(tmp_path: Path) -> None:
    """수집은 멈추라는 신호가 있으면 아무것도 부르지 않고 0으로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _collection_environ(tmp_path)

    assert main(["run", "collection"], environ=environ, stop=_stopped()) == 0


@pytest.mark.parametrize(
    "missing", ["ROBOFRAMEWORK_DATA_DIR", "KIS_APP_KEY", "DATA_GO_KR_API_KEY"]
)
def test_run_collection_without_setting_returns_two(tmp_path: Path, missing: str) -> None:
    """꼭 필요한 설정이 없으면 2다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _collection_environ(tmp_path)
    del environ[missing]

    assert main(["run", "collection"], environ=environ, stop=_stopped()) == 2


def test_default_collection_without_dart_key_starts_without_disclosures(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """기본값에서 DART 키가 없으면 공시만 끄고 뜨며, 시작 로그에 남긴다(E941).

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = _collection_environ(tmp_path)
    del environ["DART_API_KEY"]

    with caplog.at_level("INFO"):
        assert main(["run", "collection"], environ=environ, stop=_stopped()) == 0

    assert "공시: 키 없음, 꺼짐" in caplog.text
    collecting = next(r.getMessage() for r in caplog.records if "collecting" in r.getMessage())
    assert "daily_bars" in collecting and "disclosures" not in collecting


@pytest.mark.parametrize("collect", ["disclosures", "master_files, disclosures"])
def test_chosen_disclosures_without_dart_key_returns_two(tmp_path: Path, collect: str) -> None:
    """ROBOFRAMEWORK_COLLECT에 공시를 직접 적었는데 키가 없으면 설정 오류 2다.

    @doc: knowledge/semantic/design/Deploy.md#81-설정
    """
    environ = {**_collection_environ(tmp_path), "ROBOFRAMEWORK_COLLECT": collect}
    del environ["DART_API_KEY"]

    assert main(["run", "collection"], environ=environ, stop=_stopped()) == 2


def test_second_collection_on_same_folder_returns_three(tmp_path: Path) -> None:
    """같은 데이터 폴더를 쓰는 수집이 돌고 있으면 3이다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _collection_environ(tmp_path)

    with DataFolderLock(tmp_path / "data"):
        assert main(["run", "collection"], environ=environ, stop=_stopped()) == 3


def test_status_needs_no_keys(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """status는 키 없이 상태를 적고 0이다. 데이터 폴더가 없으면 2다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    assert main(["status"], environ={"ROBOFRAMEWORK_DATA_DIR": str(tmp_path)}) == 0
    out = capsys.readouterr().out
    assert "[테마·업종 파일] 켬" in out
    assert main(["status"], environ={}) == 2


def test_status_shows_disclosures_off_without_dart_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """기본값에서 DART 키가 없으면 status가 공시를 키 없음으로 꺼짐이라 적는다. 키가 있으면 켬이다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    environ = {"ROBOFRAMEWORK_DATA_DIR": str(tmp_path)}

    assert main(["status"], environ=environ) == 0
    out = capsys.readouterr().out
    assert "공시: 키 없음, 꺼짐" in out and "[공시] 끔" in out

    assert main(["status"], environ={**environ, "DART_API_KEY": "d" * 40}) == 0
    out = capsys.readouterr().out
    assert "키 없음" not in out and "[공시] 켬" in out
    assert "d" * 40 not in out

    chosen = {**environ, "ROBOFRAMEWORK_COLLECT": "master_files"}
    assert main(["status"], environ=chosen) == 0
    out = capsys.readouterr().out
    assert "키 없음" not in out and "[공시] 끔" in out


def test_status_shows_the_member_session(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """계좌 폴더가 정해져 있으면 status 끝에 회원 로그인 확인의 상태 글을 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    trading = tmp_path / "trading"
    trading.mkdir()
    environ = {"ROBOFRAMEWORK_DATA_DIR": str(tmp_path), "ROBOFRAMEWORK_TRADING_DIR": str(trading)}
    assert main(["status"], environ=environ) == 0
    assert "[이력 올리기]\n  이력 올리기: 아직 확인하지 않음" in capsys.readouterr().out


def test_daily_flows_setting_in_run_and_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """시세 밖 자료(8.8): 켜면 수집이 그대로 뜨고 status 끝에 그 줄이 붙는다. 모르는 이름이면 수집은 그대로 뜨고
    이 기능만 끄고 알리며 status에 적는다. 끄면 그 줄이 없다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    environ = _collection_environ(tmp_path)
    telegram = tmp_path / "telegram"
    telegram.mkdir()
    on = {**environ, "ROBOFRAMEWORK_DAILY_FLOWS": "investor,loan"}
    wrong = {**environ, "ROBOFRAMEWORK_DAILY_FLOWS": "x", "ROBOFRAMEWORK_TELEGRAM_DIR": str(telegram)}
    assert main(["run", "collection"], environ=on, stop=_stopped()) == 0
    assert main(["run", "collection"], environ=wrong, stop=_stopped()) == 0
    from roboframework.services.telegram_folder import TelegramFolder

    (notice,) = [item.content["text"] for item in TelegramFolder(telegram).outbox()]
    assert notice.startswith("[수집] 시세 밖 자료의 설정이 틀려 그것만 껐다. 시세 수집은 그대로 돈다:")
    assert main(["status"], environ=on) == 0
    assert "[시세 밖 자료] 켬 (투자자별 매매, 대차 거래)" in capsys.readouterr().out
    assert main(["status"], environ=environ) == 0
    assert "시세 밖 자료" not in capsys.readouterr().out
    assert main(["status"], environ=wrong) == 0
    assert "[시세 밖 자료] 설정이 틀려 꺼짐: ROBOFRAMEWORK_DAILY_FLOWS='x'" in capsys.readouterr().out


def test_daily_financials_setting_in_run_and_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """분기 재무(8.10): 켜면 수집이 뜨고 status에 그 줄이 붙는다. 글이 틀리거나 DART 키가 없으면 수집은 그대로 뜨고
    이 기능만 끄고 알린다. 끄면 그 줄이 없다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    from roboframework.services.telegram_folder import TelegramFolder

    environ = _collection_environ(tmp_path)
    telegram = tmp_path / "telegram"
    telegram.mkdir()
    name = "ROBOFRAMEWORK_DAILY_FINANCIALS"
    on = {**environ, name: "on"}
    both = {**on, "ROBOFRAMEWORK_DAILY_FLOWS": "investor"}
    wrong = {**environ, name: "x", "ROBOFRAMEWORK_TELEGRAM_DIR": str(telegram)}
    keyless = {key: value for key, value in on.items() if key != "DART_API_KEY"}
    for item in (on, both, wrong, keyless):
        assert main(["run", "collection"], environ=item, stop=_stopped()) == 0
    (notice,) = [item.content["text"] for item in TelegramFolder(telegram).outbox()]
    assert notice.startswith("[수집] 분기 재무의 설정이 틀려 그것만 껐다. 시세 수집은 그대로 돈다:")
    capsys.readouterr()
    for item, line in ((on, "[분기 재무] 켬"), (wrong, "[분기 재무] 설정이 틀려 꺼짐: ROBOFRAMEWORK_DAILY_FINANCIALS='x'"),
                       (keyless, "[분기 재무] 설정이 틀려 꺼짐: ROBOFRAMEWORK_DAILY_FINANCIALS needs the disclosures")):
        assert main(["status"], environ=item) == 0
        assert line in capsys.readouterr().out
    assert main(["status"], environ=environ) == 0
    assert "분기 재무" not in capsys.readouterr().out
