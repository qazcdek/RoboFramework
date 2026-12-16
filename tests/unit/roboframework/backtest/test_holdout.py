"""홀드아웃 잠금: 잠긴 시세, 한 번뿐인 평가, 남는 횟수, 실패한 시도, 깨진 장부.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import dataclasses
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutEvaluationError,
    HoldoutEvaluator,
    HoldoutLedger,
    HoldoutVerdict,
    LockedDataError,
    split_holdout,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import StorageError

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
NOW = datetime(2026, 4, 10, 9, tzinfo=UTC)


@pytest.fixture
def data(market_data: Callable) -> object:
    """날마다 오르는 100일 시세.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return market_data({A: [(100 + day, 101 + day) for day in range(100)]})


@pytest.fixture
def make(data: object, tmp_path: Path) -> Callable[..., HoldoutEvaluator]:
    """매번 새 장부 객체로 만들어 프로그램을 다시 켠 것과 같게 한다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def build(**overrides: object) -> HoldoutEvaluator:
        arguments = {
            "data": data,
            "split": split_holdout(
                data.days, as_of=date(2026, 4, 10), feature_window=3, prediction_horizon=2
            ),
            "ledger": HoldoutLedger(tmp_path),
            "initial_cash": Decimal(100000),
            "cost_model": ZeroCostModel(),
            "judge": lambda metrics: metrics.annual_return > 0,
            "report": lambda attempt, result: None,
            "clock": lambda: NOW,
        }
        return HoldoutEvaluator(**(arguments | overrides))

    return build


class TestHoldoutEvaluator:
    """HoldoutEvaluator: 잠긴 시세와 한 번뿐인 평가.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    def test_open_data_stops_before_the_gap(self, make: Callable, data: object) -> None:
        evaluator = make()
        split = evaluator.open_data.last_day

        assert evaluator.open_data.trading_days()[-1] == split
        for day in data.days:
            if day > split:
                with pytest.raises(LockedDataError):
                    evaluator.open_data.quotes(day)
                with pytest.raises(LockedDataError):
                    evaluator.open_data.index_close(day)

    def test_verdict_has_only_summary_and_user_gets_details(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        reports = []
        evaluator = make(report=lambda attempt, result: reports.append((attempt, result)))

        verdict = evaluator.evaluate("momentum", "1.0.0", strategy(lambda m: {A: "0.9"}))

        (attempt, result) = reports[0]
        assert verdict == HoldoutVerdict(passed=True, metrics=result.metrics, attempt_count=1)
        assert {field.name for field in dataclasses.fields(verdict)} == {
            "passed",
            "metrics",
            "attempt_count",
        }
        assert result.records[0].day == attempt.split.holdout_start
        assert result.records[-1].day == attempt.split.holdout_end
        # 장부를 다시 읽어도 쓴 경계와 결과가 그대로 있다.
        assert HoldoutLedger(tmp_path).attempts() == (attempt,)
        assert attempt.started_at == NOW

    def test_judge_decides_failure(self, make: Callable, strategy: Callable) -> None:
        verdict = make(judge=lambda metrics: False).evaluate(
            "momentum", "1.0.0", strategy(lambda m: {})
        )

        assert verdict.passed is False

    def test_second_evaluation_is_rejected_after_restart(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        idle = strategy(lambda m: {})
        make().evaluate("momentum", "1.0.0", idle)

        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate("momentum", "1.0.0", idle)

        assert HoldoutLedger(tmp_path).count() == 1
        assert make().evaluate("momentum", "1.0.1", idle).attempt_count == 2
        assert make().evaluate("other", "1.0.0", idle).attempt_count == 3

    def test_failed_evaluation_counts_and_hides_the_error(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        def leak(market: object) -> dict:
            raise RuntimeError(f"close={market.quotes(market.last_day)[A].bar.close}")

        with pytest.raises(HoldoutEvaluationError) as caught:
            make().evaluate("leaky", "1.0.0", strategy(leak))

        assert "close=" not in str(caught.value) and "RuntimeError" not in str(caught.value)
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        (attempt,) = HoldoutLedger(tmp_path).attempts()
        assert attempt.passed is None and "close=" in attempt.error
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate("leaky", "1.0.0", strategy(lambda m: {}))

    @pytest.mark.parametrize("source", ["strategy", "judge"])
    @pytest.mark.parametrize(
        ("raised", "expected"),
        [(SystemExit, HoldoutEvaluationError), (KeyboardInterrupt, KeyboardInterrupt)],
    )
    def test_base_exception_does_not_carry_locked_prices(
        self,
        make: Callable,
        strategy: Callable,
        tmp_path: Path,
        source: str,
        raised: type,
        expected: type,
    ) -> None:
        def leak(subject: object) -> dict:
            if source == "strategy":
                raise raised(f"close={subject.quotes(subject.last_day)[A].bar.close}")
            raise raised(f"close={subject.annual_return}")

        if source == "strategy":
            evaluator, tested = make(), strategy(leak)
        else:
            evaluator, tested = make(judge=leak), strategy(lambda m: {})
        with pytest.raises(BaseException) as caught:
            evaluator.evaluate("leaky", "1.0.0", tested)

        assert type(caught.value) is expected
        assert "close=" not in repr(caught.value)
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        (attempt,) = HoldoutLedger(tmp_path).attempts()
        if raised is SystemExit:
            assert attempt.error.startswith("SystemExit: close=")
        else:
            assert caught.value.args == ()
            assert not attempt.is_finished
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate("leaky", "1.0.0", strategy(lambda m: {}))

    def test_error_text_that_cannot_be_written_stays_hidden(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        def leak(market: object) -> dict:
            raise RuntimeError("close=\ud800")

        with pytest.raises(HoldoutEvaluationError):
            make().evaluate("leaky", "1.0.0", strategy(leak))

        assert HoldoutLedger(tmp_path).attempts()[0].is_finished

    def test_report_is_required(self, data: object, tmp_path: Path) -> None:
        with pytest.raises(TypeError, match="report"):
            HoldoutEvaluator(
                data=data,
                split=split_holdout(
                    data.days, as_of=date(2026, 4, 10), feature_window=3, prediction_horizon=2
                ),
                ledger=HoldoutLedger(tmp_path),
                initial_cash=Decimal(100000),
                cost_model=ZeroCostModel(),
                judge=lambda metrics: True,
            )

    def test_interrupted_evaluation_still_counts(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        def stop(market: object) -> dict:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            make().evaluate("stopped", "1.0.0", strategy(stop))

        (attempt,) = HoldoutLedger(tmp_path).attempts()
        assert not attempt.is_finished
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate("stopped", "1.0.0", strategy(lambda m: {}))

    def test_judge_must_return_bool(self, make: Callable, strategy: Callable) -> None:
        with pytest.raises(HoldoutEvaluationError):
            make(judge=lambda metrics: 1).evaluate("momentum", "1.0.0", strategy(lambda m: {}))

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"initial_cash": Decimal(0)}, ValueError),
            ({"annualization": 0}, ValueError),
            ({"judge": None}, TypeError),
            ({"report": None}, TypeError),
            ({"ledger": None}, TypeError),
            ({"split": None}, TypeError),
        ],
    )
    def test_invalid_settings_are_rejected_before_any_attempt(
        self, make: Callable, overrides: dict, error: type
    ) -> None:
        with pytest.raises(error):
            make(**overrides)

    def test_split_must_match_the_data(self, make: Callable, market_data: Callable) -> None:
        with pytest.raises(ValueError, match="trading days"):
            make(data=market_data({A: [(100, 100)] * 10}))


class TestHoldoutLedger:
    """HoldoutLedger: 형식과 깨진 파일.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """

    @pytest.mark.parametrize(
        ("name", "version"), [("../x", "1.0.0"), ("Momentum", "1.0.0"), ("m", "1.0"), ("m", "../1")]
    )
    def test_invalid_model_is_rejected(
        self, make: Callable, strategy: Callable, tmp_path: Path, name: str, version: str
    ) -> None:
        with pytest.raises(ValueError):
            make().evaluate(name, version, strategy(lambda m: {}))
        assert HoldoutLedger(tmp_path).count() == 0

    def test_broken_file_still_counts_and_blocks(
        self, make: Callable, strategy: Callable, tmp_path: Path
    ) -> None:
        (tmp_path / "broken").mkdir()
        (tmp_path / "broken" / "1.0.0.json").write_text("")
        ledger = HoldoutLedger(tmp_path)

        assert ledger.count() == 1
        with pytest.raises(StorageError):
            ledger.attempts()
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate("broken", "1.0.0", strategy(lambda m: {}))

    def test_finish_needs_one_started_attempt(
        self, make: Callable, data: object, tmp_path: Path
    ) -> None:
        ledger = HoldoutLedger(tmp_path)
        split = split_holdout(
            data.days, as_of=date(2026, 4, 10), feature_window=3, prediction_horizon=2
        )
        failed = HoldoutAttempt(
            model_name="m", model_version="1.0.0", split=split, started_at=NOW, error="stopped"
        )

        with pytest.raises(ValueError, match="not started"):
            ledger.finish(failed)
        ledger.begin("m", "1.0.0", split, NOW)
        with pytest.raises(ValueError, match="result or an error"):
            ledger.finish(dataclasses.replace(failed, error=None))
        ledger.finish(failed)
        with pytest.raises(ValueError, match="already finished"):
            ledger.finish(failed)
