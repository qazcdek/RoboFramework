"""자기개선 숙제의 후보 만들기: 공개 알파 카탈로그, 알파 후보, 모델 변형.

@doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
"""

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import cast

from roboframework.features import (
    Feature,
    ParameterSpec,
    PartChoice,
    PartKind,
    find_part,
)
from roboframework.features.formula_text import canonical_formula, parse_formula, require_unblocked

from .experiment import Experiment

ORIGINS = ("public_list", "variation", "combination")
LIMIT_DAYS = 210
_TRIES = 100
_WINDOW_SCALES = (0.5, 0.75, 1.5, 2.0)
_TRAINING_SCALES = (0.75, 1.5)
_DECAY_DAYS = (3, 5, 10)
_PERIODS = frozenset(
    {
        "correlation",
        "covariance",
        "decay_linear",
        "delay",
        "ema",
        "mean",
        "stddev",
        "sum",
        "ts_max",
        "ts_min",
        "ts_rank",
    }
)
_SWAPS = {"mean": "decay_linear", "decay_linear": "mean", "sum": "mean"}
_KINDS = ("hyperparameter", "features", "training", "architecture")
# 구조를 바꿀 때 쓰는 처음 설정값. Models.md의 예의 값이다.
_STARTING_PARAMS: Mapping[str, Mapping[str, object]] = MappingProxyType(
    {
        "rank_linear": {},
        "rank_linear_with_average": {"uses_market_trend": False},
        "boosted_trees": {
            "depth": 2,
            "feature_share": 0.8,
            "l2": 1.0,
            "learning_rate": 0.03,
            "max_trees": 200,
            "min_rows_per_leaf": 1000,
            "row_share": 0.7,
        },
        "small_cnn": {
            "dropout": 0.5,
            "filters": 8,
            "learning_rate": 0.001,
            "max_epochs": 20,
            "weight_decay": 0.01,
            "width": 5,
        },
    }
)
# 구조를 바꿀 때 받지 못하는 통계량을 빼는 순서: 넓게 남기는 것부터.
_KEPT_SCOPES = (frozenset({"stock", "universe"}), frozenset({"stock"}), frozenset({"sequence"}))


@dataclass(frozen=True, slots=True, kw_only=True)
class CatalogAlpha:
    """공개 알파 목록의 식을 사람이 식으로 옮겨 고정한 것.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """

    name: str
    choice: PartChoice
    source: str
    priority: int
    note: str = ""
    # 참이면 숙제가 고르지 않는다(예: 공매도 금지로 검사할 날이 없음, Features.md 11.5).
    blocked: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class PastAlpha:
    """지난 검사에서 잰 알파와 그 예측력의 깎은 t값.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """

    choice: PartChoice
    t: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposedAlpha:
    """숙제가 만든 알파 후보.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """

    choice: PartChoice
    origin: str
    parents: tuple[PartChoice, ...]
    change: str
    level: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposedVariant:
    """숙제가 만든 모델 변형 실험.

    @doc: knowledge/semantic/design/Models.md#1311-숙제의-모델-변형
    """

    experiment: Experiment
    kind: str
    width: str
    change: Mapping[str, object] = field(default_factory=dict)
    tries: int = 1


def _formula(
    text: str, source: str, priority: int, name: str, note: str = "", *, blocked: bool = False
) -> CatalogAlpha:
    return CatalogAlpha(
        name=name,
        choice=PartChoice("formula", {"text": canonical_formula(text)}),
        source=source,
        priority=priority,
        note=note,
        blocked=blocked,
    )


