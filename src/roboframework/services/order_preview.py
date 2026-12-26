"""승인 요청 메시지: 주문 명령이 쓴 미리 보기 파일로 주문 목록과 요약을 만든다.

경고는 정해진 규칙으로만 만들고 LLM은 쓰지 않는다.

@doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
"""

import io
import json
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.market import Market
from roboframework.services.targets import full_history_notes, used_attempt
from roboframework.storage import MasterFileStore, StorageError

PREVIEW_FORMAT = "roboframework.order-preview"
PREVIEW_VERSION = 1
# 텔레그램 한 메시지는 4,096자다. 버튼과 머리줄의 자리를 남긴다.
MESSAGE_LIMIT = 3500
TOP_ORDERS = 5
UNFILLED_NAMES = 5
# 요약에 하나씩 적는 막힌 주문과 문제의 수. 나머지는 "외 n건"이다.
LISTED_BLOCKED = 5
LISTED_ISSUES = 5
DEFAULT_TAG = "[매매]"
LEFTOVER_WARNING = Decimal("0.05")
STALE_PRICE_DAYS = 5
RULE_NOTE = "목표: 1층 예측과 고정 규칙으로 정했다."
# 1층이 "없음"인 날(13.7.4)의 목표 방법.
# @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
CASH_NOTE = "목표: 쓰는 예측 모델이 없어 현금만 든다. 들고 있는 종목은 모두 파는 것이 목표다."
# 1층이 없다고 적혔는데 시도 번호나 종목이 남은 파일. 어느 쪽으로 정했다고 꾸미지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
BROKEN_CASH_NOTE = "목표: 목표 파일이 깨져 어떻게 정했는지 모른다. 쓰는 예측 모델이 없다고 적혔는데 시도 번호나 종목이 있다."
# 학습하지 않는 규칙(allocation.rule)의 쉬운 이름. 모르는 규칙은 이름 없이 적는다.
# @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
RULE_NAMES = {
    "equal_weight": "포트폴리오마다 같은 몫을 주는 규칙",
    "inverse_volatility": "덜 흔들리는 포트폴리오에 더 주는 규칙",
}
# 아침 목록(13.5.2)의 첫 줄과 끝 줄.
LIST_FIRST_LINE = "오늘은 이렇게 주문해요. 답이 없으면 개장 1분 뒤에 이대로 주문해요."
LIST_LAST_LINES = (
    "아직 글로는 바꿀 수 없어요.",
    "지금 막으려면 /halt(/resume까지 이어져요). "
    "자동 투자를 멈추려면 /auto off(주문 전에 닿으면 오늘 주문도 멈추고, 다시 켤 때까지 이어져요).",
)

_SIDES = {"buy": "매수", "sell": "매도"}
# 주문 명령이 적는 못 사는 까닭(EngineTrading.md 9.8).
UNFILLED_REASONS = {
    "below_skip_threshold": "비중이 작아 건너뜀",
    "below_one_share": "1주 값이 배정 금액보다 큼",
    "budget_short": "돈이 모자람",
}
# 마스터 파일의 줄: 단축 코드 9자, 표준 코드 12자, 이름, 고정 길이 꼬리(Connectors.md 6.11.3).
_NAME_START = 21
_MASTER_TAILS = {"kospi_code.mst": 227, "kosdaq_code.mst": 221}


