"""격리에서 계산한 열 파일과 그것을 읽는 부품 테스트.

@doc: knowledge/semantic/design/Features.md#133-시험
"""

import hashlib
import json
import os
import pickle
import random
import struct
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    DailySeries,
    FloatSequence,
    PartChoice,
    PartKind,
    StockHistory,
    ToolColumnDay,
    ToolColumnError,
    ToolColumnInfo,
    ToolColumnTooLarge,
    compute_selected_features,
    find_part,
    read_tool_column,
    read_tool_columns,
    required_tool_columns,
    universe_candidates,
    write_tool_column,
)
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import Calendar, align_all
from roboframework.market import AssetClass, Instrument, Market

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(120)]
ASKED = DAYS[90:110]
UNIVERSE = PartChoice("top_trading_value", {"days": 20, "size": 8})
STOCKS = [
    Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
    for number in range(14)
]
_HASH = hashlib.sha256(b"part").hexdigest()
_INFO = ToolColumnInfo(
    tool=_HASH,
    params={"days": 5},
    calculation=hashlib.sha256(b"calculation").hexdigest(),
    universe=UNIVERSE,
    universe_revision=1,
    market=Market.KR,
    window=30,
)


def _bits(value: Any) -> Any:
    if isinstance(value, FloatSequence):
        return value.to_bytes()
    return None if value is None else struct.pack("<d", value)


@pytest.fixture(scope="module")
def series() -> dict[Instrument, DailySeries]:
    """분할, 거래정지, 늦은 상장이 섞인 종목 14개.

    @doc: knowledge/semantic/design/Features.md#133-시험
    """
    rng = random.Random(3)
    made = {}
    for number, stock in enumerate(STOCKS):
        price, bars = 50_000.0, []
        for position in range(len(DAYS)):
            price *= 1 + rng.gauss(0, 0.02)
            # 거래대금이 큰 종목이 늦게 상장해, 긴 창의 통계량이 비는 날이 생긴다.
            missing = (number == 0 and position < 65) or (number == 1 and 80 <= position < 95)
            bars.append(None if missing else Decimal(round(price)))
        made[stock] = DailySeries(
            days=DAYS,
            closes=bars,
            volumes=[
                None if bar is None else Decimal(rng.randrange(1, 9) * 1_000 * (20 - number))
                for bar in bars
            ],
            share_factors=[
                Fraction(2) if number == 3 and position == 100 else Fraction(1)
                for position in range(len(DAYS))
            ],
            opens=bars,
            highs=bars,
            lows=bars,
        )
    return made


def _compute_days(
    series: Mapping[Instrument, DailySeries],
    choice: PartChoice,
    days: Sequence[date] = ASKED,
    limit: int = 14,
) -> Iterator[ToolColumnDay]:
    """호스트의 본래 부품으로 계산한 날들. 격리에 묻는 일을 흉내 낸다."""
    part = find_part(PartKind.FEATURE, choice.name)
    calendar = Calendar(DAYS)
    tracks = {stock: StockTrack(aligned) for stock, aligned in align_all(calendar, series).items()}
    market = MarketTrack(list(tracks.values()), indexes={})
    candidates = universe_candidates(DAYS, series, days, universe=UNIVERSE, limit=limit)
    for day in days:
        yield ToolColumnDay(
            day=day,
            fingerprint=hashlib.sha256(str(day).encode()).hexdigest(),
            values={
                stock: part.compute(
                    StockHistory(
                        tracks[stock], calendar.position(day), part.window(choice.params)
                    ),
                    choice.params,
                )
                for stock in candidates[day]
            },
        )
    market.release()


def _store(
    folder: Path, series: Mapping[Instrument, DailySeries], choice: PartChoice, limit: int = 14
) -> PartChoice:
    """본래 부품의 값을 열 파일로 쓰고, 그것을 읽는 통계량을 준다."""
    part = find_part(PartKind.FEATURE, choice.name)
    choice = choice.normalized(PartKind.FEATURE)
    is_path = hasattr(part, "length")
    info = replace(
        _INFO,
        tool=hashlib.sha256(choice.name.encode()).hexdigest(),
        params=choice.params,
        window=part.window(choice.params),
        length=part.length(choice.params) if is_path else None,
        needs_scaling=part.needs_scaling(choice.params) if is_path else False,
    )
    sha256 = write_tool_column(
        folder, info, _compute_days(series, choice, limit=limit), expected_days=ASKED
    )
    return info.choice(sha256)


