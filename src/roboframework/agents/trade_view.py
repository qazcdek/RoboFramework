"""운용 에이전트의 평가 보기(18.13): 사람이 이름을 고정해 둔 목록과 자기 제안의 결과만으로 `views/trade.json`을 쓴다.

시도 기록과 운용 시도 기록의 폴더를 훑지 않는다. 여는 것은 목록에 적힌 번호와 자기 제안의 처리 표시에 적힌 번호뿐이다.
그래서 다른 시도, 확인, 홀드아웃, 탐색 자리, 매매 관문이 있으나 없으나 보기가 같다.

@doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
"""

import datetime as dt
import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json, read_lines
from roboframework.agents.model_view import (
    FIRST_OPEN_DAY,
    HISTORY_COUNT,
    SAME_AFTER_RUN,
    ModelAttempt,
    is_open_attempt,
    quarter_of,
    read_attempt,
    reason_parts,
)
from roboframework.agents.paths import AgentPaths
from roboframework.agents.proposals import MarkState, Proposal, week_of
from roboframework.agents.trade import (
    MAX_PORTFOLIOS,
    PLAN_FILE,
    SIMPLE_RULES,
    TRADE_VIEW_FORMAT,
    TRADE_VIEW_NAME,
    WEEKLY_TRADE_TRIALS,
    allowed_choices,
    normal_setting,
    own_proposals,
    prediction_name,
    trial_name,
    weekly_shares,
)
from roboframework.agents.view import clean_value, write_view

# 사람이 적는 고정한 목록(`<에이전트 폴더>/trade_lists.json`)과 그 모양.
# @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
TRADE_LISTS_NAME = "trade_lists.json"
# @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
TRADE_LISTS_FORMAT = "roboframework.trade-lists"
# 보기의 `trials`의 수(18.2).
# @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
MAX_TRIALS = 10
_PREDICTION = re.compile(r"p-[0-9a-f]{12}")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_LIST_LIMIT = 40
_LISTS_MAX_BYTES = 256 * 1024
_RECORD_MAX_BYTES = 64 * 1024 * 1024
_YEAR_DAYS = 252


class TradeListsError(AgentFileError):
    """고정한 목록을 쓸 수 없다. code는 `lists_missing`(없음), `lists_broken`(모양이 틀림), `no_predictions`(이번 분기에
    빌릴 수 있는 예측이 하나도 없음)이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"the trade lists cannot be used: {code}")
        self.code = code


@dataclass(frozen=True)
class TradeLists:
    """고정한 목록: 포트폴리오(`name`, `choice`, `current`, `attempt`)와 예측을 빌릴 시도 번호들.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """

    portfolios: tuple[Mapping[str, Any], ...]
    predictions: tuple[int, ...]


def read_trade_lists(paths: AgentPaths) -> TradeLists:
    """TRADE_LISTS_NAME을 읽는다. 전략 파일은 지금의 읽기 함수(experiments의 PortfolioChoice)로 본다. `current`는
    1~MAX_PORTFOLIOS개여야 한다. 없거나 모양이 틀리면 TradeListsError.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    from roboframework.experiments.portfolio_choice import PortfolioChoice

    try:
        content = read_json(paths.root / TRADE_LISTS_NAME, _LISTS_MAX_BYTES)
    except AgentFileError:
        raise TradeListsError("lists_broken") from None
    if content is None:
        raise TradeListsError("lists_missing")
    try:
        if set(content) != {"format", "format_version", "portfolios", "predictions"} or \
                (content["format"], content["format_version"]) != (TRADE_LISTS_FORMAT, 1):
            raise ValueError("wrong shape")
        portfolios = []
        for item in content["portfolios"]:
            if not set(item) <= {"name", "choice", "current", "attempt"} or not _NAME.fullmatch(item["name"]) or \
                    not isinstance(item["current"], bool) or not _is_number(item.get("attempt"), optional=True):
                raise ValueError("wrong portfolio")
            portfolios.append({**item, "choice": PortfolioChoice.from_document(item["choice"]).to_document()})
        predictions = tuple(content["predictions"])
        if len({item["name"] for item in portfolios}) != len(portfolios) or len(portfolios) > _LIST_LIMIT or \
                not 1 <= sum(item["current"] for item in portfolios) <= MAX_PORTFOLIOS or \
                not all(_is_number(number) for number in predictions) or not predictions or \
                len(set(predictions)) != len(predictions) or len(predictions) > _LIST_LIMIT:
            raise ValueError("wrong lists")
    except (TypeError, ValueError, KeyError, AttributeError):
        raise TradeListsError("lists_broken") from None
    return TradeLists(tuple(portfolios), predictions)


