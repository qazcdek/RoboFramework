"""지수 예측의 검사 테스트: 견줄 대상, 미래를 보지 않음, 지표, 합격, 홀드아웃, 명령.

@doc: knowledge/semantic/design/Models.md#164-테스트
"""

import datetime
import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.models import ModelError, index_foundation
from roboframework.models.index_forecast import (
    DieboldMariano,
    HistoryMeanForecaster,
    HorizonScore,
    IndexForecast,
    IndexForecaster,
    RecentMeanForecaster,
    ZeroForecaster,
    baseline_std,
    PeekingError,
    check_no_peeking,
    diebold_mariano,
    holm_adjust,
    overlap,
    student_t_upper,
    evaluate_forecasters,
    main,
    read_closes,
    require_before_holdout,
    score_horizon,
)

END = datetime.date(2025, 5, 22)


def series(count: int, *, drift: float = 0.0, first: datetime.date = datetime.date(2020, 1, 1)):  # type: ignore[no-untyped-def]
    """흔들리는 가짜 종가와 날짜. drift는 하루 로그 수익률에 더하는 값이다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    days = [first + datetime.timedelta(days=index) for index in range(count)]
    closes, level = [], 100.0
    for index in range(count):
        closes.append(level)
        level *= math.exp(drift + 0.01 * math.sin(index * 1.7) + 0.004 * math.cos(index * 0.3))
    return days, closes


class Oracle(IndexForecaster):
    """정답을 아는 가짜 모델. 미래를 보지 않는다는 검사가 아니라 합격을 보는 데 쓴다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    name = "oracle"

    def __init__(self, closes: Sequence[float], noise: float = 0.0) -> None:
        self.closes = list(closes)
        self.noise = noise

    def _forecast_many(self, histories, horizons):  # type: ignore[no-untyped-def]
        results = []
        for history in histories:
            index = len(history) - 1
            result = {}
            for horizon in horizons:
                later = self.closes[min(index + horizon, len(self.closes) - 1)]
                wobble = self.noise * math.sin(index * 2.3 + horizon)
                result[horizon] = IndexForecast(mean=math.log(later / history[-1]) + wobble, std=0.01)
            results.append(result)
        return results


