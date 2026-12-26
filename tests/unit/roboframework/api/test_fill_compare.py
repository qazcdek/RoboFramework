"""엔진 API 체결 견줌 경로(2.28)의 단위 테스트. 가짜 주문 기록과 저장된 일봉은 pytest 임시 폴더에 만들고, 견주는
일은 진짜 자식 프로세스가 한다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import asyncio
import json
import sys
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from roboframework.api import fill_compare_worker
from roboframework.api.app import create_app
from roboframework.api.fill_compare import FillCompareRoutes
from roboframework.api.settings import ApiSettings
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.storage.daily_bars import DailyBarError

TOKEN = "test-token-0123456789abcdef"
BASE = "http://127.0.0.1:8731"
DAY = date(2026, 12, 28)
NOW = datetime(2027, 1, 2, 3, tzinfo=UTC)
# 일봉을 읽지 못했다고 답하는 가짜 자식.
# @doc: knowledge/semantic/design/EngineApi.md#229-체결-견줌-오류
_BARS_UNREADABLE = 'print(\'{"ok": false, "error": "bars_unreadable", "message": "DailyBarError"}\')'


def _at(day: date, hour: int, minute: int) -> str:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=Market.KR.timezone).isoformat()


def _day_lines(day: date, *, fills: bool = True) -> list[dict]:
    """하루 회차: 000001 10주 매수, 10,100원에 체결(fills가 거짓이면 체결 기록 없음).

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    run, order_id = f"{day.isoformat()}-daily", f"{day:%Y%m%d}-daily-001"
    instrument = {"market": "KR", "asset_class": "stock", "symbol": "000001", "currency": "KRW"}
    request = {"client_order_id": order_id, "instrument": instrument, "side": "buy", "quantity": "10",
               "order_type": "market", "limit_price": None}
    lines = [{"type": "run_started", "at": _at(day, 9, 0), "run": run, "day": day.isoformat()},
             {"type": "decision", "at": _at(day, 9, 1), "run": run, "request": request, "approved": True,
              "rejections": [], "value": "0"},
             {"type": "submitting", "at": _at(day, 9, 1), "run": run, "request": request, "value": "0"},
             {"type": "placed", "at": _at(day, 9, 1), "run": run, "client_order_id": order_id,
              "order": {"order_id": "B001", "request": request, "status": "submitted", "filled_quantity": "0",
                        "submitted_at": _at(day, 9, 1)}},
             {"type": "run_finished", "at": _at(day, 9, 2), "run": run, "status": "done"}]
    if fills:
        lines.append({"type": "fill", "at": _at(day, 16, 0), "day": day.isoformat(), "client_order_id": order_id,
                      "order_id": "B001", "original_order_id": None, "instrument": instrument, "side": "buy",
                      "filled_quantity": "10", "added_quantity": "10", "average_price": "10100",
                      "filled_amount": None, "ordered_at": _at(day, 9, 1), "notified_at": _at(day, 9, 1),
                      "fee": None, "tax": None, "estimated_cost": "15"})
    return lines


def _bar(day: date, o: int, h: int, low: int, c: int) -> Bar:
    return Bar(instrument=Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK),
               interval=BarInterval.DAY, start=datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone),
               open=Decimal(o), high=Decimal(h), low=Decimal(low), close=Decimal(c), volume=Decimal(1000))


