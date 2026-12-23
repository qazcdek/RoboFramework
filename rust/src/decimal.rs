//! Python decimal(libmpdec)과 계수와 지수까지 같은 결과를 내는 유한 십진수 계산. Python을 모른다.
//!
//! @doc: knowledge/semantic/design/Native.md#94-십진-계산

use std::cmp::Ordering;

use num_bigint::BigUint;
use num_traits::{ToPrimitive, Zero};

/// 문맥의 반올림.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rounding {
    HalfEven,
    Floor,
}

/// 정밀도(자릿수)와 반올림.
#[derive(Clone, Copy, Debug)]
pub struct Context {
    pub precision: u32,
    pub rounding: Rounding,
}

/// 계산이 Python처럼 실패한 까닭.
#[derive(Debug, PartialEq, Eq)]
pub enum DecimalError {
    DivisionByZero,
    DivisionImpossible,
    /// 정수 몫이 i128에 들지 않는다(Python에는 없는 한계).
    TooLarge,
}

/// 음이 아닌 계수. u128에 들면 그대로, 넘치면 큰 정수로 센다.
#[derive(Clone, Debug)]
enum Coef {
    Small(u128),
    Big(BigUint),
}

const SMALL_POWERS: usize = 39;

fn power_small(exponent: u32) -> Option<u128> {
    if (exponent as usize) < SMALL_POWERS {
        Some(10u128.pow(exponent))
    } else {
        None
    }
}

impl Coef {
    fn from_big(value: BigUint) -> Coef {
        match value.to_u128() {
            Some(small) => Coef::Small(small),
            None => Coef::Big(value),
        }
    }

    fn to_big(&self) -> BigUint {
        match self {
            Coef::Small(value) => BigUint::from(*value),
            Coef::Big(value) => value.clone(),
        }
    }

    fn power(exponent: u32) -> Coef {
        match power_small(exponent) {
            Some(value) => Coef::Small(value),
            None => Coef::Big(BigUint::from(10u32).pow(exponent)),
        }
    }

    fn is_zero(&self) -> bool {
        match self {
            Coef::Small(value) => *value == 0,
            Coef::Big(value) => value.is_zero(),
        }
    }

    /// 십진 자릿수. 0은 한 자리다(Python의 계수 글 "0"처럼).
    fn digits(&self) -> u32 {
        match self {
            Coef::Small(value) => value.checked_ilog10().map_or(1, |log| log + 1),
            Coef::Big(value) => value.to_str_radix(10).len() as u32,
        }
    }

    fn is_odd(&self) -> bool {
        match self {
            Coef::Small(value) => value % 2 == 1,
            Coef::Big(value) => value.bit(0),
        }
    }

    fn add(&self, other: &Coef) -> Coef {
        if let (Coef::Small(a), Coef::Small(b)) = (self, other) {
            if let Some(sum) = a.checked_add(*b) {
                return Coef::Small(sum);
            }
        }
        Coef::from_big(self.to_big() + other.to_big())
    }

    /// self − other. self ≥ other여야 한다.
    fn sub(&self, other: &Coef) -> Coef {
        if let (Coef::Small(a), Coef::Small(b)) = (self, other) {
            return Coef::Small(a - b);
        }
        Coef::from_big(self.to_big() - other.to_big())
    }

    fn mul(&self, other: &Coef) -> Coef {
        if let (Coef::Small(a), Coef::Small(b)) = (self, other) {
            if let Some(product) = a.checked_mul(*b) {
                return Coef::Small(product);
            }
        }
        Coef::from_big(self.to_big() * other.to_big())
    }

    fn scale(&self, exponent: u32) -> Coef {
        if exponent == 0 {
            return self.clone();
        }
        self.mul(&Coef::power(exponent))
    }

    fn divmod(&self, other: &Coef) -> (Coef, Coef) {
        if let (Coef::Small(a), Coef::Small(b)) = (self, other) {
            return (Coef::Small(a / b), Coef::Small(a % b));
        }
        let (a, b) = (self.to_big(), other.to_big());
        (Coef::from_big(&a / &b), Coef::from_big(a % b))
    }

    fn cmp(&self, other: &Coef) -> Ordering {
        match (self, other) {
            (Coef::Small(a), Coef::Small(b)) => a.cmp(b),
            _ => self.to_big().cmp(&other.to_big()),
        }
    }

    fn plus_one(&self) -> Coef {
        self.add(&Coef::Small(1))
    }
}

/// 유한 십진수: (−1)^negative × coef × 10^exponent.
#[derive(Clone, Debug)]
pub struct Decimal {
    negative: bool,
    coef: Coef,
    exponent: i64,
}