class PreviewError(Exception):
    """미리 보기 파일이 없거나 읽을 수 없거나 모양이 틀리다. 메시지는 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewOrder:
    """미리 보기의 주문 하나.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """

    symbol: str
    side: str
    quantity: Decimal
    price: Decimal
    amount: Decimal
    held_before: Decimal
    approved: bool
    reasons: tuple[str, ...]
    target_weight: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Unfilled:
    """목표 비중은 있는데 주문이 없는 종목.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """

    symbol: str
    target_weight: Decimal
    allotted: Decimal
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderPreview:
    """주문 명령의 `roboframework.order-preview` v1.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """

    day: date
    price_day: date
    attempt: str
    equity: Decimal
    cash_after: Decimal
    target_cash: Decimal
    orders: tuple[PreviewOrder, ...]
    unfilled: tuple[Unfilled, ...]
    issues: tuple[str, ...]
    cash_before: Decimal | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviousDay:
    """전날 회차: 그날, 그 회차의 평가금액, 그 뒤의 입출금 합.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """

    day: date
    equity: Decimal
    transfers: Decimal


def read_previous_day(journal_file: Path, day: date) -> PreviousDay | None:
    """주문 기록에서 day보다 앞선 마지막 회차와 그 뒤의 입출금을 읽는다. 없거나 읽을 수 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    runs: dict[str, tuple[date, str]] = {}
    equities: dict[str, Decimal] = {}
    transfers: list[tuple[str, Decimal]] = []
    try:
        with journal_file.open(encoding="utf-8") as stream:
            for line in stream:
                if not any(kind in line for kind in ('"run_started"', '"account_state"', '"transfer"')):
                    continue
                record = json.loads(line)
                kind = record.get("type") if isinstance(record, dict) else None
                if kind == "run_started":
                    runs[str(record["run"])] = (date.fromisoformat(record["day"]), str(record["at"]))
                elif kind == "account_state":
                    equities.setdefault(str(record["run"]), Decimal(str(record["state"]["equity"])))
                elif kind == "transfer":
                    transfers.append((str(record["at"]), Decimal(str(record["amount"]))))
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, ArithmeticError):
        return None
    # 깨진 시각, 시간대가 없는 시각, 숫자가 아닌 값(NaN 등)을 만나면 그 줄들만 빼도록 None이다.
    try:
        earlier = [
            (run_day, _moment(at), run) for run, (run_day, at) in runs.items() if run_day < day and run in equities
        ]
        if not earlier:
            return None
        run_day, after, run = max(earlier, key=lambda item: (item[0], item[1]))
        moved = sum((amount for at, amount in transfers if _moment(at) > after), Decimal(0))
        equity = equities[run]
        if not (equity.is_finite() and moved.is_finite() and equity > 0):
            return None
    except (ValueError, TypeError, ArithmeticError):
        return None
    return PreviousDay(day=run_day, equity=equity, transfers=moved)


def _moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"time {text!r} has no time zone")
    return moment


def read_preview(path: Path, day: date) -> OrderPreview:
    """그날의 미리 보기 파일을 읽는다. 없거나 틀리면 까닭을 담은 PreviewError다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PreviewError(f"미리 보기 파일 {path}이 없음") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreviewError(f"미리 보기 파일 {path}을 읽을 수 없음: {type(error).__name__}") from None
    if not isinstance(content, dict):
        raise PreviewError("미리 보기가 JSON 객체가 아님")
    if content.get("format") != PREVIEW_FORMAT or content.get("format_version") != PREVIEW_VERSION:
        raise PreviewError(
            f"미리 보기 형식이 {PREVIEW_FORMAT} v{PREVIEW_VERSION}이 아님: "
            f"{content.get('format')!r} v{content.get('format_version')!r}"
        )
    preview = OrderPreview(
        day=_day(content, "day"),
        price_day=_day(content, "price_day"),
        attempt="알 수 없음" if content.get("attempt") is None else str(content["attempt"]),
        equity=_number(content, "equity"),
        cash_after=_number(content, "cash_after"),
        cash_before=_number(content, "cash_before"),
        target_cash=_number(content, "target_cash"),
        orders=tuple(_order(item) for item in _list(content, "orders")),
        unfilled=tuple(_unfilled(item) for item in _list(content, "unfilled")),
        issues=tuple(_issue(item) for item in _list(content, "issues")),
    )
    if preview.day != day:
        raise PreviewError(f"미리 보기의 날짜 {preview.day}가 {day}가 아님")
    return preview


def read_names(data_dir: Path | None, day: date) -> dict[str, str]:
    """데이터 폴더의 마스터 파일에서 그날까지 받은 마지막 것의 종목 이름을 읽는다. 못 읽으면 빈 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    names: dict[str, str] = {}
    if data_dir is None or not data_dir.is_dir():
        return names
    store = MasterFileStore(data_dir)
    for file, tail in _MASTER_TAILS.items():
        try:
            days = store.stored_days(Market.KR, file, date.min, day)
            stored = store.read(Market.KR, file, max(days)) if days else None
            if stored is None:
                continue
            with zipfile.ZipFile(io.BytesIO(stored.content)) as archive:
                text = archive.read(file).decode("cp949")
        except (StorageError, OSError, ValueError, KeyError, zipfile.BadZipFile):
            continue
        for line in text.splitlines():
            if len(line) > tail + _NAME_START:
                symbol, name = line[:9].strip(), line[_NAME_START:-tail].strip()
                if symbol and name:
                    names.setdefault(symbol, name)
    return names


