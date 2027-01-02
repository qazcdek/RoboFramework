//! 엔진의 느린 계산을 옮긴 Rust 확장 모듈 roboframework_native.
//!
//! @doc: knowledge/semantic/design/Native.md#2-크레이트-구조

mod align;
mod allocate;
mod decimal;

use std::collections::BTreeMap;

use pyo3::exceptions::{PyIndexError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyTuple, PyType};

use align::{Aligned, RatioTooLarge, Row, ShareEvent};
use allocate::{AllocateError, Line, Rates};
use decimal::{Decimal, DecimalError};

/// 배율의 분자와 분모가 넘으면 안 되는 크기.
const RATIO_PART_LIMIT: u64 = 1 << 63;

/// 한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다.
struct Column {
    closes: Vec<f64>,
    volumes: Vec<f64>,
    // 거의 모든 실험이 시가·고가·저가와 배율 표시를 쓰지 않으므로 처음 필요할 때 만든다.
    bars: Option<Bars>,
    factors: Option<Vec<bool>>,
    // put_factor로 넣은 배율의 값(분자, 분모). window_aligned가 쓴다.
    ratios: BTreeMap<usize, (u128, u128)>,
}

struct Bars {
    opens: Vec<f64>,
    highs: Vec<f64>,
    lows: Vec<f64>,
}

impl Column {
    fn new(count: usize) -> Self {
        Column {
            closes: vec![0.0; count],
            volumes: vec![0.0; count],
            bars: None,
            factors: None,
            ratios: BTreeMap::new(),
        }
    }

    fn has_factor(&self, position: usize) -> bool {
        self.factors.as_ref().is_some_and(|marks| marks[position])
    }

    fn bar(&self, position: usize) -> (f64, f64, f64) {
        match &self.bars {
            Some(bars) => (bars.opens[position], bars.highs[position], bars.lows[position]),
            None => (0.0, 0.0, 0.0),
        }
    }
}

/// 모든 종목의 일별 값을 float 배열로 한 번 들고, 구간마다 잘라 검사해 준다.
///
/// @doc: knowledge/semantic/design/Native.md#5-quotecolumns
#[pyclass(module = "roboframework_native")]
pub struct QuoteColumns {
    day_count: usize,
    columns: Vec<Column>,
}

#[pymethods]
impl QuoteColumns {
    #[new]
    fn new(day_count: i64) -> PyResult<Self> {
        if day_count < 0 {
            return Err(PyValueError::new_err(format!(
                "day_count must not be negative, got {day_count}"
            )));
        }
        Ok(QuoteColumns {
            day_count: day_count as usize,
            columns: Vec::new(),
        })
    }

    fn add_column(&mut self) -> usize {
        self.columns.push(Column::new(self.day_count));
        self.columns.len() - 1
    }

    fn put(
        &mut self,
        column: i64,
        position: i64,
        close: &Bound<'_, PyAny>,
        volume: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let (close, volume) = (number(close, "close")?, number(volume, "volume")?);
        let (column, position) = self.locate(column, position)?;
        let column = &mut self.columns[column];
        column.closes[position] = close;
        column.volumes[position] = volume;
        Ok(())
    }

    fn put_bars(
        &mut self,
        column: i64,
        position: i64,
        open: &Bound<'_, PyAny>,
        high: &Bound<'_, PyAny>,
        low: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let (open, high, low) = (
            number(open, "open")?,
            number(high, "high")?,
            number(low, "low")?,
        );
        let (column, position) = self.locate(column, position)?;
        let count = self.day_count;
        let bars = self.columns[column].bars.get_or_insert_with(|| Bars {
            opens: vec![0.0; count],
            highs: vec![0.0; count],
            lows: vec![0.0; count],
        });
        bars.opens[position] = open;
        bars.highs[position] = high;
        bars.lows[position] = low;
        Ok(())
    }

