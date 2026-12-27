"""비용 한도 roboframework.llm.budget을 가짜 안 클라이언트로 검증한다. 실제 Gemini는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
import multiprocessing
import os
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    BudgetedLLM,
    Completion,
    CostLedger,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    LLMSettings,
    Message,
    ModelPrice,
    Role,
    Usage,
)
from roboframework.llm.budget import KST, cost_krw, estimate_input_tokens

MODEL = "test-model"
# 100만 토큰당 입력 1달러, 캐시 0.1달러, 출력 2달러, 1달러 1,000원: 입력 토큰 0.001원, 출력 0.002원.
PRICE = ModelPrice(
    model=MODEL,
    since=dt.date(2026, 1, 1),
    input=Decimal(1),
    cached_input=Decimal("0.1"),
    output=Decimal(2),
    thinking_reserve_tokens=1000,
)
SETTINGS = LLMSettings(
    model=MODEL,
    daily_limit_krw=Decimal(10),
    monthly_limit_krw=Decimal(25),
    krw_per_usd=Decimal(1000),
    max_retries=2,
    retry_base_seconds=Decimal(1),
    prices=(PRICE,),
)
SECRET_TEXT = "프롬프트-비밀-글-xyz"
HELLO = [Message(role=Role.USER, content=SECRET_TEXT)]
NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)


class FakeLLM(LLMClient):
    """정해 둔 결과나 예외를 차례로 내는 가짜 안 클라이언트.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    model = MODEL

    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls = 0

    def _complete(self, messages: tuple[Message, ...], max_output_tokens: int, options: object) -> Completion:
        self.calls += 1
        item = self.results.pop(0) if self.results else done(10, 10)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]


def done(input_tokens: int, output_tokens: int, **extra: int) -> Completion:
    """정해 둔 사용량의 성공 결과.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    usage = Usage(input_tokens=input_tokens, output_tokens=output_tokens, **extra)
    return Completion(text="답 " + SECRET_TEXT, usage=usage, model=MODEL)


class Clock:
    """테스트가 옮기는 시계.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, now: dt.datetime) -> None:
        self.now = now

    def __call__(self) -> dt.datetime:
        return self.now


def budgeted(
    inner: LLMClient, path: Path, clock: Clock | None = None, settings: LLMSettings = SETTINGS
) -> tuple[BudgetedLLM, list[float]]:
    """가짜 시계와 기다림을 쓰는 BudgetedLLM과 기다린 시간 목록.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    slept: list[float] = []
    llm = BudgetedLLM(
        inner,
        settings=settings,
        ledger=CostLedger(path),
        caller="agent.test",
        sleep=slept.append,
        clock=clock or Clock(NOON),
        jitter=lambda: 0.0,
    )
    return llm, slept


def worst_krw(max_output: int, messages: list[Message] = HELLO) -> Decimal:
    """이 테스트의 값 표로 센 최악의 비용.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    worst = Usage(input_tokens=estimate_input_tokens(tuple(messages)), output_tokens=max_output + 1000)
    return cost_krw(worst, PRICE, Decimal(1000))


def rows(path: Path) -> list[dict[str, object]]:
    """비용 기록의 줄들.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_cost_and_estimate() -> None:
    """비용은 캐시 입력만 캐시 값이고, 입력 어림은 UTF-8 바이트에 메시지마다 16을 더한다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    usage = Usage(input_tokens=1000, output_tokens=500, cached_input_tokens=400)
    assert cost_krw(usage, PRICE, Decimal(1000)) == Decimal("0.6") + Decimal("0.04") + Decimal(1)
    assert estimate_input_tokens((Message(role=Role.USER, content="가a"),)) == 4 + 16


