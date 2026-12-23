"""테마별 종목 계산 테스트.

@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import (
    EtfComponentStore,
    EtfHolding,
    EtfSnapshot,
    Theme,
    ThemeLink,
    ThemeRegion,
    ThemeSnapshot,
    ThemeSource,
    ThemeTaxonomy,
    has_usable_weights,
    theme_snapshot,
)

KR = Market.KR
DOMESTIC, OVERSEAS, UNKNOWN = ThemeRegion.DOMESTIC, ThemeRegion.OVERSEAS, ThemeRegion.UNKNOWN
NOW = datetime(2026, 12, 21, 20, 40, tzinfo=KR.timezone)
START = date(2026, 12, 18)
PARENTS = {"tech": None, "chip": "tech", "soft": "tech"}
LINKS = {
    "A": ("chip", DOMESTIC),
    "B": ("chip", DOMESTIC),
    "C": ("soft", DOMESTIC),
    "D": ("soft", OVERSEAS),
}


def snapshot(
    weights: dict[str, str], count: int | None = None, moment: datetime = NOW
) -> EtfSnapshot:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return EtfSnapshot(
        received_at=moment,
        component_count=len(weights) if count is None else count,
        holdings=tuple(
            EtfHolding(symbol=symbol, name=symbol, weight=Decimal(weight))
            for symbol, weight in weights.items()
        ),
    )


class World:
    """작은 분류표와 빈 저장소.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.store = EtfComponentStore(root)
        self.taxonomy = ThemeTaxonomy(
            themes=[
                Theme(
                    theme_id=name,
                    parent_id=parent,
                    name_ko=name,
                    name_en=name,
                    definition=name,
                    valid_from=START,
                )
                for name, parent in PARENTS.items()
            ],
            links=[
                ThemeLink(
                    source=ThemeSource.KRX_ETF,
                    source_id=etf,
                    source_name=etf,
                    region=region,
                    theme_id=theme_id,
                    valid_from=START,
                )
                for etf, (theme_id, region) in LINKS.items()
            ],
        )

    def put(self, **snapshots: EtfSnapshot) -> None:
        for etf, item in snapshots.items():
            day = item.received_at.astimezone(KR.timezone).date()
            if self.store.read_etfs(KR, day) is None:
                self.store.start_day(KR, day, dict.fromkeys(LINKS, "이름"))
            self.store.add(KR, day, {etf: item})

    def at(self, moment: datetime = NOW, **options: object) -> ThemeSnapshot:
        return theme_snapshot(self.store, self.taxonomy, moment, **options)


@pytest.fixture
def world(tmp_path: Path) -> World:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return World(tmp_path)


