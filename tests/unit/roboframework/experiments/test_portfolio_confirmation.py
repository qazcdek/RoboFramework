"""2층의 확인 명령과, 통과한 전략을 들이고 내보내는 길. 가짜 시세로만 돈다.

2015-06~2020은 주마다 하루, 2021~2022년은 날마다인 거래일이다.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import importlib.util
import json
import os
import random
import shutil
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings, StoredDailyMarketData, train_final_model
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
    portfolio_cli,
    portfolio_confirmation,
)
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA, added_t, yearly_mean_t
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationAttempt,
    ConfirmationLedger,
    ConfirmationLimitError,
    PortfolioConfirmationAttempt,
)
from roboframework.experiments.confirmation_run import CONFIRMATION_PERIOD, ConfirmationDataError, confirmation_days
from roboframework.experiments.counted_run import ConfirmationRunError
from roboframework.experiments.exploration_run import (
    enter_candidate,
    max_similarity,
    queue_passed,
    recent_shares,
    settle_candidate,
    withdraw_candidate,
)
from roboframework.experiments.exploration_slot import AccountDays, AccountDaysBook, ExplorationBook
from roboframework.experiments.portfolio_confirmation import (
    PortfolioConfirmationRunner,
    PortfolioRequest,
    make_request,
    portfolio_candidate,
)
from roboframework.experiments.runner import ExperimentRunner
from roboframework.experiments.targets import TargetsBook, make_daily_targets
from roboframework.experiments.trade_gate import TrainingNotAllowed, require_trade_gate
from roboframework.experiments.trading_days import MarketHolidays
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import Experiment
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    BackfillStatus,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    StorageError,
)
from roboframework.storage.backfill import BackfillStatusLog

KR = Market.KR
FIRST = date(2015, 6, 1)
MODEL_DAY = datetime(2022, 1, 10, 3, tzinfo=UTC)
NOW = datetime(2022, 12, 20, 3, tzinfo=UTC)
ROLL = date(2022, 1, 11)
MERGED = BackfillStatus(first_day=FIRST, survivors_only=False, delisted_count=1, delisted_sha256="a" * 64)
PORTFOLIOS = {
    "low_volatility": PortfolioChoice(strategy="low_volatility", parameters={"slots": 3}),
    "market_wide": PortfolioChoice(strategy="market_wide"),
    "top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3}),
}
NEW = PortfolioChoice(strategy="low_volatility", parameters={"slots": 2})
WEAK = PortfolioChoice(strategy="top_inverse_volatility", parameters={"slots": 3, "cap": "0.5"})
# 주간 가짜 시세에서 한 분기는 13관측일이다. 좁은 표본에서 두 가짜 후보를 가르도록 m의 문턱도 정한다.
_SMALL = dataclasses.replace(
    PORTFOLIO_CRITERIA, min_confirmation_days=20, min_value_stocks=1, quarter_days=13, confirmation_m=0.5,
)
_SHOWN = {
    "candidate_id", "name", "kind", "outcome", "measured", "returns_saved", "gates", "failed_conditions",
    "confirmation_count", "chance_any_luck_passed",
}  # fmt: skip


def _days() -> list[date]:
    weekly = [FIRST + timedelta(weeks=offset) for offset in range(400)]
    days = [day for day in weekly if day < date(2021, 1, 1)]
    # 그 주의 평일 한 날을 옮겨 연초 개장일과 열린 구간의 거래일 순서를 같이 맞춘다.
    days[days.index(date(2018, 12, 31))] = CONFIRMATION_PERIOD[0]
    return days + [date(2021, 1, 1) + timedelta(days=offset) for offset in range(720)]


def _settings() -> ResearchSettings:
    zero = Decimal(0)
    return ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000),
        gap_days=50,
        comparison_days=40,
        holding_count=3,
        tranche_count=1,
        calibrated_architectures=(),
    )


def _experiment(days: int = 30) -> Experiment:
    return Experiment(
        training_days=days,
        validation_days=30,
        universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
        features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
        target=PartChoice("forward_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
    )


@dataclass
class Early:
    """시세 폴더와 저장 모델 둘(시도 33을 흉내 낸 것, 새 예측).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    folder: Path
    data: StoredDailyMarketData
    model: Path
    other: Path