    fn mark_factor(&mut self, column: i64, position: i64) -> PyResult<()> {
        let (column, position) = self.locate(column, position)?;
        let count = self.day_count;
        self.columns[column]
            .factors
            .get_or_insert_with(|| vec![false; count])[position] = true;
        Ok(())
    }

    fn put_factor(
        &mut self,
        column: i64,
        position: i64,
        numerator: &Bound<'_, PyAny>,
        denominator: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let ratio = (
            ratio_part(numerator, "numerator")?,
            ratio_part(denominator, "denominator")?,
        );
        self.mark_factor(column, position)?;
        self.columns[column as usize]
            .ratios
            .insert(position as usize, ratio);
        Ok(())
    }

    #[pyo3(signature = (first, stop, *, full_bars = false))]
    fn window<'py>(
        &self,
        py: Python<'py>,
        first: i64,
        stop: i64,
        full_bars: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let (first, stop) = self.span(first, stop)?;
        let result = PyList::empty(py);
        for (index, column) in self.columns.iter().enumerate() {
            let Some(picked) = pick(column, first, stop, full_bars)? else {
                continue;
            };
            let (opens, highs, lows) = match picked.bars {
                Some((opens, highs, lows)) => (
                    Some(PyTuple::new(py, opens)?),
                    Some(PyTuple::new(py, highs)?),
                    Some(PyTuple::new(py, lows)?),
                ),
                None => (None, None, None),
            };
            result.append((
                index,
                PyTuple::new(py, &picked.rows)?,
                PyTuple::new(py, picked.closes)?,
                PyTuple::new(py, picked.volumes)?,
                opens,
                highs,
                lows,
            ))?;
        }
        Ok(result)
    }

    #[pyo3(signature = (first, stop, *, max_stale_days, full_bars = false))]
    fn window_aligned<'py>(
        &self,
        py: Python<'py>,
        first: i64,
        stop: i64,
        max_stale_days: i64,
        full_bars: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        self.aligned_items(py, first, stop, max_stale_days, full_bars)
    }
}

impl QuoteColumns {
    /// window_aligned의 항목: 열 번호, 행, window의 행 값 5개, 맞춘 값 9개.
    fn aligned_items<'py>(
        &self,
        py: Python<'py>,
        first: i64,
        stop: i64,
        max_stale_days: i64,
        full_bars: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let (first, stop) = self.span(first, stop)?;
        let max_stale_days = stale_days(max_stale_days)?;
        let result = PyList::empty(py);
        for (index, column) in self.columns.iter().enumerate() {
            let Some(picked) = pick(column, first, stop, full_bars)? else {
                continue;
            };
            let mut events = Vec::new();
            for &row in &picked.rows {
                if !column.has_factor(row) {
                    continue;
                }
                let Some(&(numerator, denominator)) = column.ratios.get(&row) else {
                    return Err(PyValueError::new_err(format!(
                        "share factor on day {row} was marked without its value; use put_factor"
                    )));
                };
                events.push(ShareEvent {
                    position: row - first,
                    numerator,
                    denominator,
                });
            }
            let rows: Vec<Row> = picked
                .rows
                .iter()
                .zip(picked.closes.iter().zip(&picked.volumes))
                .map(|(&row, (&close, &volume))| Row {
                    position: row - first,
                    close,
                    volume,
                })
                .collect();
            let aligned = align::align(stop - first, &rows, &events, max_stale_days)
                .map_err(too_large)?;
            let positions: Vec<usize> = picked.rows.iter().map(|row| row - first).collect();
            let bars = picked
                .bars
                .map(|(opens, highs, lows)| [opens, highs, lows])
                .map(|values| values.map(|v| Some(spread(stop - first, &positions, &v))));
            let aligned = aligned_tuple(py, aligned, bars)?;
            let mut values = vec![
                index.into_pyobject(py)?.into_any(),
                PyTuple::new(py, &picked.rows)?.into_any(),
            ];
            // 행의 값을 맞춘 목록에서 골라, 같은 float 객체를 새로 만들지 않고 함께 쓴다.
            for slot in [0, 1, 6, 7, 8] {
                values.push(pick_rows(py, &aligned[slot], &positions)?);
            }
            values.extend(aligned);
            result.append(PyTuple::new(py, values)?)?;
        }
        Ok(result)
    }

    fn span(&self, first: i64, stop: i64) -> PyResult<(usize, usize)> {
        if !(0 <= first && first <= stop && stop <= self.day_count as i64) {
            return Err(PyValueError::new_err(format!(
                "window must satisfy 0 <= first <= stop <= {}, got first={first}, stop={stop}",
                self.day_count
            )));
        }
        Ok((first as usize, stop as usize))
    }

    fn locate(&self, column: i64, position: i64) -> PyResult<(usize, usize)> {
        if !(0 <= column && (column as usize) < self.columns.len()) {
            return Err(PyIndexError::new_err(format!(
                "column out of range: {column} (there are {})",
                self.columns.len()
            )));
        }
        if !(0 <= position && (position as usize) < self.day_count) {
            return Err(PyIndexError::new_err(format!(
                "position out of range: {position} (there are {} days)",
                self.day_count
            )));
        }
        Ok((column as usize, position as usize))
    }
}

