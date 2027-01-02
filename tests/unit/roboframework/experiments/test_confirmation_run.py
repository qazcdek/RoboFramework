"""확인 명령(관문 2·3), 잠근 시험의 관문 판정, 모은 날의 비용 견딤, 관문 1의 값을 보는 명령.

가짜 시세로만 돈다. 2015-06~2020은 주마다 하루, 2021년은 날마다인 거래일이다.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import json
import os
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    HoldoutEvaluator,
    HoldoutLedger,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    StoredDailyMarketData,
    train_final_model,
)
from roboframework.backtest.baselines import BASELINE_NAMES
from roboframework.backtest.holdout import read_returns
from roboframework.experiments import cli as experiments_cli
from roboframework.experiments import confirmation_run
from roboframework.experiments.acceptance import CRITERIA, SeedSharpes
from roboframework.experiments.agent_window import AgentWindowError
from roboframework.experiments.choosing import choosing_report
from roboframework.experiments.cli import main
from roboframework.experiments.confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationLedger,
    ConfirmationLimitError,
    PortfolioConfirmationAttempt,
    candidate_id,
)
from roboframework.experiments.confirmation_run import (
    CONFIRMATION_FIRST_DAY,
    CONFIRMATION_LAST_DAY,
    ConfirmationDataError,
    ConfirmationRunError,
    ConfirmationRunner,
    confirmation_candidate,
    feature_columns,
    folder_sha256,
    holdout_gate_judge,
    measured_coverage,
    pooled_cost_gate,
    require_merged,
)
from roboframework.experiments.journal import ExperimentJournal, Proposal
from roboframework.experiments.runner import ExperimentRunner
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import Experiment, load_experiment_model
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    BackfillStatus,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)
from roboframework.storage.backfill import BackfillStatusLog

KR = Market.KR
FIRST = date(2015, 6, 1)
END = date(2021, 12, 31)
NOW = datetime(2022, 1, 10, 3, tzinfo=UTC)
DELISTED_AFTER = date(2018, 6, 4)
MERGED = BackfillStatus(first_day=FIRST, survivors_only=False, delisted_count=1, delisted_sha256="a" * 64)
# 가짜 시세는 10종목이고 주마다라 잰 구간의 문턱(R77)만 낮춘다. 나머지는 기본값이다.
_LOOSE = dataclasses.replace(CRITERIA, min_confirmation_days=20, min_value_stocks=1)
_SHOWN = {
    "candidate_id",
    "outcome",
    "measured",
    "returns_saved",
    "gates",
    "failed_conditions",
    "seen_alphas",
    "unknown_alphas",
    "confirmation_count",
    "chance_any_luck_passed",
}


def _days() -> list[date]:
    weekly = [FIRST + timedelta(weeks=offset) for offset in range(400)]
    days = [day for day in weekly if day < date(2021, 1, 1)]
    return days + [date(2021, 1, 1) + timedelta(days=offset) for offset in range(365)]


def _daily_days() -> list[date]:
    """2016-01-04(첫 거래일)부터 2021년 끝까지의 평일."""
    days = [CONFIRMATION_FIRST_DAY + timedelta(days=offset) for offset in range(2200)]
    return [day for day in days if day.weekday() < 5 and day <= END]


def _remembering(data: StoredDailyMarketData) -> StoredDailyMarketData:
    """한 번 만든 날의 시세를 다시 쓴다. 표마다 같은 날의 시세를 되풀이해 읽는다."""
    data.quotes = functools.cache(data.quotes)  # type: ignore[method-assign]
    return data


def _write_store(
    folder: Path, days: list[date] | None = None, status: BackfillStatus = MERGED, *, count: int = 10
) -> None:
    generator = random.Random(7)
    days = _days() if days is None else days
    items = [Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(count)]
    # 마지막 종목은 2018-06-04 뒤로 행이 없다(폐지).
    alive = {item: days if number < count - 1 else [day for day in days if day <= DELISTED_AFTER] for number, item in enumerate(items)}
    bars: dict[Instrument, dict[date, Bar]] = {item: {} for item in items}
    for item in items:
        price = 100_000
        for day in alive[item]:
            opening = Decimal(price)
            price = max(1000, round(price * (1 + generator.gauss(0, 0.03))))
            close = Decimal(price)
            bars[item][day] = Bar(
                instrument=item,
                interval=BarInterval.DAY,
                start=datetime.combine(day, time(0), tzinfo=KR.timezone),
                open=opening,
                high=max(opening, close),
                low=min(opening, close),
                close=close,
                volume=Decimal(1000 + generator.randrange(1000)),
            )
    raw = RawDailyBarStore(folder)
    # 2020년 앞은 실제 채우기처럼 한 번에 넣는다(상장주식수가 비어 있다).
    raw.update_backfill(KR, {item: {day: bar for day, bar in bars[item].items() if day.year < 2020} for item in items})
    for day in (day for day in days if day.year >= 2020):
        present = [item for item in items if day in bars[item]]
        raw.replace_day(KR, day, [bars[item][day] for item in present], [], listed_shares=dict.fromkeys(present, 1000))
    AdjustedDailyBarStore(folder).replace(
        KR, {item: [AdjustedDay(day=day, bar=bar) for day, bar in series.items()] for item, series in bars.items()}
    )
    index = IndexCloseStore(folder)
    index.update(KR, "KOSPI", {day: Decimal(2000 + offset) for offset, day in enumerate(days)})
    index.update(KR, "CD91", {day: Decimal("1.5") for day in days})
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in items})
    BackfillStatusLog(folder).write(KR, status)


@pytest.fixture(scope="module")
def early_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """2015-06부터 2021년 끝까지의 가짜 시세 폴더. 한 종목이 2018년에 폐지된다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("early")
    _write_store(folder)
    return folder


@pytest.fixture(scope="module")
def recent(early_dir: Path) -> StoredDailyMarketData:
    """2020년부터의 시세(경계와 모델 검사에 쓴다).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return StoredDailyMarketData(early_dir, end=END)


@pytest.fixture(scope="module")
def early(early_dir: Path) -> StoredDailyMarketData:
    """2015-06부터의 시세.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return _remembering(StoredDailyMarketData(early_dir, end=END, start=FIRST, early_days=True))