@pytest.fixture(scope="module")
def early(tmp_path_factory: pytest.TempPathFactory) -> Early:
    """2015-06부터 2022년까지의 가짜 시세와 2022년 초에 배운 모델.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("early")
    generator = random.Random(11)
    days = _days()
    items = [Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(10)]
    bars: dict[Instrument, list[Bar]] = {}
    for number, item in enumerate(items):
        price = 100_000
        bars[item] = []
        for day in days:
            opening = Decimal(price)
            price = max(1000, round(price * (1 + generator.gauss(0.001, 0.01 + 0.004 * number))))
            close = Decimal(price)
            bars[item].append(
                Bar(
                    instrument=item, interval=BarInterval.DAY, start=datetime.combine(day, time(0), tzinfo=KR.timezone),
                    open=opening, high=max(opening, close), low=min(opening, close), close=close,
                    volume=Decimal(1000 + generator.randrange(1000)),
                )  # fmt: skip
            )
    raw = RawDailyBarStore(folder)
    for number, day in enumerate(days):
        raw.replace_day(KR, day, [bars[item][number] for item in items], [], listed_shares=dict.fromkeys(items, 1000))
    AdjustedDailyBarStore(folder).replace(
        KR, {item: [AdjustedDay(day=day, bar=bar) for day, bar in zip(days, bars[item], strict=True)] for item in items}
    )
    index = IndexCloseStore(folder)
    index.update(KR, "KOSPI", {day: Decimal(2000 + number % 7) for number, day in enumerate(days)})
    index.update(KR, "CD91", dict.fromkeys(days, Decimal("1.5")))
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in items})
    BackfillStatusLog(folder).write(KR, MERGED)
    recent = StoredDailyMarketData(folder, end=days[-1])
    models = tmp_path_factory.mktemp("models")
    for name, size in (("model", 30), ("other", 31)):
        train_final_model(
            data=recent, as_of=MODEL_DAY.date(), experiment=_experiment(size), settings=_settings(),
            folder=models / name, version="1.0.0",
        )  # fmt: skip
    data = StoredDailyMarketData(folder, end=days[-1], start=FIRST, early_days=True)
    # 되풀이해 읽는 날의 시세를 한 번만 만든다.
    data.quotes = functools.cache(data.quotes)  # type: ignore[method-assign]
    return Early(
        folder=folder,
        data=data,
        model=models / "model",
        other=models / "other",
    )


def _request(choice: PortfolioChoice = NEW, name: str = "new", **changes: object) -> PortfolioRequest:
    arguments = {
        "name": name, "chosen_on": date(2022, 12, 1), "allocation_trial": 1, "trial_count": 7,
    } | changes  # fmt: skip
    return make_request(AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS), choice, **arguments)


def _runner(early: Early, root: Path, **overrides: object) -> PortfolioConfirmationRunner:
    arguments = {
        "data": early.data,
        "settings": _settings(),
        "directory": root / "layer2",
        "layer1_directory": root / "layer1",
        "backfill_status": MERGED,
        "reference": (_experiment().id, _settings().id),
        "clock": lambda: NOW,
        "create_ledger": True,
        "criteria": _SMALL,
    }
    return PortfolioConfirmationRunner(**(arguments | overrides))


def _ledger(root: Path) -> ConfirmationLedger:
    return ConfirmationLedger(root / "layer2", record=PortfolioConfirmationAttempt)


def _record(root: Path) -> PortfolioConfirmationAttempt:
    (found,) = _ledger(root).attempts()
    return found  # type: ignore[return-value]


def _layer1_pass(root: Path, experiment_id: str, version: int = CRITERIA.version) -> None:
    ledger = ConfirmationLedger(root / "layer1")
    attempt = ConfirmationAttempt(
        candidate_id=experiment_id, settings_id="s", criteria_version=version, model_sha256="b" * 64,
        early_data={}, delisted_sha256=None, started_at=NOW,
    )  # fmt: skip
    ledger.begin(attempt)
    ledger.finish(dataclasses.replace(attempt, passed=True, gates={}))


class TestCandidateId:
    """후보 ID는 적는 법과 이름을 보지 않고, 예측은 쓰는 전략일 때만 본다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    def test_the_way_of_writing_does_not_matter(self) -> None:
        def made(experiment: str = "a" * 64, horizon: int = 5, **changes: object) -> str:
            return portfolio_candidate(
                PortfolioChoice(strategy="top_inverse_volatility", **changes), horizon_days=horizon, experiment_id=experiment
            )

        plain = made()
        assert made(parameters={"slots": 20, "cap": "0.10"}) == plain == made(settings={"exit_rank_multiple": 2.0})
        assert len({plain, made(parameters={"slots": 19}), made("b" * 64), made(horizon=20)}) == 4
        still = PortfolioChoice(strategy="low_volatility")
        first, second = (portfolio_candidate(still, horizon_days=5, experiment_id=item * 64) for item in "ab")
        assert first == second != portfolio_candidate(still, horizon_days=5, experiment_id="a" * 64, review=True)


class TestRequest:
    """E는 지금 쓰는 포트폴리오이고, 넷이면 나갈 하나를 뺀다. 쓰는 전략과 이름은 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    def test_existing_portfolios(self) -> None:
        assert dict(_request().existing) == PORTFOLIOS
        with pytest.raises(ValueError, match="already running as market_wide"):
            _request(PortfolioChoice(strategy="market_wide"))
        with pytest.raises(ValueError, match="already used"):
            _request(name="top")
        with pytest.raises(ValueError, match="already used"):
            _request(taken=["new"])
        four = AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS | {"weak": WEAK})
        make = functools.partial(
            make_request, four, NEW, name="new", chosen_on=NOW.date(), allocation_trial=1, trial_count=1
        )
        with pytest.raises(ValueError, match="the one that leaves"):
            make()
        found = make(left="top")
        assert set(found.existing) == {"low_volatility", "market_wide", "weak"} and found.left == "top"
        # 이미 쓰는 전략의 다시 보기는 그것을 뺀 나머지와 견준다.
        again = make_request(
            four, WEAK, name="weak", chosen_on=NOW.date(), allocation_trial=1, trial_count=1, review=True
        )
        assert set(again.existing) == set(PORTFOLIOS) and again.is_running and again.left is None


@pytest.fixture(scope="module")
def measured(early: Early, tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    """한 번 준비하고 잰 것. 어디서 죽는지만 보는 시험은 이것을 읽기만 한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    kept: dict[str, object] = {}
    with pytest.MonkeyPatch.context() as patch:
        for name in ("prepare_portfolio", "measure_portfolio"):

            def keep(*arguments: object, name: str = name, real: object = getattr(portfolio_confirmation, name)) -> object:
                kept[name] = real(*arguments)  # type: ignore[operator]
                return kept[name]

            patch.setattr(portfolio_confirmation, name, keep)
        _runner(early, tmp_path_factory.mktemp("measured")).confirm(early.model, _request())
    return kept