def test_reserve_then_settle_with_actual_usage(tmp_path: Path) -> None:
    """잡아 둔 뒤 실제 사용량으로 바꾸고, 기록에는 글이 없고 파일은 주인만 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "llm" / "cost.jsonl"
    llm, _ = budgeted(FakeLLM(done(100, 50, thought_tokens=20)), path)
    result = llm.complete(HELLO, max_output_tokens=500)
    assert result.text.startswith("답")
    reserve, settle = rows(path)
    assert reserve["kind"] == "reserve" and Decimal(str(reserve["cost_krw"])) == worst_krw(500)
    assert settle["kind"] == "settle" and settle["id"] == reserve["id"]
    assert Decimal(str(settle["cost_krw"])) == Decimal("0.2")
    assert settle["thought_tokens"] == 20 and settle["caller"] == "agent.test"
    assert set(settle) == {
        "v", "id", "kind", "at", "caller", "model", "input_tokens", "cached_input_tokens",
        "output_tokens", "thought_tokens", "cost_krw", "over_reserve", "tier", "shadow_cost_krw",
    }
    assert settle["v"] == 2 and settle["tier"] == "paid" and settle["shadow_cost_krw"] == "0"
    assert SECRET_TEXT not in path.read_text()
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert os.stat(path.parent).st_mode & 0o777 == 0o700
    assert llm.spent().day_krw == Decimal("0.2")


def test_refuses_before_calling_when_limit_would_be_exceeded(tmp_path: Path) -> None:
    """최악의 비용이 한도를 넘으면 부르지 않고, 한도 안의 작은 호출은 부른다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    inner = FakeLLM()
    llm, _ = budgeted(inner, tmp_path / "cost.jsonl")
    # 출력 5,000토큰 + 여유 1,000 = 12원 > 하루 10원
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=5000)
    assert caught.value.kind is LLMFailure.BUDGET and inner.calls == 0
    assert not (tmp_path / "cost.jsonl").exists() or rows(tmp_path / "cost.jsonl") == []
    llm.complete(HELLO, max_output_tokens=100)
    assert inner.calls == 1


def test_lost_answer_counts_reserved_and_known_failure_usage(tmp_path: Path) -> None:
    """답을 잃으면 잡아 둔 만큼, 실패 사용량이 있으면 그것, 닿지 않은 실패는 0으로 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    inner = FakeLLM(
        LLMError("lost", kind=LLMFailure.NETWORK, lost=True),
        LLMError("cut", kind=LLMFailure.TRUNCATED, usage=Usage(input_tokens=1000, output_tokens=1000)),
        LLMError("bad", kind=LLMFailure.BAD_REQUEST),
        RuntimeError("bug"),
    )
    llm, _ = budgeted(inner, path)
    for expected in (LLMError, LLMError, LLMError, RuntimeError):
        with pytest.raises(expected):
            llm.complete(HELLO, max_output_tokens=100)
    settles = [Decimal(str(row["cost_krw"])) for row in rows(path) if row["kind"] == "settle"]
    assert settles == [worst_krw(100), Decimal(3), Decimal(0), worst_krw(100)]


def test_crash_between_reserve_and_settle_keeps_reserved(tmp_path: Path) -> None:
    """잡아 둔 뒤 결과를 쓰지 못하면(꺼짐) 잡아 둔 만큼 쓴 것으로 남는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "cost.jsonl"
    ledger = CostLedger(path)
    usage = Usage(input_tokens=0, output_tokens=0)
    ledger.reserve(now=NOON, caller="a", model=MODEL, usage=usage, cost=Decimal(7), settings=SETTINGS)
    llm, _ = budgeted(FakeLLM(), path)
    assert llm.spent().day_krw == Decimal(7)
    with pytest.raises(LLMBudgetError):
        llm.complete(HELLO, max_output_tokens=1000)


def test_settle_failure_keeps_reserved_and_returns_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """결과를 쓰지 못해도 부른 결과는 돌려주고, 잡아 둔 것이 쓴 것으로 남는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(FakeLLM(done(1, 1)), path)

    def fail(*args: object, **kwargs: object) -> None:
        raise LLMBudgetError("x", kind=LLMFailure.LEDGER)

    monkeypatch.setattr(CostLedger, "settle", fail)
    assert llm.complete(HELLO, max_output_tokens=100).text.startswith("답")
    assert [row["kind"] for row in rows(path)] == ["reserve"]
    assert llm.spent().day_krw == worst_krw(100)


def test_over_reserve_is_recorded(tmp_path: Path) -> None:
    """실제가 잡아 둔 것보다 크면 실제를 쓰고 표시한다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(FakeLLM(done(10, 3000)), path)
    llm.complete(HELLO, max_output_tokens=100)
    settle = rows(path)[-1]
    assert settle["over_reserve"] is True and Decimal(str(settle["cost_krw"])) == Decimal("6.01")


