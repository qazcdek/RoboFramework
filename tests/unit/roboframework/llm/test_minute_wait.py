"""무료의 분 한도에서 기다렸다 부르기, 무료 한도에서 같은 모델의 유료로 잇기(S73), 한도의 종류를 가짜 HTTP로 검증한다.

실제 Gemini는 부르지 않는다. 키는 가짜다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import BudgetedLLM, CostLedger, LLMBudgetError, LLMError, LLMLimit
from roboframework.llm.budget import create_llm
from roboframework.llm.client import LLMCause, LLMFailure
from roboframework.llm.gemini import FREE_KEY_NAME, KEY_NAME, GeminiClient, HttpRequest, HttpResponse
from roboframework.llm.settings import DEFAULT_SETTINGS, GroupLimit, LLMSettings
from tests.unit.roboframework.llm.test_free_retry import FLASH, FREE_KEY, HELLO, LITE, NOON, PAID_KEY, Gemini, Ticker

CALLER = "agent.collect.read"


class Keyed(Gemini):
    """어느 키(무료·유료)로 불렸는지 남기는 가짜 Gemini. 유료의 답은 따로 정한다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str] = []
        self.paid: list[object] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        paid = PAID_KEY in request.headers.values()
        self.keys.append("paid" if paid else "free")
        if paid and self.paid:
            item = self.paid.pop(0)
            model = request.url.split("/models/")[1].split(":")[0]
            self.requests.append((model, request))
            if item == 503:
                return HttpResponse(status=503, body=b'{"error": {"code": 503}}')
            raise AssertionError(item)
        return super().__call__(request)


class Clock:
    """sleep이 단조 시계와 벽시계를 함께 흘린다. 잠자는 동안 기록의 잠금을 쥐었는지 본다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, path: Path) -> None:
        self.ticker = Ticker()
        self.now = NOON
        self.path = path
        self.locked_while_sleeping: list[bool] = []

    def sleep(self, seconds: float) -> None:
        # 다른 프로세스처럼 같은 기록의 잠금을 바로 잡아 볼 수 있어야 한다.
        got = threading.Event()

        def grab() -> None:
            with CostLedger(self.path)._locked():
                got.set()

        worker = threading.Thread(target=grab)
        worker.start()
        worker.join(2)
        self.locked_while_sleeping.append(not got.is_set())
        self.ticker.sleep(seconds)
        self.now += dt.timedelta(seconds=seconds)


def _llm(
    http: Gemini,
    path: Path,
    clock: Clock,
    *,
    wait: float | None = 65.0,
    paid: bool = False,
    settings: LLMSettings | None = None,
    fallbacks: tuple[str, ...] = (),
    caller: str = CALLER,
) -> BudgetedLLM:
    first = GeminiClient(api_key=FREE_KEY, model=LITE, tier="free", http=http)
    return BudgetedLLM(
        first,
        settings=settings or LLMSettings(free_model_requests_per_minute={LITE: 2}),
        ledger=CostLedger(path),
        caller=caller,
        clock=lambda: clock.now,
        jitter=lambda: 0.5,
        sleep=clock.sleep,
        monotonic=clock.ticker.monotonic,
        tier="free",
        fallbacks=tuple(first.with_model(model) for model in fallbacks),
        minute_wait_seconds=wait,
        paid_backup=GeminiClient(api_key=PAID_KEY, model=LITE, http=http) if paid else None,
    )


def _rows(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_off_keeps_moving_to_the_next_model_with_a_minute_limit_kind(tmp_path: Path) -> None:
    """기다리기를 켜지 않으면 지금처럼 다음 모델로 넘어가고 기다리지 않는다. 모두 한도면 budget이고 종류는 minute이다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    settings = LLMSettings(free_model_requests_per_minute={LITE: 1, FLASH: 1})
    llm = _llm(http, path, clock, wait=None, settings=settings, fallbacks=(FLASH,))
    llm.complete(HELLO, max_output_tokens=64)
    llm.complete(HELLO, max_output_tokens=64)
    assert http.models() == [LITE, FLASH] and clock.ticker.slept == []
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=64)
    error = caught.value
    assert (error.kind, error.cause, error.limit) == (LLMFailure.BUDGET, LLMCause.MINUTE_QUOTA, LLMLimit.MINUTE)
    assert clock.ticker.slept == []


