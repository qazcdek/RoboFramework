"""엔진 API 모델 관리 경로의 단위 테스트. 시도 기록은 pytest 임시 폴더에 만들고, 읽는 일은 진짜 자식 프로세스가 한다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import asyncio
import json
import logging
import subprocess
import sys
import time
from dataclasses import fields, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.models import ModelRoutes, candidate_sources
from roboframework.api.settings import ApiSettings
from roboframework.allocation import RateCostModel
from roboframework.backtest import HoldoutAttempt, HoldoutLedger, HoldoutSplit, PerformanceMetrics, ResearchSettings
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
)
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA
from roboframework.experiments.candidates import CandidateSources, show_candidates
from roboframework.experiments.catalog import CatalogSources, current_models, list_attempts, show_attempt
from roboframework.experiments.confirmation import (
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from roboframework.experiments.exploration import BEFORE_LOCKED_TEST, PortfolioLine
from roboframework.experiments.exploration_run import open_slot
from roboframework.experiments.exploration_slot import ExplorationBook, QueuedPortfolio
from roboframework.experiments.gate1 import GATE1_FILE
from roboframework.experiments.policy_test import POLICY_MODEL_NAME, PolicyTestRequest
from roboframework.experiments.portfolio_choice import PORTFOLIO_RULES_VERSION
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


# 확인과 잠근 시험의 기록에 심는 크기. 응답의 어디에도 나오면 안 된다.
SECRET = 0.7654321
_FOLDERS = ("one", "two", "holdout", "allocations", "targets")


@pytest.fixture
def research(tmp_path: Path):
    """빈 장부와 시도 33까지의 기록 한 벌. attempt는 관문 1을 지난 실험을, confirm과 lock은 크기를 심은 확인과 잠근 시험을 적는다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    zero = Decimal(0)
    settings = ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000), gap_days=35, comparison_days=40, holding_count=3, tranche_count=2,
        calibrated_architectures=(),
    )  # fmt: skip
    root = tmp_path / "private-research"
    journal = ExperimentJournal(root / "journal")
    for name in ("journal", *_FOLDERS):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    now = datetime.now(UTC)

    def attempt(m: float | None) -> str:
        number = journal.count() + 1
        experiment = Experiment(
            training_days=30 + number, validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        )  # fmt: skip
        journal.begin(Proposal(experiment=experiment, reason="시도", proposed_by="agent.model"), settings, now)
        journal.finish(number, finished_at=now, seconds=1.0, result={"comparison": None, "whole": None, "folds": []})
        if m is not None:
            journal.add_file(number, GATE1_FILE, {
                "m": m, "sharpe": 0.8, "first_day": "2022-06-01", "last_day": "2024-07-08", "day_count": 504})
        return journal.read(number).experiment_id

    def confirm(candidate: str, *, passed: bool = True) -> None:
        made = ConfirmationAttempt(candidate_id=candidate, settings_id=settings.id, model_sha256="f" * 64, early_data=None,
                                   delisted_sha256=None, started_at=now, criteria_version=CRITERIA.version)
        ledger = ConfirmationLedger(root / "one", record=ConfirmationAttempt)
        ledger.begin(made)
        (root / "one" / "returns").mkdir(exist_ok=True)
        (root / "one" / "returns" / f"{candidate}.json").write_text(json.dumps({"returns": [SECRET]}), encoding="utf-8")
        ledger.finish(replace(made, passed=passed, gates={
            "confirmation": {"passed": passed, "sharpe": SECRET, "m": SECRET, "failures": [f"m {SECRET}"]},
            "stress": {"passed": True, "sharpe": SECRET}, "held": False, "failed_conditions": [] if passed else ["m"]}))

    def lock(candidate: str, *, layer: int = 1, name: str = "m") -> None:
        split = HoldoutSplit(open_start=date(2020, 1, 2), open_end=date(2025, 1, 1), holdout_start=date(2026, 1, 1),
                             holdout_end=date(2026, 9, 30), gap_days=210)
        made = HoldoutAttempt(experiment_id=candidate, model_name=name, model_version="1", split=split, started_at=now)
        ledger = HoldoutLedger(root / "holdout", limit=9)
        ledger.begin(made)
        metrics = PerformanceMetrics(**dict.fromkeys((item.name for item in fields(PerformanceMetrics)), SECRET))
        ledger.finish(replace(made, passed=True, metrics=metrics, measures={
            "layer": layer, "criteria_version": (CRITERIA if layer == 1 else PORTFOLIO_CRITERIA).version, "holdout": {"sharpe": SECRET, "m": SECRET},
            "cost": {"passed": True, "alpha": SECRET}, "failed_conditions": [],
            "replacement": {"passed": False, "failed_conditions": ["m_not_higher"]}, "judged_on": "2026-12-20"}))

    for _ in range(33):  # 견줄 대상인 시도 33까지. 후보는 34부터다
        attempt(None)

    def client(**changes: object) -> TestClient:
        values = {"trading_dir": tmp_path / "account", "journal_dir": root / "journal", "holdout_dir": root / "holdout",
                  "research_settings": root / "settings.json", "confirmation_dir": root / "one",
                  "portfolio_confirmation_dir": root / "two"} | changes
        app = create_app(ApiSettings(**values), token=TOKEN)  # type: ignore[arg-type]
        return TestClient(app, base_url=BASE, headers={"authorization": f"Bearer {TOKEN}"})

    def direct(found: dict, **changes: object) -> dict:
        # 응답과 같은 시각에 명령의 함수가 내는 자료.
        values = {"journal": root / "journal", "allocations": root / "allocations", "targets": root / "targets",
                  "policy_tests": root / "policy_tests", "settings": root / "settings.json",
                  "prediction_confirmations": root / "one", "portfolio_confirmations": root / "two",
                  "locked_tests": root / "holdout"} | changes
        now = datetime.fromisoformat(found["created_at"])
        return _same(show_candidates(CandidateSources(**values), now=now))  # type: ignore[arg-type]

    return {"root": root, "client": client, "direct": direct, "attempt": attempt, "confirm": confirm, "lock": lock,
            "settings": settings, "journal": journal, "now": now}


