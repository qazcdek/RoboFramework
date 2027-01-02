"""부품 검사에 쓰는, 씨앗으로 만드는 가짜 시세. 실제 자료를 읽지 않는다.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
"""

import math
import random
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from roboframework.features.formula_text import EXTERNAL_INPUTS
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS

# 시가, 고가, 저가, 종가
type Bar = tuple[int, int, int, int]

_LATER_STOCKS = 3
# 지수와 빠진 날이 없는 종목의 바깥 입력은 첫 며칠에만 빈다. 창 전체가 차야 값을 내는 부품도 값이 나오게 한다.
_EARLY_DAYS = 7


@dataclass(frozen=True, slots=True)
class FakeMarket:
    """가짜 종목들의 가격, 거래량, 주식 수 배율, 바깥 입력. 자리가 종목과 날이고, 날짜와 종목 코드는 없다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    seed: int
    # 종목마다, 날마다. None이면 거래가 없던 날이거나 아직 상장하지 않은 날이다.
    prices: tuple[tuple[Bar | None, ...], ...]
    volumes: tuple[tuple[int | None, ...], ...]
    factors: tuple[tuple[Fraction, ...], ...]
    # 지수의 종가. 빈 날이 있다.
    index: tuple[float | None, ...]
    # 종목마다 시세 밖의 입력(Features.md 11.1, 12.8). 수량은 그날의 주식 수로 적은 값이다.
    external: tuple[Mapping[str, tuple[Decimal | None, ...]], ...]

    @property
    def days(self) -> int:
        """날의 수.

        @doc: knowledge/semantic/design/Features.md#84-자동-검사
        """
        return len(self.index)

    def cut(self, first: int, stop: int) -> "FakeMarket":
        """first번째 날부터 stop 앞날까지만 남긴 시장.

        @doc: knowledge/semantic/design/Features.md#84-자동-검사
        """
        if not 0 <= first < stop <= self.days:
            raise ValueError(f"days must be within 0 and {self.days}, got {first} to {stop}")
        return replace(
            self,
            prices=tuple(row[first:stop] for row in self.prices),
            volumes=tuple(row[first:stop] for row in self.volumes),
            factors=tuple(row[first:stop] for row in self.factors),
            index=self.index[first:stop],
            external=tuple(
                {name: values[first:stop] for name, values in columns.items()}
                for columns in self.external
            ),
        )

    def split_at(self, position: int) -> "FakeMarket":
        """모든 종목이 그날 2:1로 분할한 시장. 가격이 짝수라 반으로 나눠도 값이 정확하다.

        @doc: knowledge/semantic/design/Features.md#84-자동-검사
        """
        self._require_day(position)
        return replace(
            self,
            prices=tuple(
                tuple(
                    bar if bar is None or i < position else _halve(bar)
                    for i, bar in enumerate(row)
                )
                for row in self.prices
            ),
            volumes=tuple(
                tuple(v if v is None or i < position else v * 2 for i, v in enumerate(row))
                for row in self.volumes
            ),
            factors=tuple(
                tuple(Fraction(2) if i == position else f for i, f in enumerate(row))
                for row in self.factors
            ),
            # 수량은 그날의 주식 수로 오므로 분할한 날부터 두 배다. 잔고율과 재무는 그대로다.
            external=tuple(
                {
                    name: tuple(
                        v if v is None or i < position or not EXTERNAL_INPUTS.get(name, 0) else v * 2
                        for i, v in enumerate(values)
                    )
                    for name, values in columns.items()
                }
                for columns in self.external
            ),
        )

    def list_later(self, position: int) -> "FakeMarket":
        """그날 뒤에 상장하는 새 종목 셋을 맨 앞에 더한 시장.

        @doc: knowledge/semantic/design/Features.md#84-자동-검사
        """
        self._require_day(position)
        if position + 1 >= self.days:
            raise ValueError("a stock cannot be listed after the last day")
        added = []
        for number in range(_LATER_STOCKS):
            name = f"later {position} {number}"
            listed = random.Random(f"{self.seed}/{name}/listed").randrange(position + 1, self.days)
            added.append(_make_stock(_Draws(self.seed), name, self.days, listed, has_halts=False))
        return replace(
            self,
            prices=tuple(stock.prices for stock in added) + self.prices,
            volumes=tuple(stock.volumes for stock in added) + self.volumes,
            factors=((Fraction(1),) * self.days,) * _LATER_STOCKS + self.factors,
            external=tuple(stock.external for stock in added) + self.external,
        )

    def backwards(self) -> "FakeMarket":
        """종목의 차례만 거꾸로인 시장.

        @doc: knowledge/semantic/design/Features.md#84-자동-검사
        """
        return replace(
            self,
            prices=self.prices[::-1],
            volumes=self.volumes[::-1],
            factors=self.factors[::-1],
            external=self.external[::-1],
        )

    def _require_day(self, position: int) -> None:
        if not 0 <= position < self.days:
            raise ValueError(f"position must be within 0 and {self.days - 1}, got {position}")


def make_fake_market(
    seed: int,
    days: int,
    *,
    stocks: int = 12,
    redraw_after: int | None = None,
    redraw_seed: int | None = None,
) -> FakeMarket:
    """씨앗이 같으면 어느 프로세스에서나 같은 가짜 시장.

    redraw_after를 주면 그날까지는 그대로이고 그 뒤만 redraw_seed로 새로 뽑는다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """
    for name, value in (("days", days), ("stocks", stocks)):
        if value < 1:
            raise ValueError(f"{name} must be at least 1, got {value}")
    if (redraw_after is None) != (redraw_seed is None):
        raise ValueError("redraw_after and redraw_seed must be given together")
    if redraw_after is not None and not 0 <= redraw_after < days:
        raise ValueError(f"redraw_after must be within 0 and {days - 1}, got {redraw_after}")
    draws = _Draws(seed, redraw_after, redraw_seed)
    # 거래가 멈추는 종목은 셋에 하나, 도중에 상장하는 종목은 여섯에 하나다. 자리는 씨앗이 정한다.
    order = random.Random(f"{seed}/order").sample(range(stocks), stocks)
    halting = set(order[: stocks // 3])
    newcomers = set(order[stocks // 3 : stocks // 3 + stocks // 6])
    made = []
    for number in range(stocks):
        name = f"stock {number}"
        listed = draws.listing_day(name, days) if number in newcomers and days > 1 else 0
        made.append(_make_stock(draws, name, days, listed, has_halts=number in halting))
    level, index = 2_500.0, []
    for day, rng in enumerate(draws.daily("index", days)):
        level *= 1 + rng.gauss(0, 0.01)
        index.append(None if _is_missing(rng, day, has_gaps=False) else round(level, 2))
    return FakeMarket(
        seed=seed,
        prices=tuple(stock.prices for stock in made),
        volumes=tuple(stock.volumes for stock in made),
        factors=((Fraction(1),) * days,) * stocks,
        index=tuple(index),
        external=tuple(stock.external for stock in made),
    )


@dataclass(frozen=True, slots=True)
class _Draws:
    """이름마다 따로 된 난수. 정한 날 뒤는 다른 씨앗을 쓴다."""

    seed: int
    redraw_after: int | None = None
    redraw_seed: int | None = None

    def daily(self, name: str, days: int) -> Iterator[random.Random]:
        """날마다 쓸 난수 생성기."""
        # 글로 된 씨앗은 파이썬의 해시 씨앗과 상관없이 같은 난수를 낸다.
        rng = random.Random(f"{self.seed}/{name}")
        for day in range(days):
            if self.redraw_after is not None and day == self.redraw_after + 1:
                rng = random.Random(f"{self.redraw_seed}/{name}")
            yield rng

    def listing_day(self, name: str, days: int) -> int:
        """도중에 상장하는 날. 다시 뽑는 날까지 상장하지 않은 종목은 그 뒤에서 다시 뽑는다."""
        listed = random.Random(f"{self.seed}/{name}/listed").randrange(1, days)
        if self.redraw_after is None or listed <= self.redraw_after:
            return listed
        rng = random.Random(f"{self.redraw_seed}/{name}/listed")
        return rng.randrange(self.redraw_after + 1, days)


@dataclass(frozen=True, slots=True)
class _Stock:
    prices: tuple[Bar | None, ...]
    volumes: tuple[int | None, ...]
    external: dict[str, tuple[Decimal | None, ...]]


def _make_stock(draws: _Draws, name: str, days: int, listed: int, *, has_halts: bool) -> _Stock:
    traits = random.Random(f"{draws.seed}/{name}/traits")
    price = _to_price(math.exp(traits.uniform(math.log(3_000), math.log(300_000))))
    spread = traits.uniform(0.012, 0.035)
    usual_volume = math.exp(traits.uniform(math.log(1e9), math.log(1e11))) / price
    prices: list[Bar | None] = []
    volumes: list[int | None] = []
    is_halted = False
    for day, rng in enumerate(draws.daily(name, days)):
        if day < listed:
            prices.append(None)
            volumes.append(None)
            continue
        # 거래가 멈추면 며칠 이어지기도 한다. 멈춘 동안 가격은 움직이지 않는다.
        is_halted = has_halts and day > listed and rng.random() < (0.5 if is_halted else 0.03)
        if is_halted:
            prices.append(None)
            volumes.append(None)
            continue
        opened = price * (1 + _move(rng, spread / 2))
        closed = price * (1 + _move(rng, spread))
        high = max(opened, closed) * (1 + abs(_move(rng, spread / 2)))
        low = min(opened, closed) * (1 - abs(_move(rng, spread / 2)))
        price = _to_price(closed)
        prices.append((_to_price(opened), _to_price(high), _to_price(low), price))
        volumes.append(max(1, round(usual_volume * math.exp(rng.gauss(0, 0.5)))))
    external = {}
    for column in (*EXTERNAL_INPUTS, *sorted(FUNDAMENTAL_INPUTS)):
        rngs = draws.daily(f"{name}/{column}", days)
        external[column] = tuple(
            None
            if day < listed or _is_missing(rng, day, has_gaps=has_halts)
            else _draw_external(column, rng)
            for day, rng in enumerate(rngs)
        )
    return _Stock(tuple(prices), tuple(volumes), external)


def _is_missing(rng: random.Random, day: int, *, has_gaps: bool) -> bool:
    chance = 0.03 if has_gaps else 0.3 if day < _EARLY_DAYS else 0.0
    return rng.random() < chance


def _move(rng: random.Random, spread: float) -> float:
    # 하루의 가격 제한폭 안에 둔다.
    return max(-0.29, min(0.29, rng.gauss(0, spread)))


def _to_price(value: float) -> int:
    # 호가 단위처럼 10원과 100원으로 맞춘다. 늘 짝수라 2:1 분할 뒤의 가격도 정수다.
    unit = 10 if value < 100_000 else 100
    return max(unit, unit * round(value / unit))


def _halve(bar: Bar) -> Bar:
    opened, high, low, closed = bar
    return opened // 2, high // 2, low // 2, closed // 2


def _draw_external(name: str, rng: random.Random) -> Decimal:
    """시세 밖의 값 하나. 0과 음수가 섞인다."""
    draw = rng.random()
    if name in FUNDAMENTAL_INPUTS:
        # 분기 재무의 분자와 분모. 금액이라 분할과 상관없다.
        if draw < 0.02:
            return Decimal(rng.randrange(-1_000, 1))
        if name.endswith("denominator") or name.startswith("fundamental_g1"):
            return Decimal(rng.randrange(1, 10**9))
        return Decimal(rng.randrange(-(10**8), 10**8))
    if draw < 0.03:
        return Decimal(0)
    if not EXTERNAL_INPUTS[name]:
        return Decimal(rng.randrange(1, 10_000)) / 100_000
    if name.endswith("_net"):
        return Decimal(2 * rng.randrange(-50_000, 50_000))
    return Decimal(2 * rng.randrange(1_000, 500_000))