@pytest.fixture
def folders(tmp_path: Path) -> dict:
    """계좌 폴더의 주문 기록(12-28 체결, 12-29 체결 기록 없음, 12-30 일봉 없음)과 저장된 일봉, 위험 관리 설정.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    account, data = tmp_path / "account", tmp_path / "data"
    account.mkdir()
    lines = _day_lines(DAY) + _day_lines(DAY + timedelta(days=1), fills=False) + _day_lines(DAY + timedelta(days=2))
    (account / "journal.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    store = RawDailyBarStore(data)
    for day, values in ((DAY - timedelta(days=1), (10000, 10000, 10000, 10000)), (DAY, (10000, 10600, 9800, 10400)),
                        (DAY + timedelta(days=1), (10000, 10200, 9900, 10100))):
        made = _bar(day, *values)
        store.replace_day(Market.KR, day, [made], listed_shares={made.instrument: 1_000})
    risk = tmp_path / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    return {"account": account, "data": data, "risk": risk, "journal": account / "journal.jsonl"}


def _client(folders: dict, *, data: bool = True, routes=None, now: datetime = NOW) -> TestClient:
    settings = ApiSettings(trading_dir=folders["account"], data_dir=folders["data"] if data else None,
                           risk_settings=folders["risk"])
    app = create_app(settings, token=TOKEN, clock=lambda: now, fill_compare=routes)
    return TestClient(app, base_url=BASE, headers={"authorization": f"Bearer {TOKEN}"})


def test_day_and_month_documents_without_changing_anything(folders: dict) -> None:
    """하루는 9.11의 하루 문서에 줄마다 `name`을 더한 것, 한 달은 `{month, days, summary}`다. 날이 없으면 회차가 있는
    가장 늦은 날, 달이 없으면 서울의 이번 달이다. 주문 기록은 바이트까지 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
    """
    before = folders["journal"].read_bytes()
    client = _client(folders)
    day = client.get("/v1/fill-compare/day", params={"date": "2026-12-28"})
    assert day.status_code == 200
    document = day.json()
    assert document["format"] == "roboframework.fill-compare" and document["missing"] is None
    assert document["rows"][0]["symbol"] == "000001" and document["rows"][0]["name"] is None
    assert document["rows"][0]["slippage"] == pytest.approx(0.01)
    latest = client.get("/v1/fill-compare/day").json()
    assert latest["day"] == "2026-12-30" and latest["missing"] == "no_bars"
    month = client.get("/v1/fill-compare/month", params={"month": "2026-12"}).json()
    assert [item["day"] for item in month["days"]] == ["2026-12-28", "2026-12-29", "2026-12-30"]
    assert month["summary"]["format"] == "roboframework.fill-calibration"
    assert month["summary"]["missing_days"] == {"2026-12-29": "no_fills", "2026-12-30": "no_bars"}
    assert client.get("/v1/fill-compare/month").json() == {"month": "2027-01", "days": [], "summary": None,
                                                           "missing": "no_run"}
    assert folders["journal"].read_bytes() == before


def test_each_empty_or_broken_case_answers_differently(folders: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """회차 없음(`no_run`), 일봉 없음(`no_bars`), 체결 기록 없음(`no_fills`)은 200의 문서이고, 주문 기록이 깨지면 500
    `fill_compare_unreadable`, 일봉을 읽지 못하면 500 `daily_bars_unreadable`이다. 회차가 하나도 없으면 오늘의 `no_run`.

    @doc: knowledge/semantic/design/EngineApi.md#229-체결-견줌-오류
    """
    client = _client(folders)
    missing = {text: client.get("/v1/fill-compare/day", params={"date": text}).json()["missing"]
               for text in ("2026-12-27", "2026-12-29", "2026-12-30")}
    assert missing == {"2026-12-27": "no_run", "2026-12-29": "no_fills", "2026-12-30": "no_bars"}
    good = folders["journal"].read_bytes()
    folders["journal"].write_bytes(b"{broken\n" + good)
    broken = client.get("/v1/fill-compare/day", params={"date": "2026-12-28"})
    assert broken.status_code == 500 and broken.json()["error"]["code"] == "fill_compare_unreadable"
    bad_day = json.dumps({"type": "run_started", "at": "2026-12-30T09:00:00+09:00", "run": "x", "day": "2026-99-01"})
    folders["journal"].write_bytes(good + bad_day.encode() + b"\n")
    broken = client.get("/v1/fill-compare/day", params={"date": "2026-12-28"})
    assert broken.status_code == 500 and broken.json()["error"]["code"] == "fill_compare_unreadable"
    folders["journal"].write_bytes(b"")
    empty = client.get("/v1/fill-compare/day").json()
    assert empty["day"] == "2027-01-02" and empty["missing"] == "no_run"
    folders["journal"].write_bytes(good)

    def unreadable(*args, **kwargs):
        raise DailyBarError("bad file")

    monkeypatch.setattr(RawDailyBarStore, "read_bars", unreadable)
    request = {"view": "day", "date": "2026-12-28", "today": "2027-01-02", "trading_dir": str(folders["account"]),
               "data_dir": str(folders["data"])}
    answer = fill_compare_worker.run_worker(request)
    assert answer["ok"] is False and answer["error"] == "bars_unreadable"
    routes = FillCompareRoutes(ApiSettings(trading_dir=folders["account"], data_dir=folders["data"]),
                               lambda: NOW, worker=(sys.executable, "-c", _BARS_UNREADABLE))
    response = _client(folders, routes=routes).get("/v1/fill-compare/day")
    assert response.status_code == 500 and response.json()["error"]["code"] == "daily_bars_unreadable"


def test_names_come_from_the_master_when_known(folders: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """종목 이름을 알면 줄마다 `name`에 함께 준다(모르면 null).

    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
    """
    import roboframework.services.order_preview as preview

    monkeypatch.setattr(preview, "read_names", lambda data_dir, day: {"000001": "삼성전자"})
    request = {"view": "month", "month": "2026-12", "today": "2027-01-02", "trading_dir": str(folders["account"]),
               "data_dir": str(folders["data"])}
    answer = fill_compare_worker.run_worker(request)
    assert answer["ok"] is True and answer["result"]["days"][0]["rows"][0]["name"] == "삼성전자"


def test_bad_requests_not_configured_and_token(folders: dict) -> None:
    """틀린 날짜·달은 자식을 부르지 않고 400 `bad_request`(날짜 셈의 끝에 걸린 날도 400), 일봉 저장소가 없으면 503 `not_configured`, 토큰이 없으면 401.

    @doc: knowledge/semantic/design/EngineApi.md#229-체결-견줌-오류
    """
    client = _client(folders)
    for path, params in (("day", {"date": "2026-13-01"}), ("day", {"date": "20261228"}),
                         ("month", {"month": "2026-1"}), ("month", {"month": "2026-13"})):
        response = client.get(f"/v1/fill-compare/{path}", params=params)
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"
    for text in ("0001-01-01", "9999-12-31"):
        response = client.get("/v1/fill-compare/day", params={"date": text})
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"
    response = _client(folders, data=False).get("/v1/fill-compare/day")
    assert response.status_code == 503 and response.json()["error"]["code"] == "not_configured"
    response = client.get("/v1/fill-compare/month", headers={"authorization": ""})
    assert response.status_code == 401 and response.json()["error"]["code"] == "unauthorized"


def test_slow_compare_times_out_and_does_not_block_the_emergency_stop(folders: dict) -> None:
    """견주는 자식이 오래 걸려도 긴급 정지와 계좌 경로는 바로 답하고, 30초(시험은 짧게)가 넘으면 자식을 끝내고 504
    `fill_compare_timeout`이다. 답 없이 끝난 자식은 500 `fill_compare_failed`다.

    @doc: knowledge/semantic/design/EngineApi.md#229-체결-견줌-오류
    """
    settings = ApiSettings(trading_dir=folders["account"], data_dir=folders["data"], risk_settings=folders["risk"])
    slow = FillCompareRoutes(settings, lambda: NOW, timeout=20,
                             worker=(sys.executable, "-c", "import time; time.sleep(3)"))
    app = create_app(settings, token=TOKEN, clock=lambda: NOW, fill_compare=slow)
    headers = {"authorization": f"Bearer {TOKEN}"}

    async def scenario() -> tuple[float, int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE, headers=headers) as client:
            reading = asyncio.create_task(client.get("/v1/fill-compare/month"))
            await asyncio.sleep(0.5)
            started = time.monotonic()
            stop = await client.post("/v1/safety/stop", json={"reason": "test"})
            account = await client.get("/v1/account")
            took = time.monotonic() - started
            await reading
            return took, stop.status_code, account.status_code

    took, stop, account = asyncio.run(scenario())
    assert stop == 200 and account == 200 and took < 1.5
    late = FillCompareRoutes(settings, lambda: NOW, timeout=0.5,
                             worker=(sys.executable, "-c", "import time; time.sleep(30)"))
    response = _client(folders, routes=late).get("/v1/fill-compare/day")
    assert response.status_code == 504 and response.json()["error"]["code"] == "fill_compare_timeout"
    failing = FillCompareRoutes(settings, lambda: NOW, worker=(sys.executable, "-c", "import sys; sys.exit(3)"))
    response = _client(folders, routes=failing).get("/v1/fill-compare/day")
    assert response.status_code == 500 and response.json()["error"]["code"] == "fill_compare_failed"
