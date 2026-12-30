"""승인 요청 메시지(주문 목록과 요약)의 단위 테스트. 미리 보기 파일과 마스터 파일은 임시 폴더의 가짜다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import io
import json
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.order_preview import (
    BROKEN_CASH_NOTE,
    CASH_NOTE,
    MESSAGE_LIMIT,
    RULE_NOTE,
    PreviewError,
    PreviousDay,
    list_summary_message,
    order_list_messages,
    read_names,
    read_preview,
    read_previous_day,
    revised_summary_message,
    summary_message,
    target_method,
)
from roboframework.storage import MasterFileStore

KST = Market.KR.timezone
DAY = date(2026, 12, 24)
EXPIRES = datetime.combine(DAY, time(9), KST)


def order(symbol: str, side: str, quantity: str, price: str, *, approved: bool = True, reasons: tuple[str, ...] = ()) -> dict:
    """미리 보기의 주문 하나.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    amount = str(int(quantity) * int(price))
    return {
        "symbol": symbol, "side": side, "quantity": quantity, "price": price, "amount": amount,
        "held_before": "0", "target_weight": "0.05", "approved": approved, "reasons": list(reasons),
    }


def preview(orders: list[dict], unfilled: list[dict] | None = None, **changes: object) -> dict:
    """roboframework.order-preview v1 모양의 가짜 미리 보기.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    content = {
        "format": "roboframework.order-preview",
        "format_version": 1,
        "day": DAY.isoformat(),
        "price_day": "2026-12-23",
        "attempt": 33,
        "equity": "10000000",
        "cash_before": "10000000",
        "cash_after": "1500000",
        "target_cash": "0.1",
        "orders": orders,
        "unfilled": unfilled or [],
        "issues": [],
    }
    content.update(changes)
    return content


def _written(tmp_path: Path, content: dict | str) -> Path:
    path = tmp_path / "preview.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def test_reviewed_symbols_appear_in_approval_and_morning_list(tmp_path: Path) -> None:
    """검토로 거래하지 않은 종목은 별도로 알리고 그대로 둔 보유를 단순한 비중 차이라고 말하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    path = _written(tmp_path, preview(
        [], review_holdings=["000001", "000002", "000003", "000004", "000005", "00000A"],
        cash_before="8000000", cash_after="8000000", target_cash="1",
    ))
    read = read_preview(path, DAY)
    assert read.review_holdings == ("000001", "000002", "000003", "000004", "000005", "00000A")

    names = {"000001": "가람"}
    for message in (
        summary_message(read, names, nth=1, total=3, expires_at=EXPIRES),
        list_summary_message(read, names, order_at=EXPIRES),
    ):
        assert "검토 대기 종목: 6종목 (가람(000001), 000002, 000003, 000004, 000005 외 1)" in message
        assert "목표보다 많아도 그대로 둔 보유: -2,000,000원" in message
        assert "차이가 작아" not in message


@pytest.mark.parametrize("symbols", ["000001", ["000001", "000001"], ["1234567"], ["00000?"], [None]])
def test_invalid_reviewed_symbols_are_refused(tmp_path: Path, symbols: object) -> None:
    """검토 종목 목록이 틀리면 불완전한 승인 요청을 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    with pytest.raises(PreviewError, match="review_holdings"):
        read_preview(_written(tmp_path, preview([], review_holdings=symbols)), DAY)


def master_zip(file: str, rows: dict[str, str], tail: int) -> bytes:
    """한국투자증권 마스터 파일 모양의 압축(코드 9자, 표준 코드 12자, 이름, 고정 길이 꼬리).

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    lines = [f"{code:<9}{'KR7' + code + '003':<12}{name}" + "S" * tail for code, name in rows.items()]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(file, "\n".join(lines).encode("cp949"))
    return buffer.getvalue()