def _is_number(value: object, *, optional: bool = False) -> bool:
    return (optional and value is None) or (isinstance(value, int) and not isinstance(value, bool)
                                            and 0 < value < 1_000_000)


def usable_predictions(journal_dir: Path, lists: TradeLists, now: dt.datetime) -> list[ModelAttempt]:
    """목록의 번호 가운데 지금 빌릴 수 있는 것: 성공했고 2021-01-04 뒤만 검증한 이번 분기의 실험(`allocate`가 다른
    분기의 예측을 받지 않음). 확인 장부는 보지 않는다. 같은 실험이 둘이면 앞의 것만. 하나도 없으면
    TradeListsError(`no_predictions`).

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    found: dict[str, ModelAttempt] = {}
    for number in lists.predictions:
        attempt = read_attempt(journal_dir, number)
        if attempt is not None and is_open_attempt(attempt, frozenset()) and attempt.quarter == quarter_of(now):
            found.setdefault(attempt.experiment_id, attempt)
    if not found:
        raise TradeListsError("no_predictions")
    return list(found.values())


def trial_values(result: object) -> dict[str, Any] | None:
    """운용 시도의 결과(`result.json`의 `result`)에서 18.3의 값: 날 수, 비용 뒤 연 수익률, 샤프, 최대 하락, 회전율,
    현금보다의 차이(한 해)와 그 t값(묶음 오차), 지수보다의 t값(정보 비율 × √(날 수 ÷ 252)). 2021-01-04 앞의 날이 들거나
    2020년 앞의 자료를 썼거나 값이 없으면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    if not isinstance(result, Mapping) or result.get("early_data") is not None:
        return None
    found = result.get("allocation")
    if not isinstance(found, Mapping):
        return None
    try:
        if dt.date.fromisoformat(str(found.get("start"))) < FIRST_OPEN_DAY:
            return None
    except ValueError:
        return None
    metrics, cash, days = found.get("metrics"), found.get("net_return"), found.get("day_count")
    if not isinstance(metrics, Mapping) or not isinstance(cash, Mapping) or not _is_number(days):
        return None
    mean, error = _finite(cash.get("mean")), _finite(cash.get("error"))
    ratio = _finite(metrics.get("information_ratio"))
    return {"days": days, **{name: _finite(metrics.get(name)) for name in ("annual_return", "sharpe", "max_drawdown",
                                                                          "turnover")},
            "over_cash": None if mean is None else mean * _YEAR_DAYS,
            "t_cash": None if mean is None or error is None or error <= 0 else mean / error,
            "t_index": None if ratio is None else ratio * math.sqrt(int(days) / _YEAR_DAYS)}  # type: ignore[call-overload]


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _portfolio_values(journal_dir: Path, item: Mapping[str, Any]) -> dict[str, Any] | None:
    # 목록에 적힌 전략 시도의 검증 구간 값(2층). 같은 전략 파일의 성공한 시도이고 2021-01-04 뒤만 쟀을 때만.
    if item.get("attempt") is None:
        return None
    try:
        folder = journal_dir / f"{item['attempt']:06d}"
        proposal = read_json(folder / "proposal.json", _RECORD_MAX_BYTES)
        result = read_json(folder / "result.json", _RECORD_MAX_BYTES)
        whole = result["result"]["strategies"]["whole"]  # type: ignore[index]
        run = whole["strategy"]
        if proposal["experiment"]["choice"] != item["choice"] or result["status"] != "succeeded" or \
                proposal.get("early_data") is not None or result["result"].get("early_data") is not None or \
                dt.date.fromisoformat(whole["start"]) < FIRST_OPEN_DAY:
            return None
        return {"annual_return": _finite(run["metrics"].get("annual_return")),
                "max_drawdown": _finite(run["metrics"].get("max_drawdown")),
                "adjusted_sharpe": _finite(run.get("adjusted_sharpe")), "annual_cost": _finite(run.get("annual_cost"))}
    except (AgentFileError, KeyError, TypeError, ValueError, AttributeError):
        return None


@dataclass(frozen=True)
class _OwnTrial:
    """자기 제안 하나와 지금까지의 결과. 빌린 예측을 모르면 prediction이, 설정을 읽지 못하면 setting_id가 빈 글이다."""

    number: int
    proposal: Proposal
    state: str | None
    week: str | None
    at: dt.datetime | None
    kind: str
    group: str | None
    prediction: str
    setting: Mapping[str, Any]
    setting_id: str
    ran: bool
    values: Mapping[str, Any] | None
    folder: Path | None

    @property
    def name(self) -> str:
        return trial_name(self.prediction, self.setting_id)

    @property
    def score(self) -> float:
        # 현금과 지수보다의 t값 가운데 작은 것. 하나라도 잴 수 없으면 맨 뒤.
        found = [(self.values or {}).get(key) for key in ("t_cash", "t_index")]
        return -math.inf if None in found else min(float(value) for value in found)  # type: ignore[arg-type]


