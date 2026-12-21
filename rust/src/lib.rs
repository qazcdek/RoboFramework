//! 엔진의 느린 계산을 옮긴 Rust 확장 모듈 roboframework_native.
//!
//! @doc: knowledge/semantic/design/Native.md#2-크레이트-구조

use pyo3::exceptions::{PyIndexError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyList, PyTuple};

/// 한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다.
struct Column {
    closes: Vec<f64>,
    volumes: Vec<f64>,
    // 거의 모든 실험이 시가·고가·저가와 배율 표시를 쓰지 않으므로 처음 필요할 때 만든다.
    bars: Option<Bars>,
    factors: Option<Vec<bool>>,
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

    #[pyo3(signature = (first, stop, *, full_bars = false))]
    fn window<'py>(
        &self,
        py: Python<'py>,
        first: i64,
        stop: i64,
        full_bars: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        if !(0 <= first && first <= stop && stop <= self.day_count as i64) {
            return Err(PyValueError::new_err(format!(
                "window must satisfy 0 <= first <= stop <= {}, got first={first}, stop={stop}",
                self.day_count
            )));
        }
        let (first, stop) = (first as usize, stop as usize);
        let result = PyList::empty(py);
        for (index, column) in self.columns.iter().enumerate() {
            let rows: Vec<usize> = (first..stop)
                .filter(|&i| column.closes[i] != 0.0 || column.has_factor(i))
                .collect();
            if rows.is_empty() {
                continue;
            }
            let traded = |i: usize| column.closes[i] != 0.0;
            let closes = checked(py, &rows, |i| column.closes[i], traded, "close")?;
            let volumes = checked(py, &rows, |i| column.volumes[i], traded, "volume")?;
            let (opens, highs, lows) = if full_bars {
                let opens = checked(py, &rows, |i| column.bar(i).0, traded, "open")?;
                let highs = checked(py, &rows, |i| column.bar(i).1, traded, "high")?;
                let lows = checked(py, &rows, |i| column.bar(i).2, traded, "low")?;
                check_bar_order(column, &rows)?;
                (Some(opens), Some(highs), Some(lows))
            } else {
                (None, None, None)
            };
            let rows = PyTuple::new(py, &rows)?;
            result.append((index, rows, closes, volumes, opens, highs, lows))?;
        }
        Ok(result)
    }
}

impl QuoteColumns {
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

/// 행의 값을 거래가 없던 날은 None으로 꺼내며 유한한 양수인지 검사한다.
fn checked<'py>(
    py: Python<'py>,
    rows: &[usize],
    value_at: impl Fn(usize) -> f64,
    traded: impl Fn(usize) -> bool,
    name: &str,
) -> PyResult<Bound<'py, PyTuple>> {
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
    PyTuple::new(py, picked)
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

/// @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
#[pymodule]
fn roboframework_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<QuoteColumns>()?;
    Ok(())
}