_TR = "(max(high,delay(close,1)) - min(low,delay(close,1)))"
_SECTION_5 = "공개 알파 목록 5절"
_WQ = "공개 알파 목록 1.3절(WorldQuant 101)"
_CATALOG = (
    _formula("-ts_max(returns, 20)", _SECTION_5, 1, "lottery_max"),
    _formula("-mean(open/delay(close,1)-1, 20)", _SECTION_5, 2, "overnight_return"),
    _formula("-(delay(close,20)/delay(close,40)-1)", _SECTION_5, 3, "second_month_reversal"),
    _formula("close/ts_max(high,120)", _SECTION_5, 4, "high_proximity", "원래 250일을 120일로 줄인 변형"),
    _formula("log(mean(volume,5)/mean(volume,60))", _SECTION_5, 5, "volume_shock"),
    _formula(
        "ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)",
        _SECTION_5,
        6,
        "volume_reversal",
        "Alpha#43의 adv20을 거래량 평균으로, delta를 수익률로 고친 것",
    ),
    _formula("-correlation(close, volume, 10)", _SECTION_5, 7, "price_volume_correlation"),
    _formula("-mean((close-low)/(high-low), 5)", _SECTION_5, 8, "close_location"),
    _formula(f"-(mean({_TR},5)/mean({_TR},60))", _SECTION_5, 9, "range_contraction"),
    _formula(
        "(close-delay(close,60)) / sum(abs(delta(close,1)),60)", _SECTION_5, 10, "trend_straightness"
    ),
    _formula(
        "(close-open)/(high-low)",
        _WQ,
        11,
        "alpha_101",
        "가격에 0.001을 더하는 것은 단위가 섞여 뺌. 고가=저가인 날은 빈값",
    ),
    _formula(
        "-rank(open/delay(high,1)-1) * rank(open/delay(close,1)-1) * rank(open/delay(low,1)-1)",
        _WQ,
        12,
        "alpha_020",
        "가격의 차이를 비율로 바꿈(목록 1.2절의 함정 1)",
    ),
    _formula(
        "sign(delta(volume,1)) * (-returns)",
        _WQ,
        13,
        "alpha_012",
        "-delta(close,1)을 -returns로 바꿈(가격 단위)",
    ),
    _formula("-ts_rank(rank(low),9)", _WQ, 14, "alpha_004"),
    _formula(
        "(2 * (max(sign(ts_min(returns,5)),0) + max(sign(-ts_max(returns,5)),0)) - 1) * returns",
        _WQ,
        15,
        "alpha_009",
        "조건을 sign과 max로 적고 delta(close,1)을 returns로 바꿈",
    ),
    _formula(
        "-correlation(rank(log(volume/delay(volume,2))), rank((close-open)/open), 6)",
        _WQ,
        16,
        "alpha_002",
        "delta(log(volume),2)를 log(volume/delay(volume,2))로 적음",
    ),
    _formula("-correlation(open, volume, 10)", _WQ, 17, "alpha_006"),
    _formula(
        "rank((1-rank(stddev(returns,2)/stddev(returns,5))) + (1-rank(returns)))",
        _WQ,
        18,
        "alpha_034",
        "delta(close,1)을 returns로 바꿈",
    ),
    _formula(
        "-rank(stddev(high,10)/mean(high,10)) * correlation(high,volume,10)",
        _WQ,
        19,
        "alpha_040",
        "stddev(high,10)을 평균으로 나눠 가격 단위를 없앰",
    ),
    _formula(
        "-delta(((close-low)-(high-close))/(close-low), 9)",
        _WQ,
        20,
        "alpha_053",
        "원래 delay-0. 종가=저가인 날은 빈값",
    ),
    _formula(
        "-correlation(rank((close-ts_min(low,12))/(ts_max(high,12)-ts_min(low,12))), rank(volume), 6)",
        _WQ,
        21,
        "alpha_055",
    ),
)


def alpha_catalog() -> tuple[CatalogAlpha, ...]:
    """공개 알파 목록의 식을 옮긴 고정 목록. 우선순위 순서다.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """
    return _CATALOG


