"""큰 답을 받는 중에 종료 신호가 와도 수집이 곧 끝나는지 본다. 이 컴퓨터의 가짜 서버만 부른다.

@doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import roboframework
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import STOPPED_CODE, HttpRequest, HttpResponse
from roboframework.services import collection_jobs
from roboframework.services.collection import BreakPoint, CollectionInterrupted
from roboframework.services.collection_jobs import build_daily_financials, build_jobs, kis_source
from roboframework.services.collection_settings import CollectionJob, CollectionSettings
from roboframework.services.collection_state import CollectionState

# compose.collection.yaml의 stop_grace_period는 60초다. 느린 컴퓨터를 넉넉히 봐도 그 절반이면 끝난다.
STOP_LIMIT = 30
# 진짜 서비스를 가짜 서버로만 이은 프로세스. 다른 주소는 이름 찾기에서 막는다.
SERVICE = """
import socket, sys
from roboframework.marketdata import dart, datagokr, kis
from roboframework.services.cli import main

base = sys.argv[1]
find = socket.getaddrinfo

def local_only(host, *args, **options):
    if host != "127.0.0.1":
        raise OSError(f"the test must not reach {host}")
    return find(host, *args, **options)

socket.getaddrinfo = local_only
dart._BASE_URL = base + "/dart"
datagokr._BASE_URL = base + "/portal"
kis._MASTER_BASE_URL = base + "/kis/"
sys.exit(main(["run", "collection"]))
"""


class SlowServer:
    """머리글 뒤로 본문을 0.1초에 1바이트씩 주어 끝나지 않는 서버.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.receiving = threading.Event()
        self.closed = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                outer.paths.append(self.path.split("?")[0])
                self.send_response(200)
                self.send_header("content-length", "10000000")
                self.end_headers()
                try:
                    for count in range(1_000_000):
                        if outer.closed.wait(0.1):
                            return
                        self.wfile.write(b"x")
                        if count == 3:
                            outer.receiving.set()
                except OSError:
                    return

            def log_message(self, *_: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        """서버와 도는 답을 끝낸다."""
        self.closed.set()
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def server() -> Iterator[SlowServer]:
    """느린 가짜 서버.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    slow = SlowServer()
    yield slow
    slow.close()


@pytest.mark.parametrize(
    ("job", "path"),
    [
        (CollectionJob.DAILY_BARS, "/portal/"),
        (CollectionJob.MINUTE_BARS, "/kis/"),
        (CollectionJob.DISCLOSURES, "/dart/"),
    ],
)
def test_sigterm_while_receiving_ends_the_service(
    tmp_path: Path, server: SlowServer, job: CollectionJob, path: str
) -> None:
    """진짜 서비스가 큰 답을 받는 중에 SIGTERM을 받으면 유예 안에 0으로 끝나고, 실패를 남기거나 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    environ = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
        "ROBOFRAMEWORK_DATA_DIR": str(data_dir),
        "ROBOFRAMEWORK_COLLECT": job.value,
        "KIS_APP_KEY": "app-key-value",
        "KIS_APP_SECRET": "app-secret-value",
        "DATA_GO_KR_API_KEY": "portal-key-value",
        "DART_API_KEY": "d" * 40,
    }
    log = tmp_path / "log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", SERVICE, server.base],
            env=environ, cwd=tmp_path, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            assert server.receiving.wait(STOP_LIMIT), log.read_text(encoding="utf-8")
            sent = time.monotonic()
            process.send_signal(signal.SIGTERM)
            code = process.wait(STOP_LIMIT)
        finally:
            process.kill()
            process.wait()

    text = log.read_text(encoding="utf-8")
    assert code == 0, text
    assert time.monotonic() - sent < STOP_LIMIT
    assert len(server.paths) == 1 and server.paths[0].startswith(path)
    assert "수집을 끊었다" in text
    state = json.loads((data_dir / "services/collection/state.json").read_text(encoding="utf-8"))
    kept = state["jobs"][job.value]
    assert (kept.get("problem"), kept.get("retry_at"), kept.get("last_success_at")) == (None, None, None)
    assert not list(data_dir.rglob("collection_stop/**/*.json"))


class Connections:
    """stoppable_http를 대신해, 넘겨받은 멈춤 표시를 보고 받는 중에 끊긴 요청을 흉내 낸다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """

    def __init__(self, during: Callable[[], None]) -> None:
        self.during = during
        self.sent = 0

    def __call__(self, stopping: Callable[[], bool]) -> Callable[[HttpRequest], HttpResponse]:
        def send(request: HttpRequest) -> HttpResponse:
            self.sent += 1
            self.during()
            code = STOPPED_CODE if stopping() else None
            raise MarketDataError("cut", kind=FailureKind.TRANSIENT, code=code)

        return send


def _settings(data_dir: Path) -> CollectionSettings:
    return CollectionSettings(
        data_dir=data_dir, jobs=tuple(CollectionJob), kis_app_key="a", kis_app_secret="b",
        data_go_kr_key="c", dart_key="d" * 40, kis_call_interval=timedelta(0),
    )


@pytest.mark.parametrize("name", [*(job.value for job in CollectionJob), "kis_source", "financials"])
def test_every_connection_gets_the_stop_sign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """어느 수집이든 받는 중에 끊기면 한 번만 보내고 CollectionInterrupted로 끝난다. 쉬었다 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    stop = threading.Event()
    connections = Connections(stop.set)
    monkeypatch.setattr(collection_jobs, "stoppable_http", connections)
    settings, state, point = _settings(tmp_path), CollectionState(tmp_path), BreakPoint(stop)
    if name == "kis_source":
        run: Callable[[], object] = lambda: kis_source(settings, point).list_index_members(
            collection_jobs.KisIndex.KOSPI200
        )
    elif name == "financials":
        monkeypatch.setattr(
            "roboframework.collector.financials.run_daily_financials",
            lambda *, source, **_: source.get_corp_codes(),
        )
        run = build_daily_financials(settings, point, state)._collect
    else:
        run = build_jobs(settings, point, state)[CollectionJob(name)]

    with pytest.raises(CollectionInterrupted):
        run()

    assert connections.sent == 1
    assert not list(tmp_path.rglob("collection_stop/**/*.json"))


def test_yielding_does_not_cut_the_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """다른 수집에 자리를 내줄 때는 받던 답을 끊지 않는다. 멈춤이 아닌 실패는 그대로 실패다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    point = BreakPoint(threading.Event())

    def must_yield() -> None:
        point.must_yield = lambda: True

    monkeypatch.setattr(collection_jobs, "stoppable_http", Connections(must_yield))
    kis = kis_source(_settings(tmp_path), point)
    with pytest.raises(MarketDataError):
        kis.list_index_members(collection_jobs.KisIndex.KOSPI200)


def test_only_the_collection_cuts_its_answers() -> None:
    """stoppable_http는 수집만 쓴다. 주문과 텔레그램이 쓰면 이미 보낸 것의 결과를 모르게 된다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    root = Path(roboframework.__file__).parent
    users = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "stoppable_http" in path.read_text(encoding="utf-8")
    }
    assert "services/collection_jobs.py" in users
    others = {name for name in users if not name.startswith("collector/")}
    assert others == {"marketdata/http.py", "services/collection_jobs.py"}