def _use_today(research) -> None:
    """지금 쓰는 묶음: 시도 33, 처음의 세 전략, 같은 몫의 운용 시도 1."""
    root, used = research["root"], research["journal"].read(33).experiment_id
    portfolios = {"size": PortfolioChoice(strategy="low_volatility"), "wide": PortfolioChoice(strategy="market_wide"),
                  "top": PortfolioChoice(strategy="cost_aware_top_equal")}
    setting = AllocationSetting(rule="equal_weight", portfolios=portfolios)
    allocations = ExperimentJournal(root / "allocations")
    number = allocations.begin(Proposal(
        experiment=AllocationTrial(number=33, experiment_id=used, setting=setting), reason="운용", proposed_by="user"),
        research["settings"], research["now"])
    values = {"mean": 0.0004, "error": 0.0002}
    allocations.finish(number, finished_at=research["now"], seconds=1.0, result={
        "comparison": None, "whole": None, "folds": [], "allocation": {
            "rule": "equal_weight", "start": "2023-01-02", "end": "2024-07-08", "day_count": 300, "reward": values,
            "net_return": values}})
    (root / "targets" / "2026-12-28.json").write_text(json.dumps({
        "day": "2026-12-28", "attempt": 33, "experiment_id": used, "chosen_by": "user",
        "allocation": {"trial": number, "rule": "equal_weight", "weights": dict.fromkeys(portfolios, "0.3")}}))


def _names(found: dict) -> dict[str, str]:
    return {item["name"]: item["why"] for item in found["unreadable"]}


