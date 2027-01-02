"""모델 관리 화면이 읽을 자료: 시도 목록, 시도 하나의 자세한 내용, 지금 매매에 쓰는 것. 읽기만 한다.

@doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
"""

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from roboframework.backtest.holdout import HoldoutAttempt, HoldoutLedger
from roboframework.models import PORTFOLIO_RULES_VERSION

from .allocation import deflate
from .confirmation import PortfolioConfirmationAttempt
from .journal import Attempt, AttemptStatus, ExperimentJournal, chance_threshold
from .portfolio_choice import PortfolioChoice, rules_version_of

# 실험의 수익률과 견주는 지수(백테스트의 index_close).
# @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
EXPERIMENT_BENCHMARK = "KOSPI"
# 운용 시도의 net_return이 이미 뺀 기준.
# @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
ALLOCATION_BENCHMARK = "risk_free"
_KINDS = ("prediction", "allocation")
_TARGETS_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_CONDITION = re.compile(r"[a-z0-9_]+")
# 2층의 합격 없이 처음 묶음에 들 수 있는 처음 세 전략(Portfolio.md 5.1~5.3). candidates.FIRST_STRATEGIES와 같다.
_BAND = {"band_lower": "0.5", "band_upper": "2", "rebalance": "band", "speed": "1"}
_INITIAL_STRATEGIES: Mapping[str, Mapping[str, object]] = {
    "cost_aware_top_equal": {
        "parameters": {"slots": "20"},
        "settings": _BAND | {"exit_rank_multiple": "2", "uncalibrated": "rank_only"},
    },
    "low_volatility": {"parameters": {"slots": "20"}, "settings": _BAND | {"exit_rank_multiple": "2"}},
    "market_wide": {"parameters": {}, "settings": _BAND},
}


@dataclass(frozen=True, slots=True, kw_only=True)
class CatalogSources:
    """읽는 곳: 예측 시도 기록, 운용 시도 기록, 목표 폴더, 홀드아웃 장부 폴더, 설정한 운용 시도 번호, 2층 확인 장부 폴더. 없으면 None.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """

    journal: str | os.PathLike[str]
    allocations: str | os.PathLike[str] | None = None
    targets: str | os.PathLike[str] | None = None
    holdout: str | os.PathLike[str] | None = None
    allocation_trial: int | None = None
    portfolio_confirmations: str | os.PathLike[str] | None = None


def list_attempts(sources: CatalogSources, *, kind: str = "prediction") -> dict[str, Any]:
    """번호 순서의 시도 목록. 깨진 폴더는 broken 항목으로 내고 나머지는 그대로 낸다.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """
    if kind == "portfolio":
        return _list_portfolios(sources)
    reader = _Reader(sources, kind)
    return {
        "kind": kind,
        "attempt_count": len(reader.numbers),
        "broken_count": reader.broken_count,
        "attempts": [reader.entry(number) for number in reader.numbers],
    }


def show_portfolio(sources: CatalogSources, portfolio_id: str) -> dict[str, Any]:
    """2층 포트폴리오 하나의 자세한 내용(확인·잠근 시험의 수치 크기는 감춘다). 없는 ID는 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """
    if not isinstance(portfolio_id, str) or not _HEX64.fullmatch(portfolio_id):
        raise ValueError("portfolio id must be 64 lowercase hex digits")
    details = _collect_portfolios(sources)["details"]
    if portfolio_id not in details:
        raise ValueError(f"no portfolio with the id {portfolio_id}")
    return details[portfolio_id]