def test_holder_ratio_and_average_weight(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    world.put(A=snapshot({"X": "0.6", "Y": "0.4"}), B=snapshot({"X": "1"}), C=snapshot({"Z": "1"}))
    found = world.at()
    chip = found.themes["chip"]
    assert (chip.etf_count, chip.weighted_etf_count) == (2, 2)
    assert list(chip.members) == ["X", "Y"]
    assert (chip.members["X"].holder_ratio, chip.members["X"].average_weight) == (1, Decimal("0.8"))
    # 담지 않은 ETF의 비중은 0이다.
    assert chip.members["Y"].holder_ratio == Decimal("0.5")
    assert chip.members["Y"].average_weight == Decimal("0.2")
    assert found.themes["tech"].etf_count == 3
    assert found.themes["tech"].members.keys() == {"X", "Y", "Z"}
    assert not found.is_hindsight


@pytest.mark.parametrize(
    ("weights", "count", "region", "expected"),
    [
        # 현금 하나만 빠졌다.
        (["0.6", "0.35"], 3, DOMESTIC, True),
        (["0.6", "0.35"], 3, OVERSEAS, True),
        # 구글밸류체인처럼 국내 종목끼리 다시 맞춘 값이다.
        (["1"], 21, OVERSEAS, False),
        (["1"], 21, DOMESTIC, False),
        (["0.04"] * 20 + ["0.02"] * 10, 201, OVERSEAS, False),
        # KODEX 200처럼 30개에서 잘렸다.
        (["0.04"] * 20 + ["0.002"] * 10, 201, DOMESTIC, True),
        (["0.04"] * 20 + ["0.002"] * 10, 201, OVERSEAS, False),
        (["0.04"] * 20 + ["0.002"] * 10, 201, UNKNOWN, False),
        # 반올림 탓에 1보다 조금 작은 합은 1로 본다.
        (["0.0333"] * 30, 60, DOMESTIC, False),
        ([], 31, DOMESTIC, False),
    ],
)
def test_weights_rescaled_among_domestic_stocks_are_not_used(
    weights: list[str], count: int, region: ThemeRegion, expected: bool
) -> None:
    """@doc: knowledge/semantic/design/Data.md#126-비중을-쓸-수-있는-etf"""
    item = snapshot({f"S{number}": weight for number, weight in enumerate(weights)}, count)
    assert has_usable_weights(item, region) is expected


def test_unusable_weights_still_count_as_holding(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    world.put(D=snapshot({"X": "1"}, count=21))
    soft = world.at().themes["soft"]
    assert (soft.etf_count, soft.weighted_etf_count) == (1, 0)
    assert soft.members["X"].holder_ratio == 1
    assert soft.members["X"].average_weight is None
    world.put(C=snapshot({"Z": "1"}))
    soft = world.at().themes["soft"]
    assert soft.members["X"].average_weight == 0
    assert soft.members["Z"].average_weight == 1


def test_only_what_was_received_by_the_moment_is_used(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    yesterday = NOW - timedelta(days=1)
    world.put(A=snapshot({"X": "1"}, moment=yesterday))
    world.put(A=snapshot({"Y": "1"}))
    before = world.at(NOW - timedelta(seconds=1)).themes["chip"]
    assert before.members.keys() == {"X"}
    assert before.oldest_received_at == yesterday
    assert world.at().themes["chip"].members.keys() == {"Y"}
    assert world.at(yesterday - timedelta(seconds=1)).themes["chip"].etf_count == 0


def test_a_failed_day_falls_back_but_a_withheld_day_does_not(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    yesterday = NOW - timedelta(days=1)
    world.put(A=snapshot({"X": "1"}, moment=yesterday), B=snapshot({"X": "1"}, moment=yesterday))
    world.put(A=EtfSnapshot(received_at=NOW, error="TRANSIENT"), B=snapshot({}, count=31))
    assert world.at().themes["chip"].etf_count == 1
    assert world.at(max_age_days=0).themes["chip"].etf_count == 0


def test_etfs_inside_an_etf_are_not_members(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    world.put(A=snapshot({"B": "0.5", "X": "0.5"}))
    assert world.at().themes["chip"].members.keys() == {"X"}


def test_the_present_taxonomy_is_not_used_for_the_past_by_default(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도"""
    past = datetime(2026, 12, 17, 20, 40, tzinfo=KR.timezone)
    world.put(A=snapshot({"X": "1"}, moment=past))
    assert world.at(past).themes == {}
    looked_back = world.at(past, taxonomy_day=START)
    assert looked_back.is_hindsight
    assert looked_back.themes["chip"].members.keys() == {"X"}


def test_overlap_compares_average_weights(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#128-테마끼리-겹치는-정도"""
    world.put(A=snapshot({"X": "0.6", "Y": "0.4"}), C=snapshot({"X": "0.6", "Z": "0.4"}))
    found = world.at()
    assert found.overlap("chip", "soft") == pytest.approx(Decimal("0.36") / Decimal("0.52"))
    assert found.overlap("chip", "chip") == pytest.approx(Decimal(1))
    pairs = found.overlaps(["chip", "soft", "tech"])
    assert list(pairs.values()) == sorted(pairs.values(), reverse=True)


def test_overlap_is_unknown_without_usable_weights(world: World) -> None:
    """@doc: knowledge/semantic/design/Data.md#128-테마끼리-겹치는-정도"""
    world.put(A=snapshot({"X": "1"}), D=snapshot({"X": "1"}, count=21))
    assert world.at().overlap("chip", "soft") is None
    assert world.at().overlaps(["chip", "soft"]) == {}