/// 값으로 int와 float만 받는다. Decimal처럼 float로 바뀌는 다른 타입이 섞이지 않게 한다.
fn number(value: &Bound<'_, PyAny>, name: &str) -> PyResult<f64> {
    if value.is_instance_of::<PyFloat>() || value.is_instance_of::<PyInt>() {
        return value.extract::<f64>();
    }
    let type_name = value.get_type().name()?;
    Err(PyTypeError::new_err(format!(
        "{name} must be int or float, got {type_name}"
    )))
}

/// 한 열의 구간에서 꺼낸 행과 검사를 마친 행마다의 값.
struct Picked {
    rows: Vec<usize>,
    closes: Vec<Option<f64>>,
    volumes: Vec<Option<f64>>,
    bars: Option<(Vec<Option<f64>>, Vec<Option<f64>>, Vec<Option<f64>>)>,
}

/// 종가가 0이 아니거나 배율 표시가 있는 날을 행으로 꺼내 검사한다. 행이 없으면 None.
fn pick(column: &Column, first: usize, stop: usize, full_bars: bool) -> PyResult<Option<Picked>> {
    let rows: Vec<usize> = (first..stop)
        .filter(|&i| column.closes[i] != 0.0 || column.has_factor(i))
        .collect();
    if rows.is_empty() {
        return Ok(None);
    }
    let traded = |i: usize| column.closes[i] != 0.0;
    let closes = checked(&rows, |i| column.closes[i], traded, "close")?;
    let volumes = checked(&rows, |i| column.volumes[i], traded, "volume")?;
    let bars = if full_bars {
        let opens = checked(&rows, |i| column.bar(i).0, traded, "open")?;
        let highs = checked(&rows, |i| column.bar(i).1, traded, "high")?;
        let lows = checked(&rows, |i| column.bar(i).2, traded, "low")?;
        check_bar_order(column, &rows)?;
        Some((opens, highs, lows))
    } else {
        None
    };
    Ok(Some(Picked {
        rows,
        closes,
        volumes,
        bars,
    }))
}

/// 행의 값을 거래가 없던 날은 None으로 꺼내며 유한한 양수인지 검사한다.
fn checked(
    rows: &[usize],
    value_at: impl Fn(usize) -> f64,
    traded: impl Fn(usize) -> bool,
    name: &str,
) -> PyResult<Vec<Option<f64>>> {
    let mut picked = Vec::with_capacity(rows.len());
    for &i in rows {
        if !traded(i) {
            picked.push(None);
            continue;
        }
        let value = value_at(i);
        if !(value.is_finite() && value > 0.0) {
            return Err(PyValueError::new_err(format!(
                "{name} must be positive and finite, got {value} on day {i}; \
                 use None without trading"
            )));
        }
        picked.push(Some(value));
    }
    Ok(picked)
}