def test_retries_only_429_and_5xx_and_counts_each(tmp_path: Path) -> None:
    """429와 5xx만 정한 횟수만큼 다시 부르고, 기다림은 늘어나며, 시도마다 비용을 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    limited = LLMError("429", kind=LLMFailure.RATE_LIMIT, retryable=True)
    server = LLMError("503", kind=LLMFailure.SERVER, retryable=True, lost=True)
    inner = FakeLLM(limited, server, done(10, 10))
    llm, slept = budgeted(inner, path)
    llm.complete(HELLO, max_output_tokens=100)
    assert inner.calls == 3 and slept == [1.0, 2.0]
    settles = [Decimal(str(row["cost_krw"])) for row in rows(path) if row["kind"] == "settle"]
    assert settles == [Decimal(0), worst_krw(100), Decimal("0.03")]

    inner = FakeLLM(limited, limited, limited, limited)
    llm, slept = budgeted(inner, tmp_path / "other.jsonl")
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=100)
    assert caught.value.kind is LLMFailure.RATE_LIMIT and inner.calls == 3

    inner = FakeLLM(LLMError("401", kind=LLMFailure.AUTH))
    llm, slept = budgeted(inner, tmp_path / "third.jsonl")
    with pytest.raises(LLMError):
        llm.complete(HELLO, max_output_tokens=100)
    assert inner.calls == 1 and slept == []


def test_retry_stops_when_budget_runs_out(tmp_path: Path) -> None:
    """다시 부르는 도중 한도가 차면 더 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    server = LLMError("503", kind=LLMFailure.SERVER, retryable=True, lost=True)
    inner = FakeLLM(server, server, server)
    llm, _ = budgeted(inner, tmp_path / "cost.jsonl")
    # 한 번에 약 4.04원을 잡아 두므로 세 번째는 하루 10원을 넘는다.
    with pytest.raises(LLMBudgetError):
        llm.complete(HELLO, max_output_tokens=1000)
    assert inner.calls == 2


def test_unknown_model_is_never_called(tmp_path: Path) -> None:
    """값 표에 없거나 아직 값이 시작하지 않은 모델은 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    other = FakeLLM()
    other.model = "not-in-table"
    with pytest.raises(LLMBudgetError):
        budgeted(other, tmp_path / "cost.jsonl")
    later = LLMSettings(
        model=MODEL,
        prices=(ModelPrice(model=MODEL, since=dt.date(2027, 1, 1), input=1, cached_input=1, output=1),),
    )
    with pytest.raises(LLMBudgetError):
        budgeted(FakeLLM(), tmp_path / "cost.jsonl", settings=later)
    assert other.calls == 0


def test_day_and_month_boundaries_in_kst(tmp_path: Path) -> None:
    """날과 달은 잡아 둔 때의 KST로 센다. UTC로는 같은 날이어도 KST 자정을 넘으면 새날이다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    ledger = CostLedger(path)
    usage = Usage(input_tokens=0, output_tokens=0)
    late = dt.datetime(2026, 12, 31, 23, 59, tzinfo=KST)
    ledger.reserve(now=late, caller="a", model=MODEL, usage=usage, cost=Decimal(9), settings=SETTINGS)
    # 자정을 넘겨 끝났어도 앞날에 센다.
    ident = ledger.reserve(now=late, caller="a", model=MODEL, usage=usage, cost=Decimal(1), settings=SETTINGS)
    after = dt.datetime(2027, 1, 1, 0, 1, tzinfo=KST)
    ledger.settle(ident, now=after, caller="a", model=MODEL, usage=usage, cost=Decimal("0.5"), over_reserve=False)
    assert ledger.spent(late).day_krw == Decimal("9.5")
    assert ledger.spent(after).day_krw == 0 and ledger.spent(after).month_krw == 0
    # 2027-01-01 00:01 KST는 UTC로 2026-12-31 15:01이다.
    assert ledger.spent(after.astimezone(dt.UTC)).day_krw == 0
    mid = dt.datetime(2026, 12, 20, 12, tzinfo=KST)
    ledger.reserve(now=mid, caller="a", model=MODEL, usage=usage, cost=Decimal(8), settings=SETTINGS)
    assert ledger.spent(late).month_krw == Decimal("17.5")
    with pytest.raises(LLMBudgetError, match="monthly"):
        ledger.reserve(now=dt.datetime(2026, 12, 30, tzinfo=KST), caller="a", model=MODEL, usage=usage, cost=Decimal(8), settings=SETTINGS)