class TestBaselines:
    """견줄 대상 셋을 손으로 계산한 값과 견준다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    closes = (100.0, 101.0, 99.0, 102.0, 103.0, 101.0, 104.0)

    def test_by_hand(self) -> None:
        returns = [math.log(b / a) for a, b in zip(self.closes, self.closes[1:], strict=False)]
        mean = sum(returns) / 6
        spread = math.sqrt(sum((r - mean) ** 2 for r in returns) / 5)
        assert baseline_std(returns) == pytest.approx(spread)
        recent = sum(returns[-5:]) / 5
        for forecaster, daily in (
            (ZeroForecaster(), 0.0),
            (RecentMeanForecaster(5), recent),
            (HistoryMeanForecaster(), mean),
        ):
            (result,) = forecaster.forecast_many([self.closes])
            for horizon in (1, 5, 20):
                assert result[horizon].mean == pytest.approx(daily * horizon)
                assert result[horizon].std == pytest.approx(spread * math.sqrt(horizon))
        # 5거래일 평균은 마지막 다섯 수익률 = ln(104 ÷ 101) ÷ 5.
        assert recent == pytest.approx(math.log(104 / 101) / 5)

    def test_short_histories(self) -> None:
        (one,) = RecentMeanForecaster(5).forecast_many([(100.0,)], (1,))
        assert one[1] == IndexForecast(mean=0.0, std=0.01)
        (two,) = HistoryMeanForecaster().forecast_many([(100.0, 110.0)], (5,))
        assert two[5].mean == pytest.approx(5 * math.log(1.1))
        assert two[5].std == pytest.approx(0.01 * math.sqrt(5))
        assert baseline_std([0.01] * 10) == 0.01

    def test_rejects(self) -> None:
        with pytest.raises(ValueError):
            ZeroForecaster().forecast_many([()])
        with pytest.raises(ValueError):
            ZeroForecaster().forecast_many([(100.0, -1.0)])
        with pytest.raises(ValueError):
            ZeroForecaster().forecast_many([(100.0,)], (0,))
        with pytest.raises(ValueError):
            RecentMeanForecaster(0)
        with pytest.raises(ValueError):
            IndexForecast(mean=0.0, std=0.0)

        class Broken(IndexForecaster):
            name = "broken"

            def _forecast_many(self, histories, horizons):  # type: ignore[no-untyped-def]
                return [{1: IndexForecast(mean=0.0, std=1.0)}]

        with pytest.raises(ModelError):
            Broken().forecast_many([(1.0,)], (1, 5))
        with pytest.raises(ModelError):
            Broken().forecast_many([(1.0,), (2.0,)], (1,))


class TestNoFuture:
    """그날 뒤의 종가를 바꿔도 그날까지의 예측이 그대로다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_changing_the_future_changes_nothing_before(self) -> None:
        days, closes = series(400)
        changed = closes[:350] + [value * 3 for value in closes[350:]]

        class Recorder(IndexForecaster):
            name = "recorder"

            def __init__(self) -> None:
                self.seen: list[tuple[float, ...]] = []

            def _forecast_many(self, histories, horizons):  # type: ignore[no-untyped-def]
                self.seen.extend(histories)
                return [{h: IndexForecast(mean=h * (h_[-1] / h_[0] - 1), std=0.01) for h in horizons} for h_ in histories]

        first, second = Recorder(), Recorder()
        one = evaluate_forecasters(days, closes, [first], end=END, skip=252, check_peeking=False)
        two = evaluate_forecasters(days, changed, [second], end=END, skip=252, check_peeking=False)
        cut = days.index(days[349]) - 252 + 1
        assert first.seen[:cut] == second.seen[:cut]
        # 날마다 그날까지의 종가만 받는다.
        assert all(len(history) == 253 + number for number, history in enumerate(first.seen))
        assert one.days == two.days

    def test_closes_after_end_are_dropped(self) -> None:
        days, closes = series(400)
        end = days[300]
        result = evaluate_forecasters(days, closes, [], end=end, skip=252)
        assert result.days[-1] == end
        zero = next(item for item in result.results if item.model == "zero")
        # 끝 날짜의 날에는 1일 뒤 정답이 없다.
        assert zero.scores[0].count == 300 - 252
        assert {item.model for item in result.results} == {"zero", "recent_mean_5", "history_mean"}