def show_attempt(sources: CatalogSources, number: int, *, kind: str = "prediction") -> dict[str, Any]:
    """시도 하나의 자세한 내용. 없는 번호는 ValueError, 깨진 것은 broken 항목이다.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError(f"number must be int, got {type(number).__name__}")
    reader = _Reader(sources, kind)
    if number not in reader.numbers:
        raise ValueError(f"no {kind} attempt with the number {number}")
    attempt = reader.read(number)
    if not isinstance(attempt, Attempt):
        return attempt
    found = reader.entry(number)
    if found["status"] == "broken":
        return found
    result = attempt.result or {}
    found |= {"experiment": attempt.experiment, "parent": attempt.parent, "seconds": attempt.seconds}
    if kind == "allocation":
        allocation = result.get("allocation") or {}
        found |= {
            "whole": None,
            "folds": [_allocation_fold(item) for item in allocation.get("folds") or []],
            "references": _allocation_rewards(allocation.get("baselines"), allocation.get("start"), allocation.get("end")),
            "multiple_testing": {
                "allocation_count": len(reader.numbers),
                **{
                    name: ((found["validation"] or {}).get(name) or {}).get("deflated")
                    for name in ("reward", "net_return")
                },
            },
        }
    else:
        if attempt.is_portfolio_trial:
            # 전략 시도는 comparison과 whole이 비고 strategies에 있다.
            whole = _strategy_period((result.get("strategies") or {}).get("whole"))
            compared = (result.get("strategies") or {}).get("comparison") or {}
            references = compared.get("references")
        else:
            whole = _period(result.get("whole"))
            compared = result.get("comparison") or {}
            references = compared.get("references")
        found |= {
            "whole": whole,
            "folds": [_experiment_fold(item) for item in result.get("folds") or []],
            "references": _references(references, compared),
            "multiple_testing": reader.multiple_testing(attempt),
        }
    found["holdout"] = reader.holdout(attempt)
    return found


def current_models(sources: CatalogSources) -> dict[str, Any]:
    """지금 매매에 쓰는 예측 시도와 운용 정책: 가장 늦은 목표 파일과 설정한 운용 시도 번호. 고치는 길은 없다.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """
    found: dict[str, Any] = {
        "targets_day": None, "close_day": None, "created_at": None, "prediction": None, "portfolio": None,
        "allocation": None, "configured_allocation": sources.allocation_trial, "allocation_mismatch": False,
        "reason": None,
    }  # fmt: skip
    if sources.targets is None:
        return found | {"reason": "the targets folder is not known"}
    files = sorted(path for path in Path(sources.targets).glob("*.json") if _TARGETS_FILE.fullmatch(path.name))
    if not files:
        return found | {"reason": f"no targets file in {sources.targets}"}
    try:
        document = json.loads(files[-1].read_text(encoding="utf-8"))
        cash_only = document.get("chosen_by") == "none"
        number = 0 if cash_only else int(document["attempt"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        return found | {"reason": f"cannot read {files[-1]}: {type(error).__name__}: {error}"}
    found |= {"targets_day": document.get("day"), "close_day": document.get("close_day"),
              "created_at": document.get("created_at")}  # fmt: skip
    if cash_only:
        # 1층이 "없음"이라 정책도 일부러 쓰지 않은 날이다.
        return found | {"reason": "the first layer is set to none: the targets hold only cash"}
    chosen_by = document.get("chosen_by")
    why = (
        f"the first of the ranking in {document.get('ranking_quarter')}" if chosen_by == "ranking"
        else "chosen by the user" if chosen_by == "user"
        else "fixed by the policy pointer" if chosen_by == "policy" else None
    )  # fmt: skip
    predictions = _Reader(sources, "prediction")
    found["prediction"] = {
        "number": number,
        "experiment_id": document.get("experiment_id"),
        "chosen_by": chosen_by,
        "ranking_quarter": document.get("ranking_quarter"),
        "why": why,
        "attempt": predictions.entry(number) if number in predictions.numbers else None,
    }
    lengths = document.get("full_history")
    if isinstance(lengths, Mapping):
        # 모든 날로 다시 배운 모델일 때만 있는 칸이다.
        found["prediction"]["full_history"] = {
            **{key: lengths.get(key) for key in ("used", "first_day", "compared_days", "checks", "problem")},
            "rank_correlation": (lengths.get("tested") or {}).get("rank_correlation"),
        }
    allocation = document.get("allocation")
    if isinstance(allocation, Mapping) and sources.allocations is not None:
        trial = int(allocation["trial"])
        trials = _Reader(sources, "allocation")
        found["allocation"] = {
            **{key: allocation.get(key) for key in ("trial", "rule", "fold", "fingerprint", "learned_on", "roll_start")},
            "why": "the allocation attempt set for the trading service",
            "attempt": trials.entry(trial) if trial in trials.numbers else None,
        }
        found["allocation_mismatch"] = sources.allocation_trial is not None and sources.allocation_trial != trial
        if allocation.get("source") == "deployed":
            found["allocation"] |= {
                "source": "deployed", "deployed": allocation.get("deployed"),
                "why": "the retrained policy of the policy pointer",
            }  # fmt: skip
            found["allocation_mismatch"] = sources.allocation_trial is not None
    elif sources.allocation_trial is not None:
        found["allocation_mismatch"] = True
    found["portfolio"] = _current_portfolio(sources, document, found["allocation"])
    return found


class _Reader:
    """기록 하나를 번호마다 따로 읽는다. 읽을 수 없는 번호는 broken 항목이다."""

    def __init__(self, sources: CatalogSources, kind: str) -> None:
        if kind not in _KINDS:
            raise ValueError(f"kind must be one of {_KINDS}, got {kind!r}")
        if kind == "allocation" and sources.allocations is None:
            raise ValueError("the allocation folder is not known")
        self.sources = sources
        self.kind = kind
        self.journal = ExperimentJournal(sources.journal if kind == "prediction" else sources.allocations)
        self.numbers = self.journal._numbers()
        self.cache: dict[int, Attempt | dict[str, Any]] = {}
        self._holdout: list[HoldoutAttempt] | None = None
        self._holdout_broken = 0

    @property
    def broken_count(self) -> int:
        return sum(not isinstance(self.read(number), Attempt) for number in self.numbers)

    def read(self, number: int) -> Attempt | dict[str, Any]:
        if number not in self.cache:
            try:
                self.cache[number] = self.journal.read(number)
            except Exception as error:  # noqa: BLE001 - 깨진 기록 하나가 나머지를 막지 않게 한다
                self.cache[number] = {"number": number, "status": "broken", "error": f"{type(error).__name__}: {error}"}
        return self.cache[number]

    def entry(self, number: int) -> dict[str, Any]:
        attempt = self.read(number)
        if not isinstance(attempt, Attempt):
            return attempt
        try:
            return self._entry(attempt)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            return {"number": number, "status": "broken", "error": f"{type(error).__name__}: {error}"}

    def _entry(self, attempt: Attempt) -> dict[str, Any]:
        document = attempt.experiment
        result = attempt.result
        if self.kind == "allocation":
            kind = "allocation"
            model = {
                "rule": document["setting"]["rule"],
                "rules_version": rules_version_of(document),
                "predictions": document["predictions"]["number"],
            }
            validation = None if result is None else _allocation_validation(result, len(self.numbers))
        elif attempt.is_portfolio_trial:
            kind = "strategy"
            model = {"strategy": document["choice"]["strategy"], "predictions": document["predictions"]["number"]}
            validation = None if result is None else _strategy_validation(result)
        elif attempt.members:
            kind = "combination"
            model = {"members": list(attempt.members)}
            validation = None if result is None else _period(result.get("comparison"))
        else:
            kind = "experiment"
            model = {
                "architecture": document["architecture"]["name"],
                "target": document["target"]["name"],
                "features": [item["name"] for item in document["features"]],
                "calibrated": bool(attempt.is_calibrated),
            }
            validation = None if result is None else _period(result.get("comparison"))
        return {
            "number": attempt.number,
            "kind": kind,
            "model": model,
            "created_at": attempt.started_at.isoformat(),
            "finished_at": None if attempt.finished_at is None else attempt.finished_at.isoformat(),
            "status": attempt.status.value,
            "reason": attempt.reason,
            "proposed_by": attempt.proposed_by,
            "quarter": attempt.quarter,
            "settings_id": attempt.settings_id,
            "error": attempt.error,
            "validation": validation,
            "holdout_seen": self.holdout(attempt)["seen"],
            # 2020년 앞의 날을 쓴 시도는 순위에 서지 않는다(Backtest.md 4.4.1).
            "early_data": None if attempt.early_data is None else dict(attempt.early_data),
        }

    def multiple_testing(self, attempt: Attempt) -> dict[str, Any]:
        """그 시도의 연구 설정과 분기에서 잰 우연의 기준. 깨진 것은 시도 수에만 든다."""
        scores = [
            item.adjusted_sharpe
            for item in (self.read(number) for number in self.numbers)
            if isinstance(item, Attempt)
            and item.status is AttemptStatus.SUCCEEDED
            and (item.settings_id, item.quarter) == (attempt.settings_id, attempt.quarter)
            and item.adjusted_sharpe is not None
            # 순위와 같이, 2020년 앞의 날을 쓴 시도의 성적은 기준에 넣지 않는다(횟수에는 든다).
            and item.early_data is None
        ]
        count = len(self.numbers)
        threshold = chance_threshold(count, scores) if count and scores else None
        mine = attempt.adjusted_sharpe
        return {
            "trial_count": count,
            "chance_threshold": threshold,
            "passes": None if threshold is None or mine is None else mine > threshold,
            "broken_count": self.broken_count,
        }

    def holdout(self, attempt: Attempt) -> dict[str, Any]:
        """장부에서 그 실험(운용·전략 시도면 빌려 온 예측의 실험)의 기록. 끝난 평가만 성적을 낸다."""
        if self.sources.holdout is None:
            return {"seen": None, "evaluated": [], "incomplete_count": 0, "ledger_broken_count": 0}
        document = attempt.experiment
        if attempt.is_portfolio_trial or attempt.is_allocation_trial:
            experiment_id = document["predictions"]["experiment_id"]
        else:
            experiment_id = attempt.experiment_id
        records = [item for item in self._ledger() if item.experiment_id == experiment_id]
        finished = [item for item in records if item.passed is not None and item.metrics is not None]
        # 1층의 잠근 시험(9.20)의 성적은 장부에서만 본다. 여기서는 본 적이 있다는 것만 낸다.
        shown = [item for item in finished if "layer" not in (item.measures or {})]
        # 장부 파일의 이름이 실험 ID라서, 파일이 깨졌어도 본 적이 있는지는 안다.
        seen = any(Path(self.sources.holdout).glob(f"*/{experiment_id}.json"))
        return {
            "seen": seen,
            "evaluated": [_evaluated(item) for item in shown],
            "incomplete_count": len(records) - len(finished),  # 깨진 파일은 ledger_broken_count에만 든다
            "ledger_broken_count": self._holdout_broken,
        }

    def _ledger(self) -> list[HoldoutAttempt]:
        if self._holdout is None:
            # 상한은 읽기에 쓰지 않으므로 아무 값이나 준다.
            found, self._holdout_broken = HoldoutLedger(self.sources.holdout, limit=1).readable_attempts()  # type: ignore[arg-type]
            self._holdout = list(found)
        return self._holdout


def _evaluated(item: HoldoutAttempt) -> dict[str, Any]:
    """사용자가 평가해 끝난 홀드아웃 기록 하나: 기간, 비용을 뺐는지, 견준 지수와 함께."""
    return {
        "quarter": item.quarter,
        "started_at": item.started_at.isoformat(),
        "passed": item.passed,
        "start": item.split.holdout_start.isoformat(),
        "end": item.split.holdout_end.isoformat(),
        # 홀드아웃 평가는 연구 설정의 비용 모델로 매매한다(Backtest.md 7.3).
        "after_costs": True,
        "benchmark": {
            "name": EXPERIMENT_BENCHMARK,
            "value": None,
            "why": "the ledger does not keep the KOSPI return of the holdout period; "
            "information_ratio in the metrics is measured against KOSPI",
        },
        "metrics": None if item.metrics is None else asdict(item.metrics),
    }


def _money(value: object, start: object, end: object, *, after_costs: bool, index: object) -> dict[str, Any]:
    """수익률 하나: 값, 기간, 비용을 뺐는지, 견준 지수의 같은 기간 수익률."""
    return {
        "value": value, "start": start, "end": end, "after_costs": after_costs,
        "benchmark": {"name": EXPERIMENT_BENCHMARK, "value": index},
    }  # fmt: skip


def _period(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """비교 기간이나 검증 구간 전체의 성적. 매매할 수 없으면 None."""
    if not period:
        return None
    start, end, index = period.get("start"), period.get("end"), period.get("index_return")
    fills = period.get("fills") or {}
    return {
        "start": start,
        "end": end,
        "adjusted_sharpe": period.get("adjusted_sharpe"),
        "sample_count": period.get("choice_count"),
        "spread": (fills.get("adjusted_sharpe") or {}).get("spread"),
        "total_return": _money(period.get("total_return"), start, end, after_costs=True, index=index),
        "gross_return": _money(period.get("gross_return"), start, end, after_costs=False, index=index),
        "annual_cost": period.get("annual_cost"),
    }


def _strategy_validation(result: Mapping[str, Any]) -> dict[str, Any] | None:
    return _strategy_period((result.get("strategies") or {}).get("comparison"))


def _strategy_period(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """전략 시도의 한 기간: 전략과 지금 정책을 나란히."""
    if not period:
        return None
    start, end = period.get("start"), period.get("end")
    return {
        "start": start,
        "end": end,
        **{name: _period({"start": start, "end": end, "index_return": period.get("index_return"), **period[name]})
           for name in ("strategy", "policy") if name in period},
    }  # fmt: skip


def _references(references: Mapping[str, Any] | None, period: Mapping[str, Any]) -> dict[str, Any] | None:
    """견줄 기준 셋(kospi, equal_weight, low_volatility)에 기간, 비용을 뺐는지, 견준 지수를 붙인다."""
    if not references:
        return None
    start, end, index = period.get("start"), period.get("end"), period.get("index_return")
    found = {}
    for name, reference in references.items():
        # kospi는 지수라서 비용과 배당이 없고, 바구니 둘은 연구 설정의 비용 모델로 매매한다(Backtest.md 6.8).
        after_costs = name != "kospi"
        found[name] = {
            **reference,
            "start": start,
            "end": end,
            "after_costs": after_costs,
            "total_return": _money(reference.get("total_return"), start, end, after_costs=after_costs, index=index),
        }
    return found


def _utility(found: Mapping[str, Any] | None, start: object, end: object, count: int | None) -> dict[str, Any] | None:
    """운용의 보상: 수익률이 아니라 효용이고, 날마다의 평균이다."""
    if found is None:
        return None
    return {
        "mean": found.get("mean"), "error": found.get("error"),
        "deflated": None if count is None else deflate(found.get("mean"), found.get("error"), count),
        "unit": "utility", "per": "day", "start": start, "end": end,
    }  # fmt: skip


def _net(found: Mapping[str, Any] | None, start: object, end: object, count: int | None) -> dict[str, Any] | None:
    """운용의 무위험을 넘는 수익률: 날마다의 평균이고, 비용과 무위험 수익률을 이미 뺐다."""
    if found is None:
        return None
    return {
        "mean": found.get("mean"), "error": found.get("error"),
        "deflated": None if count is None else deflate(found.get("mean"), found.get("error"), count),
        "unit": "return", "per": "day", "start": start, "end": end, "after_costs": True,
        "benchmark": {"name": ALLOCATION_BENCHMARK, "already_subtracted": True},
    }  # fmt: skip


def _allocation_rewards(rewards: Mapping[str, Any] | None, start: object, end: object) -> dict[str, Any] | None:
    """규칙마다의 보상과 net_return(시험 기간, 날마다의 평균, 무위험은 이미 뺌)."""
    if not rewards:
        return None
    return {
        name: {"reward": _utility(item.get("reward"), start, end, None),
               "net_return": _net(item.get("net_return"), start, end, None)}
        for name, item in rewards.items()
    }  # fmt: skip


def _allocation_validation(result: Mapping[str, Any], count: int) -> dict[str, Any] | None:
    allocation = result.get("allocation")
    if not allocation:
        return None
    start, end = allocation.get("start"), allocation.get("end")
    return {
        "start": start,
        "end": end,
        "day_count": allocation.get("day_count"),
        "reward": _utility(allocation.get("reward"), start, end, count),
        "net_return": _net(allocation.get("net_return"), start, end, count),
        "allocation_count": count,
    }


def _experiment_fold(fold: Mapping[str, Any]) -> dict[str, Any]:
    start, end = fold.get("validation_start"), fold.get("validation_end")
    validation = fold.get("validation") or {}
    return {
        **{key: fold.get(key) for key in ("training_start", "training_end", "validation_start", "validation_end")},
        "total_return": _money(fold.get("total_return"), start, end, after_costs=True, index=fold.get("index_return")),
        "rank_correlation": validation.get("rank_correlation"),
        "error_ratio": validation.get("error_ratio"),
    }


def _allocation_fold(fold: Mapping[str, Any]) -> dict[str, Any]:
    test = fold.get("test") or {}
    return {
        **{key: fold.get(key) for key in ("number", "training", "validation", "test")},
        "rewards": _allocation_rewards(fold.get("rewards"), test.get("start"), test.get("end")),
    }


def _resolved_id(resolved: Mapping[str, object]) -> str:
    text = json.dumps(resolved, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_initial_strategy(resolved: Mapping[str, object]) -> bool:
    expected = _INITIAL_STRATEGIES.get(str(resolved.get("strategy")))
    if expected is None:
        return False
    return resolved.get("parameters") == expected["parameters"] and resolved.get("settings") == expected["settings"]


def _safe_portfolio_gates(attempt: PortfolioConfirmationAttempt) -> dict[str, Any]:
    gates = attempt.gates if isinstance(attempt.gates, Mapping) else {}
    confirmation = gates.get("confirmation") if isinstance(gates.get("confirmation"), Mapping) else {}
    stress = gates.get("stress") if isinstance(gates.get("stress"), Mapping) else {}
    raw_failed = gates.get("failed_conditions")
    failed = (
        [item for item in raw_failed if isinstance(item, str) and _CONDITION.fullmatch(item)]
        if isinstance(raw_failed, list)
        else []
    )
    return {
        "confirmation": confirmation.get("passed") if isinstance(confirmation.get("passed"), bool) else None,
        "stress": stress.get("passed") if isinstance(stress.get("passed"), bool) else None,
        "failed_conditions": failed,
    }


def _portfolio_qualification(
    *,
    attempt: PortfolioConfirmationAttempt | None,
    rules_changed: bool,
    is_initial: bool,
) -> str:
    if rules_changed:
        return "rules_changed"
    if attempt is None:
        return "initial" if is_initial else "not_measured"
    if attempt.passed is True:
        portfolio = attempt.portfolio if isinstance(attempt.portfolio, Mapping) else {}
        provisional = portfolio.get("provisional")
        return "provisional" if isinstance(provisional, str) and provisional else "confirmed"
    if attempt.passed is False or attempt.error is not None:
        return "failed"
    return "not_measured"


def _read_exploration_names(allocations: str | os.PathLike[str] | None) -> tuple[str | None, set[str], list[dict[str, Any]]]:
    if allocations is None:
        return None, set(), []
    path = Path(allocations) / "exploration.json"
    if not path.exists():
        return None, set(), []
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        running = document.get("running") or {}
        exploration = running.get("exploration") or {}
        trial_name = exploration.get("trial") if isinstance(exploration.get("trial"), str) else None
        queued = {
            str(item["name"])
            for item in document.get("queue") or ()
            if isinstance(item, Mapping) and isinstance(item.get("name"), str)
        }
        return trial_name, queued, []
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None, set(), [{"name": "exploration", "why": "broken", "count": None}]


def _read_active_portfolio_names(sources: CatalogSources) -> tuple[int | None, dict[str, str]]:
    """최신 목표 파일의 운용 시도 번호와 전략별 비중(문자열). 없으면 (None, {})."""
    if sources.targets is None:
        return None, {}
    files = sorted(path for path in Path(sources.targets).glob("*.json") if _TARGETS_FILE.fullmatch(path.name))
    if not files:
        return None, {}
    try:
        document = json.loads(files[-1].read_text(encoding="utf-8"))
        if document.get("chosen_by") == "none":
            return None, {}
        allocation = document.get("allocation")
        if not isinstance(allocation, Mapping):
            return sources.allocation_trial, {}
        trial = int(allocation["trial"]) if allocation.get("trial") is not None else sources.allocation_trial
        weights = allocation.get("weights")
        weight_map = (
            {str(k): str(v) for k, v in weights.items() if isinstance(k, str)}
            if isinstance(weights, Mapping)
            else {}
        )
        return trial, weight_map
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None, {}


def _read_allocation_portfolios(
    sources: CatalogSources,
) -> tuple[dict[int, tuple[int, dict[str, dict[str, object]], str | None]], list[dict[str, Any]]]:
    """운용 시도별 (rules_version, {name: resolved}, experiment_id) 매핑."""
    if sources.allocations is None:
        return {}, [{"name": "allocations", "why": "not_given", "count": None}]
    folder = Path(sources.allocations)
    if not folder.is_dir():
        return {}, [{"name": "allocations", "why": "missing", "count": None}]
    found: dict[int, tuple[int, dict[str, dict[str, object]], str | None]] = {}
    journal = ExperimentJournal(folder)
    for number in journal._numbers():
        try:
            attempt = journal.read(number)
            document = attempt.experiment
            setting = document.get("setting")
            if not isinstance(setting, Mapping):
                continue
            portfolios = setting.get("portfolios")
            if not isinstance(portfolios, Mapping):
                continue
            resolved_map: dict[str, dict[str, object]] = {}
            for name, raw_choice in sorted(portfolios.items()):
                if not isinstance(name, str):
                    continue
                choice = PortfolioChoice.from_document(raw_choice)
                resolved_map[name] = choice.resolved()
            predictions = document.get("predictions")
            exp_id = predictions.get("experiment_id") if isinstance(predictions, Mapping) else None
            found[number] = (
                rules_version_of(document),
                resolved_map,
                exp_id if isinstance(exp_id, str) else None,
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue
    return found, []


def _read_portfolio_confirmations(
    sources: CatalogSources,
) -> tuple[list[PortfolioConfirmationAttempt], list[dict[str, Any]], list[dict[str, Any]]]:
    """2층 확인 장부에서 읽을 수 있는 기록, 깨진 기록 목록, unreadable 표시."""
    if sources.portfolio_confirmations is None:
        return [], [], [{"name": "portfolio_confirmations", "why": "not_given", "count": None}]
    folder = Path(sources.portfolio_confirmations)
    if not folder.is_dir():
        return [], [], [{"name": "portfolio_confirmations", "why": "missing", "count": None}]
    records: list[PortfolioConfirmationAttempt] = []
    broken: list[dict[str, Any]] = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or not path.name.endswith(".json"):
            continue
        stem = path.stem
        if not _HEX64.fullmatch(stem):
            continue
        try:
            attempt = PortfolioConfirmationAttempt.from_document(json.loads(path.read_text(encoding="utf-8")))
            if attempt.candidate_id != stem:
                raise ValueError("candidate id mismatch")
            records.append(attempt)
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
            broken.append({"number": None, "id": stem, "status": "broken", "error": type(error).__name__})
    return records, broken, []


def _collect_portfolios(sources: CatalogSources) -> dict[str, Any]:
    records, broken, unreadable_conf = _read_portfolio_confirmations(sources)
    alloc_map, unreadable_alloc = _read_allocation_portfolios(sources)
    trial_name, queued_names, unreadable_exp = _read_exploration_names(sources.allocations)
    active_trial, active_weights = _read_active_portfolio_names(sources)
    unreadable = [*unreadable_conf, *unreadable_alloc, *unreadable_exp]

    # (resolved_json, rules_version) -> 연결된 운용 시도 번호들
    trials_by_resolved: dict[tuple[str, int], list[int]] = {}
    inline_entries: dict[str, tuple[str, dict[str, object], int, list[int], str | None]] = {}
    for number, (rver, resolved_map, exp_id) in sorted(alloc_map.items()):
        for name, resolved in resolved_map.items():
            key_json = json.dumps(resolved, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            trials_by_resolved.setdefault((key_json, rver), []).append(number)
            rid = hashlib.sha256(key_json.encode("utf-8")).hexdigest()
            if rid not in inline_entries:
                inline_entries[rid] = (name, resolved, rver, [number], exp_id)
            elif number not in inline_entries[rid][3]:
                inline_entries[rid][3].append(number)

    active_resolved_ids: set[str] = set()
    active_source, active_map = _resolve_active_portfolios(sources, active_trial, alloc_map)
    for resolved in active_map.values():
        active_resolved_ids.add(_resolved_id(resolved))
    del active_source

    attempts: list[dict[str, Any]] = []
    details: dict[str, dict[str, Any]] = {}
    matched_resolved_ids: set[str] = set()

    for broken_item in broken:
        attempts.append(broken_item)
        details[broken_item["id"]] = broken_item

    for record in sorted(records, key=lambda item: (item.started_at.isoformat(), item.candidate_id)):
        portfolio = record.portfolio
        resolved = portfolio.get("resolved")
        if not isinstance(resolved, Mapping):
            continue
        key_json = json.dumps(resolved, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rid = hashlib.sha256(key_json.encode("utf-8")).hexdigest()
        rver = int(portfolio.get("rules_version", 1))
        rules_changed = rver != PORTFOLIO_RULES_VERSION
        linked_trials = sorted(set(trials_by_resolved.get((key_json, rver), ())))
        if linked_trials:
            matched_resolved_ids.add(rid)
        is_current = rid in active_resolved_ids and not rules_changed
        name = str(portfolio.get("name", ""))
        qualification = _portfolio_qualification(
            attempt=record,
            rules_changed=rules_changed,
            is_initial=_is_initial_strategy(resolved),
        )
        status = (
            "passed" if record.passed is True
            else "failed" if (record.passed is False or record.error is not None)
            else "unfinished"
        )
        safe_gates = _safe_portfolio_gates(record)
        exp_id = portfolio.get("predictions") if isinstance(portfolio.get("predictions"), str) else None
        exploration_state = "trial" if name == trial_name else "queued" if name in queued_names else None
        entry: dict[str, Any] = {
            "number": None,
            "id": record.candidate_id,
            "name": name,
            "kind": "portfolio_review" if not record.is_counted else "portfolio_confirmation",
            "model": {
                "strategy": resolved.get("strategy"),
                "parameters": resolved.get("parameters"),
                "settings": resolved.get("settings"),
                "rules_version": rver,
                "predictions": exp_id,
                "provisional": portfolio.get("provisional"),
            },
            "created_at": record.started_at.isoformat(),
            "finished_at": None,
            "status": status,
            "qualification": qualification,
            "reason": str(portfolio.get("kind", "confirmation")),
            "proposed_by": None,
            "quarter": record.quarter,
            "settings_id": record.settings_id,
            "error": "confirmation error" if record.error is not None else None,
            "validation": None,
            "gates": safe_gates,
            "holdout_seen": None,
            "early_data": None,
            "rules_changed": rules_changed,
            "is_current": is_current,
            "exploration_state": exploration_state,
            "links": {
                "prediction_experiment_id": exp_id,
                "allocation_trials": linked_trials,
                "in_use": is_current,
            },
        }
        attempts.append(entry)
        existing = portfolio.get("existing")
        details[record.candidate_id] = entry | {
            "choice": portfolio.get("choice"),
            "resolved": dict(resolved),
            "existing_names": sorted(existing) if isinstance(existing, Mapping) else [],
            "left": portfolio.get("left"),
            "rebalance_days": portfolio.get("rebalance_days"),
            "chosen_on": portfolio.get("chosen_on"),
            "trial_count": portfolio.get("trial_count"),
            "criteria_version": record.criteria_version,
            "weight": active_weights.get(name) if is_current else None,
            "holdout": {"seen": None, "evaluated": [], "incomplete_count": 0, "ledger_broken_count": 0},
        }

    for rid, (name, resolved, rver, linked_trials, exp_id) in sorted(
        inline_entries.items(), key=lambda pair: (pair[1][0], pair[0])
    ):
        if rid in matched_resolved_ids:
            continue
        is_initial = _is_initial_strategy(resolved)
        is_current = rid in active_resolved_ids
        qualification = _portfolio_qualification(attempt=None, rules_changed=False, is_initial=is_initial)
        exploration_state = "trial" if name == trial_name else "queued" if name in queued_names else None
        entry = {
            "number": None,
            "id": rid,
            "name": name,
            "kind": "portfolio_inline",
            "model": {
                "strategy": resolved.get("strategy"),
                "parameters": resolved.get("parameters"),
                "settings": resolved.get("settings"),
                "rules_version": rver,
                "predictions": exp_id,
                "provisional": None,
            },
            "created_at": None,
            "finished_at": None,
            "status": "initial" if is_initial else "unconfirmed",
            "qualification": qualification,
            "reason": "inline in allocation trial",
            "proposed_by": None,
            "quarter": None,
            "settings_id": None,
            "error": None,
            "validation": None,
            "gates": {"confirmation": None, "stress": None, "failed_conditions": []},
            "holdout_seen": None,
            "early_data": None,
            "rules_changed": False,
            "is_current": is_current,
            "exploration_state": exploration_state,
            "links": {
                "prediction_experiment_id": exp_id,
                "allocation_trials": sorted(linked_trials),
                "in_use": is_current,
            },
        }
        attempts.append(entry)
        details[rid] = entry | {
            "choice": None,
            "resolved": dict(resolved),
            "existing_names": [],
            "left": None,
            "rebalance_days": None,
            "chosen_on": None,
            "trial_count": None,
            "criteria_version": None,
            "weight": active_weights.get(name) if is_current else None,
            "holdout": {"seen": None, "evaluated": [], "incomplete_count": 0, "ledger_broken_count": 0},
        }

    return {
        "kind": "portfolio",
        "attempt_count": len(attempts),
        "broken_count": len(broken),
        "unreadable": unreadable,
        "attempts": attempts,
        "details": details,
    }


def _list_portfolios(sources: CatalogSources) -> dict[str, Any]:
    collected = _collect_portfolios(sources)
    return {key: value for key, value in collected.items() if key != "details"}


def _resolve_active_portfolios(
    sources: CatalogSources,
    trial: int | None,
    alloc_map: Mapping[int, tuple[int, dict[str, dict[str, object]], str | None]],
) -> tuple[str, dict[str, dict[str, object]]]:
    base_map = alloc_map[trial][1] if (trial is not None and trial in alloc_map) else {}
    if sources.allocations is None:
        return "allocation_trial", dict(base_map)
    path = Path(sources.allocations) / "exploration.json"
    if not path.is_file():
        return "allocation_trial", dict(base_map)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        running = document.get("running")
        if not isinstance(running, Mapping):
            return "allocation_trial", dict(base_map)
        portfolios = running.get("portfolios")
        if not isinstance(portfolios, Mapping):
            return "allocation_trial", dict(base_map)
        resolved_map: dict[str, dict[str, object]] = {}
        for name, raw_choice in sorted(portfolios.items()):
            if isinstance(name, str):
                resolved_map[name] = PortfolioChoice.from_document(raw_choice).resolved()
        if resolved_map and resolved_map != base_map:
            return "exploration", resolved_map
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return "allocation_trial", dict(base_map)
    return "allocation_trial", dict(base_map)


def _current_portfolio(
    sources: CatalogSources,
    document: Mapping[str, Any],
    allocation: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    trial: int | None = None
    if isinstance(allocation, Mapping) and allocation.get("trial") is not None:
        trial = int(allocation["trial"])
    elif sources.allocation_trial is not None:
        trial = sources.allocation_trial
    if trial is None:
        return None
    alloc_map, _ = _read_allocation_portfolios(sources)
    source, resolved_map = _resolve_active_portfolios(sources, trial, alloc_map)
    if not resolved_map:
        return {
            "number": None,
            "source": source,
            "allocation_trial": trial,
            "rules_version": None,
            "count": 0,
            "strategies": [],
            "reason": f"allocation trial {trial} cannot be read",
        }
    rver = alloc_map[trial][0] if trial in alloc_map else PORTFOLIO_RULES_VERSION
    raw_weights = (document.get("allocation") or {}).get("weights") if isinstance(document.get("allocation"), Mapping) else None
    weight_map = (
        {str(k): str(v) for k, v in raw_weights.items() if isinstance(k, str)}
        if isinstance(raw_weights, Mapping)
        else {}
    )
    records, _, _ = _read_portfolio_confirmations(sources)
    best_by_resolved: dict[str, PortfolioConfirmationAttempt] = {}
    for record in sorted(records, key=lambda item: (item.started_at.isoformat(), item.candidate_id)):
        res = record.portfolio.get("resolved") if isinstance(record.portfolio, Mapping) else None
        if isinstance(res, Mapping):
            best_by_resolved[_resolved_id(res)] = record
    strategies: list[dict[str, Any]] = []
    for name, resolved in sorted(resolved_map.items()):
        rid = _resolved_id(resolved)
        matched = best_by_resolved.get(rid)
        matched_rver = int(matched.portfolio.get("rules_version", 1)) if matched is not None else rver
        rules_changed = matched_rver != PORTFOLIO_RULES_VERSION
        strategies.append(
            {
                "name": name,
                "id": rid,
                "strategy": resolved.get("strategy"),
                "qualification": _portfolio_qualification(
                    attempt=matched,
                    rules_changed=rules_changed,
                    is_initial=_is_initial_strategy(resolved),
                ),
                "rules_changed": rules_changed,
                "weight": weight_map.get(name),
            }
        )
    return {
        "number": None,
        "source": source,
        "allocation_trial": trial,
        "rules_version": rver,
        "count": len(strategies),
        "strategies": strategies,
        "reason": None,
    }