def test_torn_last_line_is_repaired_and_broken_ledger_refuses(tmp_path: Path) -> None:
    """줄바꿈 없이 끊긴 마지막 줄은 잘라 내고, 가운데 깨진 줄이나 읽을 수 없는 기록이면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "cost.jsonl"
    inner = FakeLLM()
    llm, _ = budgeted(inner, path)
    llm.complete(HELLO, max_output_tokens=10)
    with open(path, "ab") as handle:
        handle.write(b'{"v": 1, "id": "torn", "ki')
    llm.complete(HELLO, max_output_tokens=10)
    assert all(row["id"] != "torn" for row in rows(path)) and len(rows(path)) == 4

    path.write_text(path.read_text() + "garbage\n" + path.read_text())
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is LLMFailure.LEDGER and inner.calls == 2

    wrong = tmp_path / "wrong.jsonl"
    wrong.write_text(json.dumps({"v": 2}) + "\n")
    with pytest.raises(LLMBudgetError):
        budgeted(FakeLLM(), wrong)[0].complete(HELLO, max_output_tokens=10)

    unreadable = tmp_path / "unreadable.jsonl"
    unreadable.write_text("")
    unreadable.chmod(0)
    if os.geteuid() != 0:
        with pytest.raises(LLMBudgetError):
            budgeted(FakeLLM(), unreadable)[0].complete(HELLO, max_output_tokens=10)


def test_threads_share_the_limit(tmp_path: Path) -> None:
    """한 프로세스의 여러 스레드가 함께 불러도 잡은 것의 합이 한도를 넘지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "cost.jsonl"
    outcomes: list[str] = []

    def call() -> None:
        llm, _ = budgeted(FakeLLM(LLMError("lost", kind=LLMFailure.NETWORK, lost=True)), path)
        try:
            llm.complete(HELLO, max_output_tokens=1000)
        except LLMBudgetError:
            outcomes.append("refused")
        except LLMError:
            outcomes.append("called")

    threads = [threading.Thread(target=call) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # 한 번에 약 4.04원, 하루 10원: 두 번만 부른다.
    assert outcomes.count("called") == 2
    assert CostLedger(path).spent(NOON).day_krw <= SETTINGS.daily_limit_krw


def _process_call(path: str, results: "multiprocessing.Queue[str]") -> None:
    llm, _ = budgeted(FakeLLM(LLMError("lost", kind=LLMFailure.NETWORK, lost=True)), Path(path))
    try:
        llm.complete(HELLO, max_output_tokens=1000)
    except LLMBudgetError:
        results.put("refused")
    except LLMError:
        results.put("called")


def test_processes_share_the_limit(tmp_path: Path) -> None:
    """여러 프로세스가 같은 기록으로 함께 불러도 한도를 넘지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "cost.jsonl"
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    processes = [context.Process(target=_process_call, args=(str(path), results)) for _ in range(10)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(30)
        assert process.exitcode == 0
    outcomes = [results.get(timeout=5) for _ in processes]
    assert outcomes.count("called") == 2 and outcomes.count("refused") == 8
    assert CostLedger(path).spent(NOON).day_krw <= SETTINGS.daily_limit_krw


def test_usage_less_200_counts_reserved(tmp_path: Path) -> None:
    """사용량이 없는 200 응답(막힘)은 0원이 아니라 잡아 둔 만큼 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    from roboframework.llm import GeminiClient
    from roboframework.llm.gemini import HttpResponse

    def http(request: object) -> HttpResponse:
        body = {"candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": "SAFETY"}]}
        return HttpResponse(status=200, body=json.dumps(body).encode())

    inner = GeminiClient(api_key="k", model=MODEL, http=http)
    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(inner, path)
    with pytest.raises(LLMError):
        llm.complete(HELLO, max_output_tokens=100)
    assert Decimal(str(rows(path)[-1]["cost_krw"])) == worst_krw(100)