/// 거래가 있던 행마다 저가 ≤ 시가, 종가 ≤ 고가인지 검사한다.
fn check_bar_order(column: &Column, rows: &[usize]) -> PyResult<()> {
    for &i in rows {
        let close = column.closes[i];
        if close == 0.0 {
            continue;
        }
        let (open, high, low) = column.bar(i);
        if !(low <= open.min(close) && open.max(close) <= high) {
            return Err(PyValueError::new_err(format!(
                "open and close must be between low and high on day {i}"
            )));
        }
    }
    Ok(())
}

/// 종목 하나의 행을 거래일에 맞추고 일수익률을 구한다.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
#[pyfunction]
#[pyo3(signature = (size, positions, closes, volumes, share_events, *, max_stale_days, opens = None, highs = None, lows = None))]
#[allow(clippy::too_many_arguments)]
pub fn align_columns<'py>(
    py: Python<'py>,
    size: i64,
    positions: &Bound<'py, PyAny>,
    closes: &Bound<'py, PyAny>,
    volumes: &Bound<'py, PyAny>,
    share_events: &Bound<'py, PyAny>,
    max_stale_days: i64,
    opens: Option<&Bound<'py, PyAny>>,
    highs: Option<&Bound<'py, PyAny>>,
    lows: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyTuple>> {
    if size < 0 {
        return Err(PyValueError::new_err(format!(
            "size must not be negative, got {size}"
        )));
    }
    let size = size as usize;
    let max_stale_days = stale_days(max_stale_days)?;
    let positions = increasing_positions(positions, size, "positions")?;
    let closes = optional_numbers(closes, "close")?;
    let volumes = optional_numbers(volumes, "volume")?;
    if closes.len() != positions.len() || volumes.len() != positions.len() {
        return Err(PyValueError::new_err(
            "positions, closes and volumes must have the same length",
        ));
    }
    let mut events = Vec::new();
    for item in share_events.try_iter()? {
        let item = item?;
        let (position, numerator, denominator): (i64, Bound<'py, PyAny>, Bound<'py, PyAny>) =
            item.extract()?;
        if !(0 <= position && (position as usize) < size) {
            return Err(PyValueError::new_err(format!(
                "share event day out of range: {position}"
            )));
        }
        let position = position as usize;
        if events
            .last()
            .is_some_and(|last: &ShareEvent| last.position >= position)
        {
            return Err(PyValueError::new_err(
                "share event days must be strictly increasing",
            ));
        }
        events.push(ShareEvent {
            position,
            numerator: ratio_part(&numerator, "numerator")?,
            denominator: ratio_part(&denominator, "denominator")?,
        });
    }
    let mut bars: [Option<Vec<Option<f64>>>; 3] = [None, None, None];
    for (slot, (values, name)) in bars
        .iter_mut()
        .zip([opens, highs, lows].into_iter().zip(["open", "high", "low"]))
    {
        if let Some(values) = values {
            let values = optional_numbers(values, name)?;
            if values.len() != positions.len() {
                return Err(PyValueError::new_err(format!(
                    "{name}s must have the same length as positions"
                )));
            }
            *slot = Some(spread(size, &positions, &values));
        }
    }
    let rows: Vec<Row> = positions
        .iter()
        .zip(closes.iter().zip(&volumes))
        .map(|(&position, (&close, &volume))| Row {
            position,
            close,
            volume,
        })
        .collect();
    let aligned = align::align(size, &rows, &events, max_stale_days).map_err(too_large)?;
    PyTuple::new(py, aligned_tuple(py, aligned, Some(bars))?)
}