@pytest.fixture(scope="module")
def models(early_dir: Path, recent: StoredDailyMarketData, tmp_path_factory: pytest.TempPathFactory) -> dict:
    """열린 구간의 끝으로 학습한 모델 폴더 셋: 후보, 다른 후보, 시도 33을 흉내 낸 것.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("models")
    found = {}
    for name, days, horizon in (("candidate", 30, 5), ("other", 31, 5), ("incumbent", 32, 5)):
        experiment = Experiment(
            training_days=days,
            validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(
                PartChoice("momentum", {"days": 9, "skip_days": 1}),
                PartChoice("trading_value", {"days": 5}),
            ),
            target=PartChoice("forward_return", {"horizon_days": horizon}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        )
        train_final_model(
            data=recent,
            as_of=NOW.date(),
            experiment=experiment,
            settings=_settings(),
            folder=folder / name,
            version="1.0.0",
        )
        found[name] = folder / name
    return found


def _settings() -> ResearchSettings:
    zero = Decimal(0)
    return ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000),
        # 20일 예측(시도 33과 섞는 시험)도 맞도록 통계량 창과 예측 기간보다 길게 둔다.
        gap_days=50,
        comparison_days=40,
        holding_count=3,
        tranche_count=1,
        calibrated_architectures=(),
    )


def _runner(data: object, directory: Path, **overrides: object) -> ConfirmationRunner:
    arguments = {
        "data": data,
        "settings": _settings(),
        "directory": directory,
        "backfill_status": MERGED,
        "clock": lambda: NOW,
        "null_scale_count": 3,
        "create_ledger": True,
        "criteria": _LOOSE,
    }
    return ConfirmationRunner(**(arguments | overrides))


@pytest.fixture(autouse=True)
def _loose_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """명령도 낮춘 문턱으로 돈다."""
    monkeypatch.setattr(
        experiments_cli, "ConfirmationRunner", functools.partial(ConfirmationRunner, criteria=_LOOSE)
    )


@pytest.fixture
def incumbent(models: dict, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """명령에 줄 시도 33의 인자. 시도 기록은 읽지 않고 이 모델을 시도 33으로 본다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    monkeypatch.setattr(experiments_cli, "read_incumbent_id", lambda _: _experiment_id(models["incumbent"]))
    return ["--incumbent", os.fspath(models["incumbent"]), "--journal-dir", "journal"]


def _experiment_id(folder: Path) -> str:
    return load_experiment_model(folder).experiment.id


def _only(directory: Path) -> dict:
    (path,) = (item for item in directory.glob("*.json") if item.name != "leaks_summary.json")
    return json.loads(path.read_text(encoding="utf-8"))