def _select(
    series: Mapping[Instrument, DailySeries],
    features: Sequence[PartChoice],
    days: Sequence[date] = ASKED,
    **more: Any,
) -> dict[date, dict[Instrument, dict[str, Any]]]:
    return compute_selected_features(
        DAYS, series, days, universe=UNIVERSE, features=features, horizon_days=5, **more
    )


def _column(choice: PartChoice) -> str:
    return find_part(PartKind.FEATURE, choice.name).column(choice.params)


class TestSameAsTheOriginal:
    """열을 읽은 종목군과 값이 본래 부품의 것과 비트까지 같다.

    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """

    @pytest.mark.parametrize(
        "choice",
        [
            PartChoice("momentum", {"days": 40, "skip_days": 5}),
            PartChoice("volatility", {"days": 20}),
            PartChoice("trading_value", {"days": 20}),
            PartChoice("price_path", {"days": 10}),
            PartChoice("formula", {"text": "ts_rank(rank(returns),5)"}),
            PartChoice("formula_path", {"days": 8, "text": "close/mean(close,5)"}),
        ],
    )
    def test_values_and_universe(
        self, tmp_path: Path, series: dict[Instrument, DailySeries], choice: PartChoice
    ) -> None:
        choice = choice.normalized(PartKind.FEATURE)
        # 다른 통계량이 비어 건너뛰는 종목이 있어도 종목군이 같아야 한다.
        other = PartChoice("momentum", {"days": 30, "skip_days": 0})
        stored = _store(tmp_path, series, choice)
        columns = read_tool_columns(tmp_path, [stored, other])
        assert set(columns) == set(required_tool_columns([stored, other]))
        before = _select(series, [choice, other])
        after = _select(series, [stored, other], tool_columns=columns)
        assert {len(rows) for rows in before.values()} == {8}
        for day in ASKED:
            # 순서까지 같다.
            assert list(after[day]) == list(before[day])
            for stock, row in before[day].items():
                assert _bits(after[day][stock][_column(stored)]) == _bits(row[_column(choice)])

    def test_null_skips_the_stock_but_a_missing_stock_is_refused(
        self, tmp_path: Path, series: dict[Instrument, DailySeries]
    ) -> None:
        choice = PartChoice("momentum", {"days": 40, "skip_days": 5})
        # 늦게 상장한 종목의 값이 비어 아홉 번째 종목이 필요하다.
        full = _store(tmp_path, series, choice)
        values = read_tool_column(tmp_path, str(full.params["sha256"]))
        assert values.value(ASKED[0], STOCKS[0]) is None
        rows = _select(series, [full], tool_columns=read_tool_columns(tmp_path, [full]))
        assert STOCKS[0] not in rows[ASKED[0]]
        assert len(rows[ASKED[0]]) == 8
        short = _store(tmp_path, series, choice, limit=8)
        with pytest.raises(ToolColumnError, match="was not computed for"):
            _select(series, [short], tool_columns=read_tool_columns(tmp_path, [short]))

    def test_refuses_a_missing_day_before_computing(
        self, tmp_path: Path, series: dict[Instrument, DailySeries]
    ) -> None:
        stored = _store(tmp_path, series, PartChoice("volatility", {"days": 20}))
        columns = read_tool_columns(tmp_path, [stored])
        with pytest.raises(ToolColumnError, match="has no day 2024-04-20"):
            _select(series, [stored], DAYS[100:112], tool_columns=columns)

    def test_refuses_without_the_column(
        self, tmp_path: Path, series: dict[Instrument, DailySeries]
    ) -> None:
        stored = _store(tmp_path, series, PartChoice("volatility", {"days": 20}))
        with pytest.raises(ToolColumnError, match="was not given"):
            _select(series, [stored])
        track = StockTrack(align_all(Calendar(DAYS), series)[STOCKS[5]])
        with pytest.raises(ToolColumnError, match="no code to run"):
            find_part(PartKind.FEATURE, "tool_column").compute(
                StockHistory(track, 100, 30), stored.params
            )

    @pytest.mark.parametrize(
        ("name", "value"), [("window", 7), ("tool", "0" * 64), ("key", "0" * 64)]
    )
    def test_refuses_params_that_differ_from_the_file(
        self, tmp_path: Path, series: dict[Instrument, DailySeries], name: str, value: object
    ) -> None:
        stored = _store(tmp_path, series, PartChoice("volatility", {"days": 20}))
        wrong = PartChoice(stored.name, {**stored.params, name: value})
        with pytest.raises(ToolColumnError, match="is not the one"):
            read_tool_columns(tmp_path, [wrong])
        with pytest.raises(ToolColumnError, match="is not the one"):
            _select(series, [wrong], tool_columns=read_tool_columns(tmp_path, [stored]))

    def test_does_not_look_at_the_folder_without_columns(self, tmp_path: Path) -> None:
        features = [PartChoice("volatility", {"days": 20})]
        assert required_tool_columns(features) == ()
        assert read_tool_columns(tmp_path / "missing", features) == {}