def target_method(target_file: Path) -> str:
    """목표를 정한 방법 한 줄. 목표 파일에 `allocation`이 있으면 강화학습 운용 시도와 포트폴리오별 비중이다.

    굳힌 1층 시도가 운용 정책이 배운 시도와 다르면 알리는 줄을 더한다(13.7.3). 1층이 "없음"이면 CASH_NOTE이고, 모든
    날로 다시 배운 목표면 알릴 것이 있을 때 줄을 더한다(13.7.4). 가리키는 파일의 정책이면 그 달을 적는다(13.7.5).
    목표 파일을 읽을 수 없으면 PreviewError다. `allocation`의 모르는 모양은 읽은 데까지만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    try:
        content = json.loads(target_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreviewError(f"목표 파일 {target_file}을 읽을 수 없음: {type(error).__name__}") from None
    if not isinstance(content, dict):
        return RULE_NOTE
    used = used_attempt(content)
    if used.has_no_layer1:
        return CASH_NOTE if used.is_cash else BROKEN_CASH_NOTE
    return "\n".join([_method(content), *(f"주의: {note}" for note in full_history_notes(content))])


def _method(content: Mapping[str, Any]) -> str:
    allocation = content.get("allocation")
    if allocation is None:
        return RULE_NOTE
    if not isinstance(allocation, dict):
        return "목표: 강화학습 운용 시도로 정했다(내용을 읽을 수 없음)."
    number = allocation.get("trial", "?")
    weights = allocation.get("weights")
    pairs = weights.items() if isinstance(weights, dict) else ()
    parts = [f"{name} {_percent_text(weight)}" for name, weight in pairs]
    cash = allocation.get("cash")
    if cash is not None:
        parts.append(f"현금 {_percent_text(cash)}")
    detail = f"({', '.join(parts)})" if parts else ""
    rule = allocation.get("rule")
    is_learned = not isinstance(rule, str) or rule == "grpo"
    used = used_attempt(content)
    if used.is_deployed:
        month = "어느 달의 것인지 모름" if used.month is None else f"{used.month}의 것"
        text = f"목표: 다시 배운 강화학습 정책({month}, 운용 시도 {number}번의 설정)으로 정했다{detail}."
    elif is_learned:
        text = f"목표: 강화학습 운용 시도 {number}번으로 정했다{detail}."
    else:
        name = RULE_NAMES.get(str(rule), "규칙")
        text = f"목표: 학습하지 않고 {name}으로 정했다. 운용 시도 {number}번{detail}."
    if used.is_fixed and used.differs:
        text += (
            f"\n주의: 운용 정책은 1층 시도 {used.learned_on}번으로 배웠는데, "
            f"오늘 예측은 굳힌 시도 {used.attempt}번이다."
        )
    return text


def _percent_text(value: object) -> str:
    try:
        return _percent(Decimal(str(value)))
    except InvalidOperation:
        return str(value)


def order_list_messages(
    preview: OrderPreview, names: Mapping[str, str], *, tag: str = DEFAULT_TAG
) -> list[str]:
    """첫째 메시지: 모든 주문의 목록. 길면 줄 단위로 나눈다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    sells = _by_amount(order for order in preview.orders if order.side == "sell")
    buys = _by_amount(order for order in preview.orders if order.side != "sell")
    head = f"{tag} {preview.day} 주문 목록 (매도 {len(sells)}, 매수 {len(buys)})"
    lines: list[str] = []
    for title, orders in (("매도", sells), ("매수", buys)):
        if orders:
            lines.append(title)
            lines += [f"- {_order_line(order, names)}" for order in orders]
    if not lines:
        lines = ["주문 없음"]
    chunks: list[list[str]] = [[]]
    size = len(head) + 10
    for line in lines:
        if chunks[-1] and size + len(line) + 1 > MESSAGE_LIMIT:
            chunks.append([])
            size = len(head) + 10
        chunks[-1].append(line[: MESSAGE_LIMIT - len(head) - 10])
        size += len(line) + 1
    if len(chunks) == 1:
        return ["\n".join([head, *chunks[0]])]
    return [
        "\n".join([f"{head} ({n}/{len(chunks)})", *chunk]) for n, chunk in enumerate(chunks, 1)
    ]