def test_complete_last_line_missing_newline_is_kept(tmp_path: Path) -> None:
    """줄바꿈만 빠진 온전한 마지막 줄은 버리지 않고 줄바꿈을 채워 센다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    path = tmp_path / "cost.jsonl"
    ledger = CostLedger(path)
    usage = Usage(input_tokens=0, output_tokens=0)
    ledger.reserve(now=NOON, caller="a", model=MODEL, usage=usage, cost=Decimal(9), settings=SETTINGS)
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    assert ledger.spent(NOON).day_krw == Decimal(9)
    assert path.read_bytes().endswith(b"\n")
    inner = FakeLLM()
    with pytest.raises(LLMBudgetError):
        budgeted(inner, path)[0].complete(HELLO, max_output_tokens=10)
    assert inner.calls == 0 and len(rows(path)) == 1


def test_default_thinking_reserve_is_zero() -> None:
    """생각 토큰은 최대 출력 안에 들므로 기본 값 표의 생각 여유는 0이다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    from roboframework.llm import DEFAULT_SETTINGS

    assert {price.thinking_reserve_tokens for price in DEFAULT_SETTINGS.prices} == {0}


def test_create_llm_decides_paths_in_one_place(tmp_path: Path) -> None:
    """create_llm은 ROBOFRAMEWORK_LLM_DIR 한곳에서 설정과 기록의 경로를 정하고, 없으면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    from roboframework.llm import GeminiClient
    from roboframework.llm.budget import create_llm, llm_paths
    from roboframework.llm.gemini import HttpResponse

    (tmp_path / "llm.toml").write_text(
        'model = "test-model"\nkrw_per_usd = "1000"\n\n[[prices]]\nmodel = "test-model"\n'
        'since = "2026-01-01"\ninput = "1"\ncached_input = "0.1"\noutput = "2"\n'
    )
    environ = {"ROBOFRAMEWORK_LLM_DIR": str(tmp_path)}
    assert llm_paths(environ) == (tmp_path / "llm.toml", tmp_path / "cost-ledger.jsonl")
    sent: list[object] = []

    def http(request: object) -> HttpResponse:
        sent.append(request)
        body = {
            "candidates": [{"content": {"parts": [{"text": "답"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        }
        return HttpResponse(status=200, body=json.dumps(body).encode())

    llm = create_llm("agent.a", environ=environ, lookup=lambda name: "k", http=http, clock=Clock(NOON))
    assert isinstance(llm._inner, GeminiClient) and llm.model == "test-model"
    assert llm.complete(HELLO, max_output_tokens=10).text == "답"
    assert len(rows(tmp_path / "cost-ledger.jsonl")) == 2 and len(sent) == 1
    for bad in ({}, {"ROBOFRAMEWORK_LLM_DIR": "relative/dir"}):
        with pytest.raises(LLMBudgetError) as caught:
            create_llm("agent.a", environ=bad, lookup=lambda name: "k")
        assert caught.value.kind is LLMFailure.LEDGER
    (tmp_path / "llm.toml").write_text("daily_limit_krw = 0.5\n")
    with pytest.raises(LLMBudgetError):
        create_llm("agent.a", environ=environ, lookup=lambda name: "k")


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {"promptTokenCount": 0, "candidatesTokenCount": 0}, {"promptTokenCount": 12}],
)
def test_text_with_unusable_counts_counts_reserved_through_budget(tmp_path: Path, metadata: object) -> None:
    """글이 있는 200의 셈을 믿을 수 없으면 BudgetedLLM은 성공으로 돌려주지 않고 잡아 둔 만큼 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    from roboframework.llm import GeminiClient
    from roboframework.llm.gemini import HttpResponse

    def http(request: object) -> HttpResponse:
        body: dict[str, object] = {
            "candidates": [{"content": {"parts": [{"text": "글"}]}, "finishReason": "STOP"}]
        }
        if metadata is not None:
            body["usageMetadata"] = metadata
        return HttpResponse(status=200, body=json.dumps(body).encode())

    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(GeminiClient(api_key="k", model=MODEL, http=http), path)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=100)
    assert caught.value.kind is LLMFailure.MALFORMED
    assert Decimal(str(rows(path)[-1]["cost_krw"])) == worst_krw(100)