/// Aligned와 맞춘 시가·고가·저가를 Python 값 9개로.
fn aligned_tuple<'py>(
    py: Python<'py>,
    aligned: Aligned,
    bars: Option<[Option<Vec<Option<f64>>>; 3]>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let mut values = vec![
        PyList::new(py, aligned.closes)?.into_any(),
        PyList::new(py, aligned.volumes)?.into_any(),
        PyList::new(py, aligned.trading_values)?.into_any(),
        PyList::new(py, aligned.last_traded)?.into_any(),
        PyList::new(py, aligned.share_event_days)?.into_any(),
        PyList::new(py, aligned.returns)?.into_any(),
    ];
    for prices in bars.unwrap_or([None, None, None]) {
        values.push(match prices {
            Some(prices) => PyList::new(py, prices)?.into_any(),
            None => py.None().into_bound(py),
        });
    }
    Ok(values)
}

/// 맞춘 목록에서 행의 값을 골라 튜플로. 목록이 None이면 None이다.
fn pick_rows<'py>(
    py: Python<'py>,
    aligned: &Bound<'py, PyAny>,
    positions: &[usize],
) -> PyResult<Bound<'py, PyAny>> {
    if aligned.is_none() {
        return Ok(py.None().into_bound(py));
    }
    let list = aligned.cast::<PyList>()?;
    let picked = positions
        .iter()
        .map(|&position| list.get_item(position))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(PyTuple::new(py, picked)?.into_any())
}

/// 행마다의 값을 길이 size인 거래일 목록에 놓는다. 행이 없는 날은 None이다.
fn spread(size: usize, positions: &[usize], values: &[Option<f64>]) -> Vec<Option<f64>> {
    let mut spread = vec![None; size];
    for (&position, &value) in positions.iter().zip(values) {
        spread[position] = value;
    }
    spread
}

fn too_large(_: RatioTooLarge) -> PyErr {
    PyValueError::new_err("the product of share factors is too large (2**126 or more)")
}

fn stale_days(days: i64) -> PyResult<usize> {
    if days < 0 {
        return Err(PyValueError::new_err(format!(
            "max_stale_days must not be negative, got {days}"
        )));
    }
    Ok(days as usize)
}

/// 배율의 분자나 분모. 1 이상 2**63 미만의 int여야 한다.
fn ratio_part(value: &Bound<'_, PyAny>, name: &str) -> PyResult<u128> {
    if !value.is_instance_of::<PyInt>() {
        let type_name = value.get_type().name()?;
        return Err(PyTypeError::new_err(format!(
            "{name} must be int, got {type_name}"
        )));
    }
    if !(value.ge(1)? && value.lt(RATIO_PART_LIMIT)?) {
        return Err(PyValueError::new_err(format!(
            "{name} must be at least 1 and below 2**63, got {value}"
        )));
    }
    Ok(value.extract::<u64>()? as u128)
}

/// 늘어나는 [0, size) 안의 번호들.
fn increasing_positions(values: &Bound<'_, PyAny>, size: usize, name: &str) -> PyResult<Vec<usize>> {
    let mut positions: Vec<usize> = Vec::new();
    for item in values.try_iter()? {
        let position: i64 = item?.extract()?;
        if !(0 <= position && (position as usize) < size) {
            return Err(PyValueError::new_err(format!(
                "{name} must be in [0, {size}), got {position}"
            )));
        }
        let position = position as usize;
        if positions.last().is_some_and(|&last| last >= position) {
            return Err(PyValueError::new_err(format!(
                "{name} must be strictly increasing"
            )));
        }
        positions.push(position);
    }
    Ok(positions)
}

/// None이거나 int·float인 값들.
fn optional_numbers(values: &Bound<'_, PyAny>, name: &str) -> PyResult<Vec<Option<f64>>> {
    let mut numbers = Vec::new();
    for item in values.try_iter()? {
        let item = item?;
        numbers.push(if item.is_none() {
            None
        } else {
            Some(number(&item, name)?)
        });
    }
    Ok(numbers)
}

