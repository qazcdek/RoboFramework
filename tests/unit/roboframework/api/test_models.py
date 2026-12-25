"""엔진 API 모델 관리 경로의 단위 테스트. 시도 기록은 pytest 임시 폴더에 만들고, 읽는 일은 진짜 자식 프로세스가 한다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import asyncio
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.models import ModelRoutes
from roboframework.api.settings import ApiSettings
from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
)
from roboframework.experiments.catalog import CatalogSources, current_models, list_attempts, show_attempt
from roboframework.features import PartChoice
from roboframework.models import Experiment

TOKEN = "test-token-0123456789abcdef"
STARTED = datetime(2026, 12, 20, 3, tzinfo=UTC)
BASE = "http://127.0.0.1:8731"


def _period(sharpe: float) -> dict:
    return {
        "start": "2025-01-02", "end": "2025-12-30", "adjusted_sharpe": sharpe, "choice_count": 48,
        "total_return": 0.12, "gross_return": 0.15, "annual_cost": 0.02, "index_return": 0.08,
        "fills": {"adjusted_sharpe": {"spread": 0.03}},
        "references": {"kospi": {"total_return": 0.08, "metrics": {"sharpe": 0.5}}},
    }  # fmt: skip


def _result(sharpe: float) -> dict:
    return {
        "comparison": _period(sharpe), "whole": _period(sharpe), "split": {"holdout_end": "2026-09-30"},
        "folds": [{
            "training_start": "2023-01-02", "training_end": "2024-06-28", "validation_start": "2024-12-02",
            "validation_end": "2025-12-30", "total_return": 0.1, "index_return": 0.07,
            "validation": {"rank_correlation": 0.03, "error_ratio": 0.98},
        }],
    }  # fmt: skip


@pytest.fixture
def records(tmp_path: Path):
    """예측 시도 둘(하나는 성공)과 깨진 시도 하나, 운용 시도 하나, 목표 파일 하나.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    zero = Decimal(0)
    settings = ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000), gap_days=35, comparison_days=40, holding_count=3, tranche_count=2,
        calibrated_architectures=(),
    )  # fmt: skip
    journal = ExperimentJournal(tmp_path / "journal")
    allocations = ExperimentJournal(tmp_path / "allocations")

    def experiment(days: int) -> Experiment:
        return Experiment(
            training_days=days, validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        )  # fmt: skip

    def attempt(days: int, result: dict | None) -> int:
        number = journal.begin(Proposal(experiment=experiment(days), reason="시도", proposed_by="user"), settings, STARTED)
        journal.finish(number, finished_at=STARTED, seconds=1.0, result=result, error=None if result else "실패")
        return number

    good = attempt(31, _result(0.9))
    failed = attempt(32, None)
    broken = attempt(33, _result(0.4))
    (tmp_path / "journal" / f"{broken:06d}" / "result.json").write_text("{", encoding="utf-8")
    setting = AllocationSetting(rule="equal_weight", portfolios={"top": PortfolioChoice(strategy="market_wide")})
    trial = allocations.begin(Proposal(
        experiment=AllocationTrial(number=good, experiment_id=journal.read(good).experiment_id, setting=setting),
        reason="운용", proposed_by="user"), settings, STARTED)  # fmt: skip
    allocations.finish(trial, finished_at=STARTED, seconds=1.0, result={
        "comparison": None, "whole": None, "folds": [], "allocation": {
            "rule": "equal_weight", "start": "2025-06-02", "end": "2025-12-30", "day_count": 140,
            "reward": {"mean": 0.0004, "error": 0.0002}, "net_return": {"mean": 0.0005, "error": 0.0003},
            "baselines": {}, "folds": []}})  # fmt: skip
    (tmp_path / "targets").mkdir()
    (tmp_path / "targets" / "2026-12-29.json").write_text(json.dumps({
        "day": "2026-12-29", "close_day": "2026-12-28", "created_at": "2026-12-28T22:00:00+00:00",
        "attempt": good, "experiment_id": journal.read(good).experiment_id, "chosen_by": "ranking",
        "ranking_quarter": "2026Q4"}), encoding="utf-8")  # fmt: skip
    sources = CatalogSources(journal=tmp_path / "journal", allocations=tmp_path / "allocations",
                             targets=tmp_path / "targets", allocation_trial=trial)

    def settings_for(**changes: object) -> ApiSettings:
        values = {"trading_dir": tmp_path / "account", "journal_dir": tmp_path / "journal",
                  "allocation_trial": str(trial)} | changes
        return ApiSettings(**values)  # type: ignore[arg-type]

    def client(models: ModelRoutes | None = None, **changes: object) -> TestClient:
        app = create_app(settings_for(**changes), token=TOKEN, models=models)
        return TestClient(app, base_url=BASE, headers={"authorization": f"Bearer {TOKEN}"})

    return {"good": good, "failed": failed, "broken": broken, "trial": trial, "sources": sources,
            "client": client, "settings": settings_for, "root": tmp_path}


