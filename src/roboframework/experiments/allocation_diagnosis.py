"""GRPO 운용 시도의 정책을 얼려 두고 기준값 후보를 견주는 진단을 여러 프로세스로 나눠 돌리고 이어 간다.

@doc: knowledge/semantic/design/Experiments.md#55-운용-시도
"""

import hashlib
import json
import multiprocessing
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    DEFAULT_HORIZONS,
    DEFAULT_PREMIUM_PER_DAY,
    EPISODE_VERSION,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    diagnose_episode,
    plan_episodes,
    run_benchmark,
    summarize_diagnosis,
)
from roboframework.market import require_aware

from .allocation import AllocationSetting
from .journal import ExperimentJournal
from .live_allocation import PolicyUnusable, load_policy
from .runner import LoadData, _load_source, make_allocation_specs
from .targets import TargetsRefused, choose_policy

RUN_FILE = "run.json"
SUMMARY_FILE = "summary.json"
EPISODES_FOLDER = "episodes"


@dataclass(frozen=True, slots=True, kw_only=True)
class DiagnosisRequest:
    """진단 요청: 운용 시도 번호, 에피소드 수, 보상 기간들, 할인, B3의 μ̂, 시작 금액의 범위, 에피소드 길이, 씨앗,
    결정 주기(없으면 운용 설정의 rebalance_days).

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """

    trial: int
    episodes: int = 8
    horizons: tuple[int, ...] = DEFAULT_HORIZONS
    discount: float = 1.0
    premium_per_day: float = DEFAULT_PREMIUM_PER_DAY
    cash_low: Decimal | None = None
    cash_high: Decimal | None = None
    episode_days: int = 120
    seed: int = 0
    rebalance_days: int | None = None

    def __post_init__(self) -> None:
        for name in ("trial", "episodes", "episode_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        horizons = tuple(self.horizons)
        if not horizons or any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in horizons):
            raise ValueError(f"horizons must be positive integers, got {self.horizons!r}")
        object.__setattr__(self, "horizons", tuple(sorted(set(horizons))))
        if isinstance(self.discount, bool) or not isinstance(self.discount, int | float) or not 0 < self.discount <= 1:
            raise ValueError(f"discount must be in (0, 1], got {self.discount!r}")
        object.__setattr__(self, "discount", float(self.discount))
        object.__setattr__(self, "premium_per_day", float(self.premium_per_day))
        if (self.cash_low is None) != (self.cash_high is None):
            raise ValueError("cash_low and cash_high must be given together")
        if self.cash_low is not None and not (
            isinstance(self.cash_low, Decimal) and isinstance(self.cash_high, Decimal) and 0 < self.cash_low <= self.cash_high
        ):
            raise ValueError(f"cash range must be Decimals with 0 < low <= high, got {self.cash_low}, {self.cash_high}")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError(f"seed must be an integer, got {self.seed!r}")
        days = self.rebalance_days
        if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1):
            raise ValueError(f"rebalance_days must be a positive integer, got {days!r}")

    @property
    def cash_range(self) -> tuple[Decimal, Decimal] | None:
        """시작 금액의 범위. 없으면 연구 설정의 시작 금액을 쓴다."""
        return None if self.cash_low is None or self.cash_high is None else (self.cash_low, self.cash_high)

    def to_document(self) -> dict[str, object]:
        """JSON 값."""
        return {
            "trial": self.trial,
            "episodes": self.episodes,
            "horizons": list(self.horizons),
            "discount": self.discount,
            "premium_per_day": self.premium_per_day,
            "cash_low": None if self.cash_low is None else str(self.cash_low),
            "cash_high": None if self.cash_high is None else str(self.cash_high),
            "episode_days": self.episode_days,
            "seed": self.seed,
            "rebalance_days": self.rebalance_days,
            # 에피소드 기록의 판이 바뀌면 ID와 폴더도 바뀌어 옛 파일과 섞이지 않는다.
            "episode_version": EPISODE_VERSION,
        }

    @property
    def id(self) -> str:
        """내용의 SHA-256."""
        text = json.dumps(self.to_document(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run_diagnosis(
    *,
    allocations: ExperimentJournal,
    journal: ExperimentJournal,
    settings: ResearchSettings,
    load_data: LoadData,
    request: DiagnosisRequest,
    folder: str | os.PathLike[str],
    workers: int = 1,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """아직 없는 에피소드를 workers개의 새 프로세스에 나눠 돌리고 모두 모아 요약을 쓰고 낸다.

    운용 시도로 세지 않는다. 정책을 쓸 수 없으면 PolicyUnusable, 연구 설정이 다르거나 쓸 수 없는 시도면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError(f"workers must be a positive integer, got {workers!r}")
    now = clock or (lambda: datetime.now(UTC))
    try:
        chosen = choose_policy(allocations, request.trial)
    except TargetsRefused as refused:
        raise PolicyUnusable(str(refused)) from None
    load_policy(chosen.files, chosen.setting)
    attempt = allocations.read(request.trial)
    if attempt.settings_id != settings.id:
        raise ValueError(
            f"allocation attempt {request.trial} was run with other research settings ({attempt.settings_id})"
        )
    fold = next(
        (item for item in attempt.result["allocation"]["folds"] if int(item["number"]) == chosen.fold), None
    )  # type: ignore[index]
    if fold is None or "training" not in fold:
        raise ValueError(f"allocation attempt {request.trial} has no training period for fold {chosen.fold}")
    training = (date.fromisoformat(fold["training"]["start"]), date.fromisoformat(fold["training"]["end"]))
    source = _load_source(journal, int(chosen.learned_on["attempt"]), settings, attempt.quarter)
    place = Path(folder) / request.id[:12]
    (place / EPISODES_FOLDER).mkdir(parents=True, exist_ok=True)
    run_path = place / RUN_FILE
    if run_path.exists():
        run = json.loads(run_path.read_text(encoding="utf-8"))
    else:
        run = {
            "request": request.to_document(),
            "allocation_trial": request.trial,
            "fold": chosen.fold,
            "fingerprint": chosen.fingerprint,
            "training": {"start": training[0].isoformat(), "end": training[1].isoformat()},
            # 명세가 보는 시도 수는 처음 값으로 고정해 이어 가도 같게 한다.
            "trial_count": journal.count(),
            "started_at": require_aware(now(), "clock").isoformat(),
            "finished_at": None,
        }
        _write(run_path, run)
    if run["fingerprint"] != chosen.fingerprint:
        raise ValueError(f"the policy of allocation attempt {request.trial} changed since the diagnosis began")
    missing = [
        number
        for number in range(1, request.episodes + 1)
        if not (place / EPISODES_FOLDER / f"{number}.json").exists()
    ]
    if missing:
        payload = {
            "settings": settings.to_json(),
            "setting": json.dumps(chosen.setting.to_document()),
            "files": dict(chosen.files),
            "predictions": source.predictions,
            "model_days": source.model_days,
            "horizon_days": source.horizon_days,
            "answer_days": source.answer_days,
            "is_calibrated": source.is_calibrated,
            "experiment_id": source.attempt.experiment_id,
            "trial_count": int(run["trial_count"]),
            "training": training,
            "request": request.to_document(),
            "folder": str(place / EPISODES_FOLDER),
        }
        shares = [missing[part::workers] for part in range(workers)]
        shares = [share for share in shares if share]
        context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=len(shares), mp_context=context) as pool:
            futures = [pool.submit(_diagnose_in_process, load_data, payload, share) for share in shares]
            problems = []
            for future in futures:
                try:
                    future.result()
                except Exception as problem:  # noqa: BLE001 - 프로세스의 오류를 모아 알린다
                    problems.append(f"{type(problem).__name__}: {problem}")
        if problems:
            raise ValueError("the diagnosis failed: " + "; ".join(problems))
    episodes = [
        json.loads((place / EPISODES_FOLDER / f"{number}.json").read_text(encoding="utf-8"))
        for number in range(1, request.episodes + 1)
    ]
    summary = summarize_diagnosis(episodes, premium_per_day=request.premium_per_day)
    summary = {"request": request.to_document(), "folder": str(place), **summary}
    _write(place / SUMMARY_FILE, summary)
    if run.get("finished_at") is None:
        run["finished_at"] = require_aware(now(), "clock").isoformat()
        _write(run_path, run)
    return summary


def _diagnose_in_process(load_data: LoadData, payload: Mapping[str, Any], numbers: list[int]) -> None:
    """시세를 열고 정책을 읽어 맡은 에피소드를 돌리고 하나씩 파일로 쓴다."""
    research = ResearchSettings.from_json(payload["settings"])
    setting = AllocationSetting.from_document(json.loads(payload["setting"]))
    policy = load_policy(payload["files"], setting).policy
    request = payload["request"]
    start, end = payload["training"]
    data = PastMarketData(load_data(), end)
    predictions: PredictionTable = payload["predictions"]
    specs = make_allocation_specs(
        setting,
        predictions=predictions,
        horizon_days=payload["horizon_days"],
        research=research,
        is_calibrated=payload["is_calibrated"],
        experiment_id=payload["experiment_id"],
        trial_count=payload["trial_count"],
        model_days=payload["model_days"],
        answer_days=payload["answer_days"],
    )
    low, high = request["cash_low"], request["cash_high"]
    plans = plan_episodes(
        data.trading_days(),
        start=start,
        end=end,
        count=request["episodes"],
        seed=request["seed"],
        episode_days=request["episode_days"],
        cash_range=None if low is None else (Decimal(low), Decimal(high)),
        initial_cash=research.initial_cash,
    )
    fill = research.fills()[0]
    for plan in plans:
        if plan.number not in numbers:
            continue
        found = diagnose_episode(
            data=data,
            portfolios=specs,
            policy=policy,
            plan=plan,
            training_start=start,
            training_end=end,
            cost_model=research.cost_model,
            costs=research.trade_costs,
            horizons=tuple(request["horizons"]),
            discount=request["discount"],
            seed=request["seed"],
            fill_kind=fill.kind,
            skip_threshold=research.skip_threshold,
            annualization=research.annualization,
            rebalance_days=request["rebalance_days"] or setting.rebalance_days,
            settings_days=setting.settings_days,
            risk_aversion=setting.risk_aversion,
            benchmark=run_benchmark(data, plan.start, end),
        )
        _write(Path(payload["folder"]) / f"{plan.number}.json", found)


def _write(path: Path, document: Mapping[str, Any]) -> None:
    """다 쓴 뒤 바꿔 넣어, 끊겨도 반쯤 쓴 파일이 남지 않게 한다."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def summarize_folder(folder: str | os.PathLike[str], *, premium_per_day: float | None = None) -> dict[str, Any]:
    """진단 폴더 하나의 에피소드 파일만 읽어 요약을 다시 계산한다(파일은 쓰지 않음). μ̂는 없으면 run.json의 값이다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    place = Path(folder)
    run = json.loads((place / RUN_FILE).read_text(encoding="utf-8"))
    request = run["request"]
    paths = sorted((place / EPISODES_FOLDER).glob("*.json"), key=lambda path: int(path.stem))
    if not paths:
        raise ValueError(f"no episode files in {place / EPISODES_FOLDER}")
    episodes = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    mu = request["premium_per_day"] if premium_per_day is None else premium_per_day
    return {
        "request": request,
        "folder": str(place),
        "episode_count": len(episodes),
        **summarize_diagnosis(episodes, premium_per_day=mu),
    }