class TestScores:
    """지표와 Diebold–Mariano를 손으로 계산한 값과 견준다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    @staticmethod
    def _flat(means: Sequence[float], std: float = 0.01) -> list[IndexForecast]:
        return [IndexForecast(mean=value, std=std) for value in means]

    def test_by_hand(self) -> None:
        actuals = [0.01, -0.02, 0.03, 0.0]
        model = self._flat([0.02, -0.01, 0.01, 0.01])
        references = {
            "zero": self._flat([0.0] * 4),
            "recent_mean_5": self._flat([0.01, 0.01, -0.01, 0.0]),
            "history_mean": self._flat([0.001] * 4),
        }
        score = score_horizon("m", 1, model, actuals, references)
        errors = [-0.01, -0.01, 0.02, -0.01]
        sse = sum(e * e for e in errors)
        assert score.count == 4
        assert score.rmse == pytest.approx(math.sqrt(sse / 4))
        assert score.r2_vs_zero == pytest.approx(1 - sse / sum(a * a for a in actuals))
        recent_errors = [0.0, -0.03, 0.04, 0.0]
        assert score.r2_vs_recent_mean_5 == pytest.approx(1 - sse / sum(e * e for e in recent_errors))
        # 실제가 0인 날을 빼고 셋 다 부호가 같다.
        assert score.hit_rate == 1.0
        # |오차| ÷ 0.01이 1, 1, 2, 1: 1.2816 안은 셋.
        assert score.coverage_80 == 0.75
        assert score.z_rms == pytest.approx(math.sqrt((1 + 1 + 4 + 1) / 4))
        zero = score_horizon("zero", 1, references["zero"], actuals, references)
        assert zero.hit_rate is None and zero.r2_vs_zero == pytest.approx(0.0)
        assert not zero.passes

    def test_diebold_mariano_by_hand(self) -> None:
        model = [0.1, -0.2, 0.1, 0.0]
        other = [0.3, -0.1, 0.4, 0.2]
        d = [b * b - a * a for a, b in zip(model, other, strict=True)]
        mean = sum(d) / 4
        c = [x - mean for x in d]
        variance = sum(x * x for x in c) / 4
        # q = 1: HLN 인수 √((4 + 1 − 2) ÷ 4), 자유도 3의 t분포.
        one = diebold_mariano(model, other, 1)
        assert one.statistic == pytest.approx(mean / math.sqrt(variance / 4) * math.sqrt(3 / 4))
        assert one.p_value == pytest.approx(student_t_upper(one.statistic, 3))
        # q = 3: 지연 1, 2를 가중 2/3, 1/3으로 더하고 HLN 인수 √((4 + 1 − 6 + 6 ÷ 4) ÷ 4).
        lag1 = sum(c[i] * c[i - 1] for i in range(1, 4)) / 4
        lag2 = sum(c[i] * c[i - 2] for i in range(2, 4)) / 4
        long = variance + 2 * (2 / 3) * lag1 + 2 * (1 / 3) * lag2
        three = diebold_mariano(model, other, 3)
        assert three.statistic == pytest.approx(mean / math.sqrt(long / 4) * math.sqrt(0.5 / 4))
        assert diebold_mariano([0.1], [0.2], 1) == DieboldMariano(statistic=None, p_value=None)
        assert diebold_mariano([0.1, 0.1], [0.1, 0.1], 1).statistic is None

    def test_sampling_share_by_hand(self) -> None:
        actuals = [0.01, -0.02, 0.03, 0.0]
        model = [IndexForecast(mean=0.0, std=s) for s in (0.01, 0.02, 0.01, 0.02)]
        references = {name: self._flat([0.0] * 4) for name in ("zero", "recent_mean_5", "history_mean")}
        score = score_horizon("m", 1, model, actuals, references, samples=4)
        sampling = (0.0001 + 0.0004 + 0.0001 + 0.0004) / 4 / 4
        assert score.sampling_mse == pytest.approx(sampling)
        assert score.sampling_share == pytest.approx(sampling / ((0.0001 + 0.0004 + 0.0009) / 4))
        plain = score_horizon("m", 1, model, actuals, references)
        assert plain.sampling_mse is None and plain.sampling_share is None

    def test_student_t_by_hand(self) -> None:
        # 자유도 1은 코시 분포: P(T > 1) = 1/4.
        assert student_t_upper(1.0, 1) == pytest.approx(0.25)
        # 자유도 2: P(T > t) = (1 − t ÷ √(2 + t²)) ÷ 2.
        for t in (-1.5, 0.0, 0.7, 3.0):
            assert student_t_upper(t, 2) == pytest.approx((1 - t / math.sqrt(2 + t * t)) / 2)
        # 자유도가 크면 정규분포에 가깝다.
        assert student_t_upper(1.96, 100000) == pytest.approx(0.025, abs=1e-4)
        with pytest.raises(ValueError):
            student_t_upper(1.0, 0)

    def test_holm_by_hand(self) -> None:
        # m = 4: 0.01 × 4 = 0.04, 0.03 × 3 = 0.09, 0.04 × 2 = 0.08 → 누적 최댓값 0.09.
        assert holm_adjust([0.01, 0.04, 0.03, None]) == pytest.approx([0.04, 0.09, 0.09, None])
        assert holm_adjust([0.6, 0.5]) == pytest.approx([1.0, 1.0])
        assert holm_adjust([]) == []

    def test_every_sets_the_overlap(self) -> None:
        assert [overlap(20, 1), overlap(20, 5), overlap(5, 20), overlap(1, 1), overlap(5, 2)] == [20, 4, 1, 1, 3]
        actuals = [0.01 * math.sin(i) for i in range(30)]
        model = self._flat([0.5 * a for a in actuals])
        references = {name: self._flat([0.001] * 30) for name in ("zero", "recent_mean_5", "history_mean")}
        score = score_horizon("m", 20, model, actuals, references, every=5)
        errors = [a - 0.5 * a for a in actuals]
        assert score.dm_vs_zero == diebold_mariano(errors, [a - 0.001 for a in actuals], 4)


class TestPassing:
    """합격과 불합격.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_a_model_that_knows_passes_and_baselines_do_not(self) -> None:
        days, closes = series(700)
        result = evaluate_forecasters(days, closes, [Oracle(closes, noise=0.001)], end=END)
        oracle = next(item for item in result.results if item.model == "oracle")
        assert all(score.passes for score in oracle.scores)
        assert all(score.holm_p is not None and score.holm_p >= score.pair_p for score in oracle.scores)
        assert result.comparisons == 3 and result.after_training_comparisons == 0
        assert all(
            not score.passes and score.holm_p is None
            for item in result.results
            if item.model != "oracle"
            for score in item.scores
        )
        # 마지막 날을 모르면 이겨도 보류다. 견줄 대상은 판정하지 않는다.
        assert [item.verdict for item in oracle.verdicts] == ["hold", "hold", "hold"]
        assert [item.judged_days for item in oracle.verdicts] == [score.count for score in oracle.scores]
        assert all(item.verdict is None for item in result.results[0].verdicts)
        assert result.peeking_checked["oracle"]

    def test_a_noisy_model_fails(self) -> None:
        days, closes = series(700)
        result = evaluate_forecasters(days, closes, [Oracle(closes, noise=0.2)], end=END)
        oracle = next(item for item in result.results if item.model == "oracle")
        assert not any(score.passes for score in oracle.scores)
        assert [item.verdict for item in oracle.verdicts] == ["fail", "fail", "fail"]
        # 마지막 날을 알아도 진 모델은 불합격이다.
        known = evaluate_forecasters(days, closes, [Oracle(closes, noise=0.2)], end=END, training_ends={"oracle": days[400]})
        assert [item.verdict for item in known.results[-1].verdicts] == ["fail", "fail", "fail"]

    def test_rule_needs_both_and_significance(self) -> None:
        good = DieboldMariano(statistic=3.0, p_value=0.001)
        weak = DieboldMariano(statistic=1.0, p_value=0.16)

        def make(r2_zero: float, r2_recent: float, dm_zero: DieboldMariano, model: str = "m") -> HorizonScore:
            score = HorizonScore(
                model=model, horizon=1, count=10, rmse=0.01, r2_vs_zero=r2_zero, r2_vs_recent_mean_5=r2_recent,
                r2_vs_history_mean=None, hit_rate=None, coverage_80=None, z_rms=None,
                dm_vs_zero=dm_zero, dm_vs_recent_mean_5=good,
            )
            return replace(score, holm_p=holm_adjust([score.pair_p])[0])

        assert make(0.01, 0.2, good).passes
        # 보정하지 않은 점수는 이기지 않는다.
        assert not replace(make(0.01, 0.2, good), holm_p=None).passes
        assert not replace(make(0.01, 0.2, good), holm_p=0.06).passes
        assert not make(-0.01, 0.2, good).passes
        assert not make(0.01, -0.2, good).passes
        assert not make(0.01, 0.2, weak).passes
        assert not make(0.01, 0.2, good, model="zero").passes

    def test_after_training_is_measured_separately(self) -> None:
        days, closes = series(700)
        cut = days[500]
        result = evaluate_forecasters(
            days, closes, [Oracle(closes)], end=END, training_ends={"oracle": cut}, specs={"oracle": {"repo": "x"}}
        )
        oracle = next(item for item in result.results if item.model == "oracle")
        assert oracle.spec == {"repo": "x"}
        assert oracle.after_training is not None
        assert oracle.after_training[0].count == 699 - 501
        document = json.loads(json.dumps(result.to_json()))
        assert document["models"][-1]["after_training"][0]["count"] == 198
        assert document["comparisons"] == 3 and document["after_training_comparisons"] == 3
        # 마지막 날을 알면 그 뒤의 날로 판정한다.
        assert [item["verdict"] for item in document["models"][-1]["verdicts"]] == ["pass", "pass", "pass"]
        assert [item["judged_days"] for item in document["models"][-1]["verdicts"]] == [198, 194, 179]