NEW_DATA = "new_data"
_SHORT_BAN = "공매도 금지 구간이 열린 구간의 대부분이라 미룸(Features.md 11.3)"
_NEW_DATA = (
    _formula("sum(foreign_net,20)/sum(delay(volume,1),20)", NEW_DATA, 1, "F1_foreign_flow_20"),
    _formula("sum(foreign_net,5)/sum(delay(volume,1),5)", NEW_DATA, 2, "F2_foreign_flow_5"),
    _formula("sum(institution_net,20)/sum(delay(volume,1),20)", NEW_DATA, 3, "F3_institution_flow_20"),
    _formula("sum(individual_net,20)/sum(delay(volume,1),20)", NEW_DATA, 4, "F4_individual_flow_20"),
    _formula("sum(pension_net,60)/sum(delay(volume,1),60)", NEW_DATA, 5, "F5_pension_flow_60"),
    _formula(
        "sum(short_volume,20)/sum(delay(volume,1),20)", NEW_DATA, 6, "B1_short_share_20", _SHORT_BAN, blocked=True
    ),
    _formula(
        "sum(short_volume,5)/sum(delay(volume,1),5) - sum(short_volume,60)/sum(delay(volume,1),60)",
        NEW_DATA,
        7,
        "B2_short_surge",
        _SHORT_BAN,
        blocked=True,
    ),
    _formula("credit_ratio", NEW_DATA, 8, "C1_credit_ratio"),
    _formula(
        "(credit_balance-delay(credit_balance,20))/mean(delay(volume,3),60)", NEW_DATA, 9, "C2_credit_change_20"
    ),
    _formula("lending_balance/mean(delay(volume,3),60)", NEW_DATA, 10, "L1_lending_days"),
    _formula(
        "(lending_balance-delay(lending_balance,20))/mean(delay(volume,3),60)", NEW_DATA, 11, "L2_lending_change_20"
    ),
    _formula(
        "rank(sum(foreign_net,5)/sum(delay(volume,1),5)) * rank(-(delay(close,1)/delay(close,6)-1))",
        NEW_DATA,
        12,
        "X1_foreign_buying_dip",
    ),
    _formula(
        "correlation(individual_net/delay(volume,1), delay(returns,1), 20)", NEW_DATA, 13, "X2_individual_chasing"
    ),
)


FUNDAMENTALS = "fundamentals"
_FUNDAMENTALS_WAIT = "분기 재무가 채워질 때까지 막음(Features.md 12.8)"
_FUNDAMENTALS = tuple(
    CatalogAlpha(
        name=name,
        choice=PartChoice("fundamental", {"name": key}),
        source=FUNDAMENTALS,
        priority=priority,
        note=_FUNDAMENTALS_WAIT,
        blocked=True,
    )
    for priority, (key, name) in enumerate(
        (
            ("p1", "P1_operating_profitability"),
            ("p2", "P2_quarterly_roe"),
            ("e1", "E1_earnings_surprise"),
            ("e2", "E2_revenue_surprise"),
            ("g1", "G1_asset_growth"),
        ),
        start=1,
    )
)


def fundamentals_catalog() -> tuple[CatalogAlpha, ...]:
    """분기 재무로 만든 통계량 다섯(Features.md 12.1)의 계열 fundamentals. 자료가 채워질 때까지 모두 막았다.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """
    return _FUNDAMENTALS


def new_data_catalog() -> tuple[CatalogAlpha, ...]:
    """시세 밖의 자료로 만든 통계량 13개(Features.md 11.4)의 계열 new_data. 공매도 둘은 막아 두었다.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    @doc: knowledge/semantic/design/Features.md#115-시험의-차례
    """
    return _NEW_DATA


def alpha_key(choice: PartChoice, horizon_days: int) -> str:
    """알파 하나의 열쇠: 맞춘 식과 예측 기간. 검사 기록의 후보 열쇠와 같은 글이다.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """
    document = {
        "feature": {"name": choice.name, "params": dict(choice.params)},
        "horizon_days": horizon_days,
    }
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# 식의 나무. 하나로 맞춘 글(canonical_formula)만 읽는다.
type _Tree = tuple

