"""Gemini 무료 등급(roboframework.llm의 tier)을 가짜 HTTP로 검증한다. 실제 Gemini는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    FREE_TIER_CALLERS,
    BudgetedLLM,
    CostLedger,
    LLMBudgetError,
    LLMError,
    LLMFailure,
    LLMTier,
    Message,
    Role,
)
from roboframework.llm.budget import KST, create_llm
from roboframework.llm.check import CONNECTION_TEST_CALLER, main
from roboframework.llm.gemini import (
    FREE_KEY_NAME,
    KEY_NAME,
    GeminiClient,
    HttpRequest,
    HttpResponse,
)
from roboframework.llm.settings import DEFAULT_SETTINGS, LLMSettings

PAID_KEY = "paid-key-AAAA-0000000000000000000000"
FREE_KEY = "free-key-BBBB-1111111111111111111111"
KEYS = {KEY_NAME: PAID_KEY, FREE_KEY_NAME: FREE_KEY}
NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)
HELLO = [Message(role=Role.USER, content="hello")]
TEST_CALLER = CONNECTION_TEST_CALLER


class Env:
    """폴더, 키 읽기, 가짜 HTTP, 시계를 한데 둔 시험 환경. 읽은 키 이름과 보낸 요청을 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, folder: Path, keys: dict[str, str] | None = None) -> None:
        self.folder = folder
        self.keys = dict(KEYS if keys is None else keys)
        self.read: list[str] = []
        self.sent: list[HttpRequest] = []
        self.responses: list[HttpResponse] = []
        self.now = NOON

    def lookup(self, name: str) -> str | None:
        self.read.append(name)
        return self.keys.get(name)

    def http(self, request: HttpRequest) -> HttpResponse:
        self.sent.append(request)
        if self.responses:
            return self.responses.pop(0)
        body = {
            "candidates": [{"content": {"parts": [{"text": "OK-reply-text"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        }
        return HttpResponse(status=200, body=json.dumps(body).encode())

    def options(self) -> dict[str, object]:
        return {
            "environ": {"ROBOFRAMEWORK_LLM_DIR": str(self.folder)},
            "lookup": self.lookup,
            "http": self.http,
            "clock": lambda: self.now,
        }

    def create(self, caller: str = TEST_CALLER, **kwargs: object) -> BudgetedLLM:
        return create_llm(caller, **kwargs, **self.options())  # type: ignore[arg-type]

    def rows(self) -> list[dict[str, object]]:
        path = self.folder / "cost-ledger.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def sent_keys(self) -> list[str]:
        return [request.headers["x-goog-api-key"] for request in self.sent]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    """빈 LLM 폴더의 시험 환경.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return Env(tmp_path)


def _settings_file(env: Env, text: str) -> None:
    (env.folder / "llm.toml").write_text(text)


def test_default_is_paid_and_reads_only_the_paid_key(env: Env) -> None:
    """tier를 적지 않으면 유료이고 GEMINI_API_KEY만 읽어 그 키로 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    llm = env.create("agent.any")
    assert llm.tier is LLMTier.PAID and llm.model == DEFAULT_SETTINGS.model
    llm.complete(HELLO, max_output_tokens=10)
    assert env.read == [KEY_NAME] and env.sent_keys() == [PAID_KEY]
    reserve, settle = env.rows()
    assert reserve["tier"] == settle["tier"] == "paid"
    assert Decimal(settle["cost_krw"]) > 0 and settle["shadow_cost_krw"] == "0"


def test_free_reads_only_the_free_key_and_counts_zero_with_shadow(env: Env) -> None:
    """무료는 GEMINI_FREE_API_KEY만 읽고, 기록에 등급과 0원과 유료였다면 들었을 값을 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    llm = env.create(tier="free")
    assert llm.tier is LLMTier.FREE and llm.model == DEFAULT_SETTINGS.free_model
    llm.complete(HELLO, max_output_tokens=10)
    assert env.read == [FREE_KEY_NAME] and env.sent_keys() == [FREE_KEY]
    reserve, settle = env.rows()
    assert reserve["tier"] == settle["tier"] == "free"
    assert reserve["cost_krw"] == settle["cost_krw"] == "0"
    price = DEFAULT_SETTINGS.price_on(llm.model, NOON.date())
    assert price is not None
    expected = (10 * price.input + 5 * price.output) / Decimal(1_000_000) * DEFAULT_SETTINGS.krw_per_usd
    assert Decimal(settle["shadow_cost_krw"]) == expected
    assert Decimal(reserve["shadow_cost_krw"]) >= expected
    spent = llm.spent()
    assert spent.day_krw == 0 and spent.month_krw == 0 and spent.free_shadow_day_krw == expected
    text = (env.folder / "cost-ledger.jsonl").read_text()
    assert PAID_KEY not in text and FREE_KEY not in text and "OK-reply-text" not in text


@pytest.mark.parametrize(
    "caller",
    # 두 제안 에이전트는 우리 실험 결과를 보내므로 유료만 쓴다(M5-T5, EngineAgents.md 17.6).
    ["agent.feedback", "trading.orders", "llm.connection-test-x", "agent.model.propose", "agent.trade.propose"],
)
def test_callers_outside_the_allow_list_never_reach_the_free_tier(env: Env, caller: str) -> None:
    """허락 목록에 없는 caller는 키를 읽거나 부르거나 기록하기 전에 not_allowed다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    assert caller not in FREE_TIER_CALLERS
    with pytest.raises(LLMError) as caught:
        env.create(caller, tier=LLMTier.FREE)
    assert caught.value.kind is LLMFailure.NOT_ALLOWED
    assert env.read == [] and env.sent == [] and env.rows() == []
    inner = GeminiClient(api_key=FREE_KEY, model=DEFAULT_SETTINGS.free_model, tier="free", http=env.http)
    with pytest.raises(LLMError) as direct:
        BudgetedLLM(
            inner,
            settings=DEFAULT_SETTINGS,
            ledger=CostLedger(env.folder / "cost-ledger.jsonl"),
            caller=caller,
            tier="free",
        )
    assert direct.value.kind is LLMFailure.NOT_ALLOWED and env.sent == []


def test_allow_list_is_the_connection_test_and_five_public_text_agents() -> None:
    """허락 목록은 연결 시험과 공개 글만 읽는 에이전트의 이름 다섯(S69)이다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    assert (
        frozenset(
            {
                CONNECTION_TEST_CALLER,
                "agent.collect.read",
                "agent.convert.formula",
                "agent.convert.repair",
                "agent.convert.code",
                "agent.convert.code_repair",
            }
        )
        == FREE_TIER_CALLERS
    )


@pytest.mark.parametrize("model", ["gemini-3.1-pro-preview", "gemini-4-carbon", "test-model"])
def test_models_outside_the_free_table_are_not_called(env: Env, model: str) -> None:
    """무료 모델 표에 없는 모델은 키를 읽기 전에 not_allowed다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    with pytest.raises(LLMError) as caught:
        env.create(tier="free", model=model)
    assert caught.value.kind is LLMFailure.NOT_ALLOWED
    assert env.read == [] and env.sent == []


def test_missing_free_key_does_not_fall_back_to_paid(tmp_path: Path) -> None:
    """무료 키가 없으면 유료 키가 있어도 읽지 않고, 이름만 담은 auth 오류다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    env = Env(tmp_path, keys={KEY_NAME: PAID_KEY})
    with pytest.raises(LLMError) as caught:
        env.create(tier="free")
    assert caught.value.kind is LLMFailure.AUTH and FREE_KEY_NAME in str(caught.value)
    assert env.read == [FREE_KEY_NAME] and env.sent == []
    assert PAID_KEY not in str(caught.value)


@pytest.mark.parametrize(("status", "kind"), [(429, LLMFailure.RATE_LIMIT), (403, LLMFailure.AUTH), (500, LLMFailure.SERVER)])
def test_free_failures_never_switch_to_paid(env: Env, status: int, kind: LLMFailure) -> None:
    """무료가 429나 그 밖의 실패를 받아도 다시 부르기까지 모두 무료 키로만 하고 유료로 넘어가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    _settings_file(env, 'free_max_retries = 2\nretry_base_seconds = "0"\n')
    error_body = json.dumps({"error": {"code": "RESOURCE_EXHAUSTED", "message": FREE_KEY}}).encode()
    env.responses = [HttpResponse(status=status, body=error_body) for _ in range(5)]
    llm = env.create(tier="free", fallback=False)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is kind
    assert env.read == [FREE_KEY_NAME]
    assert set(env.sent_keys()) == {FREE_KEY}
    assert {row["tier"] for row in env.rows()} == {"free"}
    assert all(row["cost_krw"] == "0" for row in env.rows())
    assert FREE_KEY not in str(caught.value) and PAID_KEY not in str(caught.value)


def test_shadow_daily_limit_refuses_before_calling(env: Env) -> None:
    """유료였다면 들었을 값의 오늘 합이 무료 한도를 넘을 것 같으면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    # 출력 1,000 토큰의 최악은 2.50달러 × 1,000 / 100만 × 1,600원 = 4원. 한도 10원이면 둘까지 잡힌다.
    # 답마다 출력 1,000 토큰을 썼다고 하면 실제 그림자 값도 4원이다.
    _settings_file(env, 'free_shadow_daily_limit_krw = "10"\n')
    body = {
        "candidates": [{"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1000},
    }
    env.responses = [HttpResponse(status=200, body=json.dumps(body).encode()) for _ in range(3)]
    llm = env.create(tier="free")
    llm.complete(HELLO, max_output_tokens=1000)
    llm.complete(HELLO, max_output_tokens=1000)
    assert llm.spent().free_shadow_day_krw > 8
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=1000)
    assert caught.value.kind is LLMFailure.BUDGET and "paid tier" in str(caught.value)
    assert len(env.sent) == 2
    env.now = NOON + dt.timedelta(days=1)
    llm.complete(HELLO, max_output_tokens=1000)
    assert len(env.sent) == 3


def test_request_limits_per_minute_and_pacific_day(env: Env) -> None:
    """무료 호출 수가 그 모델의 분 한도나 태평양 시각 하루 한도에 닿으면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    _settings_file(
        env,
        '[free_model_requests_per_minute]\n"gemini-3.5-flash-lite" = 2\n'
        '[free_model_requests_per_day]\n"gemini-3.5-flash-lite" = 4\n',
    )
    # 태평양 시각 12-25의 자정은 KST 12-25 17:00이다(PST, UTC-8).
    env.now = dt.datetime(2026, 12, 25, 16, 0, tzinfo=KST)
    llm = env.create(tier="free", fallback=False)
    llm.complete(HELLO, max_output_tokens=10)
    llm.complete(HELLO, max_output_tokens=10)
    with pytest.raises(LLMError) as minute:
        llm.complete(HELLO, max_output_tokens=10)
    assert minute.value.kind is LLMFailure.BUDGET and "분 한도(minute_quota)" in str(minute.value)
    assert len(env.sent) == 2
    env.now += dt.timedelta(seconds=61)
    llm.complete(HELLO, max_output_tokens=10)
    env.now += dt.timedelta(seconds=61)
    llm.complete(HELLO, max_output_tokens=10)
    env.now += dt.timedelta(seconds=61)
    with pytest.raises(LLMError) as day:
        llm.complete(HELLO, max_output_tokens=10)
    assert day.value.kind is LLMFailure.BUDGET and "하루 한도(daily_quota)" in str(day.value)
    assert len(env.sent) == 4
    env.now = dt.datetime(2026, 12, 25, 17, 1, tzinfo=KST)
    llm.complete(HELLO, max_output_tokens=10)
    assert len(env.sent) == 5


def test_free_calls_do_not_use_the_paid_limits_and_old_rows_read_as_paid(env: Env) -> None:
    """옛 v1 줄은 유료로 읽고, 무료 호출은 유료 한도를 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#45-비용-기록
    """
    old = {
        "v": 1, "id": "old1", "kind": "reserve", "at": NOON.isoformat(), "caller": "agent.old",
        "model": "gemini-3.5-flash-lite", "input_tokens": 1, "cached_input_tokens": 0,
        "output_tokens": 1, "thought_tokens": 0, "cost_krw": "999", "over_reserve": False,
    }
    (env.folder / "cost-ledger.jsonl").write_text(json.dumps(old) + "\n")
    free = env.create(tier="free")
    free.complete(HELLO, max_output_tokens=10)
    spent = free.spent()
    assert spent.day_krw == Decimal(999) and spent.free_shadow_day_krw > 0
    # 유료 한도(하루 1,000원, 한 달 20,000원)가 넘쳐도 무료는 보지 않는다.
    over = dict(old, id="old2", cost_krw="25000")
    with (env.folder / "cost-ledger.jsonl").open("a") as handle:
        handle.write(json.dumps(over) + "\n")
    free.complete(HELLO, max_output_tokens=10)
    assert free.spent().day_krw == Decimal(25999)
    paid = env.create("agent.any")
    with pytest.raises(LLMBudgetError) as caught:
        paid.complete(HELLO, max_output_tokens=100_000)
    assert "daily limit" in str(caught.value)


def test_bad_tier_values_are_refused(env: Env) -> None:
    """등급은 paid·free만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    for bad in ("FREE", "", "trial", None):
        with pytest.raises(ValueError):
            env.create(tier=bad)
    assert env.read == []


def test_settings_free_table_and_limits() -> None:
    """무료 모델 표는 값 표와 따로이고, free_model은 그 안에 있어야 하며, 호출 수 한도는 1 이상이다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    assert DEFAULT_SETTINGS.free_model in DEFAULT_SETTINGS.free_models
    for model in DEFAULT_SETTINGS.free_models:
        assert DEFAULT_SETTINGS.price_on(model, NOON.date()) is not None
    with pytest.raises(ValueError):
        LLMSettings(free_model="gemini-3.1-pro-preview")
    with pytest.raises(ValueError):
        LLMSettings(free_default_requests_per_minute=0)
    with pytest.raises(ValueError):
        LLMSettings(free_model_requests_per_day={"gemini-3.8-flash": 0})
    with pytest.raises(ValueError):
        LLMSettings(free_shadow_daily_limit_krw="0")
    with pytest.raises(TypeError):
        LLMSettings(free_models="gemini-3.6-flash")  # type: ignore[arg-type]


def test_connection_test_command(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    """연결 시험은 정한 글 하나만 보내고, 등급과 비용을 찍으며 답의 글과 키는 찍지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#49-연결-시험
    """
    assert main(["check", "--tier", "free"], **env.options()) == 0
    out = capsys.readouterr().out
    assert out.startswith("ok tier=free") and "paid-equivalent" in out
    assert "OK-reply-text" not in out and FREE_KEY not in out
    body = json.loads(env.sent[0].body)
    assert body["contents"] == [{"role": "user", "parts": [{"text": "Reply with the single word OK."}]}]
    assert env.sent_keys() == [FREE_KEY]
    assert main(["check"], **env.options()) == 0
    assert capsys.readouterr().out.startswith("ok tier=paid")
    assert env.sent_keys() == [FREE_KEY, PAID_KEY]
    env.keys = {}
    assert main(["check", "--tier", "free"], **env.options()) == 1
    err = capsys.readouterr().err
    assert "auth" in err and FREE_KEY_NAME in err


def test_free_client_cannot_send_outside_the_budgeted_wrapper(env: Env) -> None:
    """무료 키의 GeminiClient는 바로 부르면 보내지 않고, 겉싸개로 부른 뒤에도 허락이 남지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    direct = GeminiClient.from_env("gemini-3.8-flash", tier="free", lookup=env.lookup, http=env.http)
    assert direct.tier is LLMTier.FREE and "free" in repr(direct) and FREE_KEY not in repr(direct)
    with pytest.raises(LLMError) as caught:
        direct.complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is LLMFailure.NOT_ALLOWED and env.sent == []
    llm = env.create(tier="free")
    llm.complete(HELLO, max_output_tokens=10)
    assert len(env.sent) == 1
    with pytest.raises(LLMError):
        direct.complete(HELLO, max_output_tokens=10)
    with pytest.raises(LLMError):
        llm._inner.complete(HELLO, max_output_tokens=10)
    assert len(env.sent) == 1


@pytest.mark.parametrize(("client_tier", "wrapper_tier"), [("free", "paid"), ("paid", "free")])
def test_wrapper_refuses_a_client_of_the_other_tier(env: Env, client_tier: str, wrapper_tier: str) -> None:
    """겉싸개는 자기 등급과 다른 클라이언트를 받지 않는다(무료 키를 유료로, 유료 키를 무료로 감싸지 못함).

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    inner = GeminiClient(api_key=FREE_KEY, model=DEFAULT_SETTINGS.free_model, tier=client_tier, http=env.http)
    with pytest.raises(LLMError) as caught:
        BudgetedLLM(
            inner,
            settings=DEFAULT_SETTINGS,
            ledger=CostLedger(env.folder / "cost-ledger.jsonl"),
            caller=TEST_CALLER,
            tier=wrapper_tier,
        )
    assert caught.value.kind is LLMFailure.NOT_ALLOWED
    assert env.sent == [] and env.rows() == []


def test_free_answer_carries_its_ledger_row_with_zero_krw(env: Env) -> None:
    """무료의 답도 줄 ID를 주고 확정된 원화는 0이다(그림자 값은 기록에만 있다).

    @doc: knowledge/semantic/design/Connectors.md#451-호출마다의-비용
    """
    result = env.create(tier="free").complete(HELLO, max_output_tokens=10)
    ids = [row["id"] for row in env.rows() if row["kind"] == "reserve"]
    assert result.ledger_ids == tuple(ids) and result.ledger_id == ids[-1]
    assert result.cost_krw == Decimal(0) and result.total_cost_krw == Decimal(0)


@pytest.mark.parametrize("caller", ["agent.model.propose", "agent.trade.propose"])
def test_paid_only_agents_take_no_paid_backup(env: Env, caller: str) -> None:
    """유료만 쓰는 두 에이전트에는 S73의 유료 잇기(paid_backup)가 없다. 무료 등급에만 줄 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    with pytest.raises(ValueError, match="paid_backup is only for the free tier"):
        env.create(caller, tier=LLMTier.PAID, paid_backup=True)
    assert env.sent == [] and env.rows() == []
