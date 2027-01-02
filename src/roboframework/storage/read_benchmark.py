"""일봉 저장소 읽기의 시간과 메모리를 지어낸 자료로 재는 스크립트.

`python -m roboframework.storage.read_benchmark make <폴더>`로 자료를 짓고,
`python -m roboframework.storage.read_benchmark run <폴더> --phase start|daily`로 잰다.

@doc: knowledge/semantic/design/Data.md#181-재는-방법
"""

import argparse
import json
import resource
import sys
import time
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa

from roboframework.market import Market
from roboframework.storage.daily_bars import (
    _ADJUSTED_SCHEMA,
    AdjustedDailyBarStore,
    RawDailyBarStore,
    _midnight,
    _raw_schema,
)
from roboframework.storage.files import market_folder
from roboframework.storage.tables import PRICE_TYPE, START_TYPE, write_table

_MARKET = Market.KR
# 실제와 비슷한 크기(약 2,900종목, 10년 일봉).
# @doc: knowledge/semantic/design/Data.md#181-재는-방법
BENCHMARK_SYMBOLS = 2900
# 백테스트가 한 번에 읽는 종목 수(`_SYMBOLS_PER_READ`)를 모르므로 바꿀 수 있게 둔다.
# @doc: knowledge/semantic/design/Data.md#181-재는-방법
BENCHMARK_BATCH = 300
_FIRST_YEAR = 2016
_LAST_YEAR = 2025


