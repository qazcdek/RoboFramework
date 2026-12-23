"""홀드아웃 잠금: 실험마다 한 번, 분기마다의 상한, 잠긴 시세, 실패한 시도, 깨진 장부.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import dataclasses
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutEvaluationError,
    HoldoutEvaluator,
    HoldoutLedger,
    HoldoutLimitError,
    HoldoutVerdict,
    LockedDataError,
    split_holdout,
    train_final_model,
)
from roboframework.features import (
    Column,
    FeatureDay,
    Parameters,
    PartChoice,
    TrainingExamples,
    register_part,
)
from roboframework.models import Architecture, FittedModel, ModelFileError
from roboframework.storage import StorageError

DAYS = 280
OPEN = 189
HOOKED = "holdout_test_hooked"

# 예측할 때 부르는 것. 잠긴 시세를 예외에 담아 내는 모델을 흉내 낸다.
_on_predict: list[Callable[[FeatureDay], None]] = []


class _HookedModel(FittedModel):
    """첫 통계량을 예측으로 내되, 테스트가 끼워 넣은 것을 먼저 부르는 모델."""

    def predict(self, day: FeatureDay) -> Sequence[float]:
        for hook in _on_predict:
            hook(day)
        return [row[0] for row in day.stock_rows]

    def to_files(self) -> Mapping[str, bytes]:
        return {"model.txt": b"hooked"}


class _HookedArchitecture(Architecture):
    """학습하지 않는 구조."""

    name = HOOKED

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        pass

    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        return _HookedModel()

    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        return _HookedModel()


register_part(_HookedArchitecture())


@pytest.fixture(autouse=True)
def clear_hooks() -> Iterator[None]:
    """테스트마다 끼워 넣은 것을 뺀다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    yield
    _on_predict.clear()


@pytest.fixture
def data(market_data: Callable, random_walk: Callable) -> object:
    """열두 종목의 280일 시세.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return market_data(random_walk(12, DAYS))


@pytest.fixture
def now(data: object) -> datetime:
    """모든 시세가 지난 분기의 것이 되는 시각.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    day = data.days[-1] + timedelta(days=100)
    return datetime(day.year, day.month, day.day, 3, tzinfo=UTC)


@pytest.fixture
def make(
    data: object, now: datetime, settings: Callable, tmp_path: Path
) -> Callable[..., HoldoutEvaluator]:
    """매번 새 평가기로 만들어 프로그램을 다시 켠 것과 같게 한다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def build(**overrides: object) -> HoldoutEvaluator:
        arguments = {
            "data": data,
            "settings": settings(),
            "directory": tmp_path / "ledger",
            "judge": lambda metrics: True,
            "report": lambda attempt, result: None,
            "clock": lambda: now,
        }
        return HoldoutEvaluator(**(arguments | overrides))

    return build


@pytest.fixture
def save(
    data: object, now: datetime, experiment: Callable, settings: Callable, tmp_path: Path
) -> Callable[..., Path]:
    """실험을 열린 구간의 끝으로 학습해 새 폴더에 저장하는 함수.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def call(
        *,
        version: str = "1.0.0",
        as_of: datetime = now,
        architecture: str = HOOKED,
        **changes: object,
    ) -> Path:
        folder = tmp_path / f"model-{len(list(tmp_path.glob('model-*')))}"
        train_final_model(
            data=data,
            as_of=as_of.date(),
            experiment=experiment(architecture=PartChoice(architecture, {}), **changes),
            settings=settings(),
            folder=folder,
            version=version,
        )
        return folder

    return call


def _ledger(tmp_path: Path) -> HoldoutLedger:
    return HoldoutLedger(tmp_path / "ledger", limit=3)