def test_candidates_are_the_command_json_without_sizes_or_paths(research, caplog: pytest.LogCaptureFixture) -> None:
    """한눈 보기는 명령이 쓰는 함수의 JSON과 같다. 확인과 잠근 시험을 지난 후보가 보이지만 그 크기와 경로는 없다.

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    caplog.set_level(logging.DEBUG)
    client, root = research["client"](), research["root"]
    empty = client.get("/v1/models/candidates")
    assert empty.status_code == 200 and empty.json() == research["direct"](empty.json())
    assert empty.json()["next"] == [] and _names(empty.json()) == {"allocation_trial": "not_given"}

    first, second, third = (research["attempt"](m) for m in (2.0, 1.5, 1.0))
    research["confirm"](first)
    research["lock"](first)
    research["confirm"](second)
    research["confirm"](third, passed=False)
    before = {path: path.stat().st_mtime_ns for path in root.rglob("*")}
    response = client.get("/v1/models/candidates")
    found = response.json()
    assert response.status_code == 200 and found == research["direct"](found)
    rows = found["layers"]["prediction"]["candidates"]
    assert [(row["candidate_id"], row["stage"]) for row in rows] == [
        (first, "waiting"), (second, "confirmed"), (third, "failed")]
    assert [item["action"] for item in found["next"]] == ["locked_test"]
    assert found["slots"]["prediction_confirmations"]["used"] == 3 and found["slots"]["locked_tests"]["used"] == 1
    assert str(SECRET) not in response.text and "0.765" not in response.text
    for text in (response.text, empty.text, caplog.text, str(response.headers)):
        assert str(root) not in text and "private-research" not in text
    assert {path: path.stat().st_mtime_ns for path in root.rglob("*")} == before  # 아무것도 쓰지 않는다


def test_the_examples_in_the_document_are_real_answers(research) -> None:
    """문서의 예 셋은 진짜 응답이다(부른 때만 다르다). 줄인 예 2는 적은 칸이 같고, 뺀 칸은 예 1과 같다. 칸이 바뀌면 예도 고친다.

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    page = (Path(__file__).resolve().parents[4] / "knowledge/semantic/design/EngineApi.md").read_text(encoding="utf-8")
    examples = [json.loads(page.split(f"**예 {number}: ")[1].split("```json")[1].split("```")[0]) for number in (1, 2, 3)]
    client = research["client"]()

    def answer() -> dict:
        found = client.get("/v1/models/candidates").json()
        return found | {name: examples[0][name] for name in ("created_at", "quarter")}

    empty = answer()
    assert examples[0] == empty
    research["confirm"](research["attempt"](1.31))
    short = examples[1]
    whole = empty | short | {name: empty[name] | short[name] for name in ("layers", "slots")}
    assert answer() == whole
    next((research["root"] / "one").glob("*.json")).write_text("{", encoding="utf-8")
    assert examples[2] == answer()


