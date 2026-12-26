"""확인이 새어 나간 횟수의 장부(leaks.jsonl)와 수만 든 요약(leaks_summary.json). 1층 확인 장부의 폴더에 둔다.

@doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
"""

import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path

from roboframework.backtest import HoldoutLedger
from roboframework.market import Market, require_aware
from roboframework.storage.files import StorageError, write_atomically

from .confirmation import (
    LEAKS_FILE,
    LEAKS_SUMMARY_FILE,
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from .exploration_slot import ExplorationBook, ExplorationSlot
from .journal import Attempt, ExperimentJournal

# 이만큼 확인하면 사람에게 알린다(R78의 추천 값).
# @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
LEAK_THRESHOLD = 10
# 에이전트 폴더 안에서, 모델 회차가 보인 실험과 돌린 판을 적는 파일(engine이 쓴다).
# @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
SHOWN_FILE = Path("runs", "model", "shown.jsonl")
_SUMMARY_FORMAT = "roboframework.leaks-summary"
_FORMAT_VERSION = 1
_CONFIRMATION, _AFTER_REVIEW = "confirmation:", "after_review:"
# 탐색 자리에서 나간 사건.
_LEFT_SEAT = frozenset({"untested", "dropped", "withdrawn"})


def update_leaks(
    layer1: Path,
    layer2: Path | None = None,
    *,
    holdout: Path | None = None,
    journal: Path | None = None,
    allocations: Path | None = None,
    agents: Path | None = None,
) -> tuple[dict[str, object], int]:
    """준 폴더들에서 장부에 없는 줄만 더하고 요약을 새로 해, 요약과 더한 줄의 수를 돌려준다.

    준 폴더가 없으면 ValueError, 확인 장부나 있는 leaks.jsonl을 읽을 수 없으면 StorageError이고 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """
    for folder in (layer1, layer2, holdout, journal, allocations, agents):
        if folder is not None and not folder.is_dir():
            raise ValueError(f"the folder {folder} does not exist")
    if agents is not None and journal is None:
        raise ValueError("the agent folder needs the journal, to tell which experiments a person made")
    if allocations is not None and layer2 is None:
        raise ValueError("the exploration slot needs the layer 2 confirmation folder")
    ledger = ConfirmationLedger(layer1)
    # 잘못 친 폴더에 새 장부를 만들지 않는다.
    ledger.require_known_files()
    with ledger.lock():
        confirmed = {1: ledger.attempts()}
        if layer2 is not None:
            confirmed[2] = ConfirmationLedger(layer2, record=PortfolioConfirmationAttempt).attempts()
        shown = None if agents is None else _read_shown(agents / SHOWN_FILE)
        lines = leak_lines(
            confirmed,
            holdout=[] if holdout is None else [item.started_at for item in HoldoutLedger(holdout, limit=1).attempts()],
            shown=shown or [],
            experiments=[] if journal is None or not shown else ExperimentJournal(journal).attempts(),
            slot=None if allocations is None else ExplorationBook(allocations).read(),
        )
        path = layer1 / LEAKS_FILE
        text, known = _read_ledger(path)
        added = {key: day for key, day in lines.items() if key not in known}
        for key, day in sorted(added.items(), key=lambda item: (item[1], item[0])):
            text += json.dumps({"day": day.isoformat(), "key": key}, sort_keys=True) + "\n"
        keys = known | added.keys()
        summary = {
            "format": _SUMMARY_FORMAT,
            "format_version": _FORMAT_VERSION,
            "confirmations": sum(key.startswith(_CONFIRMATION) for key in keys),
            "threshold": LEAK_THRESHOLD,
            "after_review": sum(key.startswith(_AFTER_REVIEW) for key in keys),
        }
        if shown is None and not summary["after_review"] and not _was_measured(layer1 / LEAKS_SUMMARY_FILE):
            summary["after_review"] = None
        if added:
            _write(path, text)
        # 앞에서 장부만 쓰고 죽었으면 여기서 맞춘다.
        _write(layer1 / LEAKS_SUMMARY_FILE, json.dumps(summary, sort_keys=True) + "\n")
    return summary, len(added)


def leak_lines(
    confirmed: Mapping[int, Sequence[ConfirmationAttempt]],
    *,
    holdout: Iterable[datetime] = (),
    shown: Iterable[Mapping[str, object]] = (),
    experiments: Iterable[Attempt] = (),
    slot: ExplorationSlot | None = None,
) -> dict[str, date]:
    """기록들에서 나오는 모든 줄(열쇠 → 날). 언제 돌려도 같은 기록이면 같다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """
    lines = {
        f"{_CONFIRMATION}{layer}:{item.candidate_id}": _korean_day(item.started_at)
        for layer, attempts in confirmed.items()
        for item in attempts
    }
    seen = [item.started_at for attempts in confirmed.values() for item in attempts] + list(holdout)
    if seen:
        first: dict[str, Attempt] = {}
        for item in sorted(experiments, key=lambda item: item.number):
            first.setdefault(item.experiment_id, item)
        for line in sorted(shown, key=lambda line: datetime.fromisoformat(str(line["at"]))):
            day = _korean_day(datetime.fromisoformat(str(line["at"])))
            for name in line["bases"]:  # type: ignore[attr-defined]
                if name not in first:
                    raise ValueError(f"the journal has no experiment {name}, which the model agent was shown")
                if _is_human(first[name]) and first[name].started_at > min(seen):
                    lines.setdefault(f"{_AFTER_REVIEW}experiment:{name}", day)
            prompt = line["prompt"]
            # 판에는 날짜만 있어, 첫 기록과 같은 날이면 뒤로 본다.
            if date.fromisoformat(prompt["written_at"]) >= _korean_day(min(seen)):  # type: ignore[index]
                lines.setdefault(f"{_AFTER_REVIEW}prompt:{prompt['version']}", day)  # type: ignore[index]
    for event in () if slot is None else slot.events:
        if event.kind in _LEFT_SEAT:
            lines[f"seat:{_candidate(event.name, confirmed[2])}:{event.day.isoformat()}"] = event.day
    return lines


def report_leaks(layer1: Path, layer2: Path | None) -> None:
    """확인 명령이 끝날 때 확인의 줄을 더한다. 못 하면 표준 오류에 알리기만 한다. 문턱에 이르렀으면 그것도 알린다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """
    try:
        # 없는 2층 폴더는 표시를 새로 할 때 이미 알렸다.
        summary, _ = update_leaks(layer1, layer2 if layer2 is not None and layer2.is_dir() else None)
    except (OSError, StorageError, ValueError) as error:
        print(f"warning: the leak ledger was not updated, run leak-ledger: {error}", file=sys.stderr)
        return
    if summary["confirmations"] >= LEAK_THRESHOLD:  # type: ignore[operator]
        print(
            f"warning: {summary['confirmations']} confirmations have been run (the threshold is {LEAK_THRESHOLD}); "
            "decide whether 2016-2019 can still be trusted",
            file=sys.stderr,
        )


def _is_human(attempt: Attempt) -> bool:
    return attempt.proposed_by != "homework" and not attempt.proposed_by.startswith("agent.")


def _candidate(name: str, confirmed: Sequence[ConfirmationAttempt]) -> str:
    """탐색 자리의 이름의 후보 ID. 한 번 줄에 선 이름은 다시 쓰지 못하므로 통과한 확인은 하나다."""
    found = [
        item.candidate_id
        for item in confirmed
        if isinstance(item, PortfolioConfirmationAttempt)
        and item.passed
        and item.is_counted
        and item.portfolio.get("name") == name
    ]
    if len(found) != 1:
        raise ValueError(f"the layer 2 ledger has {len(found)} passed confirmations named {name}, not one")
    return found[0]


def _read_shown(path: Path) -> list[dict[str, object]] | None:
    """모델 회차가 보인 것들. 파일이 없으면 None(engine이 아직 적지 않음)이다."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    found = []
    # 줄바꿈으로 끝나지 않은 마지막 줄은 지금 쓰는 중이거나 쓰다 만 것이다.
    for line in text.split("\n")[:-1]:
        try:
            item = json.loads(line)
            require_aware(datetime.fromisoformat(item["at"]), "at")
            date.fromisoformat(item["prompt"]["written_at"])
            if type(item["prompt"]["version"]) is not int:
                raise ValueError("version")
            if not isinstance(item["bases"], list) or not all(isinstance(name, str) for name in item["bases"]):
                raise ValueError("bases")
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ValueError(f"{path} has a wrong line: {type(error).__name__}") from None
        found.append(item)
    return found


def _read_ledger(path: Path) -> tuple[str, set[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "", set()
    try:
        if text and not text.endswith("\n"):
            raise ValueError("the last line is cut")
        keys = set()
        for line in text.splitlines():
            item = json.loads(line)
            date.fromisoformat(item["day"])
            if item.keys() != {"day", "key"} or not isinstance(item["key"], str):
                raise ValueError("unknown keys")
            keys.add(item["key"])
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        raise StorageError(f"cannot read the leak ledger {path}: {error}") from error
    return text, keys


def _was_measured(path: Path) -> bool:
    """앞의 요약에 after_review의 수가 있으면 참. 요약은 다시 만들 수 있어 깨졌으면 없는 것으로 본다."""
    try:
        return isinstance(json.loads(path.read_text(encoding="utf-8"))["after_review"], int)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False


def _write(path: Path, text: str) -> None:
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _korean_day(moment: datetime) -> date:
    return moment.astimezone(Market.KR.timezone).date()
