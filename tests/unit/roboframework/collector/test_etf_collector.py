"""ETF 구성 수집기 테스트. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#123-수집
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector import CollectionStopped, EtfCollection, EtfComponentCollector
from roboframework.market import AssetClass, Instrument, InstrumentInfo, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import EtfComponent, EtfComponents
from roboframework.storage import EtfComponentStore, EtfStatus, StopLog, StopRecord

KR = Market.KR
NOW = datetime(2026, 12, 17, 20, 40, tzinfo=KR.timezone)
TODAY = NOW.date()
ETFS = ("E1", "E2", "E3", "E4", "E5")


def components(listed: int, weight: str = "0.1") -> EtfComponents:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    items = tuple(
        EtfComponent(symbol=f"S{number}", name="이름", weight=Decimal(weight))
        for number in range(listed)
    )
    return EtfComponents(component_count=31, components=items)


class Setup:
    """가짜 공급원과 시계, 그 위의 수집기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.now = NOW
        self.symbols = list(ETFS)
        self.asked: list[str] = []
        self.list_calls = 0
        self.answers: dict[str, EtfComponents | Exception] = {}
        self.before_answer: Callable[[str], None] = lambda symbol: None
        self.notified: list[StopRecord] = []
        self.store = EtfComponentStore(root)

    def list_instruments(self, market: Market) -> tuple[InstrumentInfo, ...]:
        """ETF와 주식이 섞인 목록."""
        self.list_calls += 1
        kinds = [(name, AssetClass.ETF) for name in self.symbols] + [("S1", AssetClass.STOCK)]
        return tuple(
            InstrumentInfo(
                instrument=Instrument(symbol=name, market=market, asset_class=kind), name=name
            )
            for name, kind in kinds
        )

    def get_etf_components(self, instrument: Instrument) -> EtfComponents:
        """정해 둔 대답이 없으면 종목 넷을 준다."""
        self.asked.append(instrument.symbol)
        self.before_answer(instrument.symbol)
        answer = self.answers.get(instrument.symbol, components(4))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def collect(self, flush_every: int = 2) -> EtfCollection:
        return EtfComponentCollector(
            source=self,
            data_dir=self.root,
            clock=lambda: self.now,
            sleep=lambda seconds: None,
            on_stop=self.notified.append,
            flush_every=flush_every,
        ).collect()

    def stop(self) -> StopRecord:
        with pytest.raises(CollectionStopped) as caught:
            self.collect()
        return caught.value.record

    def statuses(self) -> dict[str, EtfStatus]:
        return {name: item.status for name, item in self.store.read_day(KR, TODAY).items()}


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Setup(tmp_path)


def failure(kind: FailureKind) -> MarketDataError:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return MarketDataError("failed", kind=kind)


def test_every_listed_etf_is_received_once_a_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers["E2"] = components(0)
    result = setup.collect()
    assert result == EtfCollection(day=TODAY, received=("E1", "E3", "E4", "E5"), withheld=("E2",))
    assert setup.asked == list(ETFS)
    assert setup.collect() == EtfCollection(day=TODAY)
    assert setup.asked == list(ETFS)
    assert setup.list_calls == 1