def test_the_rows_in_use_and_their_example(research) -> None:
    """지금 쓰는 시도 33, 확인한 적 없는 전략, 운용 시도가 줄로 나온다. 1·2층의 그 줄은 후보의 수에 들지 않고 다음 관문이 없다.
    문서의 예 4는 이 응답에서 `now`와 `layers`만 남긴 것이다.

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    _use_today(research)
    found = research["client"](allocation_trial="1").get("/v1/models/candidates").json()
    assert found == research["direct"](found, allocation_trial=1)
    assert found["next"] == found["blocked"] == found["unreadable"] == []
    layers = found["layers"]
    (first,) = layers["prediction"]["candidates"]
    assert (first["number"], first["stage"], first["next_gate"]) == (33, "in_use", None)
    second = layers["portfolio"]["candidates"]
    assert {(row["candidate_id"], row["stage"], row["next_gate"]) for row in second} == {(None, "in_use", None)}
    assert len(second) == 3 and layers["prediction"]["chosen_count"] == layers["portfolio"]["chosen_count"] == 0
    (rule,) = layers["policy"]["simple_rules"]
    assert (rule["number"], rule["in_use_number"], rule["stage"]) == (1, 1, "in_use")
    page = (Path(__file__).resolve().parents[4] / "knowledge/semantic/design/EngineApi.md").read_text(encoding="utf-8")
    example = json.loads(page.split("**예 4: ")[1].split("```json")[1].split("```")[0])
    assert example == {"now": found["now"], "layers": layers}

    # 목표를 읽지 못하면 쓰는 번호는 null이고 unreadable로 가린다.
    (research["root"] / "targets" / "2026-12-28.json").write_text("{", encoding="utf-8")
    lost = research["client"](allocation_trial="1").get("/v1/models/candidates").json()
    assert _names(lost) == {"targets": "broken"}
    assert lost["layers"]["policy"]["simple_rules"][0]["in_use_number"] is None


def test_candidates_of_the_other_layers_have_no_sizes(research) -> None:
    """2층의 옮기지 않은 잠근 시험(`record_locked_test`), 3층의 두 구간 시험과 `simple_rules`, 짝을 모르는 시험(`unmatched_records`),
    `blocked`까지 채워도 크기와 경로가 없고 명령의 함수와 같다.

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    root, now, settings = research["root"], research["now"], research["settings"]
    used = research["journal"].read(33).experiment_id
    allocations = ExperimentJournal(root / "allocations")
    chosen = {"size": PortfolioChoice(strategy="low_volatility"), "top": PortfolioChoice(strategy="cost_aware_top_equal")}
    rules = [AllocationSetting(rule=rule, portfolios=chosen) for rule in ("equal_weight", "grpo")]
    rules.append(replace(rules[1], rebalance_days=10))
    for setting in rules:
        number = allocations.begin(Proposal(
            experiment=AllocationTrial(number=33, experiment_id=used, setting=setting), reason="운용", proposed_by="user"),
            settings, now)
        values = {"mean": 0.001, "error": 0.0001}
        allocations.finish(number, finished_at=now, seconds=1.0, result={
            "comparison": None, "whole": None, "folds": [], "allocation": {
                "rule": setting.rule, "start": "2023-01-02", "end": "2024-07-08", "day_count": 300, "reward": values,
                "net_return": values, "mean_excess": 0.001, "excess_error": 0.0005, "excess_rule": "inverse_volatility"}})
    test_id = PolicyTestRequest(setting=rules[1], seed_count=2).id(used, settings.id)
    (root / "policy_tests" / "a").mkdir(parents=True)
    (root / "policy_tests" / "a" / "policy_test.json").write_text(json.dumps({
        "id": test_id, "seed_count": 2, "rounds": {"chosen": 7}, "passed": True,
        "early": {"passed": True, "reward": SECRET}, "late": {"passed": True, "reward": SECRET}}), encoding="utf-8")
    beta, second = PortfolioChoice(strategy="low_beta"), "b" * 64
    made = PortfolioConfirmationAttempt(
        candidate_id=second, settings_id=settings.id, model_sha256="f" * 64, early_data=None, delisted_sha256=None,
        started_at=now, criteria_version=PORTFOLIO_CRITERIA.version, portfolio={
            "kind": "confirmation", "name": "beta", "choice": beta.to_document(), "resolved": beta.resolved(),
            "predictions": used, "trial_count": 40, "chosen_on": "2026-12-01", "provisional": "1층 미합격",
            "rules_version": PORTFOLIO_RULES_VERSION})
    ledger = ConfirmationLedger(root / "two", record=PortfolioConfirmationAttempt)
    ledger.begin(made)
    ledger.finish(replace(made, passed=True, gates={
        "confirmation": {"passed": True, "sharpe": SECRET, "m": SECRET, "failures": []},
        "stress": {"passed": True, "sharpe": SECRET}, "held": False, "failed_conditions": []}))
    line = PortfolioLine(passed_on=date(2026, 12, 1), chosen_on=date(2026, 11, 1), review_id=second,
                         review_version=PORTFOLIO_CRITERIA.version, trial_count=40, provisional=BEFORE_LOCKED_TEST)
    queued = QueuedPortfolio(name="beta", portfolio=beta, line=line, queued_on=date(2026, 12, 1))
    ExplorationBook(root / "allocations").write(open_slot(allocations, 1).add(queued, date(2026, 12, 1)))
    research["lock"](second, layer=2)

    client = research["client"](allocation_trial="1")
    texts = []
    for is_unmatched in (False, True):
        if is_unmatched:
            research["lock"]("9" * 64, layer=3, name=POLICY_MODEL_NAME)
        response = client.get("/v1/models/candidates")
        found = response.json()
        assert found == research["direct"](found, allocation_trial=1)
        assert [item["action"] for item in found["next"]] == ["record_locked_test"]
        policy = found["layers"]["policy"]
        assert len(policy["candidates"]) == 2 and len(policy["simple_rules"]) == 1
        assert all(row["in_use_number"] is None for row in policy["candidates"] + policy["simple_rules"])
        assert "accepted" in {row["stage"] for row in policy["candidates"]}
        assert {item["why"] for item in found["blocked"]} == {"no_trade_gate"}
        assert found["unreadable"] == ([{"name": "policy_tests", "why": "unmatched_records", "count": 1}] * is_unmatched)
        texts.append(response.text)
    for text in texts:
        assert str(SECRET) not in text and "0.765" not in text and str(root) not in text