def _data_with_names(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    store = MasterFileStore(data)
    received = datetime.combine(DAY, time(8), KST)
    store.write(Market.KR, "kospi_code.mst", master_zip("kospi_code.mst", {"005930": "삼성전자", "000660": "SK하이닉스"}, 227), received)
    store.write(Market.KR, "kosdaq_code.mst", master_zip("kosdaq_code.mst", {"247540": "에코프로비엠"}, 221), received)
    return data


def test_first_day_with_buys_only(tmp_path: Path) -> None:
    """매수만 있는 첫날: 목록은 매수만, 요약은 승인 차례, 마지막 시각, 현금 나눔, 기준가, 방법 한 줄.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    names = read_names(_data_with_names(tmp_path), DAY)
    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "100", "72000"), order("247540", "buy", "10", "150000")])), DAY)

    (listing,) = order_list_messages(loaded, names)
    assert listing == (
        "[매매] 2026-12-24 주문 목록 (매도 0, 매수 2)\n매수\n"
        "- 삼성전자(005930) 매수 100주 7,200,000원\n"
        "- 에코프로비엠(247540) 매수 10주 1,500,000원"
    )
    summary = summary_message(loaded, names, nth=1, total=3, expires_at=EXPIRES, tag="[모의매매]")
    lines = summary.splitlines()
    assert lines[0] == "[모의매매] 2026-12-24 오늘 주문을 승인할까요? (승인 1/3번째 날)"
    assert lines[1] == "답할 수 있는 마지막 시각: 09:00"
    assert lines[2] == "앞서 보낸 주문 목록 메시지: 1개"
    assert "매수 2종목 8,700,000원 / 매도 0종목 0원" in lines
    assert "주문 뒤 현금(어림): 1,500,000원 (평가금액 10,000,000원의 15.0%)" in lines
    assert "- 모델이 정한 현금 10.0%: 1,000,000원" in lines
    assert "- 못 사서 남은 돈: 0원" in lines
    assert "- 그 밖(막힌 주문, 주 단위 나머지, 수수료·세금 등): 500,000원" in lines
    assert "못 사는 종목: 없음" in lines
    assert "1. 삼성전자(005930) 매수 7,200,000원 (평가금액의 72.0%)" in lines
    assert "경고:" not in lines
    assert lines[-4:] == ["기준가 2026-12-23 종가, 모델 시도 33", RULE_NOTE, "", "위험 관리: 2건 중 2건 통과, 0건 막힘"]


def split_sell(quantity: str, price: str, pieces: int, *, held: str, rest: str = "0", reasons: tuple[str, ...] = ()) -> list[dict]:
    """나눠 파는 매도의 미리 보기 항목(통과한 합과, 있으면 막힌 나머지).

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    items = [order("005930", "sell", quantity, price) | {"pieces": pieces}]
    if rest != "0":
        items.append(order("005930", "sell", rest, price, approved=False, reasons=reasons) | {"pieces": 1})
    return [item | {"held_before": held, "target_weight": "0"} for item in items]


def test_a_partly_sold_stock_is_one_line(tmp_path: Path) -> None:
    """하루 한도에 걸려 일부만 파는 종목은 한 종목으로 세고, 오늘 파는 수와 남는 수와 까닭을 적는다. 현금 줄의 합은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    names = read_names(_data_with_names(tmp_path), DAY)
    sells = split_sell("1300", "72000", 13, held="3000", rest="1700", reasons=("order_value", "daily_order_value"))
    orders = [sells[0], order("000660", "sell", "3", "175000") | {"held_before": "3", "target_weight": "0"}, sells[1]]
    content = preview(orders, equity="216525000", cash_before="0", cash_after="94000000", target_cash="1")
    loaded = read_preview(_written(tmp_path, content), DAY)
    previous = PreviousDay(day=date(2026, 12, 23), equity=Decimal(216525000), transfers=Decimal(0))

    (listing,) = order_list_messages(loaded, names)
    assert listing.splitlines() == [
        "[매매] 2026-12-24 주문 목록 (매도 2, 매수 0)", "매도",
        "- 삼성전자(005930) 매도 1300주 93,600,000원 (3000주 → 1700주) [주문 13개로 나눔]"
        " [남는 1700주 122,400,000원은 오늘 못 팖: 하루 금액 한도]",
        "- SK하이닉스(000660) 매도 3주 525,000원 (3주 → 0주)",
    ]
    lines = summary_message(loaded, names, nth=1, total=3, expires_at=EXPIRES, previous=previous).splitlines()
    assert "매수 0종목 0원 / 매도 2종목 94,125,000원 (위험 관리를 통과한 것만)" in lines
    assert "모두 파는 종목: 1종목 (SK하이닉스(000660))" in lines
    assert "- 위험 관리가 막아 팔지 못하는 만큼 덜 들어오는 돈: -122,400,000원" in lines
    assert "- 그 밖(막힌 매수, 주 단위 나머지, 수수료·세금 등): -125,000원" in lines
    assert "- 오늘 다 팔지 못하는 종목이 1개 있다. 다음 거래일에 그날의 보유와 목표로 다시 셈해 이어 판다. 한도를 고치지 않아도 된다." in lines
    assert lines[-3:] == [
        "위험 관리: 2건 중 2건 통과, 0건 막힘", "오늘 다 팔지 못하는 종목: 1종목",
        "- 삼성전자(005930) 오늘 1300주, 남는 1700주(하루 금액 한도)"]


def test_split_sells_only_promise_what_holds(tmp_path: Path) -> None:
    """다 팔리는 나눈 매도에는 남는 수가 없고, 하루 한도가 아닌 까닭이면 이어 판다고 하지 않는다. 모두 막히면 막힌 매도 하나다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    def texts(orders: list[dict]) -> tuple[str, str]:
        loaded = read_preview(_written(tmp_path, preview(orders)), DAY)
        return order_list_messages(loaded, {})[0], summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)

    listing, summary = texts(split_sell("300", "72000", 3, held="300"))
    assert listing.splitlines()[-1] == "- 005930 매도 300주 21,600,000원 (300주 → 0주) [주문 3개로 나눔]"
    assert "다 팔지 못하는" not in summary and "경고" not in summary
    listing, summary = texts(split_sell("100", "72000", 1, held="300", rest="200", reasons=("daily_order_count", "oversell")))
    assert "하루 주문 수 한도, oversell" in listing and "나눔" not in listing
    assert "다 팔지 못하는 종목이 1개 있다." in summary and "이어 판다" not in summary
    halted = split_sell("300", "72000", 3, held="300")[0] | {"approved": False, "reasons": ["halted"]}
    listing, summary = texts([halted])
    assert "(매도 1, 매수 0)" in listing and "[위험 관리가 막음: halted]" in listing
    assert "1건 중 0건 통과, 1건 막힘" in summary