def _day(number: int = 0, value: object = 0.5) -> ToolColumnDay:
    return ToolColumnDay(DAYS[number], _HASH, {STOCKS[0]: value})  # type: ignore[dict-item]


def _write(folder: Path, days: Sequence[ToolColumnDay], info: ToolColumnInfo = _INFO) -> str:
    return write_tool_column(folder, info, days, expected_days=[item.day for item in days])


class TestWriteToolColumn:
    """write_tool_column: 다 쓴 것만 이름을 얻는다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    def test_keeps_every_bit(self, tmp_path: Path) -> None:
        values = [0.1, -0.0, 5e-324, 1.7976931348623157e308, 1 / 3, None]
        day = ToolColumnDay(DAYS[0], _HASH, dict(zip(STOCKS, values, strict=False)))
        sha256 = write_tool_column(
            tmp_path, _INFO, [day, _day(1)], expected_days=[DAYS[0], DAYS[1]]
        )
        column = read_tool_column(tmp_path, sha256)
        assert column.info == _INFO
        assert column.days == (DAYS[0], DAYS[1])
        assert column.fingerprint(DAYS[0]) == _HASH
        for stock, value in zip(STOCKS, values, strict=False):
            assert _bits(column.value(DAYS[0], stock)) == _bits(value)
        content = (tmp_path / f"{sha256}.jsonl").read_bytes()
        assert hashlib.sha256(content).hexdigest() == sha256
        # 종목을 어느 차례로 주어도 같은 파일이다.
        turned = ToolColumnDay(DAYS[0], _HASH, dict(reversed(list(day.values.items()))))
        assert _write(tmp_path, [turned, _day(1)]) == sha256
        assert [path.name for path in tmp_path.iterdir()] == [f"{sha256}.jsonl"]

    def test_key_does_not_change_with_the_days(self, tmp_path: Path) -> None:
        one, two = _write(tmp_path, [_day(0)]), _write(tmp_path, [_day(0), _day(1)])
        assert one != two
        assert _column(_INFO.choice(one)) == _column(_INFO.choice(two))
        for changed in (
            replace(_INFO, tool="1" * 64),
            replace(_INFO, params={"days": 6}),
            replace(_INFO, calculation="1" * 64),
            replace(_INFO, universe=PartChoice("top_trading_value", {"days": 20, "size": 9})),
            replace(_INFO, universe_revision=2),
        ):
            assert changed.key != _INFO.key

    @pytest.mark.parametrize(
        "value", [float("nan"), float("inf"), 1, True, "0.5", [0.5], Decimal("0.5")]
    )
    def test_refuses_values_that_are_not_finite_floats(self, tmp_path: Path, value: object) -> None:
        with pytest.raises(ValueError, match="a value must be"):
            _write(tmp_path, [_day(0, value)])
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("value", [0.5, [0.5], [0.5, 1], [0.5, float("nan")], "ab", [0.5, None]])
    def test_refuses_wrong_sequences(self, tmp_path: Path, value: object) -> None:
        with pytest.raises(ValueError, match="a value must be"):
            _write(tmp_path, [_day(0, value)], replace(_INFO, length=2))

    @pytest.mark.parametrize("given", [[0], [0, 2], [0, 1, 2, 3], [0, 1, 1], [1, 0, 2], []])
    def test_refuses_other_days_than_expected(self, tmp_path: Path, given: list[int]) -> None:
        with pytest.raises(ValueError, match="day"):
            write_tool_column(
                tmp_path, _INFO, [_day(number) for number in given], expected_days=DAYS[:3]
            )
        assert list(tmp_path.iterdir()) == []

    def test_refuses_other_markets_and_kinds(self, tmp_path: Path) -> None:
        for stock in (
            Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK),
            Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF),
        ):
            with pytest.raises(ValueError, match="is not a stock of"):
                _write(tmp_path, [ToolColumnDay(DAYS[0], _HASH, {stock: 0.5})])

    @pytest.mark.parametrize(("name", "limit"), [("LINE", "line"), ("FILE", "file")])
    def test_tells_which_limit_was_passed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, limit: str
    ) -> None:
        # 한도와 꼭 같으면 되고, 한 바이트라도 넘으면 안 된다.
        content = (tmp_path / f"{_write(tmp_path, [_day(0), _day(1)])}.jsonl").read_bytes()
        size = max(map(len, content.splitlines(keepends=True))) if name == "LINE" else len(content)
        module = "roboframework.features.tool_columns"
        before = sorted(tmp_path.iterdir())
        monkeypatch.setattr(f"{module}._MAX_{name}_BYTES", size)
        _write(tmp_path, [_day(0), _day(1)])
        monkeypatch.setattr(f"{module}._MAX_{name}_BYTES", size - 1)
        with pytest.raises(ToolColumnTooLarge, match="^the column is too large$") as caught:
            _write(tmp_path, [_day(0), _day(1)])
        assert caught.value.limit == limit
        assert pickle.loads(pickle.dumps(caught.value)).limit == limit
        assert ToolColumnTooLarge.__bases__ == (ValueError,)
        assert sorted(tmp_path.iterdir()) == before

    def test_a_killed_writer_leaves_nothing_to_read(self, tmp_path: Path) -> None:
        code = f"""