def test_candidates_with_unset_missing_and_broken_places(research) -> None:
    """설정하지 않은 자리는 not_given, 없는 자리는 missing, 깨진 장부는 broken이고 그 쪽은 null이다. 200이고 나머지는 보인다.

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    root = research["root"]
    research["confirm"](research["attempt"](2.0))
    whole = research["client"]().get("/v1/models/candidates").json()
    assert [item["action"] for item in whole["next"]] == ["locked_test"] and whole["blocked"] == []  # 문서의 예 2
    unset = dict.fromkeys(("research_settings", "confirmation_dir", "portfolio_confirmation_dir", "holdout_dir"))
    found = research["client"](**unset).get("/v1/models/candidates").json()
    assert found == research["direct"](found, settings=None, prediction_confirmations=None, portfolio_confirmations=None,
                                       locked_tests=None)
    assert _names(found) == dict.fromkeys(("settings", "prediction_confirmations", "portfolio_confirmations",
                                           "locked_tests", "allocation_trial"), "not_given")
    assert found["layers"]["prediction"] is None and set(found["slots"].values()) == {None} and found["next"] == []

    changes = {name: root / f"gone-{name}" for name in (*unset, "journal_dir", "allocation_dir", "targets_dir")}
    response = research["client"](**changes, allocation_trial="7").get("/v1/models/candidates")
    assert response.status_code == 200 and set(_names(response.json()).values()) == {"missing"}
    assert set(_names(response.json())) == {"settings", "journal", "allocations", "targets", "prediction_confirmations",
                                            "portfolio_confirmations", "locked_tests"}
    assert "gone-" not in response.text and str(root) not in response.text

    next((root / "one").glob("*.json")).write_text("{" + str(SECRET), encoding="utf-8")
    response = research["client"]().get("/v1/models/candidates")
    assert response.status_code == 200 and _names(response.json())["prediction_confirmations"] == "broken"
    assert response.json()["layers"]["prediction"] is None and response.json()["layers"]["portfolio"] is not None
    assert str(SECRET) not in response.text and str(root) not in response.text


def test_candidates_configuration_errors_never_name_a_path(research, monkeypatch: pytest.MonkeyPatch) -> None:
    """기록 폴더가 없거나, 절대 경로가 아니거나, 운용 시도 번호가 틀리면 503이고 글에는 변수의 이름만 있다. 그래도 API는 뜨고
    다른 보기는 읽힌다. 뜻밖의 오류도 경로를 싣지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
    """
    from roboframework.api import models_worker

    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(research["root"] / "account"),
               "ROBOFRAMEWORK_JOURNAL_DIR": str(research["root"] / "journal"),
               "ROBOFRAMEWORK_RESEARCH_SETTINGS": "/a/settings.json", "ROBOFRAMEWORK_CONFIRMATION_DIR": "/a/one",
               "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR": "/a/two"}
    good = ApiSettings.from_env(environ)
    assert [str(path) for path in (good.research_settings, good.confirmation_dir, good.portfolio_confirmation_dir)] == [
        "/a/settings.json", "/a/one", "/a/two"]
    assert ApiSettings.from_env({**environ, "ROBOFRAMEWORK_CONFIRMATION_DIR": " "}).confirmation_dir is None
    beside = str(research["root"])
    assert candidate_sources(good) == {
        "journal": f"{beside}/journal", "allocations": f"{beside}/allocations", "targets": f"{beside}/targets",
        "policy_tests": f"{beside}/policy_tests", "settings": "/a/settings.json", "prediction_confirmations": "/a/one",
        "portfolio_confirmations": "/a/two", "locked_tests": None, "allocation_trial": None}
    for name in ("RESEARCH_SETTINGS", "CONFIRMATION_DIR", "PORTFOLIO_CONFIRMATION_DIR"):
        wrong = ApiSettings.from_env({**environ, f"ROBOFRAMEWORK_{name}": "some/place"})
        client = TestClient(create_app(wrong, token=TOKEN), base_url=BASE, headers={"authorization": f"Bearer {TOKEN}"})
        response = client.get("/v1/models/candidates")
        assert response.status_code == 503 and response.json()["error"] == {
            "code": "not_configured", "message": f"ROBOFRAMEWORK_{name} must be an absolute path"}
        assert client.get("/v1/models/attempts").status_code == client.get("/v1/safety").status_code == 200
    for changes in ({"journal_dir": None}, {"allocation_trial": "seven"}):
        response = research["client"](**changes).get("/v1/models/candidates")
        assert response.status_code == 503 and response.json()["error"]["code"] == "not_configured"
    app = create_app(good, token=TOKEN)
    assert TestClient(app, base_url=BASE).get("/v1/models/candidates").status_code == 401

    def refuse(sources, *, now):
        raise PermissionError(13, "Permission denied", str(sources.journal))

    monkeypatch.setattr("roboframework.experiments.candidates.show_candidates", refuse)
    sources = {name: "/a/place" for name in ("journal", "allocations", "targets", "policy_tests")}
    assert models_worker.run_worker({"view": "candidates", "sources": sources}) == {
        "ok": False, "error": "unreadable", "message": "PermissionError: Permission denied"}


def test_portfolio_endpoints_and_wall(records) -> None:
    """2층(portfolio) 목록·상세·current 경로가 catalog JSON을 그대로 돌려주고 수치 크기를 노출하지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    from roboframework.experiments.catalog import show_portfolio
    from roboframework.models import PORTFOLIO_RULES_VERSION

    root = records["root"]
    conf_dir = root / "portfolio_confirmations"
    conf_dir.mkdir()
    cid = "a" * 64
    choice = PortfolioChoice(strategy="low_volatility")
    exp_id = "1" * 64
    record = PortfolioConfirmationAttempt(
        candidate_id=cid,
        settings_id="s1",
        criteria_version=2,
        model_sha256="b" * 64,
        early_data={},
        delisted_sha256=None,
        started_at=STARTED,
        passed=True,
        gates={
            "confirmation": {"passed": True, "sharpe": SECRET},
            "stress": {"passed": True, "added_t": SECRET},
            "failed_conditions": [],
        },
        portfolio={
            "kind": "confirmation",
            "name": "low_vol",
            "choice": choice.to_document(),
            "resolved": choice.resolved(),
            "existing": {},
            "left": None,
            "allocation_trial": records["trial"],
            "rebalance_days": 5,
            "predictions": exp_id,
            "rules_version": PORTFOLIO_RULES_VERSION,
            "chosen_on": "2026-12-10",
            "trial_count": 2,
            "provisional": None,
        },
    )
    (conf_dir / f"{cid}.json").write_text(json.dumps(record.to_document()), encoding="utf-8")
    broken_id = "c" * 64
    (conf_dir / f"{broken_id}.json").write_text("{", encoding="utf-8")

    client = records["client"](portfolio_confirmation_dir=conf_dir)
    sources = replace(records["sources"], portfolio_confirmations=conf_dir)

    listed = client.get("/v1/models/attempts?kind=portfolio")
    assert listed.status_code == 200
    assert listed.json() == _same(list_attempts(sources, kind="portfolio"))
    assert str(SECRET) not in listed.text

    detail = client.get(f"/v1/models/attempts/portfolio/{cid}")
    assert detail.status_code == 200
    assert detail.json() == _same(show_portfolio(sources, cid))
    assert str(SECRET) not in detail.text

    broken = client.get(f"/v1/models/attempts/portfolio/{broken_id}")
    assert broken.status_code == 200 and broken.json()["status"] == "broken"

    missing = client.get(f"/v1/models/attempts/portfolio/{'f' * 64}")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "attempt_not_found"

    for bad in ("1", "abc", "A" * 64, "a" * 63):
        response = client.get(f"/v1/models/attempts/portfolio/{bad}")
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"

    current = client.get("/v1/models/current")
    assert current.status_code == 200
    assert current.json() == _same(current_models(sources))
    assert current.json()["portfolio"]["count"] == 1
    assert current.json()["portfolio"]["strategies"][0]["name"] == "top"