def _prediction_of(proposal: Proposal, journal_dir: Path) -> str:
    # 제안 파일의 까닭 글에 적힌 이름이 먼저다. 시도 기록을 읽을 수 있는지가 보기를 바꾸지 않는다.
    for word in proposal.reason.split()[2:-2]:
        if _PREDICTION.fullmatch(word):
            return word
    number = proposal.file.get("prediction")
    source = read_attempt(journal_dir, number) if _is_number(number) else None  # type: ignore[arg-type]
    return "" if source is None else prediction_name(source.experiment_id)


def _own_trials(paths: AgentPaths, journal_dir: Path, allocation_dir: Path) -> list[_OwnTrial]:
    found = []
    for number, proposal, mark in own_proposals(paths):
        try:
            setting, setting_id = normal_setting(proposal.file["setting"])
        except (KeyError, TypeError, ValueError):  # ProposalProblem 포함. 몫에는 센다.
            setting, setting_id = {}, ""
        mark = mark or {}
        state = mark.get("state")
        folder = values = None
        entry = (mark.get("result") or {}).get("allocation") if state == MarkState.DONE else None
        if _is_number(entry):
            folder = allocation_dir / f"{entry:06d}"
            try:
                record = read_json(folder / "result.json", _RECORD_MAX_BYTES)
            except AgentFileError:
                record = None
            values = trial_values(record.get("result")) if isinstance(record, Mapping) else None
        kind, group, _ = reason_parts(proposal.reason)
        try:
            at = dt.datetime.fromisoformat(str(mark.get("at")))
        except ValueError:
            at = None
        found.append(_OwnTrial(
            number=number, proposal=proposal, state=state, week=mark.get("week"), at=at, kind=kind, group=group,
            prediction=_prediction_of(proposal, journal_dir), setting=setting, setting_id=setting_id,
            ran=state in (MarkState.STARTED, MarkState.DONE) or bool(mark.get("was_started")), values=values,
            folder=folder))
    return found


def _ranked(trials: Sequence[_OwnTrial], now: dt.datetime) -> list[_OwnTrial]:
    """잰 자기 시도를 score가 큰 차례로. 같은 시도는 한 번만. 지난 분기의 끝마다 그때까지 끝난 것의 맨 위 하나를 뺀다."""
    measured = {trial.name: trial for trial in trials if trial.values is not None and trial.at is not None
                and trial.prediction and trial.setting.get("rule") in SIMPLE_RULES}
    left = sorted(((trial, quarter_of(trial.at)) for trial in measured.values() if trial.at is not None),
                  key=lambda pair: (-pair[0].score, pair[0].name))
    for quarter in sorted({ended for _, ended in left if ended < quarter_of(now)}):
        top = next((pair for pair in left if pair[1] <= quarter), None)
        if top is not None:
            left.remove(top)
    return [trial for trial, _ in left]


def _returns(folder: Path | None) -> dict[str, float]:
    if folder is None:
        return {}
    try:
        lines = read_lines(folder / "lines.jsonl", _RECORD_MAX_BYTES)
    except AgentFileError:
        return {}
    return {str(line["day"]): float(line["daily_return"]) for line in lines
            if _finite(line.get("daily_return")) is not None and str(line.get("day")) >= FIRST_OPEN_DAY.isoformat()}


def _same_account(one: _OwnTrial, other: _OwnTrial) -> bool:
    # 두 시도의 계좌의 날마다 수익의 상관이 SAME_AFTER_RUN 이상인가(18.4). 잴 수 없으면 아니다.
    left, right = _returns(one.folder), _returns(other.folder)
    days = sorted(set(left) & set(right))
    if len(days) < 3:
        return False
    a, b = [left[day] for day in days], [right[day] for day in days]
    mean_a, mean_b = sum(a) / len(a), sum(b) / len(b)
    spread = math.sqrt(sum((x - mean_a) ** 2 for x in a) * sum((y - mean_b) ** 2 for y in b))
    return spread > 0 and sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True)) / spread \
        >= SAME_AFTER_RUN