def test_a_single_share_over_the_limit_is_not_put_off(tmp_path: Path) -> None:
    """1주짜리 매도와 매수는 두 한도에 함께 걸려도 이어 판다고 하지 않고, 하루 한도에만 걸린 작은 매도의 글은 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    both = ("order_value", "daily_order_value")
    orders = [order("005930", "sell", "1", "11000000", approved=False, reasons=both),
              order("000660", "buy", "9", "2000000", approved=False, reasons=both),
              order("247540", "sell", "9", "20000", approved=False, reasons=("daily_order_value",))]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)
    (listing,) = order_list_messages(loaded, {})
    assert listing.count("[위험 관리가 막음: order_value, daily_order_value]") == 2
    assert "[위험 관리가 막음: daily_order_value]" in listing
    assert "이어 판다" not in listing + summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)


def test_a_day_of_many_split_sells_still_fits(tmp_path: Path) -> None:
    """현금만 드는 날에 많은 종목이 나뉘어도 요약은 길이 한도에 든다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [item | {"symbol": f"{number:06d}"} for number in range(60) for item in split_sell(
        "100", "72000", 2, held="300", rest="200", reasons=("order_value", "daily_order_value", "daily_order_count"))]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)
    names = {f"{number:06d}": "이름이아주아주긴종목" * 3 for number in range(60)}
    summary = summary_message(loaded, names, nth=1, total=3, expires_at=EXPIRES)
    assert "- 외 55종목" in summary and "오늘 다 팔지 못하는 종목: 60종목" in summary


@pytest.mark.parametrize("pieces", ["2", True, -1, None])
def test_wrong_pieces_are_refused(tmp_path: Path, pieces: object) -> None:
    """`pieces`가 0 이상의 정수가 아니면 메시지를 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    with pytest.raises(PreviewError, match="pieces"):
        read_preview(_written(tmp_path, preview([order("005930", "sell", "1", "1") | {"pieces": pieces}])), DAY)


def test_day_with_sells_lists_sells_first(tmp_path: Path) -> None:
    """매도가 섞인 날: 매도를 먼저, 각각 금액이 큰 차례로 적고 요약에 매도 수와 금액이 있다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    names = read_names(_data_with_names(tmp_path), DAY)
    orders = [order("005930", "buy", "1", "72000"), order("000660", "sell", "3", "175000"), order("247540", "sell", "1", "150000")]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)

    (listing,) = order_list_messages(loaded, names)
    assert listing.splitlines()[:4] == [
        "[매매] 2026-12-24 주문 목록 (매도 2, 매수 1)",
        "매도",
        "- SK하이닉스(000660) 매도 3주 525,000원",
        "- 에코프로비엠(247540) 매도 1주 150,000원",
    ]
    summary = summary_message(loaded, names, nth=2, total=3, expires_at=EXPIRES)
    assert "매수 1종목 72,000원 / 매도 2종목 675,000원" in summary


def test_unfilled_symbols_and_leftover_cash(tmp_path: Path) -> None:
    """못 사는 종목은 수, 목표 비중의 합, 비중이 큰 차례의 이름 다섯과 나머지 수를 적고 남은 돈을 나눠 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    unfilled = [
        {"symbol": f"00{n:04d}", "target_weight": f"0.0{n}", "price": "900000", "allotted": "100000", "reason": "below_one_share"}
        for n in range(1, 8)
    ]
    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "1", "72000")], unfilled, cash_after="2000000")), DAY)

    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert "못 사는 종목: 7종목, 목표 비중 28.0% (000007, 000006, 000005, 000004, 000003 외 2)" in summary
    assert "- 까닭: 1주 값이 배정 금액보다 큼 7" in summary
    assert "- 못 사서 남은 돈: 700,000원" in summary
    assert "- 그 밖(막힌 주문, 주 단위 나머지, 수수료·세금 등): 300,000원" in summary
    assert "- 못 사서 남은 돈이 평가금액의 7.0%다." in summary


def test_blocked_sells_are_told_apart_from_the_rest(tmp_path: Path) -> None:
    """막힌 매도로 그 밖이 음수가 되면 덜 들어오는 돈을 따로 적고, 줄들의 합은 그대로 주문 뒤 현금이다. 그 밖이 음수가
    아니면 막힌 매도가 있어도 앞과 같은 줄이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [
        {**order("005930", "sell", "50", "100000", approved=False, reasons=("daily_order_value",)), "held_before": "50"},
        {**order("000660", "sell", "50", "100000"), "held_before": "50"},
    ]

    def told(cash_after: str, target_cash: str) -> str:
        content = preview(orders, cash_before="0", cash_after=cash_after, target_cash=target_cash)
        loaded = read_preview(_written(tmp_path, content), DAY)
        return summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)

    summary = told("4990000", "1")
    assert "- 위험 관리가 막아 팔지 못하는 만큼 덜 들어오는 돈: -5,000,000원\n" in summary
    assert "- 그 밖(막힌 매수, 주 단위 나머지, 수수료·세금 등): -10,000원" in summary
    assert 10_000_000 - 5_000_000 - 10_000 == 4_990_000
    plain = told("4990000", "0.1")
    assert "덜 들어오는" not in plain and "- 그 밖(막힌 주문, 주 단위 나머지, 수수료·세금 등): 3,990,000원" in plain


