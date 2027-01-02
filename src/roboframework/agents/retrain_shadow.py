"""함께 굴리기(5.2): 개장일 저녁마다 쓰는 모델과 이번 달의 후보, 더해진 모델이 있으면 이전 모델을 `shadow-targets` 명령 하나로 굴려
비중을 날마다 적게 한다. 주문도 성과도 없다. 기록은 달 끝의 판정이 읽는다.

@doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
"""

import datetime as dt
import json
import os
import re
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.agents.execute import ChildResult
from roboframework.agents.retrain_child import Learner, call_child, hold_compute
from roboframework.agents.retrain_judge import day_targets
from roboframework.agents.retrain_live import LiveUnknown, as_pointer, live_model
from roboframework.agents.retrain_pointer import Pointer, read_pointer
from roboframework.agents.retrain_state import SHADOW_MODELS, MonthState, RetrainPlaces

# 모델 하나를 굴리는 데 남아 있어야 하는 시간(초). 목표 명령을 잰 값은 약 4분 20초다.
# @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
MODEL_SECONDS = 5 * 60
_REASON = re.compile(r"[a-z_]{1,40}")


def models_to_roll(places: RetrainPlaces, pointer: Pointer, state: MonthState | None, day: dt.date,
                   live: Pointer | None = None) -> list[tuple[Path, str]]:
    """day에 쓰는 모델과 함께 굴릴 정책의 폴더와 지문: 검사한 다음 거래일부터의 이번 달 후보와, 더해진 모델이 있으면 이전 모델.
    실전이 함께 도는 달이면 이전 모델은 실전의 모델(live)이고 늘 준다. 가리키는 파일이 day 뒤부터 쓰이는 것이면 그날 쓴 모델이 아니므로 없다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    if pointer.used_from > day.isoformat():
        return []
    found = {}
    if state is not None and state.stage == "checked" and state.check is not None and state.test_id == pointer.test_id and \
            state.check["on"] < day.isoformat():
        found[state.check["fingerprint"]] = places.work(state.month) / "deploy"
    earlier = live if live is not None else pointer.previous if pointer.stage == "added" else None
    if earlier is not None:
        found.setdefault(earlier.fingerprint, places.live / "policies" / earlier.policy)
    found.pop(pointer.fingerprint, None)  # 쓰는 모델은 명령이 가리키는 파일에서 읽는다.
    return [(folder, fingerprint) for fingerprint, folder in found.items()]


def shadow_command(places: RetrainPlaces, day: dt.date, models: Sequence[tuple[Path, str]],
                   targets: Mapping[str, Any] | None) -> list[str] | str:
    """부를 명령 `shadow-targets`. targets는 매매 서비스가 남긴 그날 목표의 사본(없으면 None)이고, 1층의 길이와 다시 배우는 간격을
    거기서 읽는다. 모든 날로 배운 1층인데 장부의 폴더를 모르면 `ledgers_missing`.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    argv = [
        sys.executable, "-m", "roboframework.experiments", "shadow-targets", "--date", day.isoformat(),
        "--policy-pointer", str(places.live), "--shadow-dir", str(places.root / "shadow"),
        "--models-dir", str(places.work(f"{day:%Y-%m}") / SHADOW_MODELS),
        "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir), "--settings", str(places.settings_file),
        "--allocation-dir", str(places.allocation_dir), "--market-holidays", str(places.holidays_file),
    ]
    for folder, fingerprint in models:
        argv += ["--policy", str(folder), fingerprint]
    allocation, history = ((targets or {}).get(name) for name in ("allocation", "full_history"))
    if isinstance(allocation, Mapping) and allocation.get("source") == "deployed" and type(allocation.get("retrain_days")) is int:
        argv += ["--retrain-days", str(allocation["retrain_days"])]
    if isinstance(history, Mapping) and history.get("used") == "full":
        if places.confirmation_dir is None or places.holdout_dir is None:
            return "ledgers_missing"
        argv += ["--full-history", "--confirmation-dir", str(places.confirmation_dir), "--holdout-dir", str(places.holdout_dir)]
    return argv


def roll_models(places: RetrainPlaces, state: MonthState | None, day: dt.date, *, env: Mapping[str, str], learner: Learner,
                now: Callable[[], dt.datetime], sleep: Callable[[float], None], until: dt.datetime, memory: Callable[[], int],
                least_memory: int) -> str | None:
    """개장일 day의 모델들을 until까지 한 번 굴린다. state는 이번 달의 상태다. 다 적었으면 `ok`, 굴릴 것이 없으면 None, 아니면 그날이
    빠진 까닭이다. 가리키는 파일은 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
    """
    pointer = read_pointer(places)
    models = [] if pointer is None else models_to_roll(places, pointer, state, day, _live(places, pointer, now()))
    if not models:
        return None
    argv = shadow_command(places, day, models, day_targets(places, day))
    if isinstance(argv, str):
        return argv
    month = f"{day:%Y-%m}"
    result: ChildResult | None = None
    while result is None or result.killed == "stopped":  # 숙제에 비켜 주었으면 다시 기다려 남은 모델을 잇는다.
        held = hold_compute(places, until, now, sleep)
        if isinstance(held, str):
            return held
        try:
            if now() + dt.timedelta(seconds=MODEL_SECONDS * (1 + len(models))) > until:
                return "no_time"
            if memory() < least_memory:
                return "low_memory"
            result = call_child(places, month, learner, argv, env, held, until, now)
        finally:
            os.close(held)
        if result is None:
            return "child_running"
    if result.killed is not None:
        return result.killed
    if result.returncode == 0:
        return "ok"
    if result.returncode == 2:
        # 깨진 1층 모델이 남아 있으면 날마다 같은 거절이다. 우리만 쓰는 폴더라 지우고 다음 날 새로 배운다.
        shutil.rmtree(places.work(month) / SHADOW_MODELS, ignore_errors=True)
        return "refused"
    return _reason(result.output) if result.returncode in (3, 4) else "crashed"


def _live(places: RetrainPlaces, pointer: Pointer, at: dt.datetime) -> Pointer | None:
    """실전이 함께 도는 달이면 실전의 모델. 모르면 None이라 앞의 것(`previous`)을 굴린다. 알리는 것은 바꾸기가 한다."""
    try:
        live = live_model(places, pointer)
        return None if live is None else as_pointer(places, pointer, live, at=at, used_from=at.date())
    except LiveUnknown:
        return None


def _reason(output: str) -> str:
    try:
        reason = json.loads(output)["reason"]
        return reason if _REASON.fullmatch(reason) else "crashed"
    except (KeyError, TypeError, ValueError):
        return "crashed"