def test_create_llm_refuses_missing_folder(tmp_path: Path) -> None:
    """폴더가 없으면 만들지 않고 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    from roboframework.llm.budget import create_llm

    missing = tmp_path / "typo"
    with pytest.raises(LLMBudgetError) as caught:
        create_llm("agent.a", environ={"ROBOFRAMEWORK_LLM_DIR": str(missing)}, lookup=lambda name: "k")
    assert caught.value.kind is LLMFailure.LEDGER and not missing.exists()


_TEST_ONLY = {"environ", "lookup", "http", "clock"}
# agents/ 밖의 src에 나오면 안 되는 것: 무료 허락 목록의 에이전트 이름 다섯과 에이전트용 공개 함수 둘.
_AGENTS_ONLY = (
    "agent.collect.read",
    "agent.convert.formula",
    "agent.convert.repair",
    "agent.convert.code",
    "agent.convert.code_repair",
    "agent_key_names",
    "open_spend_source",
)


def _misuses(root: Path) -> list[str]:
    """llm 밖의 src에서 create_llm에 테스트용 인자를 주거나 BudgetedLLM·CostLedger를 쓰거나, 무료 등급의 허락된 caller 이름을 빌리는 곳.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    import ast

    found = []
    for path in sorted(root.rglob("*.py")):
        if root / "llm" in path.parents:
            continue
        text = path.read_text(encoding="utf-8")
        if "BudgetedLLM" in text or "CostLedger" in text:
            found.append(f"{path}: BudgetedLLM/CostLedger")
        # 무료 키와 Gemini 클라이언트는 llm 안에서만 쓴다. 엔진의 키 목록은 이름을 보여야 하므로 뺀다.
        keys_list = path == root / "api" / "keys.py"
        if not keys_list and any(name in text for name in ("GeminiClient", "FREE_KEY_NAME", "GEMINI_FREE_API_KEY")):
            found.append(f"{path}: Gemini client or free key")
        # 무료 등급의 허락 목록에 있는 이름은 llm 안의 연결 시험만 쓴다.
        if any(name in text for name in ("llm.connection-test", "CONNECTION_TEST_CALLER", "FREE_TIER_CALLERS")):
            found.append(f"{path}: free tier caller name")
        # 무료 허락 목록의 에이전트 이름 다섯과 에이전트용 공개 함수 둘은 agents/만 쓴다.
        if root / "agents" not in path.parents and any(name in text for name in _AGENTS_ONLY):
            found.append(f"{path}: agent-only name")
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name == "create_llm" and {kw.arg for kw in node.keywords} & _TEST_ONLY:
                found.append(f"{path}:{node.lineno}: create_llm test-only argument")
    return found


def test_test_only_arguments_and_internals_are_not_used_outside_llm(tmp_path: Path) -> None:
    """llm 밖에서는 create_llm(caller, model=...)만 쓴다. 테스트용 인자와 BudgetedLLM·CostLedger는 잡는다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    src = Path(__file__).resolve().parents[4] / "src" / "roboframework"
    assert _misuses(src) == []
    fake_root = tmp_path / "roboframework"
    (fake_root / "agents").mkdir(parents=True)
    (fake_root / "agents" / "ok.py").write_text('llm = create_llm("agent.a", model="m")\n')
    assert _misuses(fake_root) == []
    (fake_root / "agents" / "bad.py").write_text(
        'llm = create_llm("agent.a", environ={})\nfrom roboframework.llm import CostLedger\n'
    )
    assert len(_misuses(fake_root)) == 2
    (fake_root / "agents" / "borrow.py").write_text(
        'llm = create_llm("llm.connection-test", tier="free")\n'
    )
    assert len(_misuses(fake_root)) == 3
    (fake_root / "api").mkdir()
    (fake_root / "api" / "keys.py").write_text('KEYS = {"GEMINI_FREE_API_KEY": 1}\n')
    assert len(_misuses(fake_root)) == 3
    (fake_root / "agents" / "direct.py").write_text(
        'from roboframework.llm.gemini import GeminiClient\nkey = "GEMINI_FREE_API_KEY"\n'
    )
    assert len(_misuses(fake_root)) == 4
    # 에이전트의 이름 다섯과 공개 함수 둘은 agents/ 안에서는 되고 밖에서는 잡는다.
    (fake_root / "agents" / "reader.py").write_text(
        "from roboframework.llm import agent_key_names, open_spend_source\n"
        'llm = create_llm("agent.collect.read", tier="free")\n'
        'other = create_llm("agent.convert.formula", tier="free")\n'
        'fix = create_llm("agent.convert.repair", tier="free")\n'
        'code = create_llm("agent.convert.code", tier="free")\n'
        'code_fix = create_llm("agent.convert.code_repair", tier="free")\n'
    )
    assert len(_misuses(fake_root)) == 4
    (fake_root / "services").mkdir()
    borrowers = (
        'create_llm("agent.collect.read", tier="free")\n',
        'create_llm("agent.convert.formula", tier="free")\n',
        'create_llm("agent.convert.repair", tier="free")\n',
        'create_llm("agent.convert.code", tier="free")\n',
        'create_llm("agent.convert.code_repair", tier="free")\n',
        "from roboframework.llm import agent_key_names\n",
        "from roboframework.llm import open_spend_source\n",
    )
    for number, text in enumerate(borrowers, start=1):
        (fake_root / "services" / f"borrow{number}.py").write_text(text)
        assert len(_misuses(fake_root)) == 4 + number


def test_empty_200_without_text_or_thought_counts_reserved(tmp_path: Path) -> None:
    """글도 생각도 없고 사용량이 {}인 200은 0원이 아니라 잡아 둔 만큼 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    from roboframework.llm import GeminiClient
    from roboframework.llm.gemini import HttpResponse

    def http(request: object) -> HttpResponse:
        body = {"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}], "usageMetadata": {}}
        return HttpResponse(status=200, body=json.dumps(body).encode())

    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(GeminiClient(api_key="k", model=MODEL, http=http), path)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=100)
    assert caught.value.kind is LLMFailure.EMPTY and caught.value.lost
    assert Decimal(str(rows(path)[-1]["cost_krw"])) == worst_krw(100)