def test_symbols_without_names_show_codes_only(tmp_path: Path) -> None:
    """마스터 파일에 없는 종목, 데이터 폴더가 없거나 깨진 마스터 파일이면 코드만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    names = read_names(_data_with_names(tmp_path), DAY)
    loaded = read_preview(_written(tmp_path, preview([order("095570", "buy", "2", "4560")])), DAY)
    assert order_list_messages(loaded, names)[0].endswith("- 095570 매수 2주 9,120원")

    assert read_names(None, DAY) == {}
    assert read_names(tmp_path / "nowhere", DAY) == {}
    broken = tmp_path / "broken"
    MasterFileStore(broken).write(Market.KR, "kospi_code.mst", b"not a zip", datetime.combine(DAY, time(8), KST))
    assert read_names(broken, DAY) == {}
    assert read_names(_data_with_names(tmp_path / "later"), date(2026, 12, 23)) == {}


def test_blocked_orders_are_marked_and_warned(tmp_path: Path) -> None:
    """위험 관리가 막은 주문은 목록에 까닭과 함께 표시하고, 요약의 위험 관리 결과와 경고에 나온다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [order("005930", "buy", "10", "72000"), order("000660", "buy", "100", "175000", approved=False, reasons=("max_order_value",))]
    loaded = read_preview(_written(tmp_path, preview(orders, cash_after="-500000", price_day="2026-12-15", issues=[{"kind": "stale_price", "symbol": "000660", "detail": "old"}])), DAY)

    (listing,) = order_list_messages(loaded, {})
    assert "- 000660 매수 100주 17,500,000원 [위험 관리가 막음: max_order_value]" in listing
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert "위험 관리: 2건 중 1건 통과, 1건 막힘" in summary
    assert "매수 1종목 720,000원 / 매도 0종목 0원 (위험 관리를 통과한 것만)" in summary
    assert "- 000660 매수: max_order_value" in summary
    assert "- 위험 관리가 막은 주문 1건은 승인해도 나가지 않는다." in summary
    assert "- 주문 뒤 현금이 모자랄 수 있다(-500,000원)." in summary
    assert "- 기준가가 9일 전 것이다." in summary
    assert "- 주문 명령이 알린 문제: stale_price 000660 old" in summary


@pytest.mark.parametrize(("reasons", "names", "is_daily", "is_total"), [
    (("daily_loss",), "하루 손실 한도에 닿음", True, False),
    (("total_loss", "cash"), "누적 손실 한도에 닿음, cash", False, True),
    (("daily_loss", "total_loss"), "하루 손실 한도에 닿음, 누적 손실 한도에 닿음", True, True),
    (("cash",), "cash", False, False),
])
def test_a_loss_limit_is_told_in_plain_words(
    tmp_path: Path, reasons: tuple[str, ...], names: str, is_daily: bool, is_total: bool
) -> None:
    """손실 한도로 매수가 막힌 날은 코드 이름 대신 쉬운 말로 적고, 하루 손실이면 승인해야 풀린다는 것을 승인 글에만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [order(symbol, "buy", "3", "72000", approved=False, reasons=reasons) for symbol in ("005930", "000660")]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)
    (listing,) = order_list_messages(loaded, {})
    assert listing.count(f"[위험 관리가 막음: {names}]") == 2
    approval = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    morning = list_summary_message(loaded, {}, order_at=EXPIRES)
    revised = revised_summary_message(loaded, {})
    for text in (approval, morning, revised):
        assert f"- 005930 매수: {names}" in text
        assert text.count("- 하루 손실 한도에 닿아 오늘은 새로 사지 않는다.") == is_daily
        assert text.count("- 누적 손실 한도에 닿아 오늘은 새로 사지 않는다.") == is_total
        assert text.count("더 잃지 않으면 다음 거래일에 풀린다.") == is_daily
        assert "daily_loss" not in text and "total_loss" not in text
    assert ("나갈 주문이 없어도 승인해야 오늘의 평가액이 남아" in approval) is is_daily
    assert "승인해야" not in morning + revised
    assert ("오늘의 주문 회차가 돌면" in morning) is is_daily


def test_the_account_limit_is_told_in_plain_words(tmp_path: Path) -> None:
    """계좌 금액의 한도에 걸린 매수는 쉬운 말로 적고 한 번 설명한다. 다음 거래일에 저절로 풀린다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [order(symbol, "buy", "3", "72000", approved=False, reasons=("account_value",)) for symbol in ("005930", "000660")]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)
    (listing,) = order_list_messages(loaded, {})
    assert listing.count("[위험 관리가 막음: 계좌 금액의 한도를 넘음]") == 2
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert summary.count("- 계좌 금액이 정한 한도를 넘어 오늘은 새로 사지 않는다. 매도는 막지 않는다.") == 1
    assert "account_value" not in listing + summary and "풀린다" not in summary


def test_unfilled_reasons_and_missing_attempt(tmp_path: Path) -> None:
    """못 사는 까닭 셋을 한국어로 세고, 목표 파일에 시도 번호가 없으면 알 수 없음이라 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    unfilled = [
        {"symbol": "000001", "target_weight": "0.001", "price": "1000", "allotted": "10000", "reason": "below_skip_threshold"},
        {"symbol": "000002", "target_weight": "0.02", "price": "900000", "allotted": "200000", "reason": "below_one_share"},
        {"symbol": "000003", "target_weight": "0.03", "price": "1000", "allotted": "300000", "reason": "budget_short"},
    ]
    loaded = read_preview(_written(tmp_path, preview([], unfilled, attempt=None)), DAY)

    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert "- 까닭: 돈이 모자람 1, 1주 값이 배정 금액보다 큼 1, 비중이 작아 건너뜀 1" in summary
    assert "기준가 2026-12-23 종가, 모델 시도 알 수 없음" in summary


def test_big_orders_show_share_and_quantity_change(tmp_path: Path) -> None:
    """큰 주문마다 평가금액에 대한 비중을, 이미 든 종목이면 주문 전후 수량을 적는다(목록에도).

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    buy = {**order("005930", "buy", "2", "72000"), "held_before": "5"}
    sell = {**order("000660", "sell", "3", "175000"), "held_before": "3"}
    loaded = read_preview(_written(tmp_path, preview([buy, sell])), DAY)

    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert "1. 000660 매도 525,000원 (평가금액의 5.3%) (3주 → 0주)" in summary
    assert "2. 005930 매수 144,000원 (평가금액의 1.4%) (5주 → 7주)" in summary
    (listing,) = order_list_messages(loaded, {})
    assert "- 005930 매수 2주 144,000원 (5주 → 7주)" in listing