_TOKEN = re.compile(r"\s*(-?\d+(?:\.\d+)?|[a-z_]+|[-+*/(),])")


def _read(text: str) -> _Tree:
    tokens = _TOKEN.findall(text)
    position = 0

    def take() -> str:
        nonlocal position
        position += 1
        return tokens[position - 1]

    def expression() -> _Tree:
        token = take()
        if token == "(":
            items, operators = [expression()], []
            while tokens[position] != ")":
                operators.append(take())
                items.append(expression())
            take()
            if len(set(operators)) != 1:
                raise ValueError(f"unexpected operators {operators} in {text!r}")
            return ("op", operators[0], tuple(items))
        if re.fullmatch(r"-?\d+(?:\.\d+)?", token):
            return ("num", token)
        if position < len(tokens) and tokens[position] == "(":
            take()
            arguments = [expression()]
            while tokens[position] == ",":
                take()
                arguments.append(expression())
            take()
            return ("call", token, tuple(arguments))
        return ("name", token)

    tree = expression()
    if position != len(tokens):
        raise ValueError(f"cannot read {text!r}")
    return tree


def _write(tree: _Tree) -> str:
    kind = tree[0]
    if kind in ("num", "name"):
        return tree[1]
    if kind == "op":
        return "(" + f" {tree[1]} ".join(_write(item) for item in tree[2]) + ")"
    return f"{tree[1]}(" + ", ".join(_write(item) for item in tree[2]) + ")"


def _paths(tree: _Tree, path: tuple[int, ...] = ()) -> list[tuple[tuple[int, ...], _Tree]]:
    found = [(path, tree)]
    if tree[0] in ("op", "call"):
        for number, child in enumerate(tree[2]):
            found.extend(_paths(child, (*path, number)))
    return found


def _replace(tree: _Tree, path: tuple[int, ...], new: _Tree) -> _Tree:
    if not path:
        return new
    children = list(tree[2])
    children[path[0]] = _replace(children[path[0]], path[1:], new)
    return (tree[0], tree[1], tuple(children))


def _is_period(tree: _Tree) -> bool:
    return tree[0] == "call" and tree[1] in _PERIODS and tree[2][-1][0] == "num"


def _days_of(tree: _Tree) -> int:
    return int(tree[2][-1][1])


def _with_days(tree: _Tree, days: int) -> _Tree:
    return ("call", tree[1], (*tree[2][:-1], ("num", str(days))))


def _simple_changes(tree: _Tree) -> list[tuple[str, _Tree]]:
    """5.2의 변형 하나씩: 창 길이와 연산자 바꾸기."""
    changes = []
    for path, node in _paths(tree):
        if _is_period(node):
            days = _days_of(node)
            for scale in _WINDOW_SCALES:
                new_days = max(2, math.floor(days * scale))
                if new_days != days:
                    changes.append(
                        (f"window {node[1]} {days}->{new_days}", _replace(tree, path, _with_days(node, new_days)))
                    )
            if node[1] in _SWAPS:
                swapped = ("call", _SWAPS[node[1]], node[2])
                changes.append((f"operator {node[1]}->{swapped[1]}", _replace(tree, path, swapped)))
            if node[1] in ("ts_max", "ts_min"):
                other = "ts_min" if node[1] == "ts_max" else "ts_max"
                flipped = ("op", "*", (("num", "-1"), ("call", other, node[2])))
                changes.append((f"operator {node[1]}->-{other}", _replace(tree, path, flipped)))
        if node[0] == "call" and node[1] == "rank":
            changes.append(("unwrap rank", _replace(tree, path, node[2][0])))
        elif node[0] in ("call", "op") and node[1] != "rank":
            changes.append((f"wrap rank around {node[1]}", _replace(tree, path, ("call", "rank", (node,)))))
    return changes