def test_minute_limit_waits_outside_the_lock_then_calls_the_same_model(tmp_path: Path) -> None:
    """분 한도면 지난 60초의 가장 이른 줄이 빠질 때까지 잠금 없이 기다렸다가 같은 모델을 부른다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, fallbacks=(FLASH,))
    llm.complete(HELLO, max_output_tokens=64)
    clock.now += dt.timedelta(seconds=10)
    llm.complete(HELLO, max_output_tokens=64)
    llm.complete(HELLO, max_output_tokens=64)
    # 첫 줄이 12:00:00, 지금 12:00:10: 50초와 1초를 기다린다. 다른 모델로 넘어가지 않는다.
    assert http.models() == [LITE, LITE, LITE]
    assert clock.ticker.slept == [51.0] and clock.locked_while_sleeping == [False]


def test_provider_minute_429_waits_without_counting_retries(tmp_path: Path) -> None:
    """공급자의 분 한도 429도 retryDelay만큼 기다렸다 같은 모델을 부르고, 다시 부르기의 수에 세지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "minute", "minute", "ok")
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, settings=LLMSettings(free_max_retries=0), fallbacks=(FLASH,))
    assert llm.complete(HELLO, max_output_tokens=64).model == f"{LITE}-001"
    assert http.models() == [LITE, LITE, LITE] and clock.ticker.slept == [30.0, 30.0]


def test_wait_stops_at_the_cap_and_then_moves_on_like_before(tmp_path: Path) -> None:
    """한 호출에서 기다린 합이 최대(65초)를 넘게 되면 더 기다리지 않고 지금처럼 다음 모델로 간다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "minute", "minute", "minute")
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, settings=LLMSettings(free_max_retries=0), fallbacks=(FLASH,))
    assert llm.complete(HELLO, max_output_tokens=64).model == f"{FLASH}-001"
    assert http.models() == [LITE, LITE, LITE, FLASH] and clock.ticker.slept == [30.0, 30.0]


def test_daily_and_money_limits_never_wait_and_say_their_kind(tmp_path: Path) -> None:
    """하루 한도(모델의 하루 수, caller의 하루 수)와 돈의 한도(그림자 값)는 기다리지 않고 종류를 day와 money로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    path = tmp_path / "c.jsonl"
    cases = [
        (LLMSettings(free_model_requests_per_day={LITE: 1}), LLMLimit.DAY),
        (LLMSettings(caller_daily_limits={CALLER: 1}), LLMLimit.DAY),
        (LLMSettings(free_shadow_daily_limit_krw="0.0001"), LLMLimit.MONEY),
    ]
    for index, (settings, kind) in enumerate(cases):
        http = Gemini()
        clock = Clock(tmp_path / f"{index}.jsonl")
        llm = _llm(http, tmp_path / f"{index}.jsonl", clock, settings=settings)
        if kind is LLMLimit.DAY:
            llm.complete(HELLO, max_output_tokens=64)
        with pytest.raises(LLMBudgetError) as caught:
            llm.complete(HELLO, max_output_tokens=64)
        assert caught.value.limit is kind and clock.ticker.slept == []
    assert not path.exists()


def test_paid_money_limit_is_money_and_settings_failure_is_no_limit(tmp_path: Path) -> None:
    """유료의 하루 원화 한도는 money이고, 한도가 아닌 실패(연결 실패)는 종류가 없다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    paid = BudgetedLLM(
        GeminiClient(api_key=PAID_KEY, model=LITE, http=http),
        settings=LLMSettings(daily_limit_krw="0.0001"),
        ledger=CostLedger(tmp_path / "c.jsonl"),
        caller="agent.a",
        clock=lambda: NOON,
    )
    with pytest.raises(LLMBudgetError) as caught:
        paid.complete(HELLO, max_output_tokens=64)
    assert caught.value.limit is LLMLimit.MONEY
    assert LLMError("x", kind=LLMFailure.NETWORK).limit is None
    assert LLMError("x", cause=LLMCause.DAILY_QUOTA).limit is LLMLimit.DAY


@pytest.mark.parametrize("caller", [CALLER, "agent.convert.formula", "agent.convert.code", "agent.convert.code_repair"])
def test_free_limit_goes_to_paid_of_the_same_model_within_free_count(tmp_path: Path, caller: str) -> None:
    """무료 한도에 걸리면 같은 모델의 유료로 한 번 부르고, 유료 수가 그날 답한 무료 수를 넘게 되면 기다린다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Keyed()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, paid=True, caller=caller)
    for _ in range(5):
        llm.complete(HELLO, max_output_tokens=64)
    # 무료 2번(분 한도 2), 유료 2번(무료 수까지), 다섯째는 기다렸다 무료.
    assert http.keys == ["free", "free", "paid", "paid", "free"]
    assert clock.ticker.slept == [61.0] and clock.locked_while_sleeping == [False]
    rows = [row for row in _rows(path) if row["kind"] == "reserve"]
    assert [row["tier"] for row in rows] == ["free", "free", "paid", "paid", "free"]
    assert all(row["model"] == LITE for row in rows)
    paid_costs = [Decimal(str(row["cost_krw"])) for row in rows if row["tier"] == "paid"]
    assert all(cost > 0 for cost in paid_costs)