def test_many_blocked_orders_keep_the_warnings(tmp_path: Path) -> None:
    """막힌 주문이 수십 건이어도 경고·기준가·방법 줄이 남고 막힌 주문은 다섯 건 뒤 외 n건으로 줄인다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    blocked = [order(f"{n:06d}", "buy", "1", "1000", approved=False, reasons=("max_order_value",)) for n in range(60)]
    loaded = read_preview(_written(tmp_path, preview(blocked)), DAY)

    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, listed=2)
    assert len(summary) <= MESSAGE_LIMIT
    assert "- 위험 관리가 막은 주문 60건은 승인해도 나가지 않는다." in summary
    assert "기준가 2026-12-23 종가, 모델 시도 33" in summary and RULE_NOTE in summary
    assert "앞서 보낸 주문 목록 메시지: 2개" in summary
    assert summary.endswith("- 000004 매수: max_order_value\n- 외 55건")


def test_too_long_summary_is_refused_not_cut(tmp_path: Path) -> None:
    """줄여도 한도를 넘는 요약은 자르지 않고 PreviewError다(승인 요청을 보내지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "1", "1000")])), DAY)
    with pytest.raises(PreviewError, match="길이 한도"):
        summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, method="목표: " + "가" * 4000)


def test_long_order_list_is_split_under_the_telegram_limit(tmp_path: Path) -> None:
    """텔레그램 한도를 넘는 긴 목록은 줄 단위로 나눠 차례를 붙이고, 모든 주문이 한 번씩 나온다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    orders = [order(f"{n:06d}", "buy", "1", str(1000 + n)) for n in range(400)]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)

    messages = order_list_messages(loaded, {})
    assert len(messages) > 1
    assert all(len(text) <= MESSAGE_LIMIT for text in messages)
    assert messages[0].startswith(f"[매매] 2026-12-24 주문 목록 (매도 0, 매수 400) (1/{len(messages)})")
    listed = [line for text in messages for line in text.splitlines() if line.startswith("- ")]
    assert len(listed) == 400
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES)
    assert len(summary) <= MESSAGE_LIMIT + 30


def test_no_orders_says_so(tmp_path: Path) -> None:
    """주문이 없으면 목록은 `주문 없음` 한 줄이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    loaded = read_preview(_written(tmp_path, preview([])), DAY)
    assert order_list_messages(loaded, {}) == ["[매매] 2026-12-24 주문 목록 (매도 0, 매수 0)\n주문 없음"]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("not json", "읽을 수 없음"),
        ("[]", "객체가 아님"),
        (json.dumps(preview([], format_version=2)), "형식"),
        (json.dumps(preview([], day="2026-12-23")), "날짜"),
        (json.dumps(preview([], equity=10000000)), "equity"),
        (json.dumps(preview([{**order("005930", "buy", "1", "1"), "side": "short"}])), "방향"),
        (json.dumps(preview([], unfilled=[{"symbol": "005930"}])), "target_weight"),
    ],
)
def test_broken_preview_is_refused(tmp_path: Path, content: str, reason: str) -> None:
    """모양이 틀린 미리 보기는 까닭을 담은 PreviewError다. 없는 파일도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    with pytest.raises(PreviewError, match=reason):
        read_preview(_written(tmp_path, content), DAY)
    with pytest.raises(PreviewError, match="없음"):
        read_preview(tmp_path / "missing.json", DAY)


def test_target_method_reads_the_optional_allocation(tmp_path: Path) -> None:
    """목표 파일에 allocation이 있으면 강화학습 운용 시도와 포트폴리오별 비중, 없으면 1층 예측과 고정 규칙이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    target = tmp_path / "2026-12-24.json"
    target.write_text(json.dumps({"format": "roboframework.targets", "target": {}}))
    assert target_method(target) == RULE_NOTE

    # Experiments.md 5.6.1의 allocation 키(trial, weights, cash)
    allocation = {
        "trial": 3, "rule": "grpo", "fold": 3, "fingerprint": "abc",
        "weights": {"top": "0.6", "low_volatility": "0.3"}, "cash": "0.1",
        "policy_weights": {"top": "0.5"}, "policy_cash": "0.5",
    }
    target.write_text(json.dumps({"target": {}, "allocation": allocation}))
    assert target_method(target) == "목표: 강화학습 운용 시도 3번으로 정했다(top 60.0%, low_volatility 30.0%, 현금 10.0%)."

    target.write_text(json.dumps({"allocation": {"trial": 4, "weights": "odd"}}))
    assert target_method(target) == "목표: 강화학습 운용 시도 4번으로 정했다."

    target.write_text("{")
    with pytest.raises(PreviewError, match="목표 파일"):
        target_method(target)