class BatchPeeker(IndexForecaster):
    """한 번에 받은 다른 날의 마지막 종가를 엿보는 가짜 모델.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    name = "peeker"

    def _forecast_many(self, histories, horizons):  # type: ignore[no-untyped-def]
        highest = max(history[-1] for history in histories)
        return [
            {h: IndexForecast(mean=math.log(highest / history[-1]) * h, std=0.01) for h in horizons}
            for history in histories
        ]


class Remembering(IndexForecaster):
    """앞 호출의 마지막 날 수가 예측에 섞이는 잘못을, 날마다 기억한 값이 가리는 가짜.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    name = "remembering"

    def __init__(self, remember: bool = True) -> None:
        self.remember = remember
        self.state = 0
        self.memo: dict[int, dict[int, IndexForecast]] = {}

    def _forecast_many(self, histories, horizons):  # type: ignore[no-untyped-def]
        results = []
        for history in histories:
            key = len(history)
            if not (self.remember and key in self.memo):
                self.memo[key] = {h: IndexForecast(mean=1e-3 * h + 1e-6 * self.state, std=0.01) for h in horizons}
            self.state = key
            results.append(self.memo[key])
        return results


class ForgetfulRemembering(Remembering):
    """기억을 끈 사본을 낼 수 있는 Remembering.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def without_memory(self) -> "ForgetfulRemembering":
        return ForgetfulRemembering(remember=False)


class TestPeeking:
    """묶음을 엿보는 모델을 엿보기 검사가 잡는다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_state_from_earlier_calls_is_caught_without_memory(self) -> None:
        days, closes = series(400)
        chosen = list(range(252, 400))
        # 기억이 미리 차 있으면 앞 호출의 상태가 섞이는 잘못이 가려진다.
        hidden = Remembering()
        hidden.forecast_many([closes[: index + 1] for index in range(252, 400)])
        assert check_no_peeking(hidden, closes, chosen)
        # 그래서 엿보기 검사는 기억을 끈 사본으로 본다.
        warmed = ForgetfulRemembering()
        warmed.forecast_many([closes[: index + 1] for index in range(252, 400)])
        with pytest.raises(PeekingError, match="remembering"):
            check_no_peeking(warmed, closes, chosen)

    def test_peeker_is_caught(self) -> None:
        days, closes = series(400)
        with pytest.raises(PeekingError, match="peeker"):
            evaluate_forecasters(days, closes, [BatchPeeker()], end=END)
        with pytest.raises(PeekingError):
            check_no_peeking(BatchPeeker(), closes, list(range(252, 400)))

    def test_honest_models_pass(self) -> None:
        days, closes = series(400)
        chosen = list(range(252, 400))
        checked = check_no_peeking(ZeroForecaster(), closes, chosen)
        assert checked == (252, 325, 392)
        assert check_no_peeking(Oracle(closes), closes, chosen) == checked
        assert check_no_peeking(ZeroForecaster(), closes, []) == ()

    def test_command_stops_without_results(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        days, closes = series(320)
        path = write_closes(tmp_path / "c.parquet", days, closes)
        output = tmp_path / "out.json"
        monkeypatch.setattr(index_foundation, "build", lambda name, **options: BatchPeeker())
        code = main(
            ["--closes", str(path), "--end", "2025-05-22", "--models", "chronos-3-base",
             "--models-dir", str(tmp_path), "--output", str(output)]
        )
        assert code == 3
        assert "pass one day at a time" in capsys.readouterr().err
        assert not output.exists()


class TestHoldout:
    """끝 날짜가 2025-05-23 이후면 거부한다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_rejects_holdout(self) -> None:
        assert require_before_holdout(datetime.date(2025, 5, 22)) == datetime.date(2025, 5, 22)
        with pytest.raises(ValueError):
            require_before_holdout(datetime.date(2025, 5, 23))
        with pytest.raises(TypeError):
            require_before_holdout(datetime.datetime(2025, 1, 1))  # type: ignore[arg-type]
        days, closes = series(300)
        with pytest.raises(ValueError):
            evaluate_forecasters(days, closes, [], end=datetime.date(2026, 1, 1))


def write_closes(path: Path, days: Sequence[datetime.date], closes: Sequence[float]) -> Path:
    """열이 day, close인 Parquet을 쓴다.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """
    pq.write_table(pa.table({"day": pa.array(days, pa.date32()), "close": pa.array(closes, pa.float64())}), path)
    return path


class TestCommand:
    """종가 파일 읽기와 명령의 표와 JSON.

    @doc: knowledge/semantic/design/Models.md#164-테스트
    """

    def test_reads_and_sorts(self, tmp_path: Path) -> None:
        days, closes = series(5)
        path = write_closes(tmp_path / "c.parquet", list(reversed(days)), list(reversed(closes)))
        assert read_closes(path) == (days, closes)
        write_closes(tmp_path / "d.parquet", [days[0], days[0]], [1.0, 2.0])
        with pytest.raises(ValueError):
            read_closes(tmp_path / "d.parquet")
        write_closes(tmp_path / "e.parquet", days[:2], [1.0, 0.0])
        with pytest.raises(ValueError):
            read_closes(tmp_path / "e.parquet")

    def test_table_and_json(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        days, closes = series(320)
        path = write_closes(tmp_path / "c.parquet", days, closes)
        output = tmp_path / "out.json"
        holidays = tmp_path / "holidays.txt"
        holidays.write_text("2024-05-06\n2024-04-10\n")
        assert main([
            "--closes", str(path), "--end", "2025-05-22", "--every", "2", "--output", str(output),
            "--holidays", str(holidays), "--samples", "50",
        ]) == 0
        table = capsys.readouterr().out.splitlines()
        assert table[0].startswith("model\th\tn")
        assert len(table) == 1 + 3 * 3 + 1
        assert table[-1] == "comparisons=0 after_training_comparisons=0"
        document = json.loads(output.read_text())
        assert document["end"] == "2025-05-22" and document["every"] == 2
        assert [item["model"] for item in document["models"]] == ["zero", "recent_mean_5", "history_mean"]
        assert document["models"][0]["horizons"][0]["passes"] is False
        # 입력: 파일의 이름과 해시, 쓴 휴장일 목록, 뽑는 수.
        inputs = document["inputs"]
        assert inputs["closes"] == {"name": "c.parquet", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        assert inputs["holidays_file"]["sha256"] == hashlib.sha256(holidays.read_bytes()).hexdigest()
        assert inputs["holidays"] == ["2024-04-10", "2024-05-06"]
        assert inputs["bars"] is None and inputs["samples"] == 50

    def test_refuses(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        days, closes = series(320)
        path = write_closes(tmp_path / "c.parquet", days, closes)
        assert main(["--closes", str(path), "--end", "2025-05-23"]) == 2
        assert "holdout" in capsys.readouterr().err
        assert main(["--closes", str(path), "--end", "2025-05-01", "--models", "nonsense"]) == 2
        assert "unknown model" in capsys.readouterr().err
        assert main(["--closes", str(path), "--end", "2025-05-01", "--models", "chronos-2"]) == 2
        assert "--models-dir" in capsys.readouterr().err
        # Kronos는 봉이 없으면 종가로 채우지 않고 멈춘다.
        assert main(["--closes", str(path), "--end", "2025-05-01", "--models", "kronos-small", "--models-dir", str(tmp_path)]) == 2
        assert "--bars" in capsys.readouterr().err
        with pytest.raises(SystemExit):
            main(["--closes", str(path)])
