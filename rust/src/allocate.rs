//! 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 자금 배분 계산(allocator._rebalance). Python을 모른다.
//!
//! @doc: knowledge/semantic/design/Native.md#95-allocate_shares

use std::cmp::Ordering;

use crate::decimal::{Context, Decimal, DecimalError, Rounding};

/// RateCostModel의 율. 없으면(ZeroCostModel) 비용은 지수 0의 0이다.
pub struct Rates {
    pub buy_fee: Decimal,
    pub sell_fee: Decimal,
    pub sell_tax: Decimal,
}

/// 종목 하나의 입력.
pub struct Line {
    pub holding: i128,
    pub price: Decimal,
    pub weight: Decimal,
    pub kept: bool,
}

/// 매매(번호, 수량 변화. 매도 먼저), 비용의 합, 매매 뒤 원화 현금.
pub struct Rebalanced {
    pub trades: Vec<(usize, i128)>,
    pub total_cost: Decimal,
    pub cash: Decimal,
}

pub enum AllocateError {
    /// 매도 비용이 매도 금액과 현금을 넘은 크기(−B).
    SellCostsExceed(Decimal),
    Decimal(DecimalError),
}

impl From<DecimalError> for AllocateError {
    fn from(error: DecimalError) -> AllocateError {
        AllocateError::Decimal(error)
    }
}

/// allocator._rebalance와 같은 차례로 매매를 정한다.
///
/// @doc: knowledge/semantic/design/Native.md#95-allocate_shares
pub fn allocate_shares(
    precision: u32,
    cash: &Decimal,
    lines: &[Line],
    skip_threshold: &Decimal,
    rates: Option<&Rates>,
) -> Result<Rebalanced, AllocateError> {
    let context = Context {
        precision,
        rounding: Rounding::HalfEven,
    };
    let costs = Costs { rates, context };
    let mut held_value = Decimal::zero();
    for line in lines {
        held_value = held_value.add(&amount(line.holding, &line.price, context), context);
    }
    let value = cash.add(&held_value, context);
    let mut sells = Vec::new();
    let mut wanted = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        // 그대로 둘 종목은 시가에서 비중이 달라졌어도 되돌리지 않는다.
        if line.kept && line.holding > 0 {
            continue;
        }
        let shares = desired_shares(line, &value, skip_threshold, context)?;
        let delta = shares - line.holding;
        match delta.cmp(&0) {
            Ordering::Less => sells.push((index, -delta)),
            Ordering::Greater => wanted.push((index, delta)),
            Ordering::Equal => {}
        }
    }
    let (budget, sell_cost) = sell(&sells, lines, &costs, cash)?;
    let (buys, spent, buy_cost) = buy(&wanted, lines, &costs, &budget)?;
    let mut trades: Vec<(usize, i128)> = sells.iter().map(|&(i, q)| (i, -q)).collect();
    trades.extend(buys);
    Ok(Rebalanced {
        trades,
        total_cost: sell_cost.add(&buy_cost, context),
        cash: budget.sub(&spent, context),
    })
}

struct Costs<'a> {
    rates: Option<&'a Rates>,
    context: Context,
}

impl Costs<'_> {
    fn sell(&self, quantity: i128, price: &Decimal) -> Decimal {
        match self.rates {
            None => Decimal::zero(),
            Some(rates) => {
                let rate = rates.sell_fee.add(&rates.sell_tax, self.context);
                amount(quantity, price, self.context).mul(&rate, self.context)
            }
        }
    }

    /// _buy_cost: 수량이 0이면 비용 모델을 부르지 않고 0이다.
    fn buy(&self, quantity: i128, price: &Decimal) -> Decimal {
        match self.rates {
            Some(rates) if quantity != 0 => {
                amount(quantity, price, self.context).mul(&rates.buy_fee, self.context)
            }
            _ => Decimal::zero(),
        }
    }

    fn outlay(&self, quantity: i128, price: &Decimal) -> Decimal {
        amount(quantity, price, self.context).add(&self.buy(quantity, price), self.context)
    }
}

fn amount(quantity: i128, price: &Decimal, context: Context) -> Decimal {
    Decimal::from_int(quantity).mul(price, context)
}

fn desired_shares(
    line: &Line,
    value: &Decimal,
    skip_threshold: &Decimal,
    context: Context,
) -> Result<i128, DecimalError> {
    if line.weight.is_zero() {
        return Ok(0);
    }
    let target = line.weight.mul(value, context);
    let gap = target.sub(&amount(line.holding, &line.price, context), context);
    if gap.abs(context).compare(&skip_threshold.mul(value, context)) == Ordering::Less {
        return Ok(line.holding);
    }
    target.floor_div(&line.price, context)
}

fn sell(
    sells: &[(usize, i128)],
    lines: &[Line],
    costs: &Costs,
    cash: &Decimal,
) -> Result<(Decimal, Decimal), AllocateError> {
    let context = costs.context;
    let mut budget = cash.clone();
    let mut total = Decimal::zero();
    for &(index, quantity) in sells {
        let price = &lines[index].price;
        let cost = costs.sell(quantity, price);
        budget = budget.add(&amount(quantity, price, context).sub(&cost, context), context);
        total = total.add(&cost, context);
    }
    if budget.is_negative() {
        return Err(AllocateError::SellCostsExceed(budget.negated()));
    }
    Ok((budget, total))
}

type Bought = (Vec<(usize, i128)>, Decimal, Decimal);

fn buy(
    wanted: &[(usize, i128)],
    lines: &[Line],
    costs: &Costs,
    budget: &Decimal,
) -> Result<Bought, AllocateError> {
    let context = costs.context;
    let needs: Vec<Decimal> = wanted
        .iter()
        .map(|&(index, quantity)| costs.outlay(quantity, &lines[index].price))
        .collect();
    let mut total_need = Decimal::zero();
    for need in &needs {
        total_need = total_need.add(need, context);
    }
    let bought: Vec<(usize, i128)> = if total_need.compare(budget) != Ordering::Greater {
        wanted.to_vec()
    } else {
        // 내림으로 나눠 매수마다의 예산을 더해도 매수 예산을 넘지 않게 한다.
        let floor = Context {
            rounding: Rounding::Floor,
            ..context
        };
        let mut bought = Vec::with_capacity(wanted.len());
        for (&(index, quantity), need) in wanted.iter().zip(&needs) {
            let share = budget.mul(need, floor).div(&total_need, floor)?;
            let affordable = largest_affordable(costs, &lines[index].price, quantity, &share);
            bought.push((index, affordable));
        }
        bought
    };
    let bought: Vec<(usize, i128)> = bought.into_iter().filter(|&(_, q)| q > 0).collect();
    let mut spent = Decimal::zero();
    let mut total_cost = Decimal::zero();
    for &(index, quantity) in &bought {
        let price = &lines[index].price;
        let cost = costs.buy(quantity, price);
        spent = spent.add(&amount(quantity, price, context).add(&cost, context), context);
        total_cost = total_cost.add(&cost, context);
    }
    Ok((bought, spent, total_cost))
}

/// 예산 안에 드는 가장 큰 수량을 0과 limit 사이에서 이분 탐색으로 찾는다.
fn largest_affordable(costs: &Costs, price: &Decimal, limit: i128, budget: &Decimal) -> i128 {
    let (mut low, mut high) = (0i128, limit);
    while low < high {
        let middle = (low + high + 1).div_euclid(2);
        if costs.outlay(middle, price).compare(budget) != Ordering::Greater {
            low = middle;
        } else {
            high = middle - 1;
        }
    }
    low
}