def summary_message(
    preview: OrderPreview,
    names: Mapping[str, str],
    *,
    nth: int,
    total: int,
    expires_at: datetime,
    method: str = RULE_NOTE,
    listed: int = 1,
    tag: str = DEFAULT_TAG,
    previous: PreviousDay | None = None,
    tail: Sequence[str] = (),
) -> str:
    """둘째 메시지: 승인 버튼과 함께 보낼 요약. 자르지 않고, 한도를 넘으면 PreviewError다.

    `tail`은 끝에 붙일 줄이다(피드백을 켰을 때만, 13.11.1). 비면 지금과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    head = [
        f"{tag} {preview.day} 오늘 주문을 승인할까요? (승인 {nth}/{total}번째 날)",
        f"답할 수 있는 마지막 시각: {expires_at.astimezone(Market.KR.timezone):%H:%M}",
    ]
    return _summary(preview, names, head=head, tail=tail, method=method, listed=listed, previous=previous)


def list_summary_message(
    preview: OrderPreview,
    names: Mapping[str, str],
    *,
    order_at: datetime,
    method: str = RULE_NOTE,
    listed: int = 1,
    tag: str = DEFAULT_TAG,
    previous: PreviousDay | None = None,
    last_lines: Sequence[str] = LIST_LAST_LINES,
) -> str:
    """아침 목록(승인이 필요 없는 날)의 버튼 없는 요약. 몸통은 승인 요청의 요약과 같다.

    자르지 않고, 한도를 넘으면 PreviewError다. `last_lines`는 피드백을 켰을 때 바꾼다(13.11.1).

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    head = [
        f"{tag} {preview.day} {LIST_FIRST_LINE}",
        f"주문 시각: {order_at.astimezone(Market.KR.timezone):%H:%M}",
    ]
    tail = ("", *last_lines)
    return _summary(preview, names, head=head, tail=tail, method=method, listed=listed, previous=previous)