def test_a_fixed_attempt_other_than_the_one_the_policy_learned_is_told(tmp_path: Path) -> None:
    """굳힌 1층 시도가 운용 정책이 배운 시도와 다르면 한 줄로 알린다. 같거나, 굳히지 않았거나, 모르면 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    target = tmp_path / "2026-12-29.json"
    plain = "목표: 강화학습 운용 시도 3번으로 정했다."

    def told(attempt: object, learned_on: object, chosen_by: str = "user") -> str:
        allocation = {"trial": 3, "learned_on": learned_on}
        target.write_text(json.dumps({"attempt": attempt, "chosen_by": chosen_by, "allocation": allocation}))
        return target_method(target)

    assert told(33, {"attempt": 33}) == plain
    assert told(40, {"attempt": 33}, "ranking") == plain
    assert told(40, None) == told("40", {"attempt": 33}) == plain
    assert told(40, {"attempt": 33}) == (
        plain + "\n주의: 운용 정책은 1층 시도 33번으로 배웠는데, 오늘 예측은 굳힌 시도 40번이다."
    )


def test_a_day_without_layer1_says_only_cash(tmp_path: Path) -> None:
    """1층이 없는 날은 시도 번호 대신 예측 모델이 없고 현금만 들며 종목을 모두 판다고 적는다. 번호를 잃은 파일은 그렇게 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    target = tmp_path / "2026-12-24.json"
    cash = {"attempt": None, "chosen_by": "none", "target": {"weights": [], "cash": "1"}}
    target.write_text(json.dumps(cash))
    method = target_method(target)
    assert method == CASH_NOTE and "현금만" in method and "모두 파는" in method
    loaded = read_preview(_written(tmp_path, preview(
        [order("005930", "sell", "100", "72000")], attempt=None, target_cash="1")), DAY)
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, method=method)
    assert f"기준가 2026-12-23 종가, 예측 모델 없음\n{CASH_NOTE}" in summary
    assert "- 목표 현금 100.0%:" in summary
    assert "모델 시도" not in summary and "모델이 정한" not in summary and "None" not in summary

    target.write_text(json.dumps({**cash, "chosen_by": "user"}))
    assert target_method(target) == RULE_NOTE
    for broken in ({"attempt": 33}, {"target": {"weights": [{"symbol": "005930"}], "cash": "0"}}, {"allocation": {}}):
        target.write_text(json.dumps({**cash, **broken}))
        assert target_method(target) == BROKEN_CASH_NOTE


def test_a_retrained_policy_and_its_month_are_told(tmp_path: Path) -> None:
    """가리키는 파일의 정책이면 다시 배운 정책인지와 그 달을 적는다. 달의 꼴이 틀리면 모른다고 적고 그 글을 싣지 않는다. 운용
    시도의 글은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    target = tmp_path / "2026-12-24.json"

    def told(deployed: object, source: str | None = "deployed") -> str:
        allocation = {"trial": 7, "rule": "grpo", "weights": {"top": "0.9"}, "cash": "0.1", "deployed": deployed}
        if source is not None:
            allocation["source"] = source
        target.write_text(json.dumps({"attempt": 33, "chosen_by": "policy", "allocation": allocation}))
        return target_method(target)

    weights = "(top 90.0%, 현금 10.0%)"
    assert told({"month": "2027-01"}) == (
        f"목표: 다시 배운 강화학습 정책(2027-01의 것, 운용 시도 7번의 설정)으로 정했다{weights}.")
    for broken in (None, {}, {"month": 1}, {"month": "2027-13"}, {"month": "2027-01\n/approve"}):
        assert "정책(어느 달의 것인지 모름, 운용" in told(broken) and "/approve" not in told(broken)
    assert told(None, source=None) == f"목표: 강화학습 운용 시도 7번으로 정했다{weights}."


def test_rules_and_the_full_history_are_told(tmp_path: Path) -> None:
    """규칙만 쓰는 목표는 강화학습이라 하지 않고 경고도 없다. 모든 날로 배운 목표는 돌아감과 문제를 한 줄씩 알리고, 긴
    문제의 글은 줄인다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    target = tmp_path / "2026-12-24.json"

    def told(**content: object) -> str:
        target.write_text(json.dumps({"attempt": 40, "chosen_by": "user", **content}))
        return target_method(target)

    rule = {"trial": 3, "rule": "equal_weight", "learned_on": None, "weights": {"top": "0.5"}, "cash": "0.5"}
    assert told(allocation=rule) == (
        "목표: 학습하지 않고 포트폴리오마다 같은 몫을 주는 규칙으로 정했다. 운용 시도 3번(top 50.0%, 현금 50.0%)."
    )
    assert "덜 흔들리는" in told(allocation={**rule, "rule": "inverse_volatility"})
    assert told(allocation={**rule, "rule": "other"}).startswith("목표: 학습하지 않고 규칙으로 정했다")
    assert "강화학습 운용 시도 3번" in told(allocation={**rule, "rule": "grpo"})
    assert told(full_history={"used": "full", "problem": None}) == told(full_history=None) == RULE_NOTE
    head, back = told(full_history={"used": "tested", "problem": None}).split("\n")
    assert head == RULE_NOTE and back.startswith("주의: ") and "시험한 길이로 배운 모델로 돌아갔다" in back

    def problem(text: str) -> str:
        head, line = told(full_history={"used": "full", "problem": text}).split("\n")
        assert head == RULE_NOTE and line.startswith("주의: ") and len(line) < 300
        return line.split("(목표는 냈다): ")[1]

    # 경로와 예외의 글은 싣지 않는다.
    denied = "PermissionError: [Errno 13] Permission denied: '/targets/full_history.json'"
    assert problem(denied) == "파일이나 연결 문제(PermissionError)"
    assert problem(f"ValueError: secret\nx; y: z; {denied}") == (
        "계산이나 자료 문제(ValueError), 파일이나 연결 문제(PermissionError)")
    assert problem("MemoryError: ") == "메모리 부족(MemoryError)"
    long = problem("A" * 500 + "Error: x")
    assert long.startswith("계산이나 자료 문제(AAA") and len(long) < 60
    assert problem("/a/b" + "x" * 5000) == problem("") == "까닭은 목표 서비스의 로그에 있음"


def _journal(tmp_path: Path, lines: list[dict]) -> Path:
    path = tmp_path / "journal.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return path


def _run(run: str, day: str, at: str, equity: str) -> list[dict]:
    return [
        {"type": "run_started", "at": at, "run": run, "day": day},
        {"type": "account_state", "at": at, "run": run, "state": {"equity": equity, "day_start_equity": equity}},
    ]