def _same(answer: dict) -> dict:
    return json.loads(json.dumps(answer, default=str))


def test_list_detail_and_current_are_the_catalog_json(records) -> None:
    """세 경로는 catalog의 JSON을 그대로 돌려준다. 깨진 시도는 목록과 상세에 broken 항목으로 나온다.

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    client, sources = records["client"](), records["sources"]

    listed = client.get("/v1/models/attempts").json()
    assert listed == _same(list_attempts(sources))
    assert listed["attempt_count"] == 3 and listed["broken_count"] == 1
    assert client.get("/v1/models/attempts?kind=allocation").json() == _same(list_attempts(sources, kind="allocation"))
    detail = client.get(f"/v1/models/attempts/prediction/{records['good']}")
    assert detail.status_code == 200 and detail.json() == _same(show_attempt(sources, records["good"]))
    broken = client.get(f"/v1/models/attempts/prediction/{records['broken']}")
    assert broken.status_code == 200 and broken.json()["status"] == "broken"
    allocation = client.get(f"/v1/models/attempts/allocation/{records['trial']}").json()
    assert allocation == _same(show_attempt(sources, records["trial"], kind="allocation"))
    current = client.get("/v1/models/current").json()
    assert current == _same(current_models(sources))
    assert current["prediction"]["number"] == records["good"] and current["configured_allocation"] == records["trial"]


def test_missing_numbers_and_bad_requests(records) -> None:
    """없는 번호는 404 attempt_not_found, 틀린 kind와 번호는 400 bad_request다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    client = records["client"]()
    missing = client.get("/v1/models/attempts/prediction/99")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "attempt_not_found"
    for path in ("/v1/models/attempts?kind=risk", "/v1/models/attempts/risk/1", "/v1/models/attempts/prediction/0",
                 "/v1/models/attempts/prediction/abc", "/v1/models/attempts/prediction/-1"):
        response = client.get(path)
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request", path
    assert client.post("/v1/models/current").status_code == 405


def test_not_configured_and_unreadable(records) -> None:
    """기록 폴더가 없거나 운용 시도 번호가 틀리면 503 not_configured, 읽을 수 없는 폴더는 500 models_unreadable이다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    for client in (records["client"](journal_dir=None), records["client"](allocation_trial="seven")):
        for path in ("/v1/models/attempts", "/v1/models/attempts/prediction/1", "/v1/models/current"):
            response = client.get(path)
            assert response.status_code == 503 and response.json()["error"]["code"] == "not_configured"
        assert client.get("/v1/safety").status_code == 200
    blocker = records["root"] / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    response = records["client"](journal_dir=blocker).get("/v1/models/attempts")
    assert response.status_code == 500 and response.json()["error"]["code"] == "models_unreadable"


def test_worker_that_fails_or_takes_too_long(records) -> None:
    """자식이 답 없이 끝나면 500 models_failed, 시간이 넘으면 자식을 끝내고 504 models_timeout이다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    settings = records["settings"]()
    failing = ModelRoutes(settings, worker=(sys.executable, "-c", "import sys; sys.exit(3)"))
    response = records["client"](models=failing).get("/v1/models/current")
    assert response.status_code == 500 and response.json()["error"] == {
        "code": "models_failed", "message": "the reader ended with exit code 3"}
    slow = ModelRoutes(settings, timeout=0.5, worker=(sys.executable, "-c", "import time; time.sleep(30)"))
    started = time.monotonic()
    response = records["client"](models=slow).get("/v1/models/current")
    assert response.status_code == 504 and response.json()["error"]["code"] == "models_timeout"
    assert time.monotonic() - started < 10