class TestConfirm:
    """ConfirmationRunner.confirm: 먼저 적고, 통과 여부만 보이고, 한 번만 센다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def test_shows_only_pass_and_fail_and_keeps_the_values_in_the_ledger(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        momentum, trading_value = feature_columns(load_experiment_model(models["candidate"]).experiment)
        runner = _runner(
            early,
            tmp_path / "confirm",
            alpha_samples={momentum: (date(2001, 1, 1), date(2017, 12, 31))},
            incumbent_id=_experiment_id(models["incumbent"]),
        )
        verdict = runner.confirm(models["candidate"], incumbent=models["incumbent"])

        document = verdict.to_document()
        assert set(document) == _SHOWN
        assert set(document["gates"]) == {"confirmation", "stress"}
        assert all(isinstance(value, bool) for value in document["gates"].values())
        # 확인 구간을 본 알파는 열 이름으로 가린다.
        assert verdict.seen_alphas == (momentum,)
        assert verdict.unknown_alphas == (trading_value,)
        assert verdict.attempt_count == 1
        assert verdict.outcome in ("passed", "failed", "held")
        record = _only(tmp_path / "confirm")
        # 재기 시작한 첫날과 잰 날 수는 보인다(성적이 아니다).
        coverage = record["gates"]["confirmation"]["coverage"]
        assert document["measured"] == {"start": coverage["start"], "day_count": coverage["day_count"]}
        assert coverage["start"] == record["gates"]["confirmation"]["start"]
        assert set(coverage["value_day_share"]) == {"candidate", "incumbent", *BASELINE_NAMES}
        assert record["early_data"]["answer_version"] == 1
        assert record["delisted_sha256"] == "a" * 64
        gates = record["gates"]
        confirmation = gates["confirmation"]
        assert set(confirmation["references"]) == set(BASELINE_NAMES)
        assert confirmation["start"] >= "2016-01-01" and confirmation["end"] <= "2019-12-31"
        # 시도 33의 실험 ID와 모델 해시를 적기 전에 남기고, 9.8의 ②·③에 쓸 값도 남긴다.
        assert record["incumbent"] == {
            "experiment_id": _experiment_id(models["incumbent"]),
            "model_sha256": folder_sha256(models["incumbent"]),
        }
        assert {"difference_t", "ic_t", "null_scale", "reference_difference_t"} <= set(gates["incumbent"])
        assert set(gates["incumbent"]["reference_difference_t"]) == set(BASELINE_NAMES)
        # 학습이 2021년에 시작해 견딤을 잰다.
        assert gates["stress"]["sharpe"] is not None
        # 늘 같은 순위의 종목 수는 폐지로만 준다.
        constant = confirmation["reference_stock_counts"]["baseline:constant_rank"]
        # 후보와 다섯이 모두 값을 가진 첫날부터 재므로 처음부터 종목을 든다.
        assert [count for _, count in constant] == [10, 9]
        assert constant[0][0] == confirmation["start"]
        assert constant[1][0] > DELISTED_AFTER.isoformat()
        # 날마다의 수익은 장부 곁의 파일에 있고, 장부의 횟수에 들지 않는다.
        saved = read_returns(runner.returns_path(verdict.candidate_id))
        assert saved is not None and len(saved["benchmark"]) == confirmation["day_count"]
        assert ConfirmationLedger(tmp_path / "confirm").count() == 1

    @pytest.mark.parametrize(
        ("wins", "complete", "passes_reference_check"),
        [(4, True, True), (3, True, False), (4, False, False)],
    )
    def test_four_strict_wins_are_required_with_all_five_references(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        wins: int, complete: bool, passes_reference_check: bool,
    ) -> None:
        unmodified_measure = confirmation_run.measure_confirmation
        unmodified_sharpes = confirmation_run.seed_sharpes
        scores: dict[int, float] = {}

        def measure(*args: object) -> dict[str, object]:
            found = unmodified_measure(*args)
            candidate = found["candidate"]
            baselines = found["baselines"]
            scores[id(candidate.seed_returns)] = 1.0
            if not complete:
                del baselines[BASELINE_NAMES[-1]]
            for name, reference in baselines.items():
                scores[id(reference.seed_returns)] = 0.0 if name in BASELINE_NAMES[:wins] else 1.0
            return found

        def seed_sharpes(returns: object, benchmark: object) -> SeedSharpes:
            score = scores.get(id(returns))
            if score is None:
                return unmodified_sharpes(returns, benchmark)
            return SeedSharpes(values=(score,), mean=score)

        monkeypatch.setattr(confirmation_run, "measure_confirmation", measure)
        monkeypatch.setattr(confirmation_run, "seed_sharpes", seed_sharpes)
        verdict = _runner(early, tmp_path).confirm(models["candidate"])

        assert ("references" not in verdict.failed_conditions) is passes_reference_check
        record = _only(tmp_path)
        assert record["criteria_version"] == 4
        assert record["gates"]["confirmation"]["reference_wins"] == wins

    def test_the_same_candidate_counts_once_even_after_a_failure(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*arguments: object) -> object:
            raise RuntimeError("secret 2017 sharpe 9.9")

        monkeypatch.setattr(confirmation_run, "measure_confirmation", broken)
        previous = dataclasses.replace(_LOOSE, version=3, min_reference_wins=5)
        with pytest.raises(ConfirmationRunError) as raised:
            _runner(early, tmp_path, criteria=previous).confirm(models["candidate"])
        assert "9.9" not in str(raised.value)
        record = _only(tmp_path)
        assert record["passed"] is None and "RuntimeError" in record["error"]
        monkeypatch.undo()
        with pytest.raises(ConfirmationAlreadyUsedError):
            _runner(early, tmp_path).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 1
        assert not list((tmp_path / "returns").iterdir())

    def test_a_process_that_dies_while_preparing_is_not_counted(
        self, recent: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        with pytest.raises(ValueError, match="exit code 9"):
            _runner(recent, tmp_path, load_data=functools.partial(os._exit, 9)).confirm(models["candidate"])
        assert not list(tmp_path.glob("*.json"))
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_limits_refuse_before_running(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = []

        def broken(*arguments: object) -> object:
            calls.append(arguments)
            raise RuntimeError("stop")

        monkeypatch.setattr(confirmation_run, "measure_confirmation", broken)
        criteria = dataclasses.replace(_LOOSE, confirmations_per_quarter=1)
        with pytest.raises(ConfirmationRunError):
            _runner(early, tmp_path, criteria=criteria).confirm(models["candidate"])
        with pytest.raises(ConfirmationLimitError):
            _runner(early, tmp_path, criteria=criteria).confirm(models["other"])
        assert len(calls) == 1
        assert ConfirmationLedger(tmp_path).count() == 1

    @pytest.mark.parametrize(
        "status",
        [
            None,
            BackfillStatus(first_day=FIRST, survivors_only=True),
            BackfillStatus(first_day=FIRST, survivors_only=False, delisted_count=1, delisted_partial=True,
                           delisted_sha256="a" * 64),
            BackfillStatus(first_day=FIRST, survivors_only=False, delisted_count=1),
            BackfillStatus(first_day=date(2016, 3, 2), survivors_only=False, delisted_count=1, delisted_sha256="a" * 64),
        ],
    )  # fmt: skip
    def test_refuses_data_before_the_delisted_stocks_are_merged(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, status: object
    ) -> None:
        with pytest.raises(ConfirmationDataError):
            require_merged(status, date(2016, 1, 1))
        with pytest.raises(ConfirmationDataError):
            _runner(early, tmp_path, backfill_status=status).confirm(models["candidate"])
        assert not list(tmp_path.glob("*.json"))

    def test_a_new_process_gives_the_same_values_and_the_command_prints_only_the_verdict(
        self,
        early: StoredDailyMarketData,
        early_dir: Path,
        models: dict,
        incumbent: list[str],
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
    ) -> None:
        _runner(early, tmp_path / "here", incumbent_id=_experiment_id(models["incumbent"])).confirm(
            models["candidate"], incumbent=models["incumbent"]
        )
        settings = tmp_path / "settings.json"
        settings.write_text(_settings().to_json(), encoding="utf-8")
        code = main(
            [
                "confirm", os.fspath(models["candidate"]), "--settings", os.fspath(settings),
                "--data-dir", os.fspath(early_dir), "--confirmation-dir", os.fspath(tmp_path / "there"),
                "--new-ledger", *incumbent,
            ]
        )  # fmt: skip
        printed = json.loads(capsys.readouterr().out)
        assert code in (0, 1)
        assert set(printed) == _SHOWN
        here, there = _only(tmp_path / "here"), _only(tmp_path / "there")
        # 새 프로세스의 가짜 알파 배율도 같은 씨앗이라 같다. 시각만 다르다.
        assert here["gates"]["confirmation"]["sharpe"] == there["gates"]["confirmation"]["sharpe"]
        assert here["gates"]["confirmation"]["references"] == there["gates"]["confirmation"]["references"]
        assert here["candidate_id"] == there["candidate_id"]

    def test_the_portfolio_ledger_refreshes_the_mark_and_is_noted(
        self, early: StoredDailyMarketData, early_dir: Path, models: dict, incumbent: list[str], tmp_path: Path,
        capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        layer2 = ConfirmationLedger(tmp_path / "layer2", record=PortfolioConfirmationAttempt)
        attempt = PortfolioConfirmationAttempt(
            candidate_id="c" * 64, settings_id="s", criteria_version=2, model_sha256="b" * 64, early_data={},
            delisted_sha256=None, started_at=NOW, portfolio={"kind": "confirmation"},
        )  # fmt: skip
        layer2.begin(attempt)
        layer2.finish(dataclasses.replace(attempt, passed=False, gates={}))
        settings = tmp_path / "settings.json"
        settings.write_text(_settings().to_json(), encoding="utf-8")
        arguments = [
            "confirm", os.fspath(models["candidate"]), "--settings", os.fspath(settings), "--data-dir",
            os.fspath(early_dir), "--confirmation-dir", os.fspath(tmp_path / "layer1"), "--new-ledger", *incumbent,
            "--portfolio-confirmation-dir", os.fspath(tmp_path / "layer2"),
        ]  # fmt: skip
        # 홀드아웃의 폴더 없이는 표시를 정할 수 없어 시작하지 않는다.
        assert main(arguments) == 2 and "given together" in capsys.readouterr().err
        arguments += ["--holdout-dir", os.fspath(tmp_path / "holdout")]
        mark = tmp_path / "layer1" / "trade_gate.json"

        # 모델 에이전트의 계산 창에는 시작하지 않고 세지 않는다.
        def busy(*_: object) -> None:
            raise AgentWindowError("busy")

        with monkeypatch.context() as patch:
            patch.setattr(experiments_cli, "require_outside_window", busy)
            assert main(arguments) == 2 and "busy" in capsys.readouterr().err
        assert not (tmp_path / "layer1").exists()
        assert main(arguments) in (0, 1)
        printed = json.loads(capsys.readouterr().out)
        assert set(printed) == _SHOWN | {"trade_gate"} and printed["trade_gate"] is False
        (record,) = ConfirmationLedger(tmp_path / "layer1").attempts()
        assert record.finished_portfolio_confirmations == 1
        # 두 층의 확인이 새어 나간 횟수에 한 번씩 든다.
        leaks = tmp_path / "layer1" / "leaks.jsonl"
        assert leaks.read_text().count("confirmation:") == 2
        leaks.unlink()
        # 이미 확인한 후보로 다시 불러도 낡은 표시를 지운다.
        mark.write_text("{}", encoding="utf-8")

        def closed(*_: object) -> None:
            raise AssertionError("the window is not asked when nothing is measured")

        monkeypatch.setattr(experiments_cli, "require_outside_window", closed)
        assert main(arguments) == 2
        assert leaks.read_text().count("confirmation:") == 2
        assert not mark.exists()

    def test_the_command_refuses_unmerged_data_without_counting(
        self, early_dir: Path, models: dict, incumbent: list[str], tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        settings = tmp_path / "settings.json"
        settings.write_text(_settings().to_json(), encoding="utf-8")
        code = main(
            [
                "confirm", os.fspath(models["candidate"]), "--settings", os.fspath(settings),
                "--data-dir", os.fspath(empty), "--confirmation-dir", os.fspath(tmp_path / "ledger"), *incumbent,
            ]
        )  # fmt: skip
        assert code == 2
        assert "backfill" in capsys.readouterr().err
        assert not (tmp_path / "ledger").exists()


class TestRefusedBeforeRecording:
    """성적과 관계없이 미리 알 수 있는 실패는 장부에 적기 전에 거절하고 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def test_the_first_trading_day_of_2016_is_enough(self) -> None:
        status = BackfillStatus(
            first_day=CONFIRMATION_FIRST_DAY, survivors_only=False, delisted_count=1, delisted_sha256="a" * 64
        )
        assert require_merged(status, CONFIRMATION_FIRST_DAY) is status
        later = dataclasses.replace(status, first_day=CONFIRMATION_FIRST_DAY + timedelta(days=1))
        with pytest.raises(ConfirmationDataError):
            require_merged(later, CONFIRMATION_FIRST_DAY)

    def test_data_without_the_first_trading_day(self, early_dir: Path, models: dict, tmp_path: Path) -> None:
        late = StoredDailyMarketData(early_dir, end=END, start=date(2016, 1, 11), early_days=True)
        with pytest.raises(ConfirmationDataError, match="first trading day"):
            _runner(late, tmp_path).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_a_model_that_learned_the_confirmation_period(
        self, early: StoredDailyMarketData, daily_dir: Path, models: dict, tmp_path: Path
    ) -> None:
        folder = tmp_path / "learned"
        train_final_model(
            data=StoredDailyMarketData(daily_dir, end=END, start=CONFIRMATION_FIRST_DAY, early_days=True),
            as_of=date(2018, 6, 4),
            experiment=load_experiment_model(models["candidate"]).experiment,
            settings=_settings(),
            folder=folder,
            version="1.0.0",
        )
        with pytest.raises(ValueError, match="inside the confirmation period"):
            _runner(early, tmp_path / "ledger").confirm(folder)
        assert not (tmp_path / "ledger").exists()

    def test_an_incumbent_that_is_not_attempt_33(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        with pytest.raises(ValueError, match="attempt 33"):
            _runner(early, tmp_path).confirm(models["candidate"], incumbent=models["incumbent"])
        with pytest.raises(ValueError, match="not attempt 33"):
            _runner(early, tmp_path, incumbent_id=_experiment_id(models["other"])).confirm(
                models["candidate"], incumbent=models["incumbent"]
            )
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_a_missing_folder_is_made_only_when_asked(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            _runner(early, tmp_path / "typo", create_ledger=False).confirm(models["candidate"])
        assert not (tmp_path / "typo").exists()
        # 기록이 없는 빈 폴더도 새 장부라고 밝혀야 쓴다.
        (tmp_path / "empty").mkdir()
        with pytest.raises(ValueError, match="has no confirmation record"):
            _runner(early, tmp_path / "empty", create_ledger=False).confirm(models["candidate"])
        assert not list((tmp_path / "empty").iterdir())

    def test_a_left_temporary_file_says_how_to_clear_it(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        (tmp_path / f".{'b' * 64}.json.tmp").write_text("{", encoding="utf-8")
        with pytest.raises(ValueError, match="interrupted.*delete it"):
            _runner(early, tmp_path).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_an_already_confirmed_candidate_is_answered_from_the_ledger_first(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        verdict = _runner(early, tmp_path).confirm(models["candidate"])
        # 수익 파일이 남아 있고 채우기 표시가 틀려도, 장부를 먼저 보아 이미 확인했다고 답한다.
        assert _runner(early, tmp_path).returns_path(verdict.candidate_id).exists()
        with pytest.raises(ConfirmationAlreadyUsedError, match=f"already confirmed at .*: {verdict.outcome.replace('held', 'failed')}"):
            _runner(early, tmp_path, backfill_status=None, create_ledger=False).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 1

    def test_the_command_answers_an_already_confirmed_candidate_before_settings_and_data(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        ledger = tmp_path / "ledger"
        _runner(early, ledger).confirm(models["candidate"])
        code = main(
            [
                "confirm", os.fspath(models["candidate"]), "--settings", os.fspath(tmp_path / "missing.json"),
                "--data-dir", os.fspath(tmp_path / "no-data"), "--confirmation-dir", os.fspath(ledger),
                "--incumbent", os.fspath(tmp_path / "no-model"), "--journal-dir", os.fspath(tmp_path / "no-journal"),
            ]
        )  # fmt: skip
        assert code == 2 and "already confirmed at" in capsys.readouterr().err

    def test_a_returns_folder_that_cannot_be_written(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        returns = tmp_path / "returns"
        returns.mkdir()
        returns.chmod(0o555)
        try:
            with pytest.raises(ValueError, match="cannot be written"):
                _runner(early, tmp_path).confirm(models["candidate"])
        finally:
            returns.chmod(0o755)
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_a_returns_file_lost_after_recording_is_shown(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def full(*arguments: object) -> None:
            raise OSError("no space left")

        monkeypatch.setattr(confirmation_run, "write_returns", full)
        verdict = _runner(early, tmp_path).confirm(models["candidate"])
        assert verdict.returns_saved is False and verdict.to_document()["returns_saved"] is False
        record = _only(tmp_path)
        assert record["gates"]["returns_saved"] is False and record["error"] is None

    def test_a_value_that_cannot_be_written_is_a_failure_not_a_crash(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = ConfirmationRunner._judge

        def infinite(self: ConfirmationRunner, *arguments: object) -> dict:
            found = original(self, *arguments)
            found["confirmation"]["sharpe"] = float("inf")
            return found

        monkeypatch.setattr(ConfirmationRunner, "_judge", infinite)
        with pytest.raises(ConfirmationRunError):
            _runner(early, tmp_path).confirm(models["candidate"])
        assert "finite" in _only(tmp_path)["error"]

    def test_data_that_stops_before_the_last_trading_day_of_2019(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        class Gap(PastMarketData):
            """2019-12-30이 빠진 시세."""

            def trading_days(self) -> tuple[date, ...]:
                return tuple(day for day in super().trading_days() if day != CONFIRMATION_LAST_DAY)

        with pytest.raises(ConfirmationDataError, match="before the last trading day 2019-12-30"):
            _runner(Gap(early, END), tmp_path).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_a_short_measured_period_is_refused(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        long = dataclasses.replace(_LOOSE, min_confirmation_days=10000)
        with pytest.raises(ConfirmationDataError, match="fewer than 10000"):
            _runner(early, tmp_path, criteria=long).confirm(models["candidate"])
        # 기본 문턱(100종목)이면 10종목인 가짜 시세는 첫날도 없다.
        with pytest.raises(ConfirmationDataError, match="100 stocks"):
            _runner(early, tmp_path, criteria=CRITERIA).confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_unknown_files_and_a_left_returns_file(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path
    ) -> None:
        (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="unknown file"):
            _runner(early, tmp_path).confirm(models["candidate"])
        (tmp_path / "notes.txt").unlink()
        runner = _runner(early, tmp_path)
        left = runner.returns_path(_experiment_id(models["candidate"]))
        left.parent.mkdir()
        left.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="returns file"):
            runner.confirm(models["candidate"])
        assert ConfirmationLedger(tmp_path).count() == 0

    def test_the_answers_stop_at_the_last_day_of_2019(
        self, early: StoredDailyMarketData, models: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ends = []
        original = confirmation_run.future_returns

        def recording(*arguments: object, **options: object) -> object:
            ends.append((options["start"], options["answer_end"]))
            return original(*arguments, **options)

        monkeypatch.setattr(confirmation_run, "future_returns", recording)
        _runner(early, tmp_path, incumbent_id=_experiment_id(models["incumbent"])).confirm(
            models["candidate"], incumbent=models["incumbent"]
        )
        inside = [end for start, end in ends if start <= date(2019, 12, 31)]
        # 후보와 시도 33의 정답은 2019년 마지막 거래일 안에서 끊는다.
        assert len(inside) == 2
        last = max(day for day in early.trading_days() if day <= date(2019, 12, 31))
        assert inside == [last, last]


@pytest.fixture(scope="module")
def daily_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """2016-01-04(실제 채우기의 첫날)에 시작하는 가짜 시세. 그 앞의 자료는 없다. 창이 차는 2016년과 모델이 배우는
    2021년만 날마다이고, 그 사이는 월요일과 2019년의 마지막 날만 열어 돌릴 날을 줄인다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("daily")
    status = BackfillStatus(
        first_day=CONFIRMATION_FIRST_DAY, survivors_only=False, delisted_count=1, delisted_sha256="a" * 64
    )
    days = [day for day in _daily_days() if day.year in (2016, 2021) or day.weekday() == 0 or day == date(2019, 12, 31)]
    _write_store(folder, days, status)
    return folder


@pytest.fixture(scope="module")
def daily_horizons(daily_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict:
    """날마다의 시세로 학습한 5일과 20일의 후보와 시도 33.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("daily-horizons")
    found = {}
    for name, days, horizon in (("candidate5", 30, 5), ("incumbent5", 32, 5), ("candidate20", 33, 20), ("incumbent20", 34, 20)):
        experiment = Experiment(
            training_days=days,
            validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
            target=PartChoice("forward_return", {"horizon_days": horizon}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        )
        train_final_model(
            data=StoredDailyMarketData(daily_dir, end=END),
            as_of=NOW.date(),
            experiment=experiment,
            settings=_settings(),
            folder=folder / name,
            version="1.0.0",
        )
        found[name] = folder / name
    return found


@pytest.fixture(scope="module")
def alone_starts(daily_dir: Path, daily_horizons: dict, tmp_path_factory: pytest.TempPathFactory) -> dict[str, date]:
    """후보만 확인했을 때의 재는 첫날(5일과 20일).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    data = _remembering(StoredDailyMarketData(daily_dir, end=END, start=CONFIRMATION_FIRST_DAY, early_days=True))
    folder = tmp_path_factory.mktemp("alone")
    names = ("candidate5", "candidate20")
    return {name: _runner(data, folder / name).confirm(daily_horizons[name]).start for name in names}


@pytest.mark.parametrize(
    ("candidate", "incumbent"),
    [
        ("candidate20", "incumbent5"),
        ("candidate5", "incumbent20"),
        ("candidate5", "incumbent5"),
        ("candidate20", "incumbent20"),
    ],
)
def test_an_incumbent_with_another_horizon_is_prepared_before_recording(
    daily_dir: Path, daily_horizons: dict, alone_starts: dict, tmp_path: Path, candidate: str, incumbent: str
) -> None:
    """예측 기간이 5일과 20일인 후보와 시도 33을 네 짝으로 함께 잰다. 시도 33의 고르는 날도 준비에서 본다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    data = _remembering(StoredDailyMarketData(daily_dir, end=END, start=CONFIRMATION_FIRST_DAY, early_days=True))
    verdict = _runner(data, tmp_path / "both", incumbent_id=_experiment_id(daily_horizons[incumbent])).confirm(
        daily_horizons[candidate], incumbent=daily_horizons[incumbent]
    )
    record = _only(tmp_path / "both")
    assert record["error"] is None and record["passed"] is not None
    assert record["gates"]["incumbent"]["sharpe"] is not None
    # 시도 33의 고르는 날까지 값이 있어야 하므로 첫날은 후보만 잴 때보다 이르지 않다.
    assert verdict.start >= alone_starts[candidate]
    assert record["gates"]["confirmation"]["start"] == verdict.start.isoformat()
    assert set(record["gates"]["confirmation"]["coverage"]["value_day_share"]) >= {"candidate", "incumbent"}


def test_the_command_runs_on_daily_data_from_the_first_trading_day(
    daily_dir: Path, daily_horizons: dict, incumbent: list[str], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """실제 채우기처럼 2016-01-04에 시작하는 시세로 명령을 끝까지 돌리고, 창이 찬 첫날부터 잰다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    settings = tmp_path / "settings.json"
    settings.write_text(_settings().to_json(), encoding="utf-8")
    code = main(
        [
            "confirm", os.fspath(daily_horizons["candidate5"]), "--settings", os.fspath(settings),
            "--data-dir", os.fspath(daily_dir), "--confirmation-dir", os.fspath(tmp_path / "ledger"), "--new-ledger",
            # 이 시세의 열린 구간으로 배운 같은 설정의 시도 33이다.
            *incumbent, "--incumbent", os.fspath(daily_horizons["incumbent5"]),
        ]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code in (0, 1), captured.err
    assert set(json.loads(captured.out)) == _SHOWN
    record = _only(tmp_path / "ledger")
    assert record["error"] is None and record["passed"] is not None
    confirmation = record["gates"]["confirmation"]
    assert CONFIRMATION_FIRST_DAY.isoformat() < confirmation["start"] < "2017-01-01"
    assert confirmation["end"] == "2019-12-31"
    for counts in confirmation["reference_stock_counts"].values():
        assert counts[0] == [confirmation["start"], 10]


def test_the_default_thresholds_run_to_the_end(tmp_path: Path) -> None:
    """문턱을 낮추지 않고(650일, 100종목, 95%) 103종목의 날마다의 시세로 확인을 끝까지 돌린다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    # 650일을 갓 넘기도록 2017년 3월부터 2019년까지만 날마다이고 나머지는 드문드문하다. 시험이 도는 시간을 줄인다.
    days = [
        day for day in _daily_days()
        if date(2017, 3, 20) <= day <= date(2019, 12, 31) or day.weekday() == 0 or (day.year == 2021 and day.weekday() in (2, 4))
    ]  # fmt: skip
    _write_store(tmp_path / "data", days, count=103)
    experiment = Experiment(
        training_days=30,
        validation_days=30,
        universe=PartChoice("top_trading_value", {"days": 5, "size": 200}),
        features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
        target=PartChoice("forward_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
    )
    train_final_model(
        data=StoredDailyMarketData(tmp_path / "data", end=END), as_of=NOW.date(), experiment=experiment,
        settings=_settings(), folder=tmp_path / "model", version="1.0.0",
    )  # fmt: skip
    data = StoredDailyMarketData(tmp_path / "data", end=END, start=CONFIRMATION_FIRST_DAY, early_days=True)
    verdict = _runner(_remembering(data), tmp_path / "ledger", criteria=CRITERIA).confirm(tmp_path / "model")
    coverage = _only(tmp_path / "ledger")["gates"]["confirmation"]["coverage"]
    assert coverage["joint_value_day_count"] >= 650 and coverage["joint_value_day_share"] >= 0.95
    assert verdict.day_count >= 650 and verdict.returns_saved
    assert all(coverage["years"][str(year)] for year in (2017, 2018, 2019))


def test_answer_version_makes_a_new_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    """정답의 판을 올리면 같은 실험도 다른 후보 ID가 된다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    experiment_id = "b" * 64
    assert confirmation_candidate([experiment_id]) == candidate_id([experiment_id])
    monkeypatch.setattr(confirmation_run, "ANSWER_VERSION", 2)
    changed = confirmation_candidate([experiment_id])
    assert changed != experiment_id and len(changed) == 64


def _returns_file(path: Path, start: date, count: int, value: float, cost: float) -> None:
    days = [start + timedelta(days=offset) for offset in range(count)]
    generator = random.Random(count)
    market = {day.isoformat(): generator.gauss(0, 0.01) for day in days}
    seed = {day: market[day] + value + generator.gauss(0, 0.001) for day in market}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1, "start": days[0].isoformat(), "end": days[-1].isoformat(),
                "seed_returns": [seed], "benchmark": market, "annual_costs": [cost],
            }
        ),
        encoding="utf-8",
    )  # fmt: skip


class TestPooledCostGate:
    """pooled_cost_gate: 확인과 잠근 시험의 날을 모아 관문 5를 잰다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def test_pools_both_files(self, tmp_path: Path) -> None:
        _returns_file(tmp_path / "a.json", date(2016, 1, 1), 300, 0.001, 0.2)
        _returns_file(tmp_path / "b.json", date(2024, 1, 1), 100, 0.001, 0.2)
        found = pooled_cost_gate(tmp_path / "a.json", tmp_path / "b.json")
        assert found["day_count"] == 400
        assert found["annual_cost"] == pytest.approx(0.2)
        # 비용 1.5배를 견디려면 α가 한 해 비용의 0.5배를 넘어야 한다.
        assert found["passed"] is (found["alpha"] - 0.5 * 0.2 >= 0)

    def test_expensive_trading_fails(self, tmp_path: Path) -> None:
        _returns_file(tmp_path / "a.json", date(2016, 1, 1), 300, 0.0002, 0.5)
        _returns_file(tmp_path / "b.json", date(2024, 1, 1), 100, 0.0002, 0.5)
        assert pooled_cost_gate(tmp_path / "a.json", tmp_path / "b.json")["passed"] is False

    def test_a_missing_file_cannot_be_measured(self, tmp_path: Path) -> None:
        _returns_file(tmp_path / "a.json", date(2016, 1, 1), 300, 0.01, 0.0)
        found = pooled_cost_gate(tmp_path / "a.json", tmp_path / "missing.json")
        assert found["passed"] is False
        assert "missing" in found["failures"][0]

    def test_overlapping_days_are_refused(self, tmp_path: Path) -> None:
        _returns_file(tmp_path / "a.json", date(2016, 1, 1), 300, 0.01, 0.0)
        _returns_file(tmp_path / "b.json", date(2016, 6, 1), 100, 0.01, 0.0)
        with pytest.raises(ValueError, match="share days"):
            pooled_cost_gate(tmp_path / "a.json", tmp_path / "b.json")


HOLDOUT_NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
HOLDOUT_END = date(2025, 1, 10)


class TestHoldoutGates:
    """잠근 시험을 관문의 값으로 판정하고 날마다의 수익을 남긴다(Backtest.md 7.4).

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    @pytest.fixture
    def folder(self, data_dir: Path, settings: ResearchSettings, experiment: Callable, tmp_path: Path) -> Path:
        saved = tmp_path / "model"
        train_final_model(
            data=StoredDailyMarketData(data_dir, end=HOLDOUT_END),
            as_of=HOLDOUT_END,
            experiment=experiment(),
            settings=settings,
            folder=saved,
            version="1.0.0",
        )
        return saved

    def _make(self, data_dir: Path, settings: ResearchSettings, directory: Path, **overrides: object) -> HoldoutEvaluator:
        arguments = {
            "data": StoredDailyMarketData(data_dir, end=HOLDOUT_END),
            "settings": settings,
            "directory": directory,
            "judge": lambda metrics: True,
            "report": lambda attempt, result: None,
            "clock": lambda: HOLDOUT_NOW,
        }
        return HoldoutEvaluator(**(arguments | overrides))

    def test_judges_by_the_gate_and_keeps_the_returns_beside_the_ledger(
        self, data_dir: Path, settings: ResearchSettings, folder: Path, tmp_path: Path
    ) -> None:
        judge = holdout_gate_judge(5)
        verdict = self._make(data_dir, settings, tmp_path / "ledger", judge_measure=judge).evaluate(folder)

        ledger = HoldoutLedger(tmp_path / "ledger", limit=3)
        (attempt,) = ledger.attempts()
        assert ledger.count() == 1
        assert attempt.passed is verdict.passed
        assert attempt.measures["passed"] is verdict.passed
        assert {"sharpe", "seed_sharpes", "ic_t", "null_scale", "m", "criteria_version"} <= set(attempt.measures)
        saved = read_returns(ledger.returns_path(attempt))
        assert saved is not None
        assert max(saved["benchmark"]) <= attempt.split.holdout_end

    def test_old_records_read_as_they_are(
        self, data_dir: Path, settings: ResearchSettings, folder: Path, tmp_path: Path
    ) -> None:
        self._make(data_dir, settings, tmp_path / "ledger").evaluate(folder)
        ledger = HoldoutLedger(tmp_path / "ledger", limit=3)
        (path,) = (tmp_path / "ledger").glob("*/*.json")
        assert "measures" not in json.loads(path.read_text(encoding="utf-8"))
        (attempt,) = ledger.attempts()
        assert attempt.measures is None
        assert not (path.parent / "returns").exists()

    def test_death_between_the_file_and_the_ledger_counts_once(
        self,
        data_dir: Path,
        settings: ResearchSettings,
        folder: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def die(self: object, attempt: object) -> None:
            raise SystemExit("killed")

        evaluator = self._make(data_dir, settings, tmp_path / "ledger", judge_measure=holdout_gate_judge(5))
        monkeypatch.setattr(HoldoutLedger, "finish", die)
        with pytest.raises(SystemExit):
            evaluator.evaluate(folder)
        monkeypatch.undo()
        ledger = HoldoutLedger(tmp_path / "ledger", limit=3)
        (attempt,) = ledger.attempts()
        assert not attempt.is_finished
        assert read_returns(ledger.returns_path(attempt)) is not None
        assert ledger.count() == 1


class TestChoosingValues:
    """choosing_report: 저장한 예측으로 관문 1을 다시 셈하고 시도로 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    """

    def test_recomputes_the_first_gate_and_the_correlations(
        self, data_dir: Path, settings: ResearchSettings, experiment: Callable, tmp_path: Path,
        capsys: pytest.CaptureFixture, in_process: None,
    ) -> None:  # fmt: skip
        journal = ExperimentJournal(tmp_path / "journal")
        load = functools.partial(StoredDailyMarketData, data_dir, end=HOLDOUT_END)
        runner = ExperimentRunner(journal=journal, settings=settings, load_data=load, clock=lambda: HOLDOUT_NOW)
        for days in (30, 31):
            attempt = runner.run(Proposal(experiment=experiment(training_days=days), reason="기준", proposed_by="user"))
            assert attempt.result is not None, attempt.error
        five_day = runner.combine([1, 2], reason="합침", proposed_by="user")
        assert five_day.result is not None, five_day.error
        data = load()
        open_end = date.fromisoformat(journal.read(1).result["whole"]["end"])
        report = choosing_report(journal, [1, 2, 3], data, settings, open_end=open_end, reference=9, null_scale_count=3)

        assert [item["number"] for item in report["attempts"]] == [1, 2, 3], report["errors"]
        for item in report["attempts"]:
            assert item["sharpe"] == pytest.approx(item["recorded_sharpe"])
            assert item["validation_days"] > 0
            # 검증이 504일보다 짧아 지나지 못한다.
            assert item["passed"] is False
        assert report["errors"] == [{"number": 9, "error": report["errors"][0]["error"]}]
        assert {tuple(item["numbers"]) for item in report["correlations"]} == {(1, 2), (1, 3), (2, 3)}
        assert journal.count() == 3

        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        code = main(
            [
                "choosing-values", "1", "2", "--journal-dir", os.fspath(tmp_path / "journal"),
                "--settings", os.fspath(settings_file), "--data-dir", os.fspath(data_dir), "--reference", "2",
            ]
        )  # fmt: skip
        assert code == 0
        printed = json.loads(capsys.readouterr().out)
        assert printed["reference"] == 2
        assert [item["number"] for item in printed["attempts"]] == [1, 2]
        assert journal.count() == 3


class TestMeasuredCoverage:
    """확인으로 인정할 잰 구간(9.3의 ⑥, R77).

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    _ITEMS = tuple(Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(5))
    _INSIDE = tuple(day for day in _daily_days() if day <= date(2019, 12, 31))
    _CRITERIA = dataclasses.replace(CRITERIA, min_value_stocks=3)

    def _table(self, empty: set[date] = frozenset()) -> PredictionTable:
        return PredictionTable(
            prediction_name="return_5d",
            days={day: {} if day in empty else dict.fromkeys(self._ITEMS, 0.0) for day in self._INSIDE},
        )

    def test_2016_may_be_empty_and_is_written_as_missing(self) -> None:
        start = date(2017, 1, 2)
        found = measured_coverage(self._INSIDE, start, {"candidate": self._table()}, self._CRITERIA)
        assert found["start"] == "2017-01-02" and found["end"] == "2019-12-31"
        assert found["day_count"] == len([day for day in self._INSIDE if day >= start]) >= 650
        assert found["missing_years"] == [2016] and found["years"]["2016"] == 0
        assert found["value_day_share"] == {"candidate": 1.0}

    def test_fewer_than_650_days_are_refused(self) -> None:
        start = self._INSIDE[-649]
        with pytest.raises(ConfirmationDataError, match="649 trading days"):
            measured_coverage(self._INSIDE, start, {"candidate": self._table()}, self._CRITERIA)

    def test_each_table_needs_values_on_95_percent_of_the_days(self) -> None:
        start = date(2016, 6, 1)
        measured = [day for day in self._INSIDE if day >= start]
        few = set(measured[: int(len(measured) * 0.06)])
        tables = {"candidate": self._table(), "incumbent": self._table(few)}
        with pytest.raises(ConfirmationDataError, match="every table has 3 stocks together on 94"):
            measured_coverage(self._INSIDE, start, tables, self._CRITERIA)
        tables["incumbent"] = self._table(set(measured[: int(len(measured) * 0.04)]))
        assert measured_coverage(self._INSIDE, start, tables, self._CRITERIA)["value_day_share"]["incumbent"] >= 0.95

    def test_the_days_are_counted_where_every_table_has_values(self) -> None:
        # 표 일곱이 저마다 다른 4.9%를 비우면 하나씩은 95%를 넘지만 함께 있는 날은 약 66%뿐이다.
        start = date(2016, 6, 1)
        measured = [day for day in self._INSIDE if day >= start]
        size = int(len(measured) * 0.049)
        tables = {
            f"table{number}": self._table(set(measured[number * size : (number + 1) * size])) for number in range(7)
        }
        with pytest.raises(ConfirmationDataError, match=r"together on 66\.\d% of the days"):
            measured_coverage(self._INSIDE, start, tables, self._CRITERIA)
        # 날 수의 문턱도 함께 있는 날로 센다.
        many = dataclasses.replace(self._CRITERIA, value_day_share=0.5, min_confirmation_days=len(measured) - 7 * size + 1)
        with pytest.raises(ConfirmationDataError, match="with values in every table are fewer"):
            measured_coverage(self._INSIDE, start, tables, many)
        enough = dataclasses.replace(many, min_confirmation_days=len(measured) - 7 * size)
        found = measured_coverage(self._INSIDE, start, tables, enough)
        assert found["joint_value_day_count"] == sum(found["years"].values()) == len(measured) - 7 * size

    def test_a_year_without_values_is_refused(self) -> None:
        empty = {day for day in self._INSIDE if day.year == 2018}
        loose = dataclasses.replace(self._CRITERIA, value_day_share=0.5)
        with pytest.raises(ConfirmationDataError, match=r"no measured day in \[2018\]"):
            measured_coverage(self._INSIDE, date(2016, 6, 1), {"candidate": self._table(empty)}, loose)