impl Decimal {
    /// 지수 0의 0. Python의 Decimal(0)이다.
    pub fn zero() -> Decimal {
        Decimal {
            negative: false,
            coef: Coef::Small(0),
            exponent: 0,
        }
    }

    /// 정수를 그대로 바꾼 값(지수 0).
    pub fn from_int(value: i128) -> Decimal {
        Decimal {
            negative: value < 0,
            coef: Coef::Small(value.unsigned_abs()),
            exponent: 0,
        }
    }

    /// str(Decimal)의 글을 읽는다. 무한과 NaN, 그 밖의 글은 None이다.
    pub fn parse(text: &str) -> Option<Decimal> {
        let (negative, rest) = match text.as_bytes().first()? {
            b'-' => (true, &text[1..]),
            b'+' => (false, &text[1..]),
            _ => (false, text),
        };
        let (mantissa, mut exponent) = match rest.find(['E', 'e']) {
            Some(at) => (&rest[..at], rest[at + 1..].parse::<i64>().ok()?),
            None => (rest, 0),
        };
        let (whole, fraction) = match mantissa.find('.') {
            Some(at) => (&mantissa[..at], &mantissa[at + 1..]),
            None => (mantissa, ""),
        };
        if whole.is_empty() && fraction.is_empty() {
            return None;
        }
        exponent -= fraction.len() as i64;
        let mut small: Option<u128> = Some(0);
        for byte in whole.bytes().chain(fraction.bytes()) {
            if !byte.is_ascii_digit() {
                return None;
            }
            small = small
                .and_then(|value| value.checked_mul(10))
                .and_then(|value| value.checked_add(u128::from(byte - b'0')));
        }
        let coef = match small {
            Some(value) => Coef::Small(value),
            None => {
                let digits = format!("{whole}{fraction}");
                Coef::from_big(BigUint::parse_bytes(digits.as_bytes(), 10)?)
            }
        };
        Some(Decimal {
            negative,
            coef,
            exponent,
        })
    }

    /// Decimal(글)이 계수와 지수를 그대로 두는 글: "<부호><계수>E<지수>".
    pub fn to_text(&self) -> String {
        let sign = if self.negative { "-" } else { "" };
        let coef = match &self.coef {
            Coef::Small(value) => value.to_string(),
            Coef::Big(value) => value.to_str_radix(10),
        };
        format!("{sign}{coef}E{}", self.exponent)
    }

    pub fn is_zero(&self) -> bool {
        self.coef.is_zero()
    }

    pub fn is_negative(&self) -> bool {
        self.negative && !self.is_zero()
    }

    /// 계수와 지수를 그대로 둔 부호 바꾸기(copy_negate).
    pub fn negated(&self) -> Decimal {
        Decimal {
            negative: !self.negative,
            ..self.clone()
        }
    }

    /// 정확한 값 (부호, 계수, 지수)를 문맥의 정밀도로 반올림한다(Python의 _fix).
    fn fix(negative: bool, coef: Coef, exponent: i64, context: Context) -> Decimal {
        let digits = coef.digits();
        let precision = context.precision;
        if digits <= precision {
            return Decimal {
                negative,
                coef,
                exponent,
            };
        }
        let mut dropped = digits - precision;
        let (mut kept, rest) = coef.divmod(&Coef::power(dropped));
        let up = match context.rounding {
            Rounding::Floor => negative && !rest.is_zero(),
            Rounding::HalfEven => {
                let half = Coef::Small(5).scale(dropped - 1);
                match rest.cmp(&half) {
                    Ordering::Greater => true,
                    Ordering::Equal => kept.is_odd(),
                    Ordering::Less => false,
                }
            }
        };
        if up {
            kept = kept.plus_one();
            if kept.digits() > precision {
                kept = kept.divmod(&Coef::Small(10)).0;
                dropped += 1;
            }
        }
        Decimal {
            negative,
            coef: kept,
            exponent: exponent + dropped as i64,
        }
    }

    /// 계수를 지수 exponent(지금 지수 이하)로 늘린 값.
    fn rescaled(&self, exponent: i64) -> Coef {
        self.coef.scale((self.exponent - exponent) as u32)
    }

    pub fn add(&self, other: &Decimal, context: Context) -> Decimal {
        let exponent = self.exponent.min(other.exponent);
        let negative_zero = context.rounding == Rounding::Floor && self.negative != other.negative;
        match (self.is_zero(), other.is_zero()) {
            (true, true) => {
                let negative = (self.negative && other.negative) || negative_zero;
                Decimal::fix(negative, Coef::Small(0), exponent, context)
            }
            (true, false) => Decimal::add_to_zero(other, exponent, context),
            (false, true) => Decimal::add_to_zero(self, exponent, context),
            (false, false) => {
                let (a, b) = (self.rescaled(exponent), other.rescaled(exponent));
                if self.negative == other.negative {
                    return Decimal::fix(self.negative, a.add(&b), exponent, context);
                }
                match a.cmp(&b) {
                    Ordering::Equal => Decimal::fix(negative_zero, Coef::Small(0), exponent, context),
                    Ordering::Greater => Decimal::fix(self.negative, a.sub(&b), exponent, context),
                    Ordering::Less => Decimal::fix(other.negative, b.sub(&a), exponent, context),
                }
            }
        }
    }