def test_slow_reading_does_not_block_the_emergency_stop(records, tmp_path: Path) -> None:
    """모델 자료를 읽는 자식이 도는 동안에도 긴급 정지와 계좌 경로는 바로 답한다.

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    risk = tmp_path / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    settings = records["settings"](risk_settings=risk)
    slow = ModelRoutes(settings, timeout=20, worker=(sys.executable, "-c", "import time; time.sleep(3)"))
    app = create_app(settings, token=TOKEN, models=slow)
    headers = {"authorization": f"Bearer {TOKEN}"}

    async def scenario() -> tuple[float, int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE, headers=headers) as client:
            reading = asyncio.create_task(client.get("/v1/models/attempts"))
            await asyncio.sleep(0.5)
            started = time.monotonic()
            stop = await client.post("/v1/safety/stop", json={"reason": "test"})
            account = await client.get("/v1/account")
            took = time.monotonic() - started
            await reading
            return took, stop.status_code, account.status_code

    took, stop, account = asyncio.run(scenario())

    assert stop == 200 and account == 200 and took < 1.5


def test_the_api_process_does_not_load_experiments_or_torch(records) -> None:
    """API 프로세스는 모델 경로를 불러도 roboframework.experiments와 PyTorch를 올리지 않는다(자식 프로세스가 읽는다).

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    journal = records["root"] / "journal"
    script = f"""
import sys
from fastapi.testclient import TestClient
from pathlib import Path
from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
settings = ApiSettings(trading_dir=Path({str(records['root'] / 'account')!r}), journal_dir=Path({str(journal)!r}))
client = TestClient(create_app(settings, token={TOKEN!r}), base_url={BASE!r},
                    headers={{"authorization": "Bearer {TOKEN}"}})
assert client.get("/v1/models/attempts").json()["attempt_count"] == 3
assert client.get("/v1/models/current").status_code == 200
loaded = sorted(name for name in ("torch", "roboframework.experiments", "roboframework.backtest") if name in sys.modules)
print(loaded)
"""
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.strip().splitlines()[-1] == "[]"


_SERVER = """
import sys
from pathlib import Path
from roboframework.api.app import create_app
from roboframework.api.cli import _serve
from roboframework.api.models import ModelRoutes
from roboframework.api.settings import ApiSettings
pids, port = sys.argv[1], int(sys.argv[2])
settings = ApiSettings(trading_dir=Path(sys.argv[3]), journal_dir=Path(sys.argv[4]))
worker = (sys.executable, "-c",
          "import os, sys, time; open(sys.argv[1], 'a').write(str(os.getpid()) + chr(10)); time.sleep(60)", pids)
_serve(create_app(settings, token=sys.argv[5], models=ModelRoutes(settings, worker=worker)), "127.0.0.1", port)
"""


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return False
    return state != "Z"