def _new_operator_changes(tree: _Tree) -> list[tuple[str, _Tree]]:
    """단계 2의 새 연산자 묶음: decay_linear로 감싸기, mean을 stddev로."""
    changes = [
        (f"wrap decay_linear {days}", ("call", "decay_linear", (tree, ("num", str(days)))))
        for days in _DECAY_DAYS
    ]
    for path, node in _paths(tree):
        if _is_period(node) and node[1] == "mean" and _days_of(node) >= 2:
            changes.append(("operator mean->stddev", _replace(tree, path, ("call", "stddev", node[2]))))
    return changes


def _text(choice: PartChoice) -> str:
    return str(choice.params["text"])


class _AlphaPicker:
    def __init__(
        self,
        screened_keys: frozenset[str],
        horizon_days: int,
        answer_days: int,
        limit_days: int,
        rng: random.Random,
    ) -> None:
        self.used = set(screened_keys)
        self.horizon_days = horizon_days
        self.answer_days = answer_days
        self.limit_days = limit_days
        self.rng = rng
        self.proposed: list[ProposedAlpha] = []

    def accept_part(self, choice: PartChoice, change: str) -> bool:
        """식이 아닌 부품의 카탈로그 알파. 설정값 검사(막음 포함)를 지나고 열쇠가 새롭고 상한 안이면 더한다."""
        part = cast(Feature, find_part(PartKind.FEATURE, choice.name))
        try:
            params = part.normalize(choice.params)
        except ValueError:
            return False
        if part.window(params) + self.answer_days > self.limit_days:
            return False
        choice = PartChoice(choice.name, dict(params))
        key = alpha_key(choice, self.horizon_days)
        if key in self.used:
            return False
        self.used.add(key)
        self.proposed.append(ProposedAlpha(choice=choice, origin="public_list", parents=(), change=change, level=1))
        return True

    def accept(self, text: str, origin: str, parents: tuple[PartChoice, ...], change: str, level: int) -> bool:
        """열쇠가 새롭고 210일 상한 안이면 더한다."""
        try:
            canonical = canonical_formula(text)
            formula = parse_formula(canonical)
            require_unblocked(formula)
        except ValueError:
            # FormulaError도 ValueError다. 막은 입력을 읽는 식은 내지 않는다.
            return False
        window = formula.window
        if window + self.answer_days > self.limit_days:
            return False
        choice = PartChoice("formula", {"text": canonical})
        key = alpha_key(choice, self.horizon_days)
        if key in self.used:
            return False
        self.used.add(key)
        self.proposed.append(
            ProposedAlpha(choice=choice, origin=origin, parents=parents, change=change, level=level)
        )
        return True


def propose_alphas(
    catalog: Sequence[CatalogAlpha],
    screened_keys: frozenset[str] | set[str],
    past_alphas: Sequence[PastAlpha],
    *,
    count: int,
    sources: Mapping[str, float],
    level: int,
    horizon_days: int,
    seed: int | str,
    overlaps: Mapping[frozenset[str], float] | None = None,
    answer_days: int | None = None,
    limit_days: int = LIMIT_DAYS,
) -> tuple[ProposedAlpha, ...]:
    """5.1~5.3대로 알파 후보 count개까지를 고른다. 같은 입력과 씨앗이면 같다.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """
    _require_count(count, "count")
    if count < 1:
        raise ValueError(f"count must be at least 1, got {count}")
    _require_count(horizon_days, "horizon_days")
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 3:
        raise ValueError(f"level must be 1, 2 or 3, got {level!r}")
    weights = _weights(sources, ("public_list", "variation"), "sources")
    rng = random.Random(seed)
    picker = _AlphaPicker(
        frozenset(screened_keys),
        horizon_days,
        horizon_days if answer_days is None else answer_days,
        limit_days,
        rng,
    )
    formulas = [item for item in past_alphas if item.choice.name == "formula"]
    new_method = count // 2 if level >= 2 else 0
    if level == 2:
        _vary(picker, formulas, new_method, two=True)
    elif level == 3:
        _combine(picker, formulas, new_method, overlaps or {})
    rest = count - len(picker.proposed)
    public_share = weights["public_list"] / (weights["public_list"] + weights["variation"])
    public = round(rest * public_share)
    _public(picker, catalog, public)
    _vary(picker, formulas, count - len(picker.proposed), two=False)
    # 한쪽이 모자라면 다른 쪽에서 채운다.
    _public(picker, catalog, count - len(picker.proposed))
    return tuple(picker.proposed)