def test_previous_day_change_and_new_and_sold_symbols(tmp_path: Path) -> None:
    """전날 회차가 있으면 평가금액의 변화(원, %)와 새로 사는 종목, 모두 파는 종목을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    lines = [*_run("r1", "2026-12-22", "2026-12-22T00:01:00+00:00", "9000000"), *_run("r2", "2026-12-23", "2026-12-23T00:01:00+00:00", "9800000")]
    previous = read_previous_day(_journal(tmp_path, lines), DAY)
    assert previous == PreviousDay(day=date(2026, 12, 23), equity=Decimal("9800000"), transfers=Decimal(0))
    orders = [
        order("005930", "buy", "2", "72000"),
        {**order("000660", "sell", "3", "175000"), "held_before": "3"},
        {**order("247540", "sell", "1", "150000"), "held_before": "4"},
        order("095570", "buy", "1", "4560", approved=False, reasons=("max_order_value",)),
    ]
    loaded = read_preview(_written(tmp_path, preview(orders)), DAY)

    summary = summary_message(loaded, {}, nth=2, total=3, expires_at=EXPIRES, previous=previous)
    assert "전날(2026-12-23) 대비 평가금액: +200,000원 (+2.0%)" in summary
    assert "새로 사는 종목: 1종목 (005930)" in summary
    assert "모두 파는 종목: 1종목 (000660)" in summary
    assert "입출금" not in summary


def test_previous_day_change_leaves_out_transfers(tmp_path: Path) -> None:
    """전날 회차 뒤의 입출금은 평가금액 변화에서 빼고 그 사실을 적는다. 회차 앞의 입출금은 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    lines = [
        {"type": "transfer", "at": "2026-12-20T00:00:00+00:00", "amount": "5000000", "note": "first"},
        *_run("r1", "2026-12-23", "2026-12-23T00:01:00+00:00", "9800000"),
        {"type": "transfer", "at": "2026-12-23T09:00:00+00:00", "amount": "1000000", "note": "deposit"},
        {"type": "transfer", "at": "2026-12-23T10:00:00+00:00", "amount": "-300000", "note": "withdrawal"},
    ]
    previous = read_previous_day(_journal(tmp_path, lines), DAY)
    assert previous is not None and previous.transfers == Decimal("700000")
    loaded = read_preview(_written(tmp_path, preview([], equity="10400000")), DAY)

    summary = summary_message(loaded, {}, nth=2, total=3, expires_at=EXPIRES, previous=previous)
    assert "전날(2026-12-23) 대비 평가금액: -100,000원 (-1.0%) (입출금 +700,000원은 빼고 계산)" in summary
    assert "새로 사는 종목: 0종목" in summary and "모두 파는 종목: 0종목" in summary


def test_no_previous_run_leaves_the_block_out(tmp_path: Path) -> None:
    """전날 회차가 없거나(첫날, 같은 날의 회차뿐, 상태 줄이 없음) 기록을 읽을 수 없으면 그 줄들을 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    assert read_previous_day(tmp_path / "missing.jsonl", DAY) is None
    same_day = _run("r1", DAY.isoformat(), "2026-12-24T00:01:00+00:00", "9800000")
    assert read_previous_day(_journal(tmp_path, same_day), DAY) is None
    started_only = [{"type": "run_started", "at": "2026-12-23T00:01:00+00:00", "run": "r1", "day": "2026-12-23"}]
    assert read_previous_day(_journal(tmp_path, started_only), DAY) is None
    (tmp_path / "journal.jsonl").write_text('{"type": "run_started", "run": \n')
    assert read_previous_day(tmp_path / "journal.jsonl", DAY) is None

    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "1", "1000")])), DAY)
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, previous=None)
    assert "전날" not in summary and "새로 사는 종목" not in summary


def _cash_lines(summary: str) -> tuple[int, list[int]]:
    """요약의 주문 뒤 현금과 그 아래 '- ' 줄들의 원 금액."""
    lines = summary.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("주문 뒤 현금"))

    def won(line: str) -> int:
        return int(line.rsplit(": ", 1)[1].split("원")[0].replace(",", ""))

    total = int(lines[start].split(": ", 1)[1].split("원")[0].replace(",", ""))
    parts = []
    for line in lines[start + 1 :]:
        if not line.startswith("- "):
            break
        parts.append(won(line))
    return total, parts


@pytest.mark.parametrize("cash_check, expected", [
    ({"text": "현금이 기록보다 2,000,000원 많음", "actual": "/fake/private/journal"}, "현금이 기록보다 2,000,000원 많음"),
    ({"text": "현금이 기록보다 1,200원 적음"}, "현금이 기록보다 1,200원 적음"),
    ({"text": None}, None),
    ({"text": "현금이 기록보다 1,200원 적음", "problem": "기록을 읽을 수 없음"}, None),
    ({"text": 12345678}, None),
    ({"text": "현금이 기록보다 1,200원 적음\n12345678-01"}, None),
    ({"text": "현금이 기록보다 1,200원 적음\n"}, None),
    ({"text": "현금이 기록보다 12345678-01원 많음"}, None),
    ({"text": "현금이 기록보다 1," + "000," * 40 + "000원 많음"}, None),
    ("현금이 기록보다 1,200원 적음", None),
])  # fmt: skip
def test_only_the_optional_cash_line_appears_in_approval(
    tmp_path: Path, cash_check: object, expected: str | None
) -> None:
    """정해진 현금 차이 한 줄만 승인 요약에 넣고 옛 파일과 다른 종류의 요약은 예전대로 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    content = preview([])
    old = read_preview(_written(tmp_path, content), DAY)
    found = read_preview(_written(tmp_path, content | {"cash_check": cash_check}), DAY)
    plain = summary_message(old, {}, nth=1, total=3, expires_at=EXPIRES)
    warning = summary_message(found, {}, nth=1, total=3, expires_at=EXPIRES)
    if expected is None:
        assert warning == plain
    else:
        assert warning.splitlines().count(expected) == 1
        assert warning.replace(expected + "\n", "") == plain
    assert list_summary_message(found, {}, order_at=EXPIRES) == list_summary_message(old, {}, order_at=EXPIRES)
    assert revised_summary_message(found, {}) == revised_summary_message(old, {})