/// 목표 비중을 정수 주식 수와 매매 수량으로 바꾼다(allocator._rebalance).
///
/// @doc: knowledge/semantic/design/Native.md#95-allocate_shares
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn allocate_shares<'py>(
    py: Python<'py>,
    precision: i64,
    cash: &Bound<'py, PyAny>,
    holdings: &Bound<'py, PyAny>,
    prices: &Bound<'py, PyAny>,
    weights: &Bound<'py, PyAny>,
    kept: &Bound<'py, PyAny>,
    skip_threshold: &Bound<'py, PyAny>,
    costs: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyTuple>> {
    if !(1..=i64::from(u32::MAX)).contains(&precision) {
        return Err(PyValueError::new_err(format!(
            "precision must be positive, got {precision}"
        )));
    }
    let cash = not_negative(py, cash, "cash")?;
    let skip_threshold = not_negative(py, skip_threshold, "skip_threshold")?;
    let rates = if costs.is_none() {
        None
    } else {
        let costs = costs.cast::<PyTuple>().map_err(|_| {
            PyTypeError::new_err("costs must be a tuple of three Decimal or None")
        })?;
        if costs.len() != 3 {
            return Err(PyValueError::new_err("costs must hold three rates"));
        }
        Some(Rates {
            buy_fee: not_negative(py, &costs.get_item(0)?, "buy_fee_rate")?,
            sell_fee: not_negative(py, &costs.get_item(1)?, "sell_fee_rate")?,
            sell_tax: not_negative(py, &costs.get_item(2)?, "sell_tax_rate")?,
        })
    };
    let holdings = holdings
        .try_iter()?
        .map(|item| share_count(&item?))
        .collect::<PyResult<Vec<_>>>()?;
    let prices = prices
        .try_iter()?
        .map(|item| {
            let price = decimal_value(py, &item?, "price")?;
            if price.is_negative() || price.is_zero() {
                return Err(PyValueError::new_err("price must be positive"));
            }
            Ok(price)
        })
        .collect::<PyResult<Vec<_>>>()?;
    let weights = weights
        .try_iter()?
        .map(|item| not_negative(py, &item?, "weight"))
        .collect::<PyResult<Vec<_>>>()?;
    let kept = kept
        .try_iter()?
        .map(|item| {
            let item = item?;
            match item.cast::<PyBool>() {
                Ok(flag) => Ok(flag.is_true()),
                Err(_) => Err(PyTypeError::new_err(format!(
                    "kept must hold bool, got {}",
                    item.get_type().name()?
                ))),
            }
        })
        .collect::<PyResult<Vec<_>>>()?;
    let count = holdings.len();
    if prices.len() != count || weights.len() != count || kept.len() != count {
        return Err(PyValueError::new_err(
            "holdings, prices, weights and kept must have the same length",
        ));
    }
    let lines: Vec<Line> = holdings
        .into_iter()
        .zip(prices)
        .zip(weights)
        .zip(kept)
        .map(|(((holding, price), weight), kept)| Line {
            holding,
            price,
            weight,
            kept,
        })
        .collect();
    let rebalanced =
        allocate::allocate_shares(precision as u32, &cash, &lines, &skip_threshold, rates.as_ref())
            .map_err(|error| allocate_error(py, error))?;
    let trades = PyList::new(py, rebalanced.trades)?;
    PyTuple::new(
        py,
        [
            trades.into_any(),
            to_python_decimal(py, &rebalanced.total_cost)?,
            to_python_decimal(py, &rebalanced.cash)?,
        ],
    )
}

static DECIMAL: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static INVALID_OPERATION: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static DIVISION_BY_ZERO: PyOnceLock<Py<PyType>> = PyOnceLock::new();

/// 유한한 decimal.Decimal을 읽는다.
fn decimal_value(py: Python<'_>, value: &Bound<'_, PyAny>, name: &str) -> PyResult<Decimal> {
    if !value.is_instance(DECIMAL.import(py, "decimal", "Decimal")?)? {
        let type_name = value.get_type().name()?;
        return Err(PyTypeError::new_err(format!(
            "{name} must be Decimal, got {type_name}"
        )));
    }
    let text = value.str()?;
    Decimal::parse(text.to_str()?)
        .ok_or_else(|| PyValueError::new_err(format!("{name} must be finite, got {text}")))
}