def test_the_next_day_asks_again_with_a_new_list(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.collect()
    setup.now += timedelta(days=1)
    setup.symbols.append("E6")
    assert setup.collect().received == (*ETFS, "E6")


@pytest.mark.parametrize(
    "answer", [failure(FailureKind.MALFORMED), components(1, "0.1234567"), ValueError("odd")]
)
def test_one_strange_answer_does_not_block_the_rest(
    setup: Setup, answer: EtfComponents | Exception
) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers["E2"] = answer
    result = setup.collect()
    assert (result.failed, result.remaining) == (("E2",), ("E2",))
    assert result.received == ("E1", "E3", "E4", "E5")
    assert setup.notified == []


def test_a_changed_format_stops_after_three(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers = dict.fromkeys(ETFS, failure(FailureKind.MALFORMED))
    assert setup.stop().code == "MALFORMED"
    assert setup.asked == ["E1", "E2", "E3"]
    assert setup.statuses() == dict.fromkeys(["E1", "E2", "E3"], EtfStatus.FAILED)


def test_one_etf_with_server_errors_is_told_after_the_rest(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers["E2"] = failure(FailureKind.TRANSIENT)
    assert setup.stop().symbol == "E2"
    assert setup.store.pending(KR, TODAY) == ("E2",)
    assert len(setup.notified) == 1
    setup.answers.clear()
    assert setup.collect().received == ("E2",)
    assert not StopLog(setup.root).read(KR, "etf_component").is_open


def test_a_second_stop_ends_the_run_and_the_rest_come_first_next_time(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers = {name: failure(FailureKind.TRANSIENT) for name in ("E1", "E3")}
    assert setup.stop().symbol == "E3"
    assert setup.statuses() == {
        "E1": EtfStatus.FAILED,
        "E2": EtfStatus.RECEIVED,
        "E3": EtfStatus.FAILED,
    }
    setup.asked.clear()
    setup.answers.clear()
    assert setup.collect().remaining == ()
    assert setup.asked == ["E4", "E5", "E1", "E3"]


def test_an_auth_failure_stops_at_once_and_keeps_what_came(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.answers["E4"] = failure(FailureKind.AUTH)
    assert setup.stop().kind == FailureKind.AUTH
    assert setup.asked == ["E1", "E2", "E3", "E4"]
    # 무엇을 물어도 나는 실패는 그 ETF의 실패로 적지 않는다.
    assert setup.statuses() == dict.fromkeys(["E1", "E2", "E3"], EtfStatus.RECEIVED)


def test_what_arrives_after_midnight_is_left_for_the_new_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""

    def pass_midnight(symbol: str) -> None:
        if symbol == "E3":
            setup.now = NOW + timedelta(hours=4)

    setup.before_answer = pass_midnight
    result = setup.collect()
    assert (result.received, result.remaining) == (("E1", "E2"), ("E3", "E4", "E5"))
    assert setup.asked == ["E1", "E2", "E3"]
    assert setup.collect().received == ETFS


def test_a_broken_stop_record_does_not_block_the_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    path = setup.root / "marketdata/collection_stop/KR/etf_component.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")
    assert setup.stop().kind == FailureKind.STORAGE
    assert setup.store.pending(KR, TODAY) == ()
    assert setup.collect() == EtfCollection(day=TODAY)
    assert not StopLog(setup.root).read(KR, "etf_component").is_open


@pytest.mark.parametrize("has_failing_etf", [False, True])
def test_a_broken_failure_record_blocks_neither_this_run_nor_the_next(
    setup: Setup, has_failing_etf: bool
) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    path = setup.root / "marketdata/collection_failure/KR/etf_component.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")
    if has_failing_etf:
        setup.answers["E2"] = failure(FailureKind.INSTRUMENT)
    assert setup.stop().kind == FailureKind.STORAGE
    assert setup.asked == list(ETFS)
    assert setup.store.pending(KR, TODAY) == (("E2",) if has_failing_etf else ())
    assert len(setup.notified) == 1
    setup.now += timedelta(days=1)
    setup.answers.clear()
    setup.asked.clear()
    assert setup.collect().remaining == ()
    # 새로 적은 실패는 다음 날의 차례에 쓰인다.
    assert setup.asked == (["E1", "E3", "E4", "E5", "E2"] if has_failing_etf else list(ETFS))
    assert not StopLog(setup.root).read(KR, "etf_component").is_open


def test_a_failure_record_that_cannot_be_cleared_does_not_block(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    # 파일 자리에 폴더가 있으면 읽지도 바꾸지도 못한다.
    (setup.root / "marketdata/collection_failure/KR/etf_component.json").mkdir(parents=True)
    setup.answers["E2"] = failure(FailureKind.INSTRUMENT)
    assert setup.stop().kind == FailureKind.STORAGE
    assert setup.asked == list(ETFS)
    assert setup.store.pending(KR, TODAY) == ("E2",)


def test_shrunken_lists_are_warned(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.collect()
    setup.now += timedelta(days=3)
    setup.answers = {"E1": components(0), "E2": components(1), "E3": components(2)}
    with caplog.at_level(logging.WARNING):
        setup.collect()
    assert "shrank on 2026-12-20: E1, E2" in caplog.text


def test_a_broken_earlier_day_does_not_block_the_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.collect()
    (setup.root / "marketdata/etf_component_log/KR/2026/2026-12-17.json").write_text("{")
    setup.now += timedelta(days=1)
    assert setup.collect().received == ETFS


def test_an_empty_list_of_etfs_is_not_a_finished_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#123-수집"""
    setup.symbols.clear()
    assert setup.stop().kind == FailureKind.MALFORMED
    assert setup.store.read_etfs(KR, TODAY) is None