class TestConfirm:
    """먼저 적고, 통과 여부만 보이고, 어디서 죽어도 한 번만 센다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    def test_parallel_fill_seeds_preserve_measure_and_order(self, early: Early, measured: dict[str, object]) -> None:
        prepared = measured["prepare_portfolio"]
        assert isinstance(prepared, portfolio_confirmation.PreparedPortfolio)
        settings = dataclasses.replace(prepared.settings, fill_model="triangular", fill_seeds=3)
        prepared = dataclasses.replace(prepared, settings=settings)
        load_data = functools.partial(
            StoredDailyMarketData, early.folder, start=FIRST, end=prepared.data.last_day, early_days=True
        )

        serial = portfolio_confirmation.measure_portfolio(prepared)
        parallel = portfolio_confirmation.measure_portfolio(prepared, load_data, workers=2)

        assert parallel == serial
        assert len(parallel["candidate"].seed_returns) == 3

    def test_shows_only_the_verdict_and_keeps_the_values_in_the_ledger(self, early: Early, tmp_path: Path) -> None:
        verdict = _runner(early, tmp_path).confirm(early.model, _request())
        assert verdict.outcome == "passed" and verdict.failed_conditions == ()
        document = verdict.to_document()
        assert set(document) == _SHOWN
        assert document["chance_any_luck_passed"] == [0.0, 1.0]
        record = _record(tmp_path)
        assert record.passed and record.criteria_version == 3 and record.is_counted
        assert record.portfolio["existing"].keys() == PORTFOLIOS.keys()
        assert record.portfolio["predictions"] == _experiment().id
        # 예측을 쓰지 않는 전략은 1층의 합격과 관계없다.
        assert record.portfolio["provisional"] is None
        values = record.gates["confirmation"]
        assert set(values["references"]) == {
            "equal_weight", "inverse_volatility", "portfolio:low_volatility", "portfolio:market_wide", "portfolio:top",
        }  # fmt: skip
        assert values["m"] == pytest.approx((values["money_t"] + values["added_t"]) / 2)
        assert values["joined_sharpe"] > max(values["existing_sharpe"], values["existing_equal_sharpe"])
        assert 0 <= values["unbought_share"] < 1
        assert values["start"] == values["coverage"]["start"] == verdict.start.isoformat()
        assert values["start"] == "2019-01-02" and values["end"] == "2019-12-30"
        assert set(values["yearly_t"]) == {"2019"}
        assert (tmp_path / "layer2" / "returns" / f"{verdict.candidate_id}.json").is_file()

    def test_a_weak_candidate_fails_on_its_conditions(self, early: Early, tmp_path: Path) -> None:
        verdict = _runner(early, tmp_path).confirm(early.model, _request(WEAK))
        assert verdict.outcome == "failed" and {"m", "account"} <= set(verdict.failed_conditions)
        record = _record(tmp_path)
        assert record.passed is False and record.portfolio["provisional"] == "1층 미합격"
        # 성적의 크기는 보이지 않는다.
        assert "sharpe" not in json.dumps(verdict.to_document()["gates"])

    @pytest.mark.parametrize("where", ["prepare", "measure", "judge", "finish"])
    def test_dying_anywhere_counts_at_most_once(
        self, early: Early, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, measured: dict[str, object], where: str
    ) -> None:
        def die(*arguments: object, **options: object) -> object:
            raise KeyboardInterrupt

        for name, value in measured.items():
            monkeypatch.setattr(portfolio_confirmation, name, lambda *_, value=value: value)
        if where == "finish":
            monkeypatch.setattr(ConfirmationLedger, "finish", die)
        else:
            monkeypatch.setattr(portfolio_confirmation, f"{where}_portfolio", die)
        with pytest.raises(KeyboardInterrupt):
            _runner(early, tmp_path).confirm(early.model, _request())
        monkeypatch.undo()
        if where == "prepare":
            assert _ledger(tmp_path).count() == 0
            assert _runner(early, tmp_path).confirm(early.model, _request()).attempt_count == 1
            return
        with pytest.raises(ConfirmationAlreadyUsedError, match="not finished"):
            _runner(early, tmp_path).confirm(early.model, _request())
        assert _ledger(tmp_path).count() == 1 and not _record(tmp_path).is_finished

    def test_a_process_that_dies_while_preparing_is_not_counted(self, early: Early, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="exit code 9"):
            _runner(early, tmp_path, load_data=functools.partial(os._exit, 9)).confirm(early.model, _request())
        assert _ledger(tmp_path).count() == 0

    def test_a_failure_hides_its_reason_and_counts(
        self, early: Early, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*arguments: object) -> object:
            raise RuntimeError("secret sharpe 9.9")

        monkeypatch.setattr(portfolio_confirmation, "measure_portfolio", broken)
        with pytest.raises(ConfirmationRunError) as raised:
            _runner(early, tmp_path).confirm(early.model, _request())
        assert "9.9" not in str(raised.value) and "9.9" in str(_record(tmp_path).error)

    def test_limits_count_confirmations_only(
        self, early: Early, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(portfolio_confirmation, "measure_portfolio", lambda prepared: 1 / 0)
        one = dataclasses.replace(_SMALL, confirmations_per_quarter=1)
        with pytest.raises(ConfirmationRunError):
            _runner(early, tmp_path, criteria=one).confirm(early.model, _request())
        with pytest.raises(ConfirmationLimitError):
            _runner(early, tmp_path, criteria=one).confirm(early.model, _request(WEAK))
        assert PORTFOLIO_CRITERIA.confirmations_total == 10 and PORTFOLIO_CRITERIA.confirmations_per_quarter == 3

    def test_refused_before_recording(self, early: Early, tmp_path: Path) -> None:
        def refused(match: str, model: Path = early.model, request: PortfolioRequest | None = None, **changes: object) -> None:
            with pytest.raises((ValueError, ConfirmationDataError), match=match):
                _runner(early, tmp_path, **changes).confirm(model, request or _request())

        refused("not attempt 33", early.other)
        refused("research settings", reference=(_experiment().id, "x"))
        refused("after today", request=_request(chosen_on=date(2023, 1, 1)))
        refused("calibrated", request=_request(PortfolioChoice(strategy="forecast_size")))
        # 주마다의 시세라 253일의 창이 2019년까지 차지 않는다.
        refused("never all have", request=_request(PortfolioChoice(strategy="low_beta", parameters={"slots": 3})))
        refused("never all have|too short", criteria=dataclasses.replace(_SMALL, min_value_stocks=11))
        refused("too short", criteria=dataclasses.replace(PORTFOLIO_CRITERIA, min_value_stocks=1))
        refused("say that a new ledger", create_ledger=False)
        with pytest.raises(ConfirmationDataError):
            _runner(early, tmp_path, backfill_status=None).confirm(early.model, _request())
        with pytest.raises(ValueError, match="different confirmation folders"):
            _runner(early, tmp_path, layer1_directory=tmp_path / "layer2")
        assert _ledger(tmp_path).count() == 0
        # 한 층의 장부를 다른 층의 것으로 읽지 않는다.
        _layer1_pass(tmp_path, "c" * 64)
        with pytest.raises(StorageError):
            ConfirmationLedger(tmp_path / "layer1", record=PortfolioConfirmationAttempt).attempts()

    def test_a_review_is_recorded_but_not_counted(self, early: Early, tmp_path: Path) -> None:
        forecast = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 2})
        review = _request(forecast, review=True)
        runner = _runner(early, tmp_path)
        other = _experiment(31).id
        with pytest.raises(ValueError, match="passed the layer 1"):
            runner.confirm(early.other, review)
        _layer1_pass(tmp_path, other)
        with pytest.raises(ValueError, match="has not passed its confirmation"):
            runner.confirm(early.other, review)
        with pytest.raises(ValueError, match="without predictions"):
            runner.confirm(early.other, _request(review=True))
        runner.confirm(early.model, _request(forecast))
        path = tmp_path / "layer2" / f"{portfolio_candidate(forecast, horizon_days=5, experiment_id=_experiment().id)}.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(document | {"passed": True, "gates": document["gates"] or {}}), encoding="utf-8")
        found = runner.confirm(early.other, review)
        assert found.kind == "review" and found.attempt_count == 1
        assert set(found.failed_conditions) <= {"sharpe", "account", "stress"}
        assert len(_ledger(tmp_path).attempts()) == 2 and _ledger(tmp_path).count() == 1
        with pytest.raises(ConfirmationAlreadyUsedError):
            runner.confirm(early.other, review)
        running = make_request(
            AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS | {"mine": forecast}), forecast, name="mine",
            chosen_on=date(2022, 12, 1), allocation_trial=1, trial_count=7, review=True,
        )  # fmt: skip
        assert running.is_running and set(running.existing) == set(PORTFOLIOS)


def test_a_missing_layer_2_folder_is_told(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """없는 2층이나 홀드아웃의 폴더로 강화학습의 표시를 새로 하면 결과는 그대로 거짓이고, 표준 오류에 한 줄씩 알린다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    _layer1_pass(tmp_path, "d" * 64)
    refresh = functools.partial(
        portfolio_cli.refresh_mark, tmp_path / "layer1", tmp_path / "layer2", tmp_path / "holdout"
    )
    for name in ("layer2", "holdout"):
        assert refresh() is False
        said = capsys.readouterr().err
        assert f"{name} does not exist" in said
        assert said.count("\n") == (2 if name == "layer2" else 1)
        (tmp_path / name).mkdir()
    assert refresh() is False
    assert capsys.readouterr().err == ""