def test_completion_carries_the_ledger_row_and_settled_krw(tmp_path: Path) -> None:
    """답은 답을 낸 시도의 비용 기록 줄 ID와 그 줄의 확정된 원화, 이 호출이 쓴 모든 줄의 ID를 함께 준다.

    @doc: knowledge/semantic/design/Connectors.md#451-호출마다의-비용
    """
    path = tmp_path / "cost.jsonl"
    busy = LLMError("busy", kind=LLMFailure.SERVER, retryable=True)
    llm, _ = budgeted(FakeLLM(busy, done(100, 50)), path)
    result = llm.complete(HELLO, max_output_tokens=100)
    written = rows(path)
    reserves = [row["id"] for row in written if row["kind"] == "reserve"]
    settle = [row for row in written if row["kind"] == "settle" and row["id"] == result.ledger_id]
    assert result.ledger_ids == tuple(reserves) and len(reserves) == 2
    assert result.ledger_id == reserves[-1]
    assert result.cost_krw == Decimal(str(settle[-1]["cost_krw"])) == Decimal("0.2")
    # 첫 시도는 사용량 없이 실패해 0원으로 확정되었다. 합은 두 줄의 확정 원화다.
    assert result.total_cost_krw == _ledger_total(path, result.ledger_ids) == Decimal("0.2")


def test_failed_calls_carry_their_ledger_rows(tmp_path: Path) -> None:
    """실패한 호출도 쓴 줄의 ID를 오류에 담는다. 기록에 잡기 전에 거절되면 비어 있다.

    @doc: knowledge/semantic/design/Connectors.md#451-호출마다의-비용
    """
    path = tmp_path / "cost.jsonl"
    llm, _ = budgeted(FakeLLM(LLMError("bad", kind=LLMFailure.BAD_REQUEST)), path)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=100)
    (ident,) = {row["id"] for row in rows(path)}
    assert caught.value.ledger_ids == (ident,) and caught.value.ledger_id == ident
    assert caught.value.total_cost_krw == Decimal(0)
    poor = LLMSettings(
        model=MODEL, daily_limit_krw=Decimal("0.001"), monthly_limit_krw=Decimal(25),
        krw_per_usd=Decimal(1000), prices=(PRICE,),
    )
    refused, _ = budgeted(FakeLLM(), tmp_path / "other.jsonl", settings=poor)
    with pytest.raises(LLMBudgetError) as budget:
        refused.complete(HELLO, max_output_tokens=100)
    assert budget.value.ledger_ids == () and budget.value.ledger_id is None
    assert budget.value.total_cost_krw == Decimal(0)