def _remaining(trials: Sequence[_OwnTrial], ranked: Sequence[_OwnTrial], now: dt.datetime,
               weekly: int) -> dict[str, int]:
    """이번 주에 남은 몫. 이번 주에 돈 것과 이번 주에 내고 아직 돌지 않은 것을 쓴 것으로 센다. 지난주의 멀리 가운데
    가장 좋은 시도와 계좌가 거의 같은 것의 수만큼 멀리를 채운다."""
    this_week, last_week = week_of(now), week_of(now - dt.timedelta(days=7))
    used = {"near": 0, "far": 0}
    refill = 0
    for trial in trials:
        waiting = trial.state is None and week_of(trial.proposal.submitted_at) == this_week
        if waiting or (trial.ran and trial.week == this_week):
            used[trial.kind] += 1
        if trial.kind == "far" and trial.state == MarkState.DONE and trial.week == last_week:
            best = next((item for item in ranked if item.name != trial.name), None)
            refill += best is not None and _same_account(trial, best)
    shares = weekly_shares(weekly=weekly, far_refill=refill)
    room = max(0, weekly - sum(used.values()))  # 한쪽이 제 몫을 넘었어도(몫이 바뀐 주) 합은 weekly를 넘지 않는다.
    far = min(room, max(0, shares["far"] - used["far"]))
    return {"near": min(room - far, max(0, shares["near"] - used["near"])), "far": far}


def _plan(paths: AgentPaths) -> tuple[dict[int, Mapping[str, Any]], dict[Any, Any]]:
    # 계획(`runs/trade/<번호>/plan.jsonl`)의 제안 줄과 보기마다의 메모.
    lines: dict[int, Mapping[str, Any]] = {}
    notes = {}
    for file in sorted(paths.runs_dir("trade").glob(f"*/{PLAN_FILE}")):
        try:
            rows = read_lines(file, _RECORD_MAX_BYTES)
        except AgentFileError:
            continue
        for row in rows:
            if row.get("type") == "proposal" and _is_number(row.get("number")):
                lines[row["number"]] = row
            elif row.get("type") == "notes":
                notes[row.get("view_sha256")] = row.get("notes")
    return lines, notes


def build_trade_view(paths: AgentPaths, journal_dir: Path, *, now: dt.datetime, weekly: int) -> dict[str, Any]:
    """보기 하나를 만든다(쓰지 않음). 규칙은 늘 학습이 없는 것뿐이다(`allowed_choices(grpo_open=False)`). S64의 표시는
    읽지 않는다. 목록을 쓸 수 없으면 TradeListsError.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    from roboframework.experiments.portfolio_choice import PortfolioChoice

    if now.utcoffset() is None:
        raise ValueError("now must be an aware datetime")
    lists = read_trade_lists(paths)
    predictions = usable_predictions(journal_dir, lists, now)
    own = _own_trials(paths, journal_dir, journal_dir.parent / "allocations")
    ranked = _ranked(own, now)
    plan, notes = _plan(paths)
    history = []
    for trial in own[-HISTORY_COUNT:]:
        line = plan.get(trial.number, {})
        history.append({
            "kind": trial.kind, "group": trial.group, "prediction": trial.prediction or None, "base": line.get("base"),
            "changes": line.get("changes"), "notes": notes.get(line.get("view_sha256")),
            "result": None if trial.state in (None, MarkState.STARTED) else {"status": str(trial.state),
                                                                            "values": trial.values}})
    return clean_value({
        "format": TRADE_VIEW_FORMAT, "format_version": 2, "created_at": now.isoformat(),
        "trials": [{"name": trial.name, "line": "rules", "rank": rank, "prediction": trial.prediction,
                    "setting": trial.setting, "values": trial.values}
                   for rank, trial in enumerate(ranked[:MAX_TRIALS], start=1)],
        "portfolios": [{"name": item["name"], "choice": item["choice"], "current": item["current"],
                        "uses_prediction": PortfolioChoice.from_document(item["choice"]).build(1).uses_forecast,
                        "open": _portfolio_values(journal_dir, item)} for item in lists.portfolios],
        "predictions": [{"name": prediction_name(item.experiment_id), "number": item.number, "gate1": item.gate1}
                        for item in predictions],
        "history": history,
        "state": {"remaining": _remaining(own, ranked, now, weekly)},
        "allowed": allowed_choices(grpo_open=False),
        "checks": {"open_trials": sorted([trial.prediction, trial.setting_id] for trial in own
                                         if trial.state in (None, MarkState.STARTED, MarkState.DONE))},
    })


def write_trade_view(paths: AgentPaths, journal_dir: Path, *, now: dt.datetime,
                     weekly: int = WEEKLY_TRADE_TRIALS) -> tuple[dict[str, Any], str]:
    """build_trade_view의 보기를 `views/trade.json`에 쓴다. 보기와, 자식에게 넘길 그 파일의 SHA-256.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    view = build_trade_view(paths, journal_dir, now=now, weekly=weekly)
    write_view(paths, TRADE_VIEW_NAME, view)
    return view, hashlib.sha256((paths.views_dir / f"{TRADE_VIEW_NAME}.json").read_bytes()).hexdigest()