def test_added_t_is_the_t_value_of_the_intercept() -> None:
    """절편의 t값이 최소제곱의 식과 같고, 묶음의 배수인 후보는 더하는 것이 없다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    days = [date(2016, 1, 4) + timedelta(days=offset) for offset in range(6)]
    base = dict(zip(days, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], strict=True))
    own = dict(zip(days, [2.1, 2.9, 4.2, 4.8, 6.1, 6.9], strict=True))
    # 손으로 푼 값: 기울기 17.1 ÷ 17.5, 절편 1.08, 나머지 제곱합 0.110857, 절편의 표준오차 0.154981.
    assert added_t(own, base) == pytest.approx(1.08 / 0.154981, rel=1e-5)
    assert added_t({day: 2 * value for day, value in base.items()}, base) == 0
    years = yearly_mean_t({**own, date(2017, 1, 2): 1.0, date(2017, 1, 3): 1.0})
    assert set(years) == {2016}


def test_the_last_trading_day_of_2019_must_be_there() -> None:
    """12월 30일만 빠지고 31일이 있는 저장소도 두 층의 확인이 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    days = [date(2016, 1, 4), date(2019, 1, 2), date(2019, 12, 27), date(2019, 12, 30), date(2019, 12, 31)]
    assert confirmation_days(days) == days[1:-1]
    with pytest.raises(ConfirmationDataError, match="has no 2019-12-30"):
        confirmation_days([day for day in days if day != date(2019, 12, 30)])


