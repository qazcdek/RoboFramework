"""어느 순간에 알 수 있던 ETF 구성과 분류표로 테마별 종목을 계산한다.

@doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import combinations

from roboframework.market import Market, require_aware
from roboframework.storage.etf_components import EtfComponentStore, EtfSnapshot, EtfStatus
from roboframework.storage.theme_taxonomy import ThemeRegion, ThemeSource, ThemeTaxonomy

# 공급원이 비중을 소수 넷째 자리까지 주므로 한 종목의 반올림 오차는 이만큼이다.
_ROUNDING = Decimal("0.00005")


@dataclass(frozen=True, slots=True, kw_only=True)
class ThemeMember:
    """테마에 든 종목 하나. 비중을 쓸 수 있는 ETF가 없으면 average_weight가 None이다.

    @doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
    """

    name: str
    holder_ratio: Decimal
    average_weight: Decimal | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ThemeMembership:
    """테마 하나의 종목과, 그것을 계산한 ETF의 수.

    @doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
    """

    etf_count: int
    weighted_etf_count: int
    oldest_received_at: datetime | None
    members: Mapping[str, ThemeMember]


@dataclass(frozen=True, slots=True, kw_only=True)
class ThemeSnapshot:
    """어느 순간의 테마별 종목. is_hindsight면 그때는 없던 분류표를 썼다.

    @doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
    """

    moment: datetime
    taxonomy_day: date
    is_hindsight: bool
    themes: Mapping[str, ThemeMembership]

    def overlap(self, first: str, second: str) -> Decimal | None:
        """두 테마의 평균 비중이 닮은 정도(0~1). 한쪽이라도 비중을 모르면 None이다."""
        left, right = (_weights(self.themes[name]) for name in (first, second))
        if not left or not right:
            return None
        shared = sum((left[name] * right[name] for name in left.keys() & right), Decimal(0))
        size = (_square_sum(left) * _square_sum(right)).sqrt()
        return min(shared / size, Decimal(1))

    def overlaps(self, theme_ids: Sequence[str]) -> dict[tuple[str, str], Decimal]:
        """준 테마끼리 겹치는 정도를 큰 것부터 돌려준다. 모르는 쌍은 넣지 않는다."""
        found = {pair: self.overlap(*pair) for pair in combinations(theme_ids, 2)}
        known = {pair: value for pair, value in found.items() if value is not None}
        return dict(sorted(known.items(), key=lambda item: (-item[1], item[0])))


def has_usable_weights(snapshot: EtfSnapshot, region: ThemeRegion) -> bool:
    """받은 비중이 ETF 전체에서의 비중이면 참. 국내 종목끼리 다시 맞춘 값이면 거짓이다.

    @doc: knowledge/semantic/design/Data.md#126-비중을-쓸-수-있는-etf
    """
    if snapshot.status is not EtfStatus.RECEIVED:
        return False
    listed = len(snapshot.holdings)
    # 하나가 모자란 것은 현금이다.
    if snapshot.component_count - listed <= 1:
        return True
    total = sum((item.weight for item in snapshot.holdings), Decimal(0))
    return total < 1 - _ROUNDING * listed and region is ThemeRegion.DOMESTIC


def theme_snapshot(
    store: EtfComponentStore,
    taxonomy: ThemeTaxonomy,
    moment: datetime,
    *,
    market: Market = Market.KR,
    taxonomy_day: date | None = None,
    max_age_days: int = 14,
) -> ThemeSnapshot:
    """moment까지 받은 구성과 그날 유효한 분류로 테마별 종목을 계산한다.

    @doc: knowledge/semantic/design/Data.md#127-종목이-테마에-드는-정도
    """
    require_aware(moment, "moment")
    if max_age_days < 0:
        raise ValueError(f"max_age_days must not be negative, got {max_age_days}")
    today = moment.astimezone(market.timezone).date()
    day = today if taxonomy_day is None else taxonomy_day
    themes = taxonomy.themes_on(day)
    links = taxonomy.links_on(day, ThemeSource.KRX_ETF)
    latest, etfs = _latest(store, market, moment, links, max_age_days)
    usable: dict[str, bool] = {}
    groups: dict[str, list[str]] = {theme_id: [] for theme_id in themes}
    for symbol, snapshot in latest.items():
        if snapshot.status is not EtfStatus.RECEIVED:
            continue
        link = links[symbol]
        usable[symbol] = has_usable_weights(snapshot, link.region)
        groups[link.theme_id].append(symbol)
        parent = themes[link.theme_id].parent_id
        if parent is not None:
            groups[parent].append(symbol)
    return ThemeSnapshot(
        moment=moment,
        taxonomy_day=day,
        is_hindsight=day > today,
        themes={
            theme_id: _membership([(latest[item], usable[item]) for item in group], etfs)
            for theme_id, group in groups.items()
        },
    )


def _latest(
    store: EtfComponentStore,
    market: Market,
    moment: datetime,
    wanted: Mapping[str, object],
    max_age_days: int,
) -> tuple[dict[str, EtfSnapshot], set[str]]:
    """ETF마다 moment까지 받은 가장 최근 구성과, 그동안 상장되어 있던 ETF의 코드."""
    latest: dict[str, EtfSnapshot] = {}
    etfs: set[str] = set()
    today = moment.astimezone(market.timezone).date()
    for age in range(max_age_days + 1):
        if len(latest) == len(wanted):
            break
        day = today - timedelta(days=age)
        etfs.update(store.read_etfs(market, day) or ())
        for symbol, snapshot in store.read_day(market, day).items():
            if (
                symbol in wanted
                and symbol not in latest
                and snapshot.status is not EtfStatus.FAILED
                and snapshot.received_at <= moment
            ):
                latest[symbol] = snapshot
    return latest, etfs


def _membership(snapshots: Sequence[tuple[EtfSnapshot, bool]], etfs: set[str]) -> ThemeMembership:
    names: dict[str, str] = {}
    holders: dict[str, int] = defaultdict(int)
    weights: dict[str, Decimal] = defaultdict(Decimal)
    weighted = sum(is_usable for _, is_usable in snapshots)
    for snapshot, is_usable in snapshots:
        for item in snapshot.holdings:
            # 다른 ETF를 담은 것은 테마에 든 회사가 아니다.
            if item.symbol in etfs:
                continue
            names[item.symbol] = item.name
            holders[item.symbol] += 1
            if is_usable:
                weights[item.symbol] += item.weight
    members = {
        symbol: ThemeMember(
            name=names[symbol],
            holder_ratio=Decimal(count) / len(snapshots),
            average_weight=weights[symbol] / weighted if weighted else None,
        )
        for symbol, count in holders.items()
    }
    ordered = sorted(
        members.items(),
        key=lambda item: (-item[1].holder_ratio, -(item[1].average_weight or 0), item[0]),
    )
    return ThemeMembership(
        etf_count=len(snapshots),
        weighted_etf_count=weighted,
        oldest_received_at=min((item.received_at for item, _ in snapshots), default=None),
        members=dict(ordered),
    )


def _weights(theme: ThemeMembership) -> dict[str, Decimal]:
    return {
        name: item.average_weight for name, item in theme.members.items() if item.average_weight
    }


def _square_sum(weights: Mapping[str, Decimal]) -> Decimal:
    return sum((value * value for value in weights.values()), Decimal(0))