def test_unsent_free_calls_do_not_earn_paid_calls(tmp_path: Path) -> None:
    """보내지 못했거나 실패한 무료 호출은 무료 수에 세지 않아, 유료를 부르지 않고 그 까닭을 무료와 유료로 나누어 적는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Keyed()
    http.script(LITE, "daily")
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, paid=True)
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=64)
    assert http.keys == ["free"]
    text = str(caught.value)
    assert f"{LITE} (free)" in text and f"{LITE} (paid) refused" in text and caught.value.limit is LLMLimit.DAY
    assert PAID_KEY not in text and FREE_KEY not in text


def test_paid_backup_keeps_the_money_limits_and_reports_paid_failures(tmp_path: Path) -> None:
    """유료로 이어도 agent. 무리의 원화 한도를 지키고, 유료 키의 실패는 (paid)로 따로 적는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Keyed()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    poor = LLMSettings(
        free_model_requests_per_minute={LITE: 1},
        caller_group_limits={"agent.": GroupLimit(daily_limit_krw=Decimal("0.0001"), monthly_limit_krw=Decimal(1))},
    )
    llm = _llm(http, path, clock, paid=True, wait=None, settings=poor)
    llm.complete(HELLO, max_output_tokens=64)
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=64)
    assert http.keys == ["free"] and "(paid) refused" in str(caught.value)
    http2 = Keyed()
    http2.paid = [503]
    path2 = tmp_path / "d.jsonl"
    clock2 = Clock(path2)
    llm2 = _llm(http2, path2, clock2, paid=True, wait=None, settings=LLMSettings(free_model_requests_per_minute={LITE: 1}))
    llm2.complete(HELLO, max_output_tokens=64)
    with pytest.raises(LLMError) as failed:
        llm2.complete(HELLO, max_output_tokens=64)
    assert http2.keys == ["free", "paid"] and f"{LITE} (paid) " in str(failed.value)


def test_create_llm_switches_on_wait_and_paid_backup_only_when_asked(tmp_path: Path) -> None:
    """create_llm은 켠 때만 기다리기(설정의 65초)와 유료로 잇기를 쓰고, 유료로 이으면 다른 무료 모델로 넘기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    assert DEFAULT_SETTINGS.free_minute_wait_seconds == 65.0
    keys = {FREE_KEY_NAME: FREE_KEY, KEY_NAME: PAID_KEY}
    common = {"environ": {"ROBOFRAMEWORK_LLM_DIR": str(tmp_path)}, "lookup": keys.get, "http": Gemini()}
    plain = create_llm(CALLER, tier="free", **common)  # type: ignore[arg-type]
    assert plain._minute_wait is None and plain._paid_backup is None and len(plain._clients) > 1
    both = create_llm(CALLER, tier="free", wait_for_minute_limit=True, paid_backup=True, **common)  # type: ignore[arg-type]
    assert both._minute_wait == 65.0 and [client.model for client in both._clients] == [LITE]
    assert both._paid_backup is not None and both._paid_backup.tier == "paid" and both._paid_backup.model == LITE
    no_paid_key = {**common, "lookup": {FREE_KEY_NAME: FREE_KEY}.get}
    missing = create_llm(CALLER, tier="free", paid_backup=True, **no_paid_key)  # type: ignore[arg-type]
    assert missing._paid_backup is None and "is not set" in str(missing._paid_backup_missing)
    with pytest.raises(ValueError):
        create_llm("agent.a", paid_backup=True, **common)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        create_llm(CALLER, tier="free", wait_for_minute_limit="yes", **common)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        LLMSettings(free_minute_wait_seconds=0)


class Failing(Keyed):
    """무료 키의 요청을 정한 실패(연결 거절, 이름을 찾지 못함, 시간 초과, 503)로 끝내는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, failure: str) -> None:
        super().__init__()
        self.failure = failure

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if PAID_KEY in request.headers.values():
            return super().__call__(request)
        self.keys.append("free")
        if self.failure == "refused":
            raise ConnectionRefusedError(111, "Connection refused")
        if self.failure == "dns":
            import socket

            raise socket.gaierror(-2, "Name or service not known")
        if self.failure == "timeout":
            raise TimeoutError("timed out")
        return HttpResponse(status=503, body=b'{"error": {"code": 503, "status": "UNAVAILABLE"}}')