class TestHoldoutEvaluator:
    """HoldoutEvaluator: 잠긴 시세와 한 번뿐인 평가.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    def test_open_data_stops_before_the_gap(self, make: Callable, data: object) -> None:
        open_data = make().open_data

        assert open_data.last_day == data.days[OPEN - 1]
        for day in data.days[OPEN:]:
            with pytest.raises(LockedDataError):
                open_data.quotes(day)

    def test_verdict_has_only_summary_and_user_gets_details(
        self, make: Callable, save: Callable, data: object, tmp_path: Path
    ) -> None:
        reports = []
        seen = []
        _on_predict.append(lambda day: seen.append(day))
        folder = save()
        evaluator = make(report=lambda attempt, result: reports.append((attempt, result)))
        verdict = evaluator.evaluate(folder)

        ((attempt, result),) = reports
        assert verdict == HoldoutVerdict(passed=True, metrics=result.metrics, attempt_count=1)
        assert {field.name for field in dataclasses.fields(verdict)} == {
            "passed",
            "metrics",
            "attempt_count",
        }
        assert [record.day for record in result.records] == list(data.days[-56:])
        assert result.trades
        # 홀드아웃의 날마다 한 번씩과, 첫날에 물려받을 고르는 날 하루만 예측한다.
        assert len(seen) == 57
        # 장부를 다시 읽어도 쓴 경계와 결과가 그대로 있다.
        assert _ledger(tmp_path).attempts() == (attempt,)
        assert attempt.model_version == "1.0.0"
        assert len(attempt.experiment_id) == 64

    def test_judge_decides_failure(self, make: Callable, save: Callable) -> None:
        assert make(judge=lambda metrics: False).evaluate(save()).passed is False

    def test_same_experiment_is_evaluated_once_in_a_quarter(
        self, make: Callable, save: Callable, now: datetime, tmp_path: Path
    ) -> None:
        make().evaluate(save())
        # 이름에 쓰는 버전, 씨앗, 통계량의 순서를 바꿔도 같은 실험이다(I33).
        renamed = save(
            version="2.0.0",
            seed=7,
            features=(
                PartChoice("trading_value", {"days": 5.0}),
                PartChoice("momentum", {"days": 9, "skip_days": 1}),
            ),
        )
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate(renamed)
        # 같은 분기의 다른 날에도 마찬가지다.
        with pytest.raises(HoldoutAlreadyUsedError):
            make(clock=lambda: now + timedelta(days=1)).evaluate(renamed)
        assert _ledger(tmp_path).count() == 1

        later = now + timedelta(days=95)
        assert make(clock=lambda: later).evaluate(renamed).attempt_count == 2

    def test_quarter_allows_three_evaluations(
        self, make: Callable, save: Callable, now: datetime, tmp_path: Path
    ) -> None:
        folders = [save(training_days=days) for days in (30, 31, 32, 33)]
        for folder in folders[:3]:
            make().evaluate(folder)
        with pytest.raises(HoldoutLimitError):
            make().evaluate(folders[3])
        assert _ledger(tmp_path).count() == 3
        later = now + timedelta(days=95)
        assert make(clock=lambda: later).evaluate(folders[3]).attempt_count == 4

    def test_quarter_change_needs_a_new_evaluator(
        self, make: Callable, save: Callable, now: datetime, tmp_path: Path
    ) -> None:
        moments = iter([now, now + timedelta(days=95)])
        evaluator = make(clock=lambda: next(moments))
        with pytest.raises(ValueError, match="new evaluator"):
            evaluator.evaluate(save())
        assert _ledger(tmp_path).count() == 0

    def test_unusable_models_do_not_use_up_an_attempt(
        self, make: Callable, save: Callable, settings: Callable, now: datetime, tmp_path: Path
    ) -> None:
        broken = save()
        (broken / "model" / "model.txt").write_bytes(b"changed")
        untradable = save(
            target=PartChoice("forward_excess_return", {"horizon_days": 5}),
        )
        # 다음 분기의 경계로 학습한 모델은 지금의 간격과 홀드아웃을 본 것이다.
        for evaluator, folder, error, message in (
            (make(), broken, ModelFileError, "checksum"),
            (make(), tmp_path / "missing", FileNotFoundError, "missing"),
            (make(), untradable, ValueError, "cannot be traded"),
            (make(settings=settings(gap_days=34)), save(), ValueError, "gap"),
            (
                make(settings=settings(calibrated_architectures=(HOOKED,))),
                save(),
                ValueError,
                "turn calibration on",
            ),
            (make(settings=settings(gap_days=50)), save(), ValueError, "after the open period"),
        ):
            with pytest.raises(error, match=message):
                evaluator.evaluate(folder)
        assert _ledger(tmp_path).count() == 0

    @pytest.mark.parametrize("source", ["model", "judge"])
    @pytest.mark.parametrize(
        ("raised", "expected"),
        [
            (RuntimeError, HoldoutEvaluationError),
            (SystemExit, HoldoutEvaluationError),
            (KeyboardInterrupt, KeyboardInterrupt),
        ],
    )
    def test_errors_do_not_carry_locked_prices(
        self,
        make: Callable,
        save: Callable,
        tmp_path: Path,
        source: str,
        raised: type,
        expected: type,
    ) -> None:
        def leak(subject: object) -> bool:
            # \ud800은 UTF-8로 쓸 수 없는 글자다.
            raise raised("close=123 \ud800")

        folder = save()
        if source == "model":
            evaluator = make()
            _on_predict.append(leak)
        else:
            evaluator = make(judge=leak)
        with pytest.raises(BaseException) as caught:
            evaluator.evaluate(folder)

        assert type(caught.value) is expected
        assert "close=" not in repr(caught.value)
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        (attempt,) = _ledger(tmp_path).attempts()
        if raised is KeyboardInterrupt:
            assert caught.value.args == ()
            assert not attempt.is_finished
        else:
            assert raised.__name__ in attempt.error and "close=123" in attempt.error
        _on_predict.clear()
        with pytest.raises(HoldoutAlreadyUsedError):
            make().evaluate(folder)

    def test_judge_must_return_bool(self, make: Callable, save: Callable) -> None:
        with pytest.raises(HoldoutEvaluationError):
            make(judge=lambda metrics: 1).evaluate(save())

    def test_invalid_arguments_are_rejected(self, make: Callable) -> None:
        for name in ("judge", "report"):
            with pytest.raises(TypeError, match=name):
                make(**{name: None})
        with pytest.raises(TypeError, match="settings"):
            make(settings=None)


def _begin(directory: Path, attempt: HoldoutAttempt) -> bool:
    try:
        HoldoutLedger(directory, limit=3).begin(attempt)
    except HoldoutLimitError:
        return False
    return True


class TestHoldoutLedger:
    """HoldoutLedger: 형식, 함께 시작하기, 깨진 파일.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """

    @pytest.fixture
    def attempt(self, data: object, now: datetime) -> HoldoutAttempt:
        """끝나지 않은 시도."""
        return HoldoutAttempt(
            experiment_id="a" * 64,
            model_name="m",
            model_version="1.0.0",
            split=split_holdout(data.days, as_of=now.date(), gap_days=35),
            started_at=now,
        )

    def test_quarter_is_the_korean_one(self, attempt: HoldoutAttempt) -> None:
        # 한국은 이미 2027년 1월 1일이다.
        moment = datetime(2026, 12, 31, 16, tzinfo=UTC)
        assert dataclasses.replace(attempt, started_at=moment).quarter == "2027Q1"
        with pytest.raises(ValueError, match="experiment_id"):
            dataclasses.replace(attempt, experiment_id="../x")

    def test_starting_together_stays_within_the_limit(
        self, attempt: HoldoutAttempt, tmp_path: Path
    ) -> None:
        attempts = [dataclasses.replace(attempt, experiment_id=f"{i:064x}") for i in range(8)]
        # 파일 잠금은 파일을 연 것마다 따로라서 스레드끼리도 프로세스끼리와 같다.
        with ThreadPoolExecutor(8) as pool:
            begun = list(pool.map(lambda item: _begin(tmp_path, item), attempts))
        assert sum(begun) == HoldoutLedger(tmp_path, limit=3).count() == 3

    def test_broken_file_still_counts_and_blocks(
        self, attempt: HoldoutAttempt, tmp_path: Path
    ) -> None:
        folder = tmp_path / attempt.quarter
        folder.mkdir()
        (folder / f"{attempt.experiment_id}.json").write_text(json.dumps({"version": 1}))
        ledger = HoldoutLedger(tmp_path, limit=1)

        assert ledger.count() == 1
        with pytest.raises(StorageError):
            ledger.attempts()
        with pytest.raises(HoldoutAlreadyUsedError):
            ledger.begin(attempt)
        with pytest.raises(HoldoutLimitError):
            ledger.begin(dataclasses.replace(attempt, experiment_id="b" * 64))

    def test_finish_needs_one_started_attempt(
        self, attempt: HoldoutAttempt, tmp_path: Path
    ) -> None:
        ledger = HoldoutLedger(tmp_path, limit=3)
        failed = dataclasses.replace(attempt, error="stopped")

        with pytest.raises(ValueError, match="not started"):
            ledger.finish(failed)
        with pytest.raises(ValueError, match="not have a result"):
            ledger.begin(failed)
        ledger.begin(attempt)
        with pytest.raises(ValueError, match="result or an error"):
            ledger.finish(attempt)
        ledger.finish(failed)
        with pytest.raises(ValueError, match="already finished"):
            ledger.finish(failed)
        assert ledger.attempts() == (failed,)