def _wait(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


@pytest.fixture
def served(records, tmp_path: Path):
    """진짜 uvicorn 서버(느린 자식을 쓰는 모델 경로)를 띄우고, 요청을 보내는 함수와 자식 pid를 읽는 함수.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    pids = tmp_path / "pids.txt"
    pids.write_text("", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-c", _SERVER, str(pids), str(port), str(tmp_path / "account"),
                               str(records["root"] / "journal"), TOKEN])

    def connect() -> socket.socket:
        connection = socket.create_connection(("127.0.0.1", port), timeout=5)
        connection.sendall(f"GET /v1/models/current HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                           f"Authorization: Bearer {TOKEN}\r\n\r\n".encode())
        return connection

    def started() -> list[int]:
        return [int(line) for line in pids.read_text(encoding="utf-8").split()]

    def up() -> bool:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return True
        except OSError:
            return False

    assert _wait(up, 20)
    yield {"server": server, "connect": connect, "started": started}
    server.kill()
    server.wait()


def test_a_caller_that_goes_away_stops_the_reader(served) -> None:
    """부른 쪽이 끊으면 도는 자식을 바로 끝내고, 자리를 기다리던 요청은 자식을 띄우지 않는다(진짜 uvicorn).

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    connections = [served["connect"]() for _ in range(3)]
    assert _wait(lambda: len(served["started"]()) == 2, 10)
    time.sleep(0.5)
    assert len(served["started"]()) == 2  # 셋째는 자리를 기다린다
    for connection in connections:
        connection.close()

    assert _wait(lambda: not any(_alive(pid) for pid in served["started"]()), 3)
    time.sleep(1)
    assert len(served["started"]()) == 2  # 기다리던 요청은 자식을 띄우지 않았다
    assert served["server"].poll() is None


def test_sigterm_stops_the_reader_and_the_engine_soon(served) -> None:
    """SIGTERM을 받으면 도는 자식을 바로 끝내고 엔진이 곧 꺼진다(진짜 uvicorn).

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    import signal

    connection = served["connect"]()
    assert _wait(lambda: len(served["started"]()) == 1, 10)
    started = time.monotonic()

    served["server"].send_signal(signal.SIGTERM)
    served["server"].wait(timeout=15)

    assert time.monotonic() - started < 8
    assert not _alive(served["started"]()[0])
    connection.close()


def test_missing_folder_broken_attempt_and_child_environment(records, monkeypatch: pytest.MonkeyPatch) -> None:
    """없는 기록 폴더는 500 models_unreadable, 있는 시도를 읽다 난 ValueError는 404가 아니다. 자식에는 키·토큰을 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    from roboframework.api import models_worker

    missing = records["root"] / "no-such-journal"
    for path in ("/v1/models/attempts", "/v1/models/attempts/prediction/1"):
        response = records["client"](journal_dir=missing).get(path)
        assert response.status_code == 500 and response.json()["error"]["code"] == "models_unreadable"

    def wrong(*args, **kwargs):
        raise ValueError("a field has a wrong shape")

    monkeypatch.setattr("roboframework.experiments.catalog.show_attempt", wrong)
    request = {"view": "show", "kind": "prediction", "number": records["good"],
               "sources": {"journal": records["sources"].journal, "allocations": None, "targets": None}}
    assert models_worker.run_worker(request)["error"] == "unreadable"
    assert models_worker.run_worker({**request, "number": 999})["error"] == "not_found"

    monkeypatch.setenv("ROBOFRAMEWORK_SECRETS_FILE", "/secret/place")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TZ", "Asia/Seoul")
    from roboframework.api.models import _child_environment

    environment = _child_environment()
    assert "TELEGRAM_BOT_TOKEN" not in environment and "ROBOFRAMEWORK_SECRETS_FILE" not in environment
    assert environment["TZ"] == "Asia/Seoul" and "PATH" in environment


def test_default_allocation_folder_that_does_not_exist(records, tmp_path: Path) -> None:
    """운용 폴더를 정하지 않았고 기본 폴더가 없으면 빈 목록이고, 정한 폴더가 없으면 500이다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    import shutil

    shutil.rmtree(records["root"] / "allocations")
    client = records["client"](allocation_trial=None)
    listing = client.get("/v1/models/attempts", params={"kind": "allocation"})
    assert listing.status_code == 200
    assert listing.json() == _same(list_attempts(records["sources"], kind="allocation"))
    assert client.get("/v1/models/attempts/allocation/1").json()["error"]["code"] == "attempt_not_found"
    named = records["client"](allocation_dir=tmp_path / "no-allocations")
    response = named.get("/v1/models/attempts", params={"kind": "allocation"})
    assert response.status_code == 500 and response.json()["error"]["code"] == "models_unreadable"