def test_existing_values_are_kept_and_a_failed_settle_reports_the_reserve(tmp_path: Path) -> None:
    """안 클라이언트가 이미 채운 줄 ID와 원화는 그대로 쓴다. 확정 줄을 쓰지 못하면 잡아 둔 원화를 준다.

    @doc: knowledge/semantic/design/Connectors.md#451-호출마다의-비용
    """
    filled = Completion(
        text="x", usage=Usage(input_tokens=1, output_tokens=1), model=MODEL,
        ledger_id="inner-row", cost_krw=Decimal(7), ledger_ids=("inner-row",),
    )
    llm, _ = budgeted(FakeLLM(filled), tmp_path / "a.jsonl")
    result = llm.complete(HELLO, max_output_tokens=100)
    assert (result.ledger_id, result.cost_krw, result.ledger_ids) == ("inner-row", Decimal(7), ("inner-row",))
    path = tmp_path / "b.jsonl"
    llm, _ = budgeted(FakeLLM(done(100, 50)), path)
    ledger = llm._ledger  # type: ignore[attr-defined]

    def broken(*args: object, **kwargs: object) -> None:
        raise LLMBudgetError("disk full", kind=LLMFailure.LEDGER)

    ledger.settle = broken
    result = llm.complete(HELLO, max_output_tokens=100)
    assert result.cost_krw == worst_krw(100) and result.ledger_id == rows(path)[0]["id"]
    assert result.total_cost_krw == worst_krw(100)
    with pytest.raises(ValueError):
        Completion(text="x", usage=Usage(input_tokens=1, output_tokens=1), model=MODEL, cost_krw=Decimal(-1))


def _ledger_total(path: Path, idents: tuple[str, ...]) -> Decimal:
    # 기록에서 그 줄들의 쓴 원화: settle이 있으면 그 값, 없으면 reserve의 값.
    reserve: dict[str, Decimal] = {}
    settle: dict[str, Decimal] = {}
    for row in rows(path):
        target = reserve if row["kind"] == "reserve" else settle
        target[str(row["id"])] = Decimal(str(row["cost_krw"]))
    return sum((settle.get(ident, reserve[ident]) for ident in idents), Decimal(0))


def test_total_cost_matches_the_ledger_over_random_failures(tmp_path: Path) -> None:
    """무작위로 섞은 실패(사용량이 있는 것, 답을 잃은 것, 아무것도 없는 것)와 성공에서 total_cost_krw는 기록의 합과 같다.

    cost_krw는 답을 낸 줄 하나의 값이고, 다시 부른 시도가 돈을 쓰면 합보다 작다.

    @doc: knowledge/semantic/design/Connectors.md#451-호출마다의-비용
    """
    import random

    generator = random.Random(20261226)
    roomy = LLMSettings(
        model=MODEL, daily_limit_krw=Decimal(100000), monthly_limit_krw=Decimal(1000000),
        krw_per_usd=Decimal(1000), max_retries=3, retry_base_seconds=Decimal(1), prices=(PRICE,),
    )
    smaller = 0
    for trial in range(200):
        path = tmp_path / f"cost-{trial}.jsonl"
        steps: list[object] = []
        for _ in range(generator.randint(0, 4)):
            kind = generator.choice(("usage", "lost", "none", "fatal"))
            used = Usage(input_tokens=generator.randint(1, 500), output_tokens=generator.randint(0, 300))
            if kind == "usage":
                steps.append(LLMError("busy", kind=LLMFailure.SERVER, retryable=True, usage=used))
            elif kind == "lost":
                steps.append(LLMError("lost", kind=LLMFailure.SERVER, retryable=True, lost=True))
            elif kind == "none":
                steps.append(LLMError("busy", kind=LLMFailure.SERVER, retryable=True))
            else:
                steps.append(LLMError("bad", kind=LLMFailure.BAD_REQUEST, usage=used))
        steps.append(done(generator.randint(1, 500), generator.randint(1, 300)))
        llm, _ = budgeted(FakeLLM(*steps), path, settings=roomy)
        try:
            result = llm.complete(HELLO, max_output_tokens=100)
        except LLMError as error:
            assert error.total_cost_krw == _ledger_total(path, error.ledger_ids)
            assert set(error.ledger_ids) == {str(row["id"]) for row in rows(path)}
        else:
            assert result.total_cost_krw == _ledger_total(path, result.ledger_ids)
            assert set(result.ledger_ids) == {str(row["id"]) for row in rows(path)}
            assert result.cost_krw is not None and result.cost_krw <= result.total_cost_krw
            smaller += result.cost_krw < result.total_cost_krw
    assert smaller > 0