    /// 0에 value를 더한 값: value를 더 작은 지수로 옮긴다(Python처럼 정밀도 + 1자리까지만).
    fn add_to_zero(value: &Decimal, exponent: i64, context: Context) -> Decimal {
        let exponent = exponent.max(value.exponent - context.precision as i64 - 1);
        Decimal::fix(value.negative, value.rescaled(exponent), exponent, context)
    }

    pub fn sub(&self, other: &Decimal, context: Context) -> Decimal {
        self.add(&other.negated(), context)
    }

    pub fn mul(&self, other: &Decimal, context: Context) -> Decimal {
        Decimal::fix(
            self.negative != other.negative,
            self.coef.mul(&other.coef),
            self.exponent + other.exponent,
            context,
        )
    }

    pub fn div(&self, other: &Decimal, context: Context) -> Result<Decimal, DecimalError> {
        if other.is_zero() {
            return Err(DecimalError::DivisionByZero);
        }
        let negative = self.negative != other.negative;
        let ideal = self.exponent - other.exponent;
        if self.is_zero() {
            return Ok(Decimal::fix(negative, Coef::Small(0), ideal, context));
        }
        let shift = other.coef.digits() as i64 - self.coef.digits() as i64
            + context.precision as i64
            + 1;
        let mut exponent = ideal - shift;
        let (mut quotient, remainder) = if shift >= 0 {
            self.coef.scale(shift as u32).divmod(&other.coef)
        } else {
            self.coef.divmod(&other.coef.scale((-shift) as u32))
        };
        if !remainder.is_zero() {
            // 몫이 5의 배수이면 1을 더해 정밀도로 반올림할 때 정확하지 않음을 남긴다.
            if quotient.divmod(&Coef::Small(5)).1.is_zero() {
                quotient = quotient.plus_one();
            }
        } else {
            while exponent < ideal {
                let (smaller, rest) = quotient.divmod(&Coef::Small(10));
                if !rest.is_zero() {
                    break;
                }
                quotient = smaller;
                exponent += 1;
            }
        }
        Ok(Decimal::fix(negative, quotient, exponent, context))
    }

    /// 0 쪽으로 버린 정수 몫(Python의 //). 몫이 10^정밀도 이상이거나 i128에 들지 않으면 오류다.
    pub fn floor_div(&self, other: &Decimal, context: Context) -> Result<i128, DecimalError> {
        if other.is_zero() {
            return Err(DecimalError::DivisionByZero);
        }
        if self.is_zero() {
            return Ok(0);
        }
        let exponent = self.exponent.min(other.exponent);
        let (quotient, _) = self.rescaled(exponent).divmod(&other.rescaled(exponent));
        if quotient.cmp(&Coef::power(context.precision)) != Ordering::Less {
            return Err(DecimalError::DivisionImpossible);
        }
        let magnitude = match quotient {
            Coef::Small(value) => i128::try_from(value).map_err(|_| DecimalError::TooLarge)?,
            Coef::Big(_) => return Err(DecimalError::TooLarge),
        };
        Ok(if self.negative != other.negative {
            -magnitude
        } else {
            magnitude
        })
    }

    pub fn abs(&self, context: Context) -> Decimal {
        Decimal::fix(false, self.coef.clone(), self.exponent, context)
    }

    /// 정확한 비교. 부호가 다른 0은 같다.
    pub fn compare(&self, other: &Decimal) -> Ordering {
        match (self.is_zero(), other.is_zero()) {
            (true, true) => return Ordering::Equal,
            (true, false) => {
                return if other.negative {
                    Ordering::Greater
                } else {
                    Ordering::Less
                };
            }
            (false, true) => {
                return if self.negative {
                    Ordering::Less
                } else {
                    Ordering::Greater
                };
            }
            (false, false) => {}
        }
        if self.negative != other.negative {
            return if self.negative {
                Ordering::Less
            } else {
                Ordering::Greater
            };
        }
        let exponent = self.exponent.min(other.exponent);
        let magnitude = self.rescaled(exponent).cmp(&other.rescaled(exponent));
        if self.negative {
            magnitude.reverse()
        } else {
            magnitude
        }
    }
}

impl PartialEq for Decimal {
    fn eq(&self, other: &Decimal) -> bool {
        self.compare(other) == Ordering::Equal
    }
}