def _public(picker: _AlphaPicker, catalog: Sequence[CatalogAlpha], wanted: int) -> None:
    target = len(picker.proposed) + max(wanted, 0)
    for item in sorted(catalog, key=lambda entry: entry.priority):
        if len(picker.proposed) >= target:
            return
        if item.blocked:
            continue
        if item.choice.name != "formula":
            picker.accept_part(item.choice, f"catalog {item.name}")
            continue
        picker.accept(_text(item.choice), "public_list", (), f"catalog {item.name}", 1)


def _pick_weighted(rng: random.Random, items: Sequence[PastAlpha]) -> PastAlpha:
    weights = [abs(item.t) for item in items]
    if not any(weights):
        return items[rng.randrange(len(items))]
    return rng.choices(items, weights=weights)[0]


def _vary(picker: _AlphaPicker, bases: Sequence[PastAlpha], wanted: int, *, two: bool) -> None:
    if not bases:
        return
    target = len(picker.proposed) + max(wanted, 0)
    tries = 0
    while len(picker.proposed) < target and tries < _TRIES * max(wanted, 1):
        tries += 1
        base = _pick_weighted(picker.rng, bases)
        try:
            tree = _read(_text(base.choice))
        except (ValueError, IndexError):
            continue
        first = _new_operator_changes(tree) if two else _simple_changes(tree)
        if not first:
            continue
        change, tree = first[picker.rng.randrange(len(first))]
        if two:
            second = _simple_changes(tree)
            if not second:
                continue
            more, tree = second[picker.rng.randrange(len(second))]
            change = f"{change}; {more}"
        picker.accept(_write(tree), "variation", (base.choice,), change, 2 if two else 1)


_COMBINATIONS = (
    ("rank product", "(rank({a}) * rank({b}))"),
    ("rank difference", "(rank({a}) + (-1 * rank({b})))"),
    ("sign switch", "(sign({b}) * {a})"),
)


def _combine(
    picker: _AlphaPicker,
    bases: Sequence[PastAlpha],
    wanted: int,
    overlaps: Mapping[frozenset[str], float],
) -> None:
    if len(bases) < 2:
        return
    target = len(picker.proposed) + max(wanted, 0)
    tries = 0
    while len(picker.proposed) < target and tries < _TRIES * max(wanted, 1):
        tries += 1
        first = _pick_weighted(picker.rng, bases)
        others = [
            item
            for item in bases
            if item.choice != first.choice
            and abs(overlaps.get(frozenset({_column(first.choice), _column(item.choice)}), 0.0)) < 0.7
        ]
        if not others:
            continue
        second = _pick_weighted(picker.rng, others)
        name, pattern = _COMBINATIONS[picker.rng.randrange(len(_COMBINATIONS))]
        text = pattern.format(a=_text(first.choice), b=_text(second.choice))
        picker.accept(text, "combination", (first.choice, second.choice), name, 3)


def _column(choice: PartChoice) -> str:
    return cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)