def test_kept_holdings_get_their_own_cash_line_and_the_lines_add_up(tmp_path: Path) -> None:
    """주문 없이 그대로 둔 보유가 목표보다 많은 만큼을 따로 한 줄로 떼고, 남는 돈의 줄을 더하면 주문 뒤 현금과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    # 평가금액 1,000만 원: 현금 100만, 주문하는 종목의 보유 0, 그대로 두는 보유 900만(목표는 1,000만 × (1 - 0.1 - 0.05 - 0.06) = 790만).
    orders = [{**order("005930", "buy", "7", "71000"), "target_weight": "0.05"}]
    unfilled = [{"symbol": "207940", "target_weight": "0.06", "price": "1020000", "allotted": "600000.4", "reason": "below_one_share"}]
    content = preview(orders, unfilled, cash_before="1000000", cash_after="502333.7")
    summary = summary_message(read_preview(_written(tmp_path, content), DAY), {}, nth=1, total=3, expires_at=EXPIRES)

    assert "- 목표보다 많지만 차이가 작아 그대로 둔 보유: -1,100,000원" in summary
    total, parts = _cash_lines(summary)
    assert total == 502334 and sum(parts) == total
    assert len(parts) == 4

    fewer = preview(orders, unfilled, cash_before="1000000", cash_after="502333.7", equity="4000000")
    summary = summary_message(read_preview(_written(tmp_path, fewer), DAY), {}, nth=1, total=3, expires_at=EXPIRES)
    assert "- 목표보다 적지만 차이가 작아 그대로 둔 보유: 160,000원" in summary
    total, parts = _cash_lines(summary)
    assert sum(parts) == total


def test_first_day_has_no_kept_holdings_line(tmp_path: Path) -> None:
    """그대로 두는 보유가 없으면(첫날) 그 줄을 넣지 않고 세 줄의 합이 주문 뒤 현금이다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    content = preview([order("005930", "buy", "3", "72000")], cash_after="9783999.6")
    summary = summary_message(read_preview(_written(tmp_path, content), DAY), {}, nth=1, total=3, expires_at=EXPIRES)
    assert "그대로 둔 보유" not in summary
    total, parts = _cash_lines(summary)
    assert len(parts) == 3 and sum(parts) == total


@pytest.mark.parametrize(
    "broken",
    [
        {"type": "run_started", "at": "not a time", "run": "r1", "day": "2026-12-23"},
        {"type": "run_started", "at": "2026-12-23T09:01:00", "run": "r1", "day": "2026-12-23"},
        {"type": "account_state", "at": "2026-12-23T00:01:00+00:00", "run": "r1", "state": {"equity": "NaN"}},
        {"type": "transfer", "at": "2026-12-23T09:00:00", "amount": "1000", "note": "naive time"},
        {"type": "transfer", "at": "2026-12-23T09:00:00+00:00", "amount": "NaN", "note": "nan"},
    ],
    ids=["broken time", "run without zone", "nan equity", "transfer without zone", "nan transfer"],
)
def test_broken_previous_records_leave_only_those_lines_out(tmp_path: Path, broken: dict) -> None:
    """깨진 시각, 시간대가 섞인 시각, NaN을 만나면 전날 회차는 None이고 요약은 그 줄들만 빼고 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    lines = _run("r1", "2026-12-23", "2026-12-23T00:01:00+00:00", "9800000")
    if broken["type"] == "transfer":
        lines.append(broken)
    else:
        lines = [broken if line["type"] == broken["type"] else line for line in lines]
    previous = read_previous_day(_journal(tmp_path, lines), DAY)
    assert previous is None
    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "1", "1000")])), DAY)
    summary = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, previous=previous)
    assert "전날" not in summary and "주문 뒤 현금" in summary


def test_list_summary_has_the_same_body_with_its_own_head_and_tail(tmp_path: Path) -> None:
    """아침 목록의 요약은 승인 요청의 요약과 몸통이 같고, 머리는 그대로 주문한다는 말과 주문 시각, 끝은 글로 바꿀 수 없다는 말과 멈추는 법이다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    loaded = read_preview(_written(tmp_path, preview([order("005930", "buy", "100", "72000")])), DAY)
    approval = summary_message(loaded, {}, nth=1, total=3, expires_at=EXPIRES, tag="[모의매매]").splitlines()
    order_at = datetime.combine(DAY, time(9, 1), KST)
    listed = list_summary_message(loaded, {}, order_at=order_at, tag="[모의매매]").splitlines()
    assert listed[0] == "[모의매매] 2026-12-24 오늘은 이렇게 주문해요. 답이 없으면 개장 1분 뒤에 이대로 주문해요."
    assert listed[1] == "주문 시각: 09:01"
    assert listed[2:-3] == approval[2:]
    assert listed[-3:] == [
        "",
        "아직 글로는 바꿀 수 없어요.",
        "지금 막으려면 /halt(/resume까지 이어져요). "
        "자동 투자를 멈추려면 /auto off(주문 전에 닿으면 오늘 주문도 멈추고, 다시 켤 때까지 이어져요).",
    ]
    with pytest.raises(PreviewError, match="길이 한도"):
        list_summary_message(loaded, {}, order_at=order_at, method="목표: " + "가" * 4000)