def revised_summary_message(
    preview: OrderPreview,
    names: Mapping[str, str],
    *,
    method: str = RULE_NOTE,
    listed: int = 1,
    tag: str = DEFAULT_TAG,
    previous: PreviousDay | None = None,
) -> str:
    """바뀐 안(피드백의 `-r`)의 요약. 몸통은 승인 요청의 요약과 같고 머리만 다르다. 한도를 넘으면 PreviewError다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    head = [f"{tag} {preview.day} 바꾼 뒤의 주문이에요."]
    return _summary(preview, names, head=head, tail=(), method=method, listed=listed, previous=previous)


def _summary(
    preview: OrderPreview,
    names: Mapping[str, str],
    *,
    head: Sequence[str],
    tail: Sequence[str],
    method: str,
    listed: int,
    previous: PreviousDay | None,
) -> str:
    # 주문 뒤 현금처럼 위험 관리를 통과한 주문만 센다. 막힌 주문은 위험 관리 줄에 따로 적는다.
    passed = [order for order in preview.orders if order.approved]
    buys = [order for order in passed if order.side != "sell"]
    sells = [order for order in passed if order.side == "sell"]
    blocked = [order for order in preview.orders if not order.approved]
    equity = preview.equity
    model_cash = equity * preview.target_cash
    leftover = sum((item.allotted for item in preview.unfilled), Decimal(0))
    kept = _kept_over_target(preview)
    # 원 단위로 적은 줄들의 합이 적은 주문 뒤 현금과 꼭 같도록 그 밖을 반올림한 값들로 셈한다.
    other = _rounded(preview.cash_after) - _rounded(model_cash) - _rounded(leftover) + _rounded(kept)
    rest = "막힌 주문"
    unsold = _rounded(_total([order for order in blocked if order.side == "sell"]))
    if unsold == 0 or other >= 0:
        unsold = Decimal(0)
    else:
        # 막힌 매도 때문에 그 밖이 음수면 따로 적는다(그 밖만으로는 왜 현금이 적은지 알 수 없다).
        other += unsold
        rest = "막힌 매수"
    lines = [
        *head,
        f"앞서 보낸 주문 목록 메시지: {listed}개",
        *_previous_lines(preview, previous, passed, names),
        "",
        f"매수 {len(buys)}종목 {_won(_total(buys))} / 매도 {len(sells)}종목 {_won(_total(sells))}"
        + (" (위험 관리를 통과한 것만)" if blocked else ""),
        f"주문 뒤 현금(어림): {_won(preview.cash_after)} (평가금액 {_won(equity)}의 "
        f"{_percent(_share(preview.cash_after, equity))})",
        f"- {'목표' if method == CASH_NOTE else '모델이 정한'} 현금 {_percent(preview.target_cash)}: {_won(model_cash)}",
        f"- 못 사서 남은 돈: {_won(leftover)}",
        *_kept_lines(kept),
        *([f"- 위험 관리가 막아 팔지 못하는 만큼 덜 들어오는 돈: {_won(-unsold)}"] if unsold else []),
        f"- 그 밖({rest}, 주 단위 나머지, 수수료·세금 등): {_won(other)}",
    ]
    if preview.unfilled:
        weight = sum((item.target_weight for item in preview.unfilled), Decimal(0))
        ranked = sorted(preview.unfilled, key=lambda item: (-item.target_weight, item.symbol))
        shown = ", ".join(_name(item.symbol, names) for item in ranked[:UNFILLED_NAMES])
        more = len(ranked) - UNFILLED_NAMES
        lines.append(
            f"못 사는 종목: {len(ranked)}종목, 목표 비중 {_percent(weight)} "
            f"({shown}{f' 외 {more}' if more > 0 else ''})"
        )
        counts: dict[str, int] = {}
        for item in ranked:
            label = UNFILLED_REASONS.get(item.reason, item.reason or "까닭 없음")
            counts[label] = counts.get(label, 0) + 1
        lines.append("- 까닭: " + ", ".join(f"{label} {n}" for label, n in counts.items()))
    else:
        lines.append("못 사는 종목: 없음")
    if preview.orders:
        lines += ["", "큰 주문:"]
        for n, order in enumerate(_by_amount(preview.orders)[:TOP_ORDERS], 1):
            side = _SIDES.get(order.side, order.side)
            share = _percent(_share(order.amount, equity))
            lines.append(
                f"{n}. {_name(order.symbol, names)} {side} {_won(order.amount)} "
                f"(평가금액의 {share}){_held_change(order)}"
            )
    warnings = _warnings(preview, blocked, leftover)
    if warnings:
        lines += ["", "경고:"] + [f"- {text}" for text in warnings]
    lines += [
        "",
        f"기준가 {preview.price_day} 종가, "
        + ("예측 모델 없음" if method == CASH_NOTE else f"모델 시도 {preview.attempt}"),
        method,
        "",
        f"위험 관리: {len(preview.orders)}건 중 {len(passed)}건 통과, {len(blocked)}건 막힘",
    ]
    for order in blocked[:LISTED_BLOCKED]:
        side = _SIDES.get(order.side, order.side)
        reasons = ", ".join(order.reasons) or "까닭 없음"
        lines.append(f"- {_name(order.symbol, names)} {side}: {reasons}")
    if len(blocked) > LISTED_BLOCKED:
        lines.append(f"- 외 {len(blocked) - LISTED_BLOCKED}건")
    lines += list(tail)
    text = "\n".join(lines)
    if len(text) > MESSAGE_LIMIT:
        # 잘린 요약으로 승인받지 않게 보내지 않는다.
        raise PreviewError(f"요약이 길이 한도({MESSAGE_LIMIT}자)를 넘음")
    return text


def _previous_lines(
    preview: OrderPreview,
    previous: PreviousDay | None,
    passed: Sequence[PreviewOrder],
    names: Mapping[str, str],
) -> list[str]:
    """전날과 달라진 점. 전날 회차가 없으면 넣지 않는다."""
    if previous is None:
        return []
    change = preview.equity - previous.equity - previous.transfers
    rate = f" ({_signed_percent(change / previous.equity)})" if previous.equity > 0 else ""
    line = f"전날({previous.day}) 대비 평가금액: {_signed_won(change)}{rate}"
    if previous.transfers:
        line += f" (입출금 {_signed_won(previous.transfers)}은 빼고 계산)"
    new = [order for order in passed if order.side == "buy" and order.held_before == 0]
    gone = [order for order in passed if order.side == "sell" and order.quantity == order.held_before]
    return [
        "",
        line,
        f"새로 사는 종목: {_symbols(new, names)}",
        f"모두 파는 종목: {_symbols(gone, names)}",
    ]


def _symbols(orders: Sequence[PreviewOrder], names: Mapping[str, str]) -> str:
    if not orders:
        return "0종목"
    ranked = _by_amount(orders)
    shown = ", ".join(_name(order.symbol, names) for order in ranked[:UNFILLED_NAMES])
    more = len(ranked) - UNFILLED_NAMES
    return f"{len(ranked)}종목 ({shown}{f' 외 {more}' if more > 0 else ''})"


def _signed_won(value: Decimal) -> str:
    return ("+" if value > 0 else "") + _won(value)


def _signed_percent(value: Decimal) -> str:
    return ("+" if value > 0 else "") + _percent(value)


def _kept_over_target(preview: OrderPreview) -> Decimal:
    """주문 없이 그대로 두는 보유분이 그 목표 금액보다 얼마나 많은지(적으면 음수). 그만큼 현금이 줄어든다.

    그대로 두는 보유의 금액 = 평가금액 - 주문 전 현금 - 주문이 있는 종목의 주문 전 보유 금액.
    그 목표 금액 = 평가금액 × (1 - 목표 현금 - 주문이 있는 종목과 못 사는 종목의 목표 비중).
    그대로 두는 보유가 없으면 0이다(남는 차이는 그 밖에 든다).
    """
    if preview.cash_before is None:
        return Decimal(0)
    ordered = {order.symbol: order for order in preview.orders}
    held = preview.equity - preview.cash_before - sum(
        (order.held_before * order.price for order in ordered.values()), Decimal(0)
    )
    if held <= 0:
        return Decimal(0)
    weights = sum((order.target_weight for order in ordered.values()), Decimal(0))
    weights += sum((item.target_weight for item in preview.unfilled), Decimal(0))
    return held - preview.equity * (1 - preview.target_cash - weights)


def _kept_lines(kept: Decimal) -> list[str]:
    if _rounded(kept) == 0:
        return []
    if kept > 0:
        return [f"- 목표보다 많지만 차이가 작아 그대로 둔 보유: {_won(-_rounded(kept))}"]
    return [f"- 목표보다 적지만 차이가 작아 그대로 둔 보유: {_won(-_rounded(kept))}"]


def _held_change(order: PreviewOrder) -> str:
    if order.held_before <= 0:
        return ""
    after = order.held_before - order.quantity if order.side == "sell" else order.held_before + order.quantity
    return f" ({_plain(order.held_before)}주 → {_plain(after)}주)"


def _warnings(preview: OrderPreview, blocked: Sequence[PreviewOrder], leftover: Decimal) -> list[str]:
    warnings = []
    if blocked:
        warnings.append(f"위험 관리가 막은 주문 {len(blocked)}건은 승인해도 나가지 않는다.")
    if preview.cash_after < 0:
        warnings.append(f"주문 뒤 현금이 모자랄 수 있다({_won(preview.cash_after)}).")
    if preview.equity > 0 and leftover / preview.equity >= LEFTOVER_WARNING:
        warnings.append(f"못 사서 남은 돈이 평가금액의 {_percent(leftover / preview.equity)}다.")
    age = (preview.day - preview.price_day).days
    if age > STALE_PRICE_DAYS:
        warnings.append(f"기준가가 {age}일 전 것이다.")
    warnings += [f"주문 명령이 알린 문제: {issue}" for issue in preview.issues[:LISTED_ISSUES]]
    if len(preview.issues) > LISTED_ISSUES:
        warnings.append(f"주문 명령이 알린 문제 외 {len(preview.issues) - LISTED_ISSUES}건")
    return warnings


def _order_line(order: PreviewOrder, names: Mapping[str, str]) -> str:
    side = _SIDES.get(order.side, order.side)
    line = f"{_name(order.symbol, names)} {side} {_plain(order.quantity)}주 {_won(order.amount)}"
    line += _held_change(order)
    if not order.approved:
        line += f" [위험 관리가 막음: {', '.join(order.reasons) or '까닭 없음'}]"
    return line


def _by_amount(orders: Any) -> list[PreviewOrder]:
    return sorted(orders, key=lambda order: (-order.amount, order.symbol))


def _total(orders: Sequence[PreviewOrder]) -> Decimal:
    return sum((order.amount for order in orders), Decimal(0))


def _name(symbol: str, names: Mapping[str, str]) -> str:
    name = names.get(symbol)
    return f"{name}({symbol})" if name else symbol


def _rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def _won(value: Decimal) -> str:
    return f"{int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP)):,}원"


def _percent(value: Decimal) -> str:
    return f"{(value * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}%"


def _plain(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _share(part: Decimal, whole: Decimal) -> Decimal:
    return part / whole if whole else Decimal(0)


# ---- 읽기 ----


def _list(content: Mapping[str, Any], name: str) -> list[Any]:
    value = content.get(name, [])
    if not isinstance(value, list):
        raise PreviewError(f"미리 보기의 {name}이 목록이 아님")
    return value


def _mapping(item: object, name: str) -> Mapping[str, Any]:
    if not isinstance(item, dict):
        raise PreviewError(f"미리 보기의 {name} 항목이 객체가 아님")
    return item


def _number(content: Mapping[str, Any], name: str) -> Decimal:
    raw = content.get(name)
    if not isinstance(raw, str):
        raise PreviewError(f"미리 보기의 {name}이 숫자 문자열이 아님")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise PreviewError(f"미리 보기의 {name}={raw!r}이 숫자가 아님") from None
    if not value.is_finite():
        raise PreviewError(f"미리 보기의 {name}={raw!r}이 숫자가 아님")
    return value


def _day(content: Mapping[str, Any], name: str) -> date:
    raw = content.get(name)
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) else date.fromisoformat("")
    except ValueError:
        raise PreviewError(f"미리 보기의 {name}={raw!r}이 날짜가 아님") from None


def _symbol(item: Mapping[str, Any]) -> str:
    symbol = item.get("symbol")
    if not isinstance(symbol, str) or not symbol.strip():
        raise PreviewError("미리 보기의 종목 코드가 없음")
    return symbol.strip()


def _order(item: object) -> PreviewOrder:
    item = _mapping(item, "orders")
    side = item.get("side")
    if side not in _SIDES:
        raise PreviewError(f"미리 보기의 주문 방향 {side!r}이 buy나 sell이 아님")
    reasons = item.get("reasons") or []
    if not isinstance(reasons, list):
        raise PreviewError("미리 보기의 reasons가 목록이 아님")
    return PreviewOrder(
        symbol=_symbol(item),
        side=side,
        quantity=_number(item, "quantity"),
        price=_number(item, "price"),
        amount=_number(item, "amount"),
        held_before=_number(item, "held_before"),
        approved=item.get("approved") is True,
        reasons=tuple(str(reason) for reason in reasons),
        target_weight=_number(item, "target_weight"),
    )


def _unfilled(item: object) -> Unfilled:
    item = _mapping(item, "unfilled")
    return Unfilled(
        symbol=_symbol(item),
        target_weight=_number(item, "target_weight"),
        allotted=_number(item, "allotted"),
        reason=str(item.get("reason", "")),
    )


def _issue(item: object) -> str:
    if isinstance(item, dict):
        parts = (item.get("kind"), item.get("symbol"), item.get("detail"))
        return " ".join(str(part) for part in parts if part)
    return str(item)
