//! 종목 하나의 행을 거래일 번호에 맞추고 일수익률을 구한다. Python을 모르는 순수 계산이다.
//!
//! @doc: knowledge/semantic/design/Native.md#6-거래일에-맞추기

/// 배율 곱의 분자와 분모가 넘으면 안 되는 크기. 분수를 float로 바꾸는 계산이 넘치지 않는 한계다.
const RATIO_LIMIT: u128 = 1 << 126;

/// 한 행. 거래가 없던 날은 종가나 거래량이 None이다.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub struct Row {
    pub position: usize,
    pub close: Option<f64>,
    pub volume: Option<f64>,
}

/// 배율이 1이 아닌 날과 그 값(분자, 분모).
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub struct ShareEvent {
    pub position: usize,
    pub numerator: u128,
    pub denominator: u128,
}

/// 거래일 길이로 맞춘 값과 일수익률.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub struct Aligned {
    pub closes: Vec<Option<f64>>,
    pub volumes: Vec<Option<f64>>,
    pub trading_values: Vec<f64>,
    pub last_traded: Vec<i64>,
    pub share_event_days: Vec<usize>,
    pub returns: Vec<Option<f64>>,
}

/// 배율의 곱이 너무 커 float로 바꿀 수 없다.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub struct RatioTooLarge;

/// 행을 길이 size인 거래일에 맞추고 일수익률을 구한다. 행과 배율은 검사를 마친 것이다.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub fn align(
    size: usize,
    rows: &[Row],
    events: &[ShareEvent],
    max_stale_days: usize,
) -> Result<Aligned, RatioTooLarge> {
    let mut closes = vec![None; size];
    let mut volumes = vec![None; size];
    let mut trading_values = vec![0.0; size];
    for row in rows {
        if let (Some(close), Some(volume)) = (row.close, row.volume) {
            closes[row.position] = Some(close);
            volumes[row.position] = Some(volume);
            trading_values[row.position] = close * volume;
        }
    }
    let mut last_traded = Vec::with_capacity(size);
    let mut last = -1i64;
    for (position, close) in closes.iter().enumerate() {
        if close.is_some() {
            last = position as i64;
        }
        last_traded.push(last);
    }
    let reference = |position: i64| -> Option<usize> {
        if position < 0 {
            return None;
        }
        let last = last_traded[position as usize];
        (last >= 0 && position - last <= max_stale_days as i64).then_some(last as usize)
    };
    let mut returns = Vec::with_capacity(size);
    for (position, close) in closes.iter().enumerate() {
        let value = match (close, reference(position as i64 - 1)) {
            (Some(after), Some(start)) => {
                let before = closes[start].expect("a reference day has trading");
                Some(change_of_price(before, *after, start, position, events)?)
            }
            _ => None,
        };
        returns.push(value);
    }
    Ok(Aligned {
        closes,
        volumes,
        trading_values,
        last_traded,
        share_event_days: events.iter().map(|event| event.position).collect(),
        returns,
    })
}

/// AlignedSeries.change_of_price와 같은 순서로 계산한 start일에서 end일까지의 수익률.
fn change_of_price(
    before: f64,
    after: f64,
    start: usize,
    end: usize,
    events: &[ShareEvent],
) -> Result<f64, RatioTooLarge> {
    if events.is_empty() {
        return Ok(after / before - 1.0);
    }
    let (mut numerator, mut denominator) = (1u128, 1u128);
    for event in events.iter().filter(|e| start < e.position && e.position <= end) {
        (numerator, denominator) =
            multiply(numerator, denominator, event.numerator, event.denominator)?;
    }
    Ok(after * ratio_to_f64(numerator, denominator) / before - 1.0)
}

/// 기약분수 a/b와 c/d의 곱을 기약분수로. 너무 커지면 오류다.
fn multiply(a: u128, b: u128, c: u128, d: u128) -> Result<(u128, u128), RatioTooLarge> {
    // 넣은 배율은 기약분수가 아닐 수 있다. 둘 다 기약이어야 엇갈려 나눈 곱이 기약이 된다.
    let g = gcd(c, d);
    let (c, d) = (c / g, d / g);
    let (g1, g2) = (gcd(a, d), gcd(c, b));
    let numerator = (a / g1).checked_mul(c / g2).ok_or(RatioTooLarge)?;
    let denominator = (b / g2).checked_mul(d / g1).ok_or(RatioTooLarge)?;
    if numerator >= RATIO_LIMIT || denominator >= RATIO_LIMIT {
        return Err(RatioTooLarge);
    }
    Ok((numerator, denominator))
}

fn gcd(mut a: u128, mut b: u128) -> u128 {
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

/// 양의 분수 n/d에 가장 가까운 float(같으면 짝수 쪽). Python의 int / int와 같은 값이다.
///
/// @doc: knowledge/semantic/design/Native.md#62-align_columns
pub fn ratio_to_f64(n: u128, d: u128) -> f64 {
    const EXACT: u128 = 1 << 53;
    if n < EXACT && d < EXACT {
        // 둘 다 float로 정확히 담기므로 IEEE 나눗셈 한 번이 가장 가까운 값이다.
        return n as f64 / d as f64;
    }
    let bits = |value: u128| 128 - value.leading_zeros();
    let (mut quotient, mut remainder, mut exponent) = (n / d, n % d, 0i32);
    // 몫이 54비트(가수 53비트와 반올림 비트 하나)가 될 때까지 소수 비트를 붙이거나 덜어 낸다.
    while bits(quotient) < 54 {
        remainder <<= 1;
        quotient <<= 1;
        if remainder >= d {
            remainder -= d;
            quotient |= 1;
        }
        exponent -= 1;
    }
    let mut sticky = remainder != 0;
    while bits(quotient) > 54 {
        sticky |= quotient & 1 == 1;
        quotient >>= 1;
        exponent += 1;
    }
    let round = quotient & 1 == 1;
    let mut mantissa = quotient >> 1;
    exponent += 1;
    if round && (sticky || mantissa & 1 == 1) {
        mantissa += 1;
        if mantissa == EXACT {
            mantissa >>= 1;
            exponent += 1;
        }
    }
    // RATIO_LIMIT 덕분에 지수는 정규 float의 범위 안이라 2의 거듭제곱 곱이 정확하다.
    mantissa as f64 * f64::from_bits(((exponent + 1023) as u64) << 52)
}