def propose_variants(
    base: Experiment,
    *,
    count: int,
    width: str,
    kinds: Mapping[str, float],
    architectures: Sequence[str],
    extra_features: Sequence[PartChoice],
    seed: int | str,
    known_ids: frozenset[str] | set[str],
) -> tuple[ProposedVariant, ...]:
    """6절대로 바탕 실험을 바꾼 변형 count개까지. 같은 입력과 씨앗이면 같다.

    @doc: knowledge/semantic/design/Models.md#1311-숙제의-모델-변형
    """
    if not isinstance(base, Experiment):
        raise TypeError(f"base must be Experiment, got {type(base).__name__}")
    _require_count(count, "count")
    if width not in ("small", "wide"):
        raise ValueError(f"width must be 'small' or 'wide', got {width!r}")
    weights = _weights(kinds, _KINDS, "kinds")
    if width == "small":
        weights = {kind: weight for kind, weight in weights.items() if kind != "architecture"}
        if not any(weights.values()):
            raise ValueError("small width needs a kind other than architecture")
    rng = random.Random(seed)
    seen = set(known_ids) | {base.id}
    result = []
    for _ in range(count):
        for tries in range(1, _TRIES + 1):
            kind = rng.choices(list(weights), weights=list(weights.values()))[0]
            made = _make_variant(base, kind, width, architectures, extra_features, rng)
            if made is None:
                continue
            experiment, change = made
            if experiment.id in seen:
                continue
            seen.add(experiment.id)
            result.append(
                ProposedVariant(
                    experiment=experiment,
                    kind=kind,
                    width=width,
                    change=MappingProxyType(change),
                    tries=tries,
                )
            )
            break
    return tuple(result)


def _make_variant(
    base: Experiment,
    kind: str,
    width: str,
    architectures: Sequence[str],
    extra_features: Sequence[PartChoice],
    rng: random.Random,
) -> tuple[Experiment, dict[str, object]] | None:
    times = 1 if width == "small" else rng.choice((2, 3))
    experiment, change = base, {}
    try:
        if kind == "architecture":
            return _switch_architecture(base, architectures, rng)
        for _ in range(times):
            step = {
                "hyperparameter": _change_hyperparameter,
                "features": lambda e, r: _change_features(e, extra_features, r),
                "training": _change_training,
            }[kind](experiment, rng)
            if step is None:
                return None
            experiment, more = step
            # 넓은 변형은 서로 다른 곳을 바꾼다.
            if set(more) & set(change):
                return None
            change.update(more)
    except ValueError:
        return None
    return experiment, change


def _change_hyperparameter(
    experiment: Experiment, rng: random.Random
) -> tuple[Experiment, dict[str, object]] | None:
    part = find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    params = dict(experiment.architecture.params)
    if not params:
        return None
    name = rng.choice(sorted(params))
    new = _moved(part.parameters[name], params[name], rng)
    if new is None or new == params[name]:
        return None
    params[name] = new
    changed = replace(experiment, architecture=PartChoice(experiment.architecture.name, params))
    return changed, {f"architecture.{name}": [experiment.architecture.params[name], new]}


def _moved(spec: ParameterSpec, value: object, rng: random.Random) -> object | None:
    """설정값 하나를 범위 안에서 한 칸 옮긴다."""
    if spec.type is bool:
        return not value
    if spec.type is str:
        if not spec.choices:
            return None
        index = spec.choices.index(value) + rng.choice((-1, 1))
        return spec.choices[index] if 0 <= index < len(spec.choices) else None
    if spec.type is int:
        new: float = int(value) + rng.choice((-1, 1))  # type: ignore[call-overload]
    else:
        new = float(value) * rng.choice((0.75, 1.25))  # type: ignore[arg-type]
        new = float(f"{new:.6g}")
    if spec.minimum is not None and new < spec.minimum:
        return None
    if spec.maximum is not None and new > spec.maximum:
        return None
    return new


def _change_features(
    experiment: Experiment, extra_features: Sequence[PartChoice], rng: random.Random
) -> tuple[Experiment, dict[str, object]] | None:
    features = list(experiment.features)
    action = rng.choice(("remove", "add", "window"))
    if action == "remove":
        if len(features) < 2:
            return None
        removed = features.pop(rng.randrange(len(features)))
        change: dict[str, object] = {"features.remove": _document(removed)}
    elif action == "add":
        present = {_key(choice) for choice in features}
        candidates = [choice for choice in extra_features if _key(choice) not in present]
        if not candidates:
            return None
        added = candidates[rng.randrange(len(candidates))]
        features.append(added)
        change = {"features.add": _document(added)}
    else:
        index = rng.randrange(len(features))
        made = _rewindowed(features[index], rng)
        if made is None:
            return None
        change = {"features.window": [_document(features[index]), _document(made)]}
        features[index] = made
    return replace(experiment, features=tuple(features)), change


