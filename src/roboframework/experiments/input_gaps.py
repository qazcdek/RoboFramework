"""새 자료의 입력마다 빈 비율을 재어, 알파 검사에서 따로 재야 하는 알파를 말하는 명령.

`python -m roboframework.experiments.input_gaps`로 부른다. 기록과 장부를 만들지 않고 검사 번호와 M을 쓰지 않는다.

@doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
"""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from roboframework.backtest import EarlyDataError, MissingMarketDataError, required_external_inputs
from roboframework.backtest.external import EXTERNAL_COLUMNS
from roboframework.backtest.input_gaps import GapShare, InputGaps, measure_input_gaps
from roboframework.models import new_data_catalog
from roboframework.storage import StorageError

# 기간의 평균이 이보다 크면 그 입력을 읽는 알파를 따로 잰다(Features.md 11.5).
# @doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
MAX_GAP_SHARE = 0.02


def gap_document(gaps: InputGaps, *, with_days: bool = False) -> dict[str, object]:
    """잰 것과, 2%를 넘는 입력과 그것을 읽는 알파를 담은 JSON 값.

    @doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
    """
    over = [name for name, gap in gaps.inputs.items() if gap.total.share > MAX_GAP_SHARE]
    separate, together = [], []
    for alpha in new_data_catalog():
        reads = required_external_inputs([alpha.choice]) if not alpha.blocked else ()
        if not reads or not gaps.inputs.keys() >= set(reads):
            continue
        if causes := [name for name in reads if name in over]:
            separate.append({"name": alpha.name, "inputs_over_limit": causes})
        else:
            together.append(alpha.name)
    days = sorted(gaps.universe_sizes)
    inputs = {}
    for name, gap in gaps.inputs.items():
        inputs[name] = {
            **_share(gap.total),
            "is_over_limit": name in over,
            "delay_days": EXTERNAL_COLUMNS[name].delay,
            "stocks_without_any_row": len(gap.without_any_row),
            "years": {str(year): _share(share) for year, share in gap.years.items()},
        }
        if with_days:
            inputs[name]["days"] = {day.isoformat(): round(share, 6) for day, share in gap.days.items()}
    return {
        "first_day": days[0].isoformat(),
        "last_day": days[-1].isoformat(),
        "day_count": len(days),
        "days_without_universe": len(gaps.days_without_universe),
        "smallest_universe": min(gaps.universe_sizes.values()),
        "stocks_without_security_group": len(gaps.unknown_groups),
        "limit": MAX_GAP_SHARE,
        "inputs_over_limit": over,
        "alphas_to_measure_separately": separate,
        "alphas_to_measure_together": together,
        "inputs": inputs,
        "early_data": None if gaps.early_data is None else gaps.early_data.to_document(),
    }


def _share(share: GapShare) -> dict[str, object]:
    return {
        "share": round(share.share, 6),
        "reasons": {reason.value: round(value, 6) for reason, value in share.reasons.items()},
    }


def main(arguments: Sequence[str] | None = None) -> int:
    """명령을 실행한다. 되면 0, 잴 수 없으면 2다.

    @doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.experiments.input_gaps", description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path, help="the stored market data (read only)")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--accept-survivors-only", action="store_true", help="use early days without delisted stocks")
    parser.add_argument("--daily", action="store_true", help="also print the share of every day")
    options = parser.parse_args(arguments)
    try:
        gaps = measure_input_gaps(
            options.data_dir, options.start, options.end, accept_survivors_only=options.accept_survivors_only,
            on_progress=lambda text: print(text, file=sys.stderr, flush=True),
        )  # fmt: skip
    except (EarlyDataError, MissingMarketDataError, OSError, StorageError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(gap_document(gaps, with_days=options.daily), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
