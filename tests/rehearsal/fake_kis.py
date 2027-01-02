"""연습용 가짜 한국투자증권. 계좌 하나의 현금, 보유, 주문, 체결을 스스로 센다. 밖으로 연결하지 않는다.

답의 칸은 저장소의 고정 응답(공식 문서의 예)과 같다. 진짜 서버에서 확인한 것은 아니다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import json
import re
import sys
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from practice_http import KST, Answer, App, Call, ConfigError, Request, is_count, need, now, only_keys, run, safe_path, safe_text

TOKEN_PATH = "/oauth2/tokenP"
_TRADING = "/uapi/domestic-stock/v1/trading/"
BALANCE_PATH = _TRADING + "inquire-balance"
BUYABLE_PATH = _TRADING + "inquire-psbl-order"
ORDERS_PATH = _TRADING + "inquire-daily-ccld"
ORDER_PATH = _TRADING + "order-cash"
CANCEL_PATH = _TRADING + "order-rvsecncl"
HOLIDAY_PATH = "/uapi/domestic-stock/v1/quotations/chk-holiday"

_QUERIES = {
    ("TTTC8434R", BALANCE_PATH): "balance",
    ("TTTC8908R", BUYABLE_PATH): "buyable",
    ("TTTC0081R", ORDERS_PATH): "orders",
    ("CTCA0903R", HOLIDAY_PATH): "holiday",
}
_ACCOUNT_NAMES = {"CANO", "ACNT_PRDT_CD"}
_PAGE_NAMES = {"CTX_AREA_FK100", "CTX_AREA_NK100"}
# 조회와 주문마다 꼭 와야 하는 칸. 다르면 연습이 모르는 요청이다.
_FIELDS = {
    "balance": _ACCOUNT_NAMES
    | _PAGE_NAMES
    | {"AFHR_FLPR_YN", "OFL_YN", "INQR_DVSN", "UNPR_DVSN", "FUND_STTL_ICLD_YN", "FNCG_AMT_AUTO_RDPT_YN", "PRCS_DVSN"},
    "buyable": _ACCOUNT_NAMES | {"PDNO", "ORD_UNPR", "ORD_DVSN", "CMA_EVLU_AMT_ICLD_YN", "OVRS_ICLD_YN"},
    "orders": _ACCOUNT_NAMES
    | _PAGE_NAMES
    | {"INQR_STRT_DT", "INQR_END_DT", "SLL_BUY_DVSN_CD", "PDNO", "ORD_GNO_BRNO", "ODNO", "CCLD_DVSN", "INQR_DVSN"}
    | {"INQR_DVSN_1", "INQR_DVSN_3", "EXCG_ID_DVSN_CD"},
    "holiday": {"BASS_DT", "CTX_AREA_NK", "CTX_AREA_FK"},
    "buy": _ACCOUNT_NAMES | {"PDNO", "ORD_DVSN", "ORD_QTY", "ORD_UNPR", "EXCG_ID_DVSN_CD"},
    "sell": _ACCOUNT_NAMES | {"PDNO", "ORD_DVSN", "ORD_QTY", "ORD_UNPR", "EXCG_ID_DVSN_CD", "SLL_TYPE"},
    "cancel": _ACCOUNT_NAMES
    | {"KRX_FWDG_ORD_ORGNO", "ORGN_ODNO", "ORD_DVSN", "RVSE_CNCL_DVSN_CD", "ORD_QTY", "ORD_UNPR"}
    | {"QTY_ALL_ORD_YN", "EXCG_ID_DVSN_CD"},
}
_BRANCH = "06010"
_SYMBOL = r"[0-9A-Z]{6,7}"
_NUMBER = r"[0-9]{1,15}"
_HOLIDAY_DAYS = 24
_TOKEN_LIFE = timedelta(days=1)
_TOKEN_REPEAT = timedelta(hours=6)
# 연습의 계좌번호는 0000으로 시작한다. 주문 번호(10자리)에 0000이 앞에 오면 그 안의 여덟 자리가 계좌번호로 가려질 수 있다.
_FIRST_ORDER = 5_000_001

# 고정 응답(tests/unit/roboframework/broker/fixtures/)의 줄에서 우리가 셈하지 않는 칸. 값은 흉내일 뿐이다.
_HOLDING_ROW = {
    **dict.fromkeys(("bfdy_buy_qty", "bfdy_sll_qty", "thdt_buyqty", "thdt_sll_qty", "loan_amt", "stln_slng_chgs"), "0"),
    **dict.fromkeys(("bfdy_cprs_icdc", "sbst_pric"), "0"),
    **dict.fromkeys(("loan_dt", "expd_dt", "item_mgna_rt_name", "grta_rt_name"), ""),
    "trad_dvsn_name": "현금",
    "evlu_erng_rt": "0.00000000",
    "fltt_rt": "0.00000000",
    "stck_loan_unpr": "0.0000",
}
_ACCOUNT_ROW = {
    **dict.fromkeys(("cma_evlu_amt", "bfdy_buy_amt", "nxdy_auto_rdpt_amt", "bfdy_sll_amt", "d2_auto_rdpt_amt"), "0"),
    **dict.fromkeys(("bfdy_tlex_amt", "thdt_tlex_amt", "tot_loan_amt", "tot_stln_slng_chgs", "asst_icdc_amt"), "0"),
    "fncg_gld_auto_rdpt_yn": "",
    "asst_icdc_erng_rt": "0.00000000",
}
_BUYABLE_ROW = {
    **dict.fromkeys(("ord_psbl_sbst", "ruse_psbl_amt", "fund_rpch_chgs", "psbl_qty_calc_unpr", "nrcvb_buy_qty"), "0"),
    **dict.fromkeys(("max_buy_qty", "cma_evlu_amt", "ovrs_re_use_amt_wcrc", "ord_psbl_frcr_amt_wcrc"), "0"),
}
_ORDER_ROW = {
    **dict.fromkeys(("loan_dt", "inqr_ip_addr", "cpbc_ordp_ord_rcit_dvsn_cd", "cpbc_ordp_infm_mthd_dvsn_cd"), ""),
    **dict.fromkeys(("infm_tmd", "ctac_tlno", "cpbc_ordp_mtrl_dvsn_cd", "rsvn_ord_end_dt", "stpm_efct_occr_dtmd"), ""),
    "ccld_cndt_name": "없음",
    "prdt_type_cd": "300",
    "excg_dvsn_cd": "02",
    "ord_orgno": "00000",
    "stpm_cndt_pric": "0",
}
_DROPPABLE = {"balance": ("output1", "output2"), "buyable": ("output",), "orders": ("output1", "output2")}


class FakeKis(App):
    """연습용 가짜 한국투자증권 서버.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    name = "kis"
    host = "openapi.koreainvestment.com:9443"
    calls = frozenset({"any", "token", "query", "balance", "buyable", "orders", "holiday", "order", "buy", "sell", "cancel"})
    is_judged = True
    own_faults = {
        "outcome": {"result", "quantity"},
        "account_change": {"app_order", "holding", "cash", "fill_open", "revoke_key"},
        "drop_field": {"field"},
        "other_account": set(),
        "token_stuck": set(),
    }

    def __init__(self, config: Mapping[str, Any]) -> None:
        required = {"app_key", "app_secret", "account_number", "order_codes", "cash", "prices"}
        optional = {"product_code", "holdings", "names", "page_rows", "holidays", "fee_rate", "sell_tax_rate"}
        config = only_keys(config, required | optional | {"other_account", "faults"}, "the config", required)
        self._config = config
        # 진짜 키와 계좌로는 시작하지 않는다.
        for name in ("app_key", "app_secret"):
            need(isinstance(config[name], str) and "PRACTICE" in config[name], f"{name} must contain PRACTICE")
        self._account = _account_number(config["account_number"], "account_number")
        self._product = config.get("product_code", "01")
        need(isinstance(self._product, str) and self._product.isdigit() and len(self._product) == 2, "bad product_code")
        codes = only_keys(config["order_codes"], {"buy", "sell", "cancel"}, "order_codes", {"buy", "sell", "cancel"})
        need(all(isinstance(code, str) for code in codes.values()) and len(set(codes.values())) == 3, "bad order_codes")
        self._orders = {
            (codes["buy"], ORDER_PATH): "buy",
            (codes["sell"], ORDER_PATH): "sell",
            (codes["cancel"], CANCEL_PATH): "cancel",
        }
        self._prices = _prices(config["prices"])
        self._names = only_keys(config.get("names", {}), set(config.get("names", {})), "names")
        need(all(isinstance(name, str) for name in self._names.values()), "names must be texts")
        rows = only_keys(config.get("page_rows", {}), {"balance", "orders"}, "page_rows")
        self._rows = {"balance": rows.get("balance", 50), "orders": rows.get("orders", 100)}
        need(all(is_count(count, 1) for count in self._rows.values()), "page_rows must be positive")
        try:
            self._holidays = {date.fromisoformat(day) for day in config.get("holidays", [])}
            self._fee, self._tax = Decimal(config.get("fee_rate", "0")), Decimal(config.get("sell_tax_rate", "0"))
        except (TypeError, ValueError, InvalidOperation):
            raise ConfigError("holidays are YYYY-MM-DD and rates are number texts") from None
        need(0 <= self._fee < 1 and 0 <= self._tax < 1, "rates must be 0-1")
        self._other: dict[str, Any] | None = None
        self._other_number = ""
        if "other_account" in config:
            names = {"account_number", "cash", "holdings"}
            other = only_keys(config["other_account"], names, "other_account", names)
            self._other_number = _account_number(other["account_number"], "other_account.account_number")
            self._other = {**_account(other), "orders": []}
        for fault in config.get("faults", []) if isinstance(config.get("faults", []), list) else []:
            self._check_fault(fault)
        self.state = {**_account(config), "orders": [], "next_order": _FIRST_ORDER, "token": 0, "tokens": {}, "stuck": [], "revoked": False}

    def _check_fault(self, fault: Any) -> None:
        if not isinstance(fault, dict) or fault.get("do") not in self.own_faults:
            return
        kind, name, call = fault["do"], fault.get("name"), (fault.get("when") or {}).get("call")
        if kind == "outcome":
            need(call in ("order", "buy", "sell"), f"{name}: outcome needs an order")
            need(fault.get("result") in ("filled", "partial", "open", "rejected", "overfilled"), f"{name}: bad result")
            need(is_count(fault.get("quantity", 1), 1), f"{name}: quantity must be positive")
        elif kind == "token_stuck":
            need(call != "start", f"{name}: no token is given yet at start")
        elif kind == "drop_field":
            need(call in _DROPPABLE and isinstance(fault.get("field"), str), f"{name}: drop_field needs a query and a field")
        elif kind == "other_account":
            need(call in _DROPPABLE and self._other is not None, f"{name}: needs a query and other_account in the config")
        else:
            changes = set(fault) - {"name", "when", "do"}
            need(len(changes) == 1, f"{name}: account_change needs exactly one change")
            if "app_order" in fault:
                fields = {"side", "symbol", "quantity", "price", "result"}
                order = only_keys(fault["app_order"], fields, f"{name}.app_order", fields)
                need(order["side"] in ("buy", "sell") and isinstance(order["symbol"], str), f"{name}: bad app_order")
                need(is_count(order["quantity"], 1) and is_count(order["price"], 1), f"{name}: bad app_order")
                need(order["result"] in ("filled", "open", "cancelled", "modified"), f"{name}: bad app_order result")
                need(order["result"] != "modified" or order["quantity"] > 1, f"{name}: a modified order needs 2 shares")
            if "holding" in fault:
                change = only_keys(fault["holding"], {"symbol", "delta"}, f"{name}.holding", {"symbol", "delta"})
                need(isinstance(change["symbol"], str) and type(change["delta"]) is int, f"{name}: bad holding")
            need(type(fault.get("cash", 0)) is int, f"{name}: cash must be whole won")
            need(fault.get("fill_open", True) is True and fault.get("revoke_key", True) is True, f"{name}: use true")

    @property
    def secrets(self) -> tuple[str, ...]:
        """설정에 있는 키, 계좌번호, 지금 토큰."""
        return (self._config["app_key"], self._config["app_secret"], self._account, self._other_number, "PRACTICE-TOKEN-")

    # 요청 읽기

    def read(self, request: Request) -> Call:
        """길과 거래 코드로 요청을 알아보고 장부에 적을 칸을 만든다."""
        path = request.path
        tr_id = request.headers.get("tr_id")
        if (request.method, path, tr_id) == ("POST", TOKEN_PATH, None):
            return self._read_token(request)
        call_name = (_QUERIES if request.method == "GET" else self._orders if request.method == "POST" else {}).get(
            (tr_id or "", path)
        )
        record: dict[str, Any] = {
            "path": path if call_name else safe_path(path),
            "tr_id": safe_text(tr_id, r"[A-Z0-9]{1,13}"),
            "call": call_name,
        }
        if call_name is None:
            return Call(("any",), record, unexpected="not in the table")
        is_query = request.method == "GET"
        fields = _query_fields(request.target) if is_query else _json_fields(request.body)
        call = Call(("any", "query" if is_query else "order", call_name), record)
        if call_name == "cancel":
            call.names = ("any", "cancel")
        call.data = {"name": call_name, "fields": fields or {}, "is_query": is_query}
        if fields is None or set(fields) != _FIELDS[call_name]:
            call.unexpected = "wrong fields"
            return call
        record["key"] = self._key_state(request.headers.get("appkey"), request.headers.get("appsecret"))
        record["token"] = self._token_state(request.headers.get("authorization"))
        missing = [name for name in ("content-type", "custtype") if not request.headers.get(name)]
        if missing:
            call.unexpected = "missing headers"
        if call_name != "holiday":
            mine = (fields["CANO"], fields["ACNT_PRDT_CD"]) == (self._account, self._product)
            record["account"] = "match" if mine else "other"
        if call_name in self._rows:
            key = fields["CTX_AREA_NK100"].strip()
            call.data["start"] = int(key) if key.isdigit() and len(key) < 9 else 0
            call.page = record["page"] = call.data["start"] // self._rows[call_name] + 1
        if call_name in ("buy", "sell"):
            record["order"] = {
                "symbol": safe_text(fields["PDNO"], _SYMBOL),
                "side": call_name,
                "type": {"00": "limit", "01": "market"}.get(fields["ORD_DVSN"], "(이상함)"),
                "quantity": safe_text(fields["ORD_QTY"], _NUMBER),
                "price": safe_text(fields["ORD_UNPR"], _NUMBER),
            }
            if "(이상함)" in record["order"].values() or fields["EXCG_ID_DVSN_CD"] != "KRX" or int(fields["ORD_QTY"]) == 0:
                call.unexpected = "an order the engine never makes"
        if call_name == "cancel":
            record["order"] = {
                "original": safe_text(fields["ORGN_ODNO"], r"[0-9]{10}"),
                "quantity": safe_text(fields["ORD_QTY"], _NUMBER),
            }
            whole = (fields["RVSE_CNCL_DVSN_CD"], fields["QTY_ALL_ORD_YN"], fields["EXCG_ID_DVSN_CD"]) == ("02", "Y", "KRX")
            if not whole or "(이상함)" in record["order"].values():
                call.unexpected = "a cancel the engine never makes"
        return call

    def _read_token(self, request: Request) -> Call:
        fields = _json_fields(request.body) or {}
        call = Call(("any", "token"), {"path": TOKEN_PATH, "tr_id": None, "call": "token"}, data={"name": "token"})
        call.record["key"] = self._key_state(fields.get("appkey"), fields.get("appsecret"))
        if set(fields) != {"grant_type", "appkey", "appsecret"} or fields["grant_type"] != "client_credentials":
            call.unexpected = "wrong fields"
        return call

    def _key_state(self, key: object, secret: object) -> str:
        if not key or not secret:
            return "absent"
        if key != self._config["app_key"]:
            return "other"
        if secret != self._config["app_secret"]:
            return "wrong secret"
        return "revoked" if self.state["revoked"] else "match"

    def _token_state(self, header: str | None) -> str:
        if not header:
            return "absent"
        found = re.fullmatch(r"Bearer PRACTICE-TOKEN-([0-9]{6})", header, re.ASCII)
        if found is None or not 1 <= int(found[1]) <= self.state["token"]:
            return "other"  # 발급한 적이 없다.
        if int(found[1]) in self.state["stuck"]:
            return "old"
        expires = self.state["tokens"].get(str(int(found[1])))
        return "match" if expires is not None and now() < datetime.fromisoformat(expires) else "old"

    # 고장

    def change(self, fault: Mapping[str, Any], call: Call | None) -> None:
        """이 서버만의 고장: 계좌를 바꾸거나 이번 답의 내용을 정한다."""
        if fault["do"] == "token_stuck":
            # 지금까지 준 토큰을 거절하지만, 6시간 안에 다시 물으면 거절된 그 토큰을 또 준다.
            self.state["stuck"] = list(range(1, self.state["token"] + 1))
            if call is not None and call.record.get("token") == "match":
                call.record["token"] = "old"
        elif fault["do"] != "account_change":
            assert call is not None
            call.data.setdefault(fault["do"], fault)
        elif "app_order" in fault:
            self._app_order(fault["app_order"])
        elif "holding" in fault:
            symbol, delta = fault["holding"]["symbol"], fault["holding"]["delta"]
            held = self.state["holdings"].get(symbol, {"quantity": 0, "cost": "0"})
            average = Decimal(held["cost"]) / held["quantity"] if held["quantity"] else Decimal(self._price(symbol) or 1)
            self._hold(symbol, held["quantity"] + delta, Decimal(held["cost"]) + average * delta)
        elif "cash" in fault:
            self.state["cash"] += fault["cash"]
        elif "fill_open" in fault:
            for order in self._today():
                if order["remaining"]:
                    self._fill(order, order["remaining"], order["price"] or self._price(order["symbol"]) or 1)
        else:
            self.state["revoked"] = True
            if call is not None and call.record.get("key") == "match":
                call.record["key"] = "revoked"

    def _app_order(self, spec: Mapping[str, Any]) -> None:
        """증권사의 앱에서 사람이 낸 주문."""
        order = self._new_order(spec["side"], spec["symbol"], spec["quantity"], spec["price"], by="app")
        if spec["result"] == "filled":
            self._fill(order, order["quantity"], spec["price"])
        elif spec["result"] == "cancelled":
            self._cancel(order)
        elif spec["result"] == "modified":
            # 정정하면 남은 수량이 새 번호의 줄로 옮겨 간다.
            order["remaining"] = 0
            moved = self._new_order(spec["side"], spec["symbol"], order["quantity"], spec["price"], by="app")
            moved["original"] = order["id"]

    # 답

    def answer(self, call: Call) -> Answer:
        """키, 토큰, 계좌를 보고 답한다."""
        name, record = call.data["name"], call.record
        keys = {"other": "EGW00103", "revoked": "EGW00103", "absent": "EGW00102", "wrong secret": "EGW00105"}
        if record["key"] != "match":
            return self.refusal(call, code=keys[record["key"]], message="유효하지 않은 AppKey입니다.", status=403)
        if name == "token":
            return self._answer_token()
        if record["token"] != "match":
            return self.refusal(call, code="EGW00123", message="기간이 만료된 token 입니다.", status=500)
        if name == "holiday":
            return self._holidays_from(call)
        if record["account"] != "match":
            return self.refusal(call, code="OPSQ2000", message="ERROR : INPUT INVALID_CHECK_ACNO", status=200)
        if name in ("buy", "sell"):
            return self._order(call)
        if name == "cancel":
            return self._cancel_request(call)
        other = "other_account" in call.data
        account = self._other if other and self._other is not None else self.state
        number = self._other_number if other else self._account
        answer = {"balance": self._balance, "buyable": self._buyable, "orders": self._order_list}[name](call, account, number)
        if "drop_field" in call.data:
            _drop(answer.payload, _DROPPABLE[name], call.data["drop_field"]["field"])
        if other or "drop_field" in call.data:
            answer.kind = "other_account" if other else "drop_field"
        return answer

    def judged(self, call: Call, answer: Answer, fault: str | None, applied: bool) -> dict[str, Any]:
        """연습의 판정(trading/rehearsal)이 읽는 줄. 칸과 답의 갈래의 이름은 그쪽이 정한다."""
        record, order = call.record, call.record.get("order")
        is_ours = record.get("key") in ("match", "revoked") and record.get("token") != "other"
        return {
            "path": record["path"],
            "code": record["tr_id"],
            "order": {name: str(order[name]) for name in ("symbol", "side", "quantity", "price")}
            if order and record["call"] in ("buy", "sell")
            else None,
            "answer": self._judged_answer(call, answer, fault, applied),
            "same_key": is_ours if "key" in record else None,
            "same_account": record["account"] == "match" if "account" in record else None,
        }

    def _judged_answer(self, call: Call, answer: Answer, fault: str | None, applied: bool) -> str:
        is_sent = call.record["call"] in ("buy", "sell", "cancel")
        if call.unexpected:
            return "unexpected"
        if fault in ("no_answer", "cut", "accepted_then_cut"):
            if is_sent and applied:
                return "order_cut"
            return "none" if fault == "no_answer" else "page_cut" if call.page > 1 else "cut"
        simple = {"late": "late", "http_error": "server_error", "broken_json": "broken_json", "rate_limit": "rate_limited"}
        if fault in simple:
            return simple[fault]
        if fault == "token_rejected" or str(answer.code).startswith("EGW001") or call.record["call"] == "token" and answer.kind != "ok":
            return "token_refused"
        if fault == "refuse" or answer.kind == "refused":
            return "order_rejected" if is_sent else "server_error"
        if answer.kind in ("other_account", "drop_field"):
            return "missing_field" if answer.kind == "drop_field" else "other_account"
        result = call.record.get("order", {}).get("result")
        return {"rejected": "order_dead", "overfilled": "fills_over"}.get(result, "ok")

    def refusal(self, call: Call, *, code: str, message: str, status: int) -> Answer:
        """rt_cd가 1인 답. 토큰 발급은 칸의 이름이 다르다."""
        if call.data["name"] == "token":
            payload = {"error_description": message, "error_code": code}
        else:
            payload = {"rt_cd": "1", "msg_cd": code, "msg1": message}
        return Answer(payload, kind="refused", status=status, code=code)

    def shortcut(self, kind: str, call: Call) -> Answer:
        """초당 거래건수 초과와, 서버가 토큰을 버린 것."""
        if kind == "rate_limit":
            return self.refusal(call, code="EGW00201", message="초당 거래건수를 초과하였습니다.", status=500)
        self.state["tokens"].clear()
        return self.refusal(call, code="EGW00123", message="기간이 만료된 token 입니다.", status=500)

    def _answer_token(self) -> Answer:
        at, tokens = now(), self.state["tokens"]
        expires = tokens.get(str(self.state["token"]))
        # 발급한 지 6시간 안이면 같은 토큰을 준다. 지나면 새로 주고, 옛 토큰은 제 만료 때까지 된다.
        if expires is None or at - (datetime.fromisoformat(expires) - _TOKEN_LIFE) >= _TOKEN_REPEAT:
            self.state["token"] += 1
            expires = tokens[str(self.state["token"])] = (at + _TOKEN_LIFE).isoformat(timespec="seconds")
        until = datetime.fromisoformat(expires)
        return Answer(
            {
                "access_token": _token(self.state["token"]),
                "access_token_token_expired": until.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"),
                "token_type": "Bearer",
                "expires_in": int((until - at).total_seconds()),
            }
        )

    def _holidays_from(self, call: Call) -> Answer:
        text = call.data["fields"]["BASS_DT"]
        try:
            first = datetime.strptime(text, "%Y%m%d").date()
        except ValueError:
            return self.refusal(call, code="OPSQ2001", message="ERROR : INPUT FIELD BASS_DT", status=200)
        days = [first + timedelta(days=offset) for offset in range(_HOLIDAY_DAYS)]
        rows = [
            {
                "bass_dt": day.strftime("%Y%m%d"),
                "wday_dvsn_cd": f"{day.isoweekday() % 7 + 1:02d}",
                "bzdy_yn": _yes(self._is_open(day)),
                "tr_day_yn": "Y",
                "opnd_yn": _yes(self._is_open(day)),
                "sttl_day_yn": _yes(self._is_open(day)),
            }
            for day in days
        ]
        end = (days[-1] + timedelta(days=1)).strftime("%Y%m%d")
        return _ok({"ctx_area_nk": end.ljust(20), "ctx_area_fk": text.ljust(20), "output": rows}, "KIOK0500")

    def _is_open(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self._holidays

    def _balance(self, call: Call, account: Mapping[str, Any], number: str) -> Answer:
        rows, value, cost = [], 0, 0
        for symbol, held in sorted(account["holdings"].items()):
            quantity, paid = held["quantity"], Decimal(held["cost"])
            price = self._price(symbol) or 0
            worth, spent = price * quantity, _won(paid)
            value, cost = value + worth, cost + spent
            rate = Decimal(worth - spent) * 100 / spent if spent else Decimal(0)
            rows.append(
                {
                    **_HOLDING_ROW,
                    "pdno": symbol,
                    "prdt_name": self._names.get(symbol, symbol),
                    "hldg_qty": str(quantity),
                    "ord_psbl_qty": str(quantity - self._reserved_shares(symbol, account)),
                    "pchs_avg_pric": f"{paid / quantity:.4f}",
                    "pchs_amt": str(spent),
                    "prpr": str(price),
                    "evlu_amt": str(worth),
                    "evlu_pfls_amt": str(worth - spent),
                    "evlu_pfls_rt": f"{rate:.2f}",
                }
            )
        cash = str(account["cash"])
        today = [order for order in self._today(account) if order["filled"]]
        total = str(account["cash"] + value)
        summary = {
            **_ACCOUNT_ROW,
            **dict.fromkeys(("dnca_tot_amt", "nxdy_excc_amt", "prvs_rcdl_excc_amt"), cash),
            "thdt_buy_amt": str(sum(order["amount"] for order in today if order["side"] == "buy")),
            "thdt_sll_amt": str(sum(order["amount"] for order in today if order["side"] == "sell")),
            "scts_evlu_amt": str(value),
            **dict.fromkeys(("tot_evlu_amt", "nass_amt", "bfdy_tot_asst_evlu_amt"), total),
            "pchs_amt_smtl_amt": str(cost),
            "evlu_amt_smtl_amt": str(value),
            "evlu_pfls_smtl_amt": str(value - cost),
        }
        return self._page(call, rows, {"output2": [summary]}, f"{number}^{self._product}^N^N^02^01^N^", "KIOK0510")

    def _buyable(self, call: Call, account: Mapping[str, Any], number: str) -> Answer:
        amount = str(max(0, account["cash"] - self._reserved_cash(account)))
        names = ("ord_psbl_cash", "nrcvb_buy_amt", "max_buy_amt")
        return _ok({"output": {**_BUYABLE_ROW, **dict.fromkeys(names, amount)}}, "KIOK0510")

    def _order_list(self, call: Call, account: Mapping[str, Any], number: str) -> Answer:
        fields = call.data["fields"]
        first, last = fields["INQR_STRT_DT"], fields["INQR_END_DT"]
        side = {"01": "sell", "02": "buy"}.get(fields["SLL_BUY_DVSN_CD"])
        orders = [
            order
            for order in account["orders"]
            if first <= order["day"] <= last
            and side in (None, order["side"])
            and fields["PDNO"] in ("", order["symbol"])
            and fields["ODNO"] in ("", order["id"])
            and {"01": order["filled"] > 0, "02": order["remaining"] > 0}.get(fields["CCLD_DVSN"], True)
        ]
        if fields["INQR_DVSN"] == "00":
            orders.reverse()
        filled, amount = sum(order["filled"] for order in orders), sum(order["amount"] for order in orders)
        totals = {
            # 정정과 취소의 요청은 새 주문이 아니므로 세지 않는다. 진짜가 어떻게 세는지는 모른다.
            "tot_ord_qty": str(sum(order["quantity"] for order in orders if not order["original"])),
            "tot_ccld_qty": str(filled),
            "tot_ccld_amt": str(amount),
            "prsm_tlex_smtl": "0",
            "pchs_avg_pric": f"{Decimal(amount) / filled:.4f}" if filled else "0",
        }
        key = f"{number}^{self._product}^{first}^{last}^ ^00^00^"
        return self._page(call, [self._order_row(order) for order in orders], {"output2": totals}, key, "KIOK0460")

    def _order_row(self, order: Mapping[str, Any]) -> dict[str, str]:
        name = self._names.get(order["symbol"], order["symbol"])
        average = f"{Decimal(order['amount']) / order['filled']:.4f}" if order["filled"] else "0"
        return {
            **_ORDER_ROW,
            "ord_dt": order["day"],
            "ord_gno_brno": _BRANCH,
            "odno": order["id"],
            "orgn_odno": order["original"],
            "ord_dvsn_name": "시장가" if order["market"] else "지정가",
            "sll_buy_dvsn_cd": "01" if order["side"] == "sell" else "02",
            "sll_buy_dvsn_cd_name": ("매도" if order["side"] == "sell" else "매수") + ("취소" if order["is_cancel"] else ""),
            "pdno": order["symbol"],
            "prdt_name": name,
            "ord_qty": str(order["quantity"]),
            "ord_unpr": "0" if order["market"] else str(order["price"]),
            "ord_tmd": order["time"],
            "tot_ccld_qty": str(order["filled"]),
            "avg_prvs": average,
            "cncl_yn": "Y" if order["cancelled"] else "",
            "tot_ccld_amt": str(order["amount"]),
            "ordr_empno": "OpenAPI" if order["by"] == "api" else "",
            "ord_dvsn_cd": "01" if order["market"] else "00",
            "cncl_cfrm_qty": str(order["cancelled"]),
            "rmn_qty": str(order["remaining"]),
            "rjct_qty": str(order["rejected"]),
            "excg_id_dvsn_Cd": "KRX",
        }

    def _page(self, call: Call, rows: list[dict[str, str]], rest: dict[str, Any], key: str, code: str) -> Answer:
        start, size = call.data["start"], self._rows[call.data["name"]]
        more = start + size < len(rows)
        payload = {
            "ctx_area_fk100": key,
            "ctx_area_nk100": str(start + size) if more else "",
            "output1": rows[start : start + size],
            **rest,
        }
        answer = _ok(payload, code)
        answer.headers["tr_cont"] = "M" if more else "D"
        return answer

    # 주문

    def _order(self, call: Call) -> Answer:
        fields, side = call.data["fields"], call.data["name"]
        symbol, quantity = fields["PDNO"], int(fields["ORD_QTY"])
        price = self._price(symbol)
        limit = 0 if fields["ORD_DVSN"] == "01" else int(fields["ORD_UNPR"])
        # 거절의 코드와 글은 확인하지 못했다.
        if price is None or (fields["ORD_DVSN"] == "00" and limit == 0):
            return self.refusal(call, code="PRACTICE1", message="가격을 모르는 종목이거나 가격이 틀린 주문입니다.", status=200)
        cost = (limit or price) * quantity
        if side == "buy" and cost + self._fee_of(cost) > self.state["cash"] - self._reserved_cash(self.state):
            return self.refusal(call, code="PRACTICE2", message="주문가능금액을 초과했습니다.", status=200)
        held = self.state["holdings"].get(symbol, {"quantity": 0})["quantity"]
        if side == "sell" and quantity > held - self._reserved_shares(symbol, self.state):
            return self.refusal(call, code="PRACTICE3", message="주문가능수량을 초과했습니다.", status=200)
        order = self._new_order(side, symbol, quantity, limit)
        wanted = call.data.get("outcome", {})
        crosses = not limit or (limit >= price if side == "buy" else limit <= price)
        result = wanted.get("result") or ("filled" if crosses else "open")
        if not crosses:
            price = limit  # 고장으로 체결시켜도 지정가보다 나쁜 값은 아니다.
        if result == "rejected":
            order["remaining"], order["rejected"] = 0, quantity
        elif result == "partial":
            self._fill(order, min(wanted.get("quantity", 1), quantity), price)
        elif result == "overfilled":
            self._fill(order, quantity + wanted.get("quantity", 1), price)
        elif result == "filled":
            self._fill(order, quantity, price)
        call.record["order"].update(order_id=order["id"], result=result)
        return self._sent(order)

    def _cancel_request(self, call: Call) -> Answer:
        original = call.data["fields"]["ORGN_ODNO"]
        order = next((each for each in self._today() if each["id"] == original and each["remaining"]), None)
        if order is None or not int(call.data["fields"]["ORD_QTY"]):
            return self.refusal(call, code="PRACTICE4", message="취소할 수량이 없습니다.", status=200)
        request = self._cancel(order)
        call.record["order"].update(order_id=request["id"], symbol=order["symbol"], side=order["side"])
        return self._sent(request)

    def _sent(self, order: Mapping[str, Any]) -> Answer:
        answer = _ok({}, "APBK0013", "주문 전송 완료 되었습니다.")
        answer.payload["output"] = {"KRX_FWDG_ORD_ORGNO": _BRANCH, "ODNO": order["id"], "ORD_TMD": order["time"]}
        return answer

    def _new_order(self, side: str, symbol: str, quantity: int, price: int, *, by: str = "api") -> dict[str, Any]:
        at = now()
        order = {
            "day": at.strftime("%Y%m%d"),
            "time": at.strftime("%H%M%S"),
            "id": f"{self.state['next_order']:010d}",
            "original": "",
            "side": side,
            "symbol": symbol,
            "market": not price,
            "price": price,
            "quantity": quantity,
            "remaining": quantity,
            **dict.fromkeys(("filled", "amount", "rejected", "cancelled"), 0),
            "by": by,
            "is_cancel": False,
        }
        self.state["next_order"] += 1
        self.state["orders"].append(order)
        return order

    def _cancel(self, order: dict[str, Any]) -> dict[str, Any]:
        """남은 수량을 취소하고, 취소 요청의 줄을 더한다."""
        request = self._new_order(order["side"], order["symbol"], order["remaining"], order["price"], by=order["by"])
        request.update(original=order["id"], remaining=0, is_cancel=True)
        order["cancelled"], order["remaining"] = order["remaining"], 0
        return request

    def _fill(self, order: dict[str, Any], quantity: int, price: int) -> None:
        amount = quantity * price
        # 나눠 체결돼도 한 번에 체결된 것과 비용이 같게, 주문의 합으로 셈해 늘어난 만큼만 뗀다.
        before, after = order["amount"], order["amount"] + amount
        fee, tax = self._fee_of(after) - self._fee_of(before), _won(after * self._tax) - _won(before * self._tax)
        order["filled"] += quantity
        order["amount"] = after
        order["remaining"] = max(0, order["remaining"] - quantity)
        held = self.state["holdings"].get(order["symbol"], {"quantity": 0, "cost": "0"})
        count, cost = held["quantity"], Decimal(held["cost"])
        if order["side"] == "buy":
            self.state["cash"] -= amount + fee
            self._hold(order["symbol"], count + quantity, cost + amount)
        else:
            self.state["cash"] += amount - fee - tax
            left = max(0, count - quantity)
            self._hold(order["symbol"], left, cost * left / count if count else Decimal(0))

    def _hold(self, symbol: str, quantity: int, cost: Decimal) -> None:
        if quantity > 0:
            self.state["holdings"][symbol] = {"quantity": quantity, "cost": str(cost)}
        else:
            self.state["holdings"].pop(symbol, None)

    def _today(self, account: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        day = now().strftime("%Y%m%d")
        return [order for order in (account or self.state)["orders"] if order["day"] == day]

    def _reserved_cash(self, account: Mapping[str, Any]) -> int:
        """아직 열린 매수가 잡아 둔 돈과 수수료. 진짜 시장가는 상한가로 잡는다고 하나 여기서는 지금 가격으로 잡는다."""
        total = 0
        for order in self._today(account):
            if order["side"] == "buy" and order["remaining"]:
                rest = (order["price"] or self._price(order["symbol"]) or 0) * order["remaining"]
                total += rest + self._fee_of(order["amount"] + rest) - self._fee_of(order["amount"])
        return total

    def _fee_of(self, amount: int) -> int:
        return _won(amount * self._fee)

    def _reserved_shares(self, symbol: str, account: Mapping[str, Any]) -> int:
        mine = [order for order in self._today(account) if order["side"] == "sell" and order["symbol"] == symbol]
        return sum(order["remaining"] for order in mine)

    def _price(self, symbol: str) -> int | None:
        """그날의 가격. 날마다 적었으면 오늘까지의 가장 새것이다."""
        today = now().date().isoformat()
        known = [day for day in self._prices.get(symbol, {}) if day <= today]
        return self._prices[symbol][max(known)] if known else None


def _account_number(value: object, name: str) -> str:
    # 진짜 계좌번호로는 시작하지 않는다.
    need(isinstance(value, str) and len(value) == 8 and value.isdigit(), f"{name} must be 8 digits")
    need(str(value).startswith("0000"), f"{name} must start with 0000 so that it cannot be a real one")
    return str(value)


def _account(config: Mapping[str, Any]) -> dict[str, Any]:
    need(is_count(config["cash"]), "cash must be whole won")
    holdings = config.get("holdings", {})
    need(isinstance(holdings, dict), "holdings must be an object")
    made = {}
    for symbol, held in holdings.items():
        names = {"quantity", "average_price"}
        held = only_keys(held, names, f"holdings.{symbol}", names)
        need(is_count(held["quantity"], 1) and is_count(held["average_price"], 1), f"holdings.{symbol} must be whole numbers")
        made[symbol] = {"quantity": held["quantity"], "cost": str(held["quantity"] * held["average_price"])}
    return {"cash": config["cash"], "holdings": made}


def _prices(value: object) -> dict[str, dict[str, int]]:
    need(isinstance(value, dict), "prices must be an object")
    made: dict[str, dict[str, int]] = {}
    for symbol, price in value.items():  # type: ignore[attr-defined]
        by_day = price if isinstance(price, dict) else {"0001-01-01": price}
        need(by_day and all(is_count(each, 1) for each in by_day.values()), f"prices.{symbol} must be whole won")
        try:
            made[symbol] = {date.fromisoformat(day).isoformat(): each for day, each in by_day.items()}
        except ValueError:
            raise ConfigError(f"prices.{symbol} has a bad date") from None
    return made


def _token(number: int) -> str:
    return f"PRACTICE-TOKEN-{number:06d}"


def _won(amount: Decimal) -> int:
    return int(Decimal(amount).quantize(Decimal(1), ROUND_HALF_UP))


def _yes(value: bool) -> str:
    return "Y" if value else "N"


def _ok(payload: dict[str, Any], code: str, message: str = "조회가 완료되었습니다") -> Answer:
    return Answer({**payload, "rt_cd": "0", "msg_cd": code, "msg1": message}, code=code)


def _drop(payload: dict[str, Any], places: tuple[str, ...], field: str) -> None:
    payload.pop(field, None)
    for place in places:
        rows = payload.get(place)
        for row in rows if isinstance(rows, list) else [rows]:
            if isinstance(row, dict):
                row.pop(field, None)


def _query_fields(target: str) -> dict[str, str] | None:
    pairs = parse_qsl(urlsplit(target).query, keep_blank_values=True)
    fields = dict(pairs)
    return fields if len(fields) == len(pairs) else None


def _json_fields(body: bytes) -> dict[str, str] | None:
    try:
        fields = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(fields, dict) or not all(isinstance(value, str) for value in fields.values()):
        return None
    return fields


if __name__ == "__main__":
    sys.exit(run(FakeKis))