import os, sys
sys.path.insert(0, {str(Path(__file__).parent)!r})
import test_tool_columns as t
def days():
    yield t._day(0)
    yield t._day(1)
    os._exit(9)
t.write_tool_column({str(tmp_path)!r}, t._INFO, days(), expected_days=t.DAYS[:3])
"""
        ran = subprocess.run([sys.executable, "-c", code], check=False)
        assert ran.returncode == 9
        assert not list(tmp_path.glob("*.jsonl"))
        sha256 = _write(tmp_path, [_day(number) for number in range(3)])
        assert read_tool_column(tmp_path, sha256).days == tuple(DAYS[:3])

    def test_a_failed_rename_leaves_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(*_: object) -> None:
            raise OSError("no space")

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", fail)
            with pytest.raises(OSError, match="no space"):
                _write(tmp_path, [_day(0)])
        assert list(tmp_path.iterdir()) == []


def _change_line(number: int, **changes: object) -> Callable[[list[bytes]], list[bytes]]:
    def change(lines: list[bytes]) -> list[bytes]:
        document = json.loads(lines[number]) | changes
        lines[number] = json.dumps(document).encode() + b"\n"
        return lines

    return change


def _put_line(number: int, line: bytes) -> Callable[[list[bytes]], list[bytes]]:
    return lambda lines: [*lines[:number], line + b"\n", *lines[number + 1 :]]


class TestReadToolColumn:
    """read_tool_column: 깨졌거나 다른 파일은 거절한다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            (lambda lines: lines[:-1], "cut off"),
            (lambda lines: [*lines[:-1], lines[-1][:-1]], "cut off"),
            (lambda lines: [*lines[:-1], lines[-1][:4]], "cut off"),
            (lambda lines: [], "cut off"),
            (lambda lines: lines[:1] + lines[2:], "2 days, not 3"),
            (lambda lines: [lines[0], lines[1], lines[1], *lines[2:]], "increasing"),
            (lambda lines: [lines[0], lines[2], lines[1], *lines[3:]], "increasing"),
            (lambda lines: [*lines, lines[-1]], "goes on"),
            (lambda lines: [*lines, b"x"], "goes on"),
            (lambda lines: [lines[0], lines[-1]], "0 days"),
            (_change_line(0, format="other"), "format must be"),
            (_change_line(0, format_version=2), "format_version"),
            (_change_line(0, format_version=True), "format_version"),
            (_change_line(0, format_version=1.0), "format_version"),
            (_change_line(0, extra=1), "keys"),
            (_change_line(0, key="0" * 64), "key does not match"),
            (_change_line(0, params={"days": 6}), "key does not match"),
            (_change_line(0, window=0), "window"),
            (_change_line(0, market="XX"), "XX"),
            (_change_line(1, date="20240101"), "YYYY-MM-DD"),
            (_change_line(1, date="2024-02-30"), "cannot read"),
            (_change_line(1, date=3), "cannot read"),
            (_change_line(1, fingerprint="abc"), "fingerprint"),
            (_change_line(1, extra=1), "keys"),
            (_change_line(1, values=[1.0]), "values"),
            (_change_line(1, values={"000000": 1}), "finite float"),
            (_change_line(1, values={"000000": True}), "finite float"),
            (_change_line(1, values={"000000": "1.0"}), "finite float"),
            (_change_line(1, values={"000000": [1.0]}), "finite float"),
            (_change_line(1, values={"000000": float("nan")}), "finite"),
            (_change_line(1, values={"000000": float("-inf")}), "finite"),
            (_change_line(4, days=4), "3 days, not 4"),
            (_change_line(4, days=3.0), "3 days, not 3.0"),
            (_put_line(1, b"{"), "cannot read"),
            (_put_line(1, b""), "cannot read"),
            (_put_line(1, b"[1]"), "JSON object"),
            (_put_line(1, b"\xff"), "cannot read"),
            (_put_line(1, b"[" * 100_000), "cannot read"),
            (_put_line(1, b'{"values":{"000000":1.0,"000000":2.0}}'), "repeated key"),
            (_put_line(1, b"1" * 5_000), "cannot read"),
            (_put_line(1, b" " * (4 * 2**20)), "too large"),
        ],
    )
    def test_refuses_a_broken_file(
        self, tmp_path: Path, change: Callable[[list[bytes]], list[bytes]], message: str
    ) -> None:
        sha256 = _write(tmp_path, [_day(0), _day(1), _day(2)])
        lines = (tmp_path / f"{sha256}.jsonl").read_bytes().splitlines(keepends=True)
        content = b"".join(change(lines))
        # 해시를 새 내용에 맞춰 적어도 거절한다.
        named = hashlib.sha256(content).hexdigest()
        (tmp_path / f"{named}.jsonl").write_bytes(content)
        with pytest.raises(ToolColumnError, match=message):
            read_tool_column(tmp_path, named)

    def test_refuses_a_huge_number(self, tmp_path: Path) -> None:
        sha256 = _write(tmp_path, [_day(0)])
        content = (tmp_path / f"{sha256}.jsonl").read_bytes().replace(b"0.5", b"1e999")
        named = hashlib.sha256(content).hexdigest()
        (tmp_path / f"{named}.jsonl").write_bytes(content)
        with pytest.raises(ToolColumnError, match="finite"):
            read_tool_column(tmp_path, named)

    def test_refuses_another_hash(self, tmp_path: Path) -> None:
        one, two = _write(tmp_path, [_day(0)]), _write(tmp_path, [_day(0, 0.25)])
        (tmp_path / f"{one}.jsonl").write_bytes((tmp_path / f"{two}.jsonl").read_bytes())
        with pytest.raises(ToolColumnError, match="does not match its hash"):
            read_tool_column(tmp_path, one)

    def test_refuses_what_is_not_a_plain_file(self, tmp_path: Path) -> None:
        sha256 = _write(tmp_path, [_day(0)])
        path = tmp_path / f"{sha256}.jsonl"
        real = path.rename(tmp_path / "real")
        with pytest.raises(ToolColumnError, match="cannot read"):
            read_tool_column(tmp_path, sha256)
        path.symlink_to(real)
        with pytest.raises(ToolColumnError, match="link"):
            read_tool_column(tmp_path, sha256)
        path.unlink()
        path.mkdir()
        with pytest.raises(ToolColumnError):
            read_tool_column(tmp_path, sha256)
        path.rmdir()
        os.mkfifo(path)
        with pytest.raises(ToolColumnError, match="regular file"):
            read_tool_column(tmp_path, sha256)

    @pytest.mark.parametrize("sha256", ["../x", "A" * 64, "0" * 63, "", None])
    def test_refuses_a_wrong_name(self, tmp_path: Path, sha256: Any) -> None:
        with pytest.raises(ValueError, match="64 lowercase hex"):
            read_tool_column(tmp_path, sha256)

    def test_asks_only_what_was_computed(self, tmp_path: Path) -> None:
        column = read_tool_column(tmp_path, _write(tmp_path, [_day(0)]))
        assert column.value(DAYS[0], STOCKS[0]) == 0.5
        etf = Instrument(market=Market.KR, symbol="000000", asset_class=AssetClass.ETF)
        for day, stock in ((DAYS[1], STOCKS[0]), (DAYS[0], STOCKS[1]), (DAYS[0], etf)):
            with pytest.raises(ToolColumnError):
                column.value(day, stock)
        with pytest.raises(ToolColumnError):
            column.fingerprint(DAYS[1])


class TestUniverseCandidates:
    """universe_candidates: 점수가 높은 차례로 준다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """

    def test_starts_with_the_universe(self, series: dict[Instrument, DailySeries]) -> None:
        plain = _select(series, [PartChoice("trading_value", {"days": 20})])
        candidates = universe_candidates(DAYS, series, ASKED, universe=UNIVERSE, limit=11)
        for day in ASKED:
            assert candidates[day][:8] == tuple(plain[day])
            assert len(candidates[day]) == 11
        every = universe_candidates(DAYS, series, ASKED[:1], universe=UNIVERSE, limit=500)
        assert len(every[ASKED[0]]) == 13
        with pytest.raises(ValueError, match="limit"):
            universe_candidates(DAYS, series, ASKED, universe=UNIVERSE, limit=0)