@pytest.mark.parametrize("failure", ["refused", "dns", "timeout", 503])
def test_free_calls_without_an_answer_do_not_earn_paid_calls(tmp_path: Path, failure: object) -> None:
    """답을 받지 못한 무료 호출(연결 거절, 이름을 찾지 못함, 시간 초과, 503)은 무료 수에 세지 않아 유료가 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Failing(str(failure))
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    settings = LLMSettings(free_model_requests_per_minute={LITE: 2}, free_max_retries=0)
    llm = _llm(http, path, clock, paid=True, wait=None, settings=settings)
    for _ in range(4):
        with pytest.raises(LLMError):
            llm.complete(HELLO, max_output_tokens=64)
    assert "paid" not in http.keys
    settles = [row for row in _rows(path) if row["kind"] == "settle"]
    assert settles and not any(row.get("answered") for row in settles)


def test_old_rows_without_the_answer_mark_are_not_counted(tmp_path: Path) -> None:
    """답을 받았다는 표시가 없는 옛 확정 줄은 토큰이 있어도 무료 수에 세지 않는다. 답을 받은 줄에만 표시가 남는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Keyed()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, paid=True, wait=None, settings=LLMSettings(free_model_requests_per_minute={LITE: 1}))
    llm.complete(HELLO, max_output_tokens=64)
    rows = _rows(path)
    assert rows[-1]["kind"] == "settle" and rows[-1]["answered"] is True
    # 표시를 지워 옛 줄처럼 만든다.
    del rows[-1]["answered"]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(LLMBudgetError):
        llm.complete(HELLO, max_output_tokens=64)
    assert http.keys == ["free"]


def test_shortest_wait_is_one_second(tmp_path: Path) -> None:
    """공급자가 0초 뒤에 다시 하라고 해도 가장 짧은 기다림은 1초다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    zero = json.loads(
        __import__("tests.unit.roboframework.llm.test_free_retry", fromlist=["MINUTE"]).MINUTE.decode().replace('"30s"', '"0s"')
    )
    http = Gemini()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    llm = _llm(http, path, clock, settings=LLMSettings(free_max_retries=0))
    real = http.__call__
    calls = {"n": 0}

    def once(request: HttpRequest) -> HttpResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return HttpResponse(status=429, body=json.dumps(zero).encode())
        return real(request)

    llm._inner._http = once  # type: ignore[attr-defined]
    llm.complete(HELLO, max_output_tokens=64)
    assert clock.ticker.slept == [1.0]


def test_free_caller_daily_count_counts_only_free_calls(tmp_path: Path) -> None:
    """무료로 부르는 쪽의 하루 횟수 한도는 무료 호출만 센다. 그 쪽의 유료 잇기는 이 수로 막지 않고 S73 셈이 막는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    http = Keyed()
    path = tmp_path / "c.jsonl"
    clock = Clock(path)
    settings = LLMSettings(free_model_requests_per_minute={LITE: 2}, caller_daily_limits={CALLER: 2})
    llm = _llm(http, path, clock, paid=True, wait=None, settings=settings)
    for _ in range(4):
        llm.complete(HELLO, max_output_tokens=64)
    # 무료 2번이 하루 한도를 채워도 유료 2번(무료 수까지)은 나간다.
    assert http.keys == ["free", "free", "paid", "paid"]
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=64)
    assert caught.value.limit is LLMLimit.DAY and http.keys == ["free", "free", "paid", "paid"]