fn not_negative(py: Python<'_>, value: &Bound<'_, PyAny>, name: &str) -> PyResult<Decimal> {
    let number = decimal_value(py, value, name)?;
    if number.is_negative() {
        return Err(PyValueError::new_err(format!(
            "{name} must not be negative, got {value}"
        )));
    }
    Ok(number)
}

/// 보유 주식 수: 0 이상이고 2**127 미만인 int.
fn share_count(value: &Bound<'_, PyAny>) -> PyResult<i128> {
    if value.is_instance_of::<PyBool>() || !value.is_instance_of::<PyInt>() {
        let type_name = value.get_type().name()?;
        return Err(PyTypeError::new_err(format!(
            "holdings must hold int, got {type_name}"
        )));
    }
    let count: i128 = value
        .extract()
        .map_err(|_| PyValueError::new_err(format!("holding {value} is too large")))?;
    if count < 0 {
        return Err(PyValueError::new_err(format!(
            "holdings must not be negative, got {count}"
        )));
    }
    Ok(count)
}

fn to_python_decimal<'py>(py: Python<'py>, value: &Decimal) -> PyResult<Bound<'py, PyAny>> {
    DECIMAL
        .import(py, "decimal", "Decimal")?
        .call1((value.to_text(),))
}

fn allocate_error(py: Python<'_>, error: AllocateError) -> PyErr {
    let (cell, name, message) = match error {
        AllocateError::SellCostsExceed(amount) => {
            return match to_python_decimal(py, &amount) {
                Ok(amount) => PyValueError::new_err(format!(
                    "sell costs exceed sell proceeds and KRW cash by {amount}"
                )),
                Err(error) => error,
            };
        }
        AllocateError::Decimal(DecimalError::DivisionImpossible) => (
            &INVALID_OPERATION,
            "InvalidOperation",
            "the integer quotient has more digits than the precision",
        ),
        AllocateError::Decimal(DecimalError::TooLarge) => {
            return PyValueError::new_err("the share count is 2**127 or more");
        }
        AllocateError::Decimal(DecimalError::DivisionByZero) => {
            (&DIVISION_BY_ZERO, "DivisionByZero", "division by zero")
        }
    };
    match cell.import(py, "decimal", name) {
        Ok(kind) => PyErr::from_type(kind.clone(), message),
        Err(error) => error,
    }
}

/// 원래 행 번호로 날짜와 배율을 고른다.
/// @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
#[pyfunction]
#[pyo3(signature = (rows, days, unit_factor, factors=None))]
fn quote_window_labels<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyTuple>,
    days: &Bound<'py, PyTuple>,
    unit_factor: &Bound<'py, PyAny>,
    factors: Option<&Bound<'py, PyDict>>,
) -> PyResult<(Bound<'py, PyTuple>, Bound<'py, PyTuple>)> {
    let mut dates = Vec::with_capacity(rows.len());
    let mut ratios = Vec::with_capacity(rows.len());
    for row in rows.iter() {
        dates.push(days.get_item(row.extract::<usize>()?)?);
        let factor = match factors {
            Some(factors) => factors.get_item(&row)?,
            None => None,
        };
        ratios.push(factor.unwrap_or_else(|| unit_factor.clone()));
    }
    Ok((PyTuple::new(py, dates)?, PyTuple::new(py, ratios)?))
}

/// @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
#[pymodule]
fn roboframework_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<QuoteColumns>()?;
    module.add_function(wrap_pyfunction!(align_columns, module)?)?;
    module.add_function(wrap_pyfunction!(allocate_shares, module)?)?;
    module.add_function(wrap_pyfunction!(quote_window_labels, module)?)?;
    Ok(())
}