def test_a_missing_index_close_is_refused(early: Early) -> None:
    """전략이 쓰는 지수의 종가가 창의 첫날부터 끝까지 하나라도 없으면 준비에서 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    @dataclass
    class Uses:
        index_names: tuple[str, ...]
        history_days: int = 3

    class Closes:
        def named_index_closes(self, name: str, start: date, end: date) -> dict[date, int]:
            return {day: 1 for day in days[1:] if start <= day <= end}

    days = [date(2016, 1, 4) + timedelta(days=offset) for offset in range(9)]
    check = functools.partial(portfolio_confirmation.require_indexes, Closes(), days, {"x": Uses(("KOSPI200",))})
    check(days[3], days[-1])
    with pytest.raises(ConfirmationDataError, match="KOSPI200"):
        check(days[2], days[-1])


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
class TestSlotToTargets:
    """통과한 전략을 줄에 세우고, 들이고, 날마다의 목표에 넣고, 판단하고, 내보낸다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def test_from_the_confirmation_to_the_way_out(
        self, early: Early, world: "World", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        root = world.root
        before = world.make(date(2022, 2, 10), "plain")
        # 확인: 명령이 재고, 줄에 세우고, 강화학습의 표시를 새로 한다. 1층에 통과가 없으면 표시는 없다.
        assert world.confirm() == 0
        shown = json.loads(capsys.readouterr().out)
        assert set(shown) == _SHOWN | {"trade_gate", "queued"}
        assert (shown["outcome"], shown["trade_gate"], shown["queued"]) == ("passed", False, True)
        # 이미 확인한 후보로 다시 부르면 뒤의 일만 다시 하고 2로 끝난다. 줄에 두 번 서지 않는다.
        _layer1_pass(root, "d" * 64)
        assert world.confirm() == 2
        # 두 층의 확인만 지난 때에는 강화학습이 닫혀 있다.
        with pytest.raises(TrainingNotAllowed, match="does not exist"):
            require_trade_gate(root / "layer1")
        assert _ledger(root).count() == 1
        # 줄에 서 있기만 하면 목표 파일은 바이트까지 같다.
        assert world.make(date(2022, 2, 10), "queued") == before

        enter = functools.partial(
            enter_candidate, world.allocations, world.number, today=date(2022, 1, 31), targets=root / "targets",
            confirmations=root / "layer2", calendar=MarketHolidays({2022: frozenset({date(2022, 2, 2)})}), correlate=world.correlate,
        )  # fmt: skip
        for day, match in (
            (date(2022, 2, 5), "not a trading day"), (date(2022, 2, 2), "not a trading day"),
            (date(2022, 1, 28), "before today"), (date(2023, 1, 3), "cannot tell"),
        ):  # fmt: skip
            with pytest.raises(ValueError, match=match):
                enter(day=day, accept_provisional=True)
        with pytest.raises(ValueError, match="accept-provisional"):
            enter(day=date(2022, 2, 1))
        assert ExplorationBook(world.allocations.directory).read().running.trial is None
        slot = enter(day=date(2022, 2, 1), accept_provisional=True)
        assert slot.running.trial == "new" and slot.queue == ()

        # 날마다의 목표: 후보가 몫을 받고, 두 계좌의 날들은 목표 폴더에 들어온 날부터 쌓인다.
        first = json.loads(world.make(date(2022, 2, 10), "targets"))
        assert first["allocation"]["exploration"] == {
            "trial": "new", "entered_on": "2022-02-01", "days_saved": True, "days_problem": None,
        }  # fmt: skip
        assert Decimal("0.15") <= Decimal(first["allocation"]["policy_weights"]["new"]) <= Decimal("0.25")
        book = AccountDaysBook(root / "targets")
        assert book.read().days[0] == date(2022, 2, 1) and len(book.read().days) == 9
        slot, changed = settle_candidate(world.allocations, world.number, targets=root / "targets")
        assert not changed and slot.running.trial == "new"

        # 252거래일이 차면 판단하고, 그다음 목표에는 시험 중인 후보가 없다.
        world.make(date(2022, 10, 12), "targets")
        accounts = book.read()
        assert len(accounts.days) >= 252
        slot, changed = settle_candidate(world.allocations, world.number, targets=root / "targets")
        assert changed and slot.running.trial is None and slot.events[-1].kind in ("kept", "dropped")
        after = json.loads(world.make(date(2022, 10, 13), "targets"))
        assert "exploration" not in after["allocation"]
        assert ("new" in after["allocation"]["weights"]) is (slot.events[-1].kind == "kept")

    def test_a_dropped_or_withdrawn_candidate_gives_the_old_targets_back(self, early: Early, world: "World") -> None:
        root, targets = world.root, world.root / "targets"
        before = world.make(date(2022, 2, 10), "plain")
        _runner(early, root).confirm(early.model, _request())
        candidate = _record(root).candidate_id
        put = functools.partial(
            queue_passed, world.allocations, world.number, root / "layer2", candidate, today=date(2022, 12, 20)
        )
        entering = functools.partial(
            enter_candidate, world.allocations, world.number, day=date(2022, 12, 20), today=date(2022, 12, 20),
            calendar=MarketHolidays({2022: frozenset()}), correlate=lambda *_: 0.1, targets=targets,
            confirmations=root / "layer2", accept_provisional=True,
        )  # fmt: skip
        assert put() is True and put() is False
        with pytest.raises(ValueError, match="already waiting"):
            put(again=True)
        entered = entering()
        assert entered.running.exploration.lines["new"].passed_on == date(2022, 12, 20)
        assert entered.running.exploration.lines["new"].provisional == "관문 4·5 전"
        with pytest.raises(ValueError, match="still being tested"):
            entering()
        with pytest.raises(ValueError, match="does not exist"):
            settle_candidate(world.allocations, world.number, targets=targets)
        days = tuple(date(2022, 12, 20) + timedelta(days=offset) for offset in range(252))
        AccountDaysBook(targets).write(
            AccountDays(
                trial="new", entered_on=days[0], days=days, watched=((Decimal(1), Decimal(0)),) * 252,
                with_trial=tuple(-0.01 + 0.001 * (number % 2) for number in range(252)), without_trial=(0.0,) * 252,
            )
        )  # fmt: skip
        slot, _ = settle_candidate(world.allocations, world.number, targets=targets)
        assert slot.events[-1].kind == "dropped" and slot.running == slot.base
        assert world.make(date(2022, 2, 10), "dropped") == before
        # 내보낸 것은 저절로 다시 서지 않고, 사람이 다시 세우면 선다. 도중에 거둘 수도 있다.
        assert put() is False and put(again=True) is True
        entering()
        with pytest.raises(ValueError, match="not running"):
            withdraw_candidate(world.allocations, world.number, today=NOW.date(), reason="stop", fallen=["typo"])
        slot = withdraw_candidate(world.allocations, world.number, today=NOW.date(), reason="failed its review")
        assert slot.events[-1].kind == "withdrawn" and slot.running == slot.base

    def test_the_exploration_command(
        self, early: Early, world: "World", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        # 가짜 시도의 검증은 2020년에 시작해, 전략의 창을 채우려면 2020년 앞의 날도 읽어야 한다.
        monkeypatch.setattr(
            portfolio_cli, "StoredDailyMarketData", functools.partial(StoredDailyMarketData, start=FIRST, early_days=True)
        )

        def run(*arguments: str) -> tuple[int, dict | str]:
            code = main(
                [
                    "exploration", *arguments, "--journal-dir", str(world.journal.directory),
                    "--allocation", str(world.number), "--targets-dir", str(world.root / "targets"),
                ]
            )  # fmt: skip
            said = capsys.readouterr()
            return code, json.loads(said.out) if code == 0 else said.err

        path = world.allocations.directory / "exploration.json"
        today = datetime.now(Market.KR.timezone).date()
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        monday = saturday + timedelta(days=2)
        holidays = world.root / "holidays.json"
        holidays.write_text(json.dumps({str(monday.year + step): [] for step in (-1, 0, 1)}), encoding="utf-8")
        enter = [
            "enter", "--settings", str(world.root / "settings.json"), "--data-dir", str(early.folder),
            "--market-holidays", str(holidays), "--confirmation-dir", str(world.root / "layer2"), "--date",
        ]  # fmt: skip
        assert run("show")[1]["trial"] is None and not path.exists()
        assert world.confirm() == 0
        candidate = json.loads(capsys.readouterr().out)["candidate_id"]
        assert [item["name"] for item in run("show")[1]["queue"]] == ["new"]
        assert run("add")[0] == run("add", candidate, "--confirmation-dir", str(world.root / "layer2"))[0] == 2
        # 거절은 자리를 바꾸지 않는다.
        before = path.read_bytes()
        for arguments, match in (
            (["enter"], "enter needs"), ([*enter, str(saturday), "--accept-provisional"], "not a trading day"),
            ([*enter, str(monday)], "accept-provisional"), (["settle"], ""), (["withdraw"], "needs --reason"),
        ):  # fmt: skip
            code, said = run(*arguments)
            assert code == 2 and match in said
        assert path.read_bytes() == before
        code, shown = run(*enter, str(monday), "--accept-provisional")
        assert code == 0, shown
        assert (code, shown["trial"], shown["entered_on"], shown["day_count"]) == (0, "new", monday.isoformat(), 0)
        assert run("settle")[0] == 2
        code, shown = run("withdraw", "--reason", "test")
        assert (code, shown["trial"], shown["events"][-1]["kind"]) == (0, None, "withdrawn")

    def test_targets_come_out_when_the_days_cannot_be_saved(
        self, early: Early, world: "World", capsys: pytest.CaptureFixture
    ) -> None:
        day = date(2022, 2, 20)
        world.enter_directly(date(2022, 2, 1))
        whole = json.loads(world.make(day, "whole"))
        text = (world.root / "whole" / "exploration_days.json").read_bytes()
        shutil.rmtree(world.root / "whole")
        # 같은 날을 다시 만들면 두 파일 모두 바이트까지 같다.
        assert json.loads(world.make(day, "whole")) == whole
        assert (world.root / "whole" / "exploration_days.json").read_bytes() == text
        # 지난 날의 목표를 다시 만들어도 더 긴 날들을 덮지 않는다.
        world.make(date(2022, 2, 10), "whole")
        assert (world.root / "whole" / "exploration_days.json").read_bytes() == text
        # 쓸 수 없는 자리: 목표는 같고, 쓰지 못했다고 적는다.
        (world.root / "blocked" / "exploration_days.json").mkdir(parents=True)
        blocked = json.loads(world.make(day, "blocked"))
        found = blocked["allocation"].pop("exploration")
        assert found["days_saved"] is False and "Error" in found["days_problem"]
        whole["allocation"].pop("exploration")
        assert blocked == whole
        # 깨진 파일은 새로 쓴다.
        (world.root / "broken").mkdir()
        (world.root / "broken" / "exploration_days.json").write_text("{", encoding="utf-8")
        world.make(day, "broken")
        assert (world.root / "broken" / "exploration_days.json").read_bytes() == text
        # 매일의 명령도 표준 오류로 알리고 0으로 끝난다.
        (world.root / "command" / "exploration_days.json").mkdir(parents=True)
        assert world.targets_command(day, "command") == 0
        assert "were not saved" in capsys.readouterr().err

    def test_a_roll_that_starts_after_the_entry_still_gives_targets(self, early: Early, world: "World") -> None:
        # 들어온 날 앞의 굴리기가 없으면 두 계좌를 이을 수 없다. 목표는 나오고 까닭을 적는다.
        world.enter_directly(date(2022, 1, 12))
        found = json.loads(world.make(date(2022, 3, 1), "late", roll_start=date(2022, 2, 1)))["allocation"]
        assert found["exploration"]["days_saved"] is False and "miss trading days" in found["exploration"]["days_problem"]
        assert "new" in found["weights"]

    def test_recent_shares_and_similarity(self, early: Early, world: "World") -> None:
        folder = world.root / "shares"
        folder.mkdir()
        for number in range(130):
            day = date(2022, 3, 1) + timedelta(days=number)
            weights = {"top": "0.4"} | ({"late": "0.2"} if number >= 120 else {})
            (folder / f"{day}.json").write_text(json.dumps({"allocation": {"weights": weights}}), encoding="utf-8")
        (folder / "2022-01-01.json").write_text(json.dumps({"target": {}}), encoding="utf-8")
        AccountDaysBook(folder).write(
            AccountDays(
                trial="late", entered_on=date(2022, 3, 1), days=(date(2022, 3, 1),), with_trial=(0.0,),
                without_trial=(0.0,), watched=(None,), left="old", left_shares=(Decimal("0.3"),),
            )
        )  # fmt: skip
        shares, fallback = recent_shares(folder, ["top", "late", "old"])
        assert len(shares["top"]) == 126 and shares["late"].count(None) == 116 and set(shares["old"]) == {None}
        assert fallback == {"old": (Decimal("0.3"),)}
        assert world.correlate(NEW, {"same": NEW}) == pytest.approx(1.0)
        assert -1 <= world.correlate(NEW, PORTFOLIOS) < 1


@dataclass
class World:
    """시도 33을 흉내 낸 예측 시도와 GRPO 운용 시도가 있는 폴더. 매일의 목표와 확인 명령을 돌린다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    root: Path
    early: Early
    journal: ExperimentJournal
    allocations: ExperimentJournal
    attempt: int
    number: int

    def make(self, day: date, folder: str, roll_start: date = ROLL) -> bytes:
        """그날의 목표 파일의 내용."""
        make_daily_targets(
            journal=self.journal, settings=_settings(), book=TargetsBook(self.root / folder), day=day,
            load_data=functools.partial(_stored_quotes, self.early.folder), index_days=lambda _: _days(),
            number=self.attempt, close=day - timedelta(days=1), clock=lambda: NOW, allocations=self.allocations,
            allocation=self.number, roll_start=roll_start, retrain_days=60, models_dir=self.root / "roll-models",
        )  # fmt: skip
        return (self.root / folder / f"{day}.json").read_bytes()

    def correlate(self, choice: PortfolioChoice, existing: object) -> float:
        """시도 33의 검증 구간에서 잰 상관."""
        return max_similarity(
            self.journal, self.early.data, _settings(), choice, existing, open_end=date(2022, 11, 1), reference=self.attempt
        )

    def enter_directly(self, day: date) -> None:
        """확인 없이 후보를 자리에 넣는다."""
        from roboframework.experiments.exploration import PortfolioLine
        from roboframework.experiments.exploration_run import open_slot
        from roboframework.experiments.exploration_slot import QueuedPortfolio

        line = PortfolioLine(
            passed_on=date(2022, 1, 3), chosen_on=date(2022, 1, 3), review_id="b" * 64, review_version=2, trial_count=3
        )
        slot = open_slot(self.allocations, self.number).add(
            QueuedPortfolio(name="new", portfolio=NEW, line=line, queued_on=day), day
        )
        ExplorationBook(self.allocations.directory).write(slot.enter(day, lambda _: 0.1))

    def _files(self) -> list[str]:
        (self.root / "settings.json").write_text(_settings().to_json(), encoding="utf-8")
        return [
            "--settings", str(self.root / "settings.json"), "--data-dir", str(self.early.folder),
            "--journal-dir", str(self.journal.directory), "--allocation", str(self.number),
        ]  # fmt: skip

    def confirm(self) -> int:
        """confirm-portfolio 명령."""
        path = self.root / "choice.json"
        path.write_text(json.dumps(NEW.to_document()), encoding="utf-8")
        return main(
            [
                "confirm-portfolio", str(self.early.model), str(path), "--name", "new", "--chosen-on", "2022-01-05",
                "--confirmation-dir", str(self.root / "layer2"), "--layer1-dir", str(self.root / "layer1"),
                "--holdout-dir", str(self.root / "holdout"), "--new-ledger", *self._files(),
            ]
        )  # fmt: skip

    def targets_command(self, day: date, folder: str) -> int:
        """targets 명령."""
        return main(
            [
                "targets", "--date", str(day), "--close", str(day - timedelta(days=1)), "--attempt", str(self.attempt),
                "--targets-dir", str(self.root / folder), "--roll-start", str(ROLL), "--retrain-days", "60",
                "--models-dir", str(self.root / "roll-models"), *self._files(),
            ]
        )  # fmt: skip


@pytest.fixture
def world(early: Early, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_process: None) -> World:
    """실제로 돌린 예측 시도와 정책을 저장한 운용 시도. 명령은 낮춘 잰 구간의 문턱과 이 시도를 시도 33으로 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    from roboframework.models.allocation_policy import AllocationPolicy

    journal = ExperimentJournal(tmp_path / "journal")
    runner = ExperimentRunner(
        journal=journal,
        settings=_settings(),
        load_data=functools.partial(StoredDailyMarketData, early.folder, end=date(2022, 1, 9)),
        clock=lambda: MODEL_DAY,
    )
    source = runner.run(Proposal(experiment=_experiment(), reason="test", proposed_by="test"))
    assert source.error is None
    setting = AllocationSetting(
        rule="grpo", portfolios=PORTFOLIOS, values={"hidden": "8", "state_version": "2"}
    )
    allocations = ExperimentJournal(tmp_path / "allocations")
    trial = AllocationTrial(number=source.number, experiment_id=source.experiment_id, setting=setting)
    number = allocations.begin(Proposal(experiment=trial, reason="t", proposed_by="t"), _settings(), MODEL_DAY)
    place = allocations.work_folder(number) / "folds" / "1" / "policy"
    place.mkdir(parents=True)
    for name, content in AllocationPolicy(setting.grpo_settings(), seed=0).to_files().items():
        (place / name).write_bytes(content)
    result = {"comparison": None, "whole": None, "folds": [], "allocation": {"rule": "grpo", "folds": [{"number": 1}]}}
    allocations.finish(number, finished_at=MODEL_DAY, seconds=1.0, result=result)
    monkeypatch.setattr(portfolio_cli, "DEFAULT_REFERENCE", source.number)
    monkeypatch.setattr(
        portfolio_cli,
        "PortfolioConfirmationRunner",
        # 들이는 날(2022-02-01)보다 앞에 확인한 것으로 한다.
        functools.partial(
            PortfolioConfirmationRunner, criteria=_SMALL, clock=lambda: datetime(2022, 1, 28, 3, tzinfo=UTC)
        ),
    )
    return World(tmp_path, early, journal, allocations, source.number, number)