def trading_days(year: int) -> list[date]:
    """그해의 평일. 지어낸 자료의 거래일이다.

    @doc: knowledge/semantic/design/Data.md#181-재는-방법
    """
    day = date(year, 1, 1)
    days = []
    while day.year == year:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def make_data(
    data_dir: Path,
    symbols: int = BENCHMARK_SYMBOLS,
    first_year: int = _FIRST_YEAR,
    last_year: int = _LAST_YEAR,
    seed: int = 0,
) -> None:
    """지금 저장 모양 그대로 원주가와 수정주가 연도 파일을 짓는다.

    상장과 폐지(종목마다 다른 첫날과 끝날), 거래정지(빈 봉), 2020년 앞의 빈 상장주식수,
    수정주가의 락 구분과 분할 비율이 들어 있다.

    진짜 자료를 덮어쓰지 않게, 비어 있지 않은 폴더는 쓰기 전에 ValueError로 거절한다.

    @doc: knowledge/semantic/design/Data.md#181-재는-방법
    """
    if data_dir.exists() and any(data_dir.iterdir()):
        raise ValueError(f"{data_dir} is not empty; give a new folder for made-up data")
    rng = np.random.default_rng(seed)
    codes = np.array([f"{index:06d}" for index in range(symbols)])
    classes = np.where(rng.random(symbols) < 0.1, "etf", "stock")
    all_days = [day for year in range(first_year, last_year + 1) for day in trading_days(year)]
    total = len(all_days)
    # 열의 하나는 처음부터, 나머지는 뒤에 상장한다. 다섯의 하나는 중간에 폐지된다.
    listed = np.where(rng.random(symbols) < 0.6, 0, rng.integers(0, total, symbols))
    delisted = np.where(rng.random(symbols) < 0.2, rng.integers(0, total, symbols), total).clip(
        min=listed + 20
    )
    base = rng.uniform(1_000, 100_000, symbols)
    steps = rng.normal(0, 0.02, (symbols, total))
    closes = np.round(base[:, None] * np.exp(np.cumsum(steps, axis=1)))
    closes = np.maximum(closes, 1)
    halted = rng.random((symbols, total)) < 0.01
    for symbol in rng.choice(symbols, symbols // 20, replace=False):
        begin = int(rng.integers(0, total - 60))
        halted[symbol, begin : begin + int(rng.integers(5, 60))] = True
    shares = rng.integers(1_000_000, 500_000_000, symbols)
    raw_folder = market_folder(data_dir, "daily_raw", _MARKET)
    adjusted_folder = market_folder(data_dir, "daily_adjusted", _MARKET)
    offset = 0
    for year in range(first_year, last_year + 1):
        days = trading_days(year)
        index = np.arange(offset, offset + len(days))
        offset += len(days)
        active = (index[None, :] >= listed[:, None]) & (index[None, :] < delisted[:, None])
        rows, columns = np.nonzero(active)
        day_index = index[columns]
        close = closes[rows, day_index]
        empty = halted[rows, day_index]
        spread = np.round(close * rng.uniform(0, 0.03, close.size))
        high = close + spread
        low = np.maximum(close - spread, 1)
        open_ = np.clip(np.round(close * rng.uniform(0.98, 1.02, close.size)), low, high)
        volume = rng.integers(0, 5_000_000, close.size)
        starts = [_midnight(_MARKET, day) for day in days]
        start_array = pa.array(starts, START_TYPE).take(pa.array(columns))
        prices = {
            name: pa.array(values.astype(np.int64), mask=empty)
            .cast(pa.decimal128(38, 4))
            .cast(PRICE_TYPE)
            for name, values in (("open", open_), ("high", high), ("low", low), ("close", close))
        }
        bar_columns = {
            "symbol": pa.array(codes[rows]),
            "asset_class": pa.array(classes[rows]),
            "start": start_array,
            **prices,
            "volume": pa.array(volume, mask=empty),
        }
        schema = _raw_schema(year)
        if year < 2020:
            listed_shares = pa.nulls(close.size, pa.int64())
        else:
            listed_shares = pa.array(shares[rows])
        raw = pa.table({**bar_columns, "listed_shares": listed_shares}, schema=schema)
        write_table(raw_folder / f"{year:04d}.parquet", raw)
        lock = rng.random(close.size) < 0.002
        ex_code = pa.array(np.where(lock, "02", ""), mask=~lock)
        split = rng.random(close.size) < 0.0005
        split_rate = (
            pa.array(np.where(split, 5, 0), mask=~split)
            .cast(pa.decimal128(38, 10))
            .cast(pa.decimal128(20, 10))
        )
        adjusted = pa.table(
            {**bar_columns, "ex_code": ex_code, "split_rate": split_rate}, schema=_ADJUSTED_SCHEMA
        )
        write_table(adjusted_folder / f"{year:04d}.parquet", adjusted)


def _months(first: date, last: date) -> list[tuple[date, date]]:
    months = []
    day = first.replace(day=1)
    while day <= last:
        following = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
        months.append((day, min(following - timedelta(days=1), last)))
        day = following
    return months


def run_phase(
    data_dir: Path, phase: str, days: int = 245, batch: int = BENCHMARK_BATCH
) -> dict[str, float]:
    """한 단계를 재고 걸린 초와 프로세스의 최고 메모리(MB)를 돌려준다.

    `start`와 `columns`는 백테스트의 `StoredData`가 시작할 때 부르는 모양이다. 달마다 전 종목의
    상장주식수, 2020년 앞의 봉과 거래 없는 날을 한 번, 종목을 코드 차례로 `batch`개씩 묶어 원주가와
    수정주가의 전 기간 봉을 읽는다. `columns`는 마지막 것을 `read_bar_columns`로 읽는다.
    `daily`는 마지막 해의 거래일마다 그날의 원주가·수정주가 봉과 상장주식수를 읽는다.

    @doc: knowledge/semantic/design/Data.md#181-재는-방법
    """
    raw = RawDailyBarStore(data_dir)
    adjusted = AdjustedDailyBarStore(data_dir)
    first = date(_FIRST_YEAR, 1, 1)
    last = date(_LAST_YEAR, 12, 31)
    began = time.perf_counter()
    count = 0
    if phase in ("start", "columns"):
        for month_first, month_last in _months(date(2020, 1, 1), last):
            count += len(raw.read_listed_shares(_MARKET, month_first, month_last))
        early_last = date(2019, 12, 31)
        count += sum(len(items) for items in raw.read_bars(_MARKET, first, early_last).values())
        count += sum(len(items) for items in raw.read_untraded(_MARKET, first, early_last).values())
        symbols = sorted(item.symbol for item in raw.listed_ranges(_MARKET))
        for index in range(0, len(symbols), batch):
            chosen = symbols[index : index + batch]
            for store in (raw, adjusted):
                if phase == "start":
                    bars = store.read_bars(_MARKET, first, last, chosen)
                    count += sum(len(items) for items in bars.values())
                else:
                    count += len(store.read_bar_columns(_MARKET, first, last, chosen).day)
    elif phase == "daily":
        for day in trading_days(_LAST_YEAR)[:days]:
            count += len(raw.read_bars(_MARKET, day, day))
            count += len(adjusted.read_bars(_MARKET, day, day))
            count += len(raw.read_listed_shares(_MARKET, day, day))
    else:
        raise ValueError(f"unknown phase {phase!r}")
    seconds = time.perf_counter() - began
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    return {"seconds": round(seconds, 2), "peak_mb": round(peak, 1), "count": count}


def main(argv: Sequence[str] | None = None) -> int:
    """명령을 실행한다.

    @doc: knowledge/semantic/design/Data.md#181-재는-방법
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.storage.read_benchmark")
    parser.add_argument("command", choices=("make", "run"))
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("--phase", choices=("start", "columns", "daily"), default="start")
    parser.add_argument("--batch", type=int, default=BENCHMARK_BATCH)
    parser.add_argument("--symbols", type=int, default=BENCHMARK_SYMBOLS)
    parser.add_argument("--days", type=int, default=245)
    args = parser.parse_args(argv)
    if args.command == "make":
        try:
            make_data(args.data_dir, symbols=args.symbols)
        except ValueError as error:
            print(json.dumps({"error": str(error)}))
            return 2
        print(json.dumps({"made": str(args.data_dir)}))
    else:
        print(json.dumps(run_phase(args.data_dir, args.phase, args.days, args.batch)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
