"""다시 배운 정책의 검사(4절)를 하는 새 프로세스. 정책을 읽어 보고, 사본의 마지막 60거래일을 새 정책과 쓰던 정책으로 굴려 비중만
본다. 굴리는 날은 새 정책이 배운 날이라 수익률, 총자산, 보상은 보지도 내지도 않는다.

    python -m roboframework.agents.retrain_check load <폴더>
    python -m roboframework.agents.retrain_check roll <폴더> --used <폴더> --data-dir … --journal-dir … --settings … --end … \\
        --trial-count N --models-dir …

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import argparse
import datetime as dt
import json
import math
import statistics
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

# 굴려 보는 거래일과, 두 정책의 비중을 견주는 마지막 거래일의 수.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
ROLL_DAYS = 60
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
COMPARED_DAYS = 20


def weights_problem(decisions: Mapping[dt.date, Mapping[str, Decimal]]) -> str | None:
    """결정마다의 비중(현금 포함)의 모양: 없음(`no_decision`), 음수나 숫자가 아님이나 합이 1을 넘음(`bad_weights`). 맞으면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    if not decisions:
        return "no_decision"
    for weights in decisions.values():
        values = [float(value) for value in weights.values()]
        if not all(math.isfinite(value) and value >= 0 for value in values) or sum(weights.values()) > 1:
            return "bad_weights"
    return None


def mean_difference(new: Mapping[dt.date, Mapping[str, Decimal]], used: Mapping[dt.date, Mapping[str, Decimal]],
                    first: dt.date) -> float | None:
    """first부터 같은 결정 시점마다의 비중의 차이(절댓값의 합의 절반)의 평균. 함께 정한 날이 없으면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    found = []
    for day in sorted(new.keys() & used.keys()):
        if day >= first:
            names = new[day].keys() | used[day].keys()
            found.append(float(sum(abs(new[day].get(name, Decimal(0)) - used[day].get(name, Decimal(0))) for name in names) / 2))
    return statistics.fmean(found) if found else None


def _load(folder: Path) -> tuple[Any, Any]:
    from roboframework.experiments.live_allocation import load_policy
    from roboframework.experiments.policy_pointer import read_deployed_policy

    found = read_deployed_policy(folder)
    return found, load_policy(found.files, found.setting)


def _roll(options: argparse.Namespace) -> dict[str, Any]:
    from roboframework.backtest import ResearchSettings, StoredDailyMarketData
    from roboframework.experiments.journal import ExperimentJournal
    from roboframework.experiments.live_allocation import allocation_parts, policy_fingerprint
    from roboframework.models import experiment_from_json

    # 정책은 예측 앞에 모두 읽는다(XGBoost가 계산한 프로세스에 PyTorch를 올리면 죽는다).
    used, used_rule = _load(options.used)
    try:
        new, new_rule = _load(options.folder)
    except ValueError:
        return {"problem": "no_policy"}
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    source = new.document["source"]["prediction"]
    attempt = ExperimentJournal(options.journal_dir).read(source["attempt"])
    if attempt.experiment_id != source["experiment_id"]:
        return {"problem": "another_first_layer"}
    experiment = experiment_from_json(json.dumps(attempt.experiment))
    data = StoredDailyMarketData(options.data_dir, end=options.end)
    days = list(data.trading_days())
    # 첫 결정은 굴리기의 첫날에서 예측 기간 뒤다.
    lead = ROLL_DAYS + experiment.horizon_days
    if len(days) <= lead or days[-1] != options.end:
        raise ValueError("the copied prices are too short")

    def decided(policy: Any, rule: Any) -> dict[dt.date, dict[str, Decimal]]:
        parts = allocation_parts(
            data=data, close_day=options.end, experiment=experiment, experiment_id=attempt.experiment_id, settings=settings,
            setting=policy.setting, rule=rule, roll_start=days[-lead], retrain_days=options.retrain_days,
            trial_count=options.trial_count, models_dir=options.models_dir,
        )
        records = {item.day: item for item in (*parts.day.decisions, parts.day.last_decision)}
        return {day: {**item.decision.weights, "cash": item.decision.cash} for day, item in records.items()}

    base = decided(used, used_rule)
    try:
        mine = decided(new, new_rule)
    except (ArithmeticError, ValueError):  # 비중의 값은 만들 때 모양을 지키는지 본다. 같은 자료로 쓰던 정책은 굴렀다.
        return {"problem": "bad_weights"}
    problem = weights_problem(mine)
    if problem is not None:
        return {"problem": problem}
    divergence = new.document.get("divergence") or {}
    return {"problem": None, "fingerprint": policy_fingerprint(new.files), "max_weight_gap": divergence.get("max_weight_gap"),
            "used_weight_gap": (used.document.get("divergence") or {}).get("max_weight_gap"),
            "mean_difference": mean_difference(mine, base, days[-COMPARED_DAYS])}


def main(argv: Sequence[str] | None = None) -> int:
    """검사 하나를 하고 JSON 한 줄을 낸다: `problem`이 까닭이고 없으면 null이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.retrain_check")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("load").add_argument("folder", type=Path)
    roll = commands.add_parser("roll")
    roll.add_argument("folder", type=Path)
    for name in ("used", "data-dir", "journal-dir", "settings", "models-dir"):
        roll.add_argument(f"--{name}", type=Path, required=True)
    roll.add_argument("--end", type=dt.date.fromisoformat, required=True)
    roll.add_argument("--trial-count", type=int, required=True)
    roll.add_argument("--retrain-days", type=int, default=20)
    options = parser.parse_args(argv)
    if options.command == "load":
        try:
            _load(options.folder)
            found: dict[str, Any] = {"problem": None}
        except ValueError:
            found = {"problem": "no_policy"}
    else:
        found = _roll(options)
    print(json.dumps(found, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