def _rewindowed(choice: PartChoice, rng: random.Random) -> PartChoice | None:
    """통계량 하나의 창 길이를 5.2처럼 바꾼다."""
    scale = rng.choice(_WINDOW_SCALES)
    if choice.name == "formula":
        tree = _read(_text(choice))
        periods = [(path, node) for path, node in _paths(tree) if _is_period(node)]
        if not periods:
            return None
        path, node = periods[rng.randrange(len(periods))]
        days = max(2, math.floor(_days_of(node) * scale))
        return PartChoice("formula", {"text": _write(_replace(tree, path, _with_days(node, days)))})
    numbers = sorted(
        name
        for name, value in choice.params.items()
        if isinstance(value, int) and not isinstance(value, bool) and name.endswith("days") and value > 0
    )
    if not numbers:
        return None
    name = rng.choice(numbers)
    value = int(choice.params[name])
    new = max(1, math.floor(value * scale))
    if new == value:
        return None
    return PartChoice(choice.name, {**choice.params, name: new})


def _change_training(
    experiment: Experiment, rng: random.Random
) -> tuple[Experiment, dict[str, object]] | None:
    name = rng.choice(("training_days", "validation_days"))
    value = getattr(experiment, name)
    new = math.floor(value * rng.choice(_TRAINING_SCALES))
    if new == value:
        return None
    return replace(experiment, **{name: new}), {name: [value, new]}


def _switch_architecture(
    experiment: Experiment, architectures: Sequence[str], rng: random.Random
) -> tuple[Experiment, dict[str, object]] | None:
    others = [
        name for name in architectures
        if name != experiment.architecture.name and name in _STARTING_PARAMS
    ]
    if not others:
        return None
    name = rng.choice(others)
    architecture = PartChoice(name, dict(_STARTING_PARAMS[name]))
    change: dict[str, object] = {"architecture": [experiment.architecture.name, name]}
    try:
        return replace(experiment, architecture=architecture), change
    except ValueError:
        pass
    # 그 구조가 받지 못하는 종류의 통계량을 뺀다.
    for scopes in _KEPT_SCOPES:
        features = tuple(
            choice
            for choice in experiment.features
            if cast(Feature, find_part(PartKind.FEATURE, choice.name)).scope.value in scopes
        )
        if not features or features == experiment.features:
            continue
        try:
            changed = replace(experiment, architecture=architecture, features=features)
        except ValueError:
            continue
        removed = [_document(choice) for choice in experiment.features if choice not in features]
        return changed, {**change, "features.remove": removed}
    return None


def _key(choice: PartChoice) -> tuple[str, str]:
    return choice.normalized(PartKind.FEATURE).sort_key


def _document(choice: PartChoice) -> dict[str, object]:
    return {"name": choice.name, "params": dict(choice.params)}


def _weights(values: Mapping[str, float], names: Sequence[str], label: str) -> dict[str, float]:
    if not isinstance(values, Mapping):
        raise TypeError(f"{label} must be a mapping, got {type(values).__name__}")
    unknown = set(values) - set(names)
    if unknown:
        raise ValueError(f"{label} has unknown keys {sorted(unknown)}")
    weights = {}
    for name in names:
        weight = values.get(name, 0.0)
        if isinstance(weight, bool) or not isinstance(weight, int | float) or not math.isfinite(weight) or weight < 0:
            raise ValueError(f"{label}.{name} must be a number of at least 0, got {weight!r}")
        weights[name] = float(weight)
    if not any(weights.values()):
        raise ValueError(f"{label} must have a positive weight")
    return weights


def _require_count(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must not be negative, got {value}")
