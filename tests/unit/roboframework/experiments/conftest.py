"""실험 실행기 테스트가 함께 쓰는 시세 폴더와 실험.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import pickle
import random
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings
from roboframework.experiments import runner, targets
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import Experiment
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)

KR = Market.KR
DAYS = [date(2024, 1, 2) + timedelta(days=offset) for offset in range(280)]


@pytest.fixture(autouse=True)
def agents_are_off(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """모델 에이전트가 꺼진 빈 폴더를 준다. 확인 명령의 시험이 도는 시각에 기대지 않게 한다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """
    monkeypatch.setenv("ROBOFRAMEWORK_AGENTS_DIR", str(tmp_path_factory.getbasetemp()))


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """열 종목의 280일 시세를 담은 저장소 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("marketdata")
    generator = random.Random(1)
    items = [
        Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        for number in range(10)
    ]
    bars: dict[Instrument, list[Bar]] = {item: [] for item in items}
    for item in items:
        price = 100_000
        for day in DAYS:
            price = round(price * (1 + generator.gauss(0, 0.02)))
            close = Decimal(price)
            bars[item].append(
                Bar(
                    instrument=item,
                    interval=BarInterval.DAY,
                    start=datetime.combine(day, time(0), tzinfo=KR.timezone),
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=Decimal(1000),
                )
            )
    raw = RawDailyBarStore(folder)
    for offset, day in enumerate(DAYS):
        raw.replace_day(
            KR,
            day,
            [bars[item][offset] for item in items],
            [],
            listed_shares=dict.fromkeys(items, 1000),
        )
    AdjustedDailyBarStore(folder).replace(
        KR,
        {
            item: [AdjustedDay(day=day, bar=bar) for day, bar in zip(DAYS, series, strict=True)]
            for item, series in bars.items()
        },
    )
    index = IndexCloseStore(folder)
    index.update(KR, "KOSPI", {day: Decimal(2600) for day in DAYS})
    index.update(KR, "CD91", {day: Decimal("3.5") for day in DAYS})
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in items})
    return folder


@pytest.fixture(scope="session")
def plain_experiment(experiment: Callable[..., Experiment]) -> Experiment:
    """아무 값도 바꾸지 않은 작은 실험. 모듈마다 한 번 만드는 준비가 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return experiment()


@pytest.fixture(scope="session")
def experiment() -> Callable[..., Experiment]:
    """5일을 예측하는 작은 실험을 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def make(**overrides: object) -> Experiment:
        arguments = {
            "training_days": 30,
            "validation_days": 30,
            "universe": PartChoice("top_trading_value", {"days": 5, "size": 20}),
            "features": (
                PartChoice("momentum", {"days": 9, "skip_days": 1}),
                PartChoice("trading_value", {"days": 5}),
            ),
            "target": PartChoice("forward_return", {"horizon_days": 5}),
            "architecture": PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        }
        return Experiment(**(arguments | overrides))

    return make


@pytest.fixture(scope="session")
def research() -> ResearchSettings:
    """비용이 없고 세 종목을 사는 작은 연구 설정. 모듈마다 한 번 만드는 준비가 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    zero = Decimal(0)
    return ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000),
        gap_days=35,
        comparison_days=40,
        holding_count=3,
        tranche_count=2,
        calibrated_architectures=(),
    )


@pytest.fixture
def settings(research: ResearchSettings) -> ResearchSettings:
    """research와 같다(바꿀 수 없는 값이다).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return research


class _Box:
    """새 프로세스의 통로 대신, 보낸 것을 직렬화해 담는다."""

    def __init__(self) -> None:
        self.sent = b""

    def send(self, outcome: object) -> None:
        self.sent = pickle.dumps(outcome)


def _run_here(work: Callable[[], object]) -> object:
    """실행기와 목표의 새 프로세스가 하는 일을 이 프로세스에서 한다. 일과 결과는 새 프로세스처럼 직렬화해 오간다."""
    box = _Box()
    runner._work(box, pickle.loads(pickle.dumps(work)))  # type: ignore[arg-type]
    return pickle.loads(box.sent)


@pytest.fixture(scope="session")
def stay_here() -> Callable[[pytest.MonkeyPatch], None]:
    """in_process가 하는 바꿔 넣기. 모듈마다 한 번 만드는 준비가 자기 MonkeyPatch로 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def patch(monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner.ExperimentRunner, "_run_process", lambda self, work: _run_here(work))
        monkeypatch.setattr(targets, "_run_process", _run_here)

    return patch


@pytest.fixture
def in_process(monkeypatch: pytest.MonkeyPatch, stay_here: Callable[[pytest.MonkeyPatch], None]) -> None:
    """새 프로세스를 띄우고 라이브러리를 다시 가져오는 시간을 줄인다. 프로세스 자체를 보는 시험과 XGBoost로 배우는
    시험에는 쓰지 않는다(XGBoost가 계산한 프로세스에 PyTorch를 가져오면 죽는다).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    stay_here(monkeypatch)


def mean_of(t: float) -> dict:
    """t값 하나로 만든 날마다의 평균 값.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return {"mean": 0.01, "t": t, "day_count": 100, "effective_count": 50.0}


def _screening_result(adjusted: dict, overlaps: dict | None = None) -> dict:
    """손으로 만든 검사 결과. adjusted는 열 이름마다 (기본 지표를 뺀 t값, 앞뒤 두 쪽)이다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    base = ["return_126d_skip_21d", "return_21d", "trading_value_60d", "volatility_60d"]
    candidates = [
        {
            "name": name, "is_base": False, "pair": None, "power": mean_of(t + 1),
            "null_scale": 1.0, "persistence": 0.1, "adjusted_power": mean_of(t),
            "adjusted_halves": list(halves), "in_parents": False,
        }
        for name, (t, halves) in adjusted.items()
    ] + [
        {
            "name": name, "is_base": True, "pair": None, "power": mean_of(5.0), "null_scale": 1.0,
            "persistence": 0.1, "adjusted_power": None, "adjusted_halves": None, "in_parents": False,
        }
        for name in base
    ]
    comparisons = [
        {"first": first, "second": second, "value_correlation": value, "power_correlation": None,
         "twisted": None, "overlaps": abs(value) >= 0.7, "is_same": abs(value) >= 0.99}
        for (first, second), value in (overlaps or {}).items()
    ]
    return {
        "period": {}, "first_day": "2024-03-01", "last_day": "2024-09-01", "day_count": 100,
        "answer_days": 5, "candidates": candidates, "comparisons": comparisons,
    }


@pytest.fixture
def screening_result() -> object:
    """손으로 만든 검사 결과를 만드는 함수(열 이름마다 기본 지표를 뺀 t값과 앞뒤 두 쪽, 겹침).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return _screening_result
