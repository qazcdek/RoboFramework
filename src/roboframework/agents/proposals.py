"""제안 파일과 처리 표시, 제안 실행기의 한 바퀴(부를 수 있는 것, 한 주 상한, 죽은 뒤 이어 하기).

제안 실행기는 LLM이 없는 믿는 코드다. 실제로 `screen`·`run`·`allocate`를 부르는 것은 넘겨받은 executor이고(10절의 단계 9),
여기서는 무엇을 언제 한 번만 부르는지를 정한다.

@doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
"""

import datetime as dt
import enum
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from roboframework.agents.cards import CardStore, Choice
from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import create_json, read_json, write_json
from roboframework.agents.paths import RANDOM_PROPOSER, AgentPaths, check_folders
from roboframework.agents.settings import AgentSettings

# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
PROPOSAL_FORMAT = "roboframework.agent-proposal"
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
MARK_FORMAT = "roboframework.agent-proposal-mark"
# 제안 하나와 표시 하나의 크기 한도.
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
PROPOSAL_MAX_BYTES = 1024 * 1024
# 제안을 쓰는 에이전트.
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
PROPOSING_AGENTS = ("convert", "model", RANDOM_PROPOSER, "trade")
# executor가 같은 제안에서 이만큼 실패하면 failed로 닫는다.
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
EXECUTE_ATTEMPTS = 3
# 운용 시도(GRPO)를 창의 끝에서 멈추고 이은 수가 이만큼을 넘으면 failed로 닫는다(18.11). 40시간 상한을 가장 짧은
# 창(개장일 밤 몇 시간)으로 나눈 것에 넉넉히 더한 값이다.
# @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
MAX_PAUSES = 30
_KST = dt.timezone(dt.timedelta(hours=9))
_NAME = re.compile(r"([0-9]{6})\.json")
_PARENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_CARD_ID = re.compile(r"c-[0-9a-f]{16}")
_TOOL_ID = re.compile(r"[0-9a-f]{64}")
# 제안의 파일에 있으면 거절하는 칸 이름. 이름을 `_`·`-`·빈칸·대문자 앞에서 낱말로 나누어 본다(`direction`은 막지 않음).
_FORBIDDEN_WORDS = frozenset({"dir", "dirs", "directory", "path", "paths", "file", "files", "folder", "folders",
                              "journal", "journals", "ledger", "ledgers", "deploy", "deployment", "holdout",
                              "confirm", "confirmation"})
# 낱말을 붙여 쓴 이름에서 찾는 조각.
_FORBIDDEN_JOINED = ("earlystart", "holdout", "confirm", "policytest", "allocationtrial")
# 낱말을 붙여 쓴 이름의 끝(`datapath`, `outdir`).
_FORBIDDEN_ENDINGS = ("dir", "dirs", "path", "paths", "file", "files", "folder", "folders", "journal", "ledger")
# 검사 제안의 파일에 둘 수 있는 맨 위 칸(experiments.screening의 칸과 같음). 실험과 운용 시도는 지금의 읽기 함수가
# 9단계에서 칸을 본다.
_SCREENING_KEYS = frozenset({"format", "format_version", "alphas", "target", "make_pairs"})
# 경로로 보이는 값(절대 경로, 홈, 위 폴더, 윈도 경로).
_PATH_VALUE = re.compile(r"^\s*(/|~|\.\.?(/|\\|$)|[A-Za-z]:[\\/]|\\\\)|(^|[/\\])\.\.([/\\]|$)")
# 표시의 시각이 지금보다 이만큼 넘게 앞서면 믿지 않는다(사람에게 남김).
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
FUTURE_TOLERANCE = dt.timedelta(days=1)
_TEXT_LIMIT = 400
# 열린 구간의 첫해(2020-01-02~2020-12-30)의 거래일 수. 워크포워드는 열린 구간의 첫날부터 학습을 놓으므로, 학습 일 수와
# 예측 기간의 합이 이 이상이면 첫 검증일이 2021-01-04 뒤다(17.2, Backtest.md 6.2).
# @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
DAYS_BEFORE_OPEN = 248


class ProposalKind(enum.StrEnum):
    """제안의 종류. 이 셋뿐이다(확인, 견딤, `policy-test`, `deploy-policy`, 홀드아웃을 부르는 종류는 없다).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    SCREENING = "screening"
    EXPERIMENT = "experiment"
    ALLOCATION = "allocation"


# 종류마다 부르는 지금의 명령.
# @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
COMMANDS: Mapping[ProposalKind, str] = {
    ProposalKind.SCREENING: "screen",
    ProposalKind.EXPERIMENT: "run",
    ProposalKind.ALLOCATION: "allocate",
}


class MarkState(enum.StrEnum):
    """처리 표시의 상태. started는 executor를 부르기 직전에 쓰고, 나머지는 끝난 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    STARTED = "started"
    DONE = "done"
    REFUSED = "refused"
    FAILED = "failed"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Proposal:
    """제안 하나(3.4). file은 지금의 파일 모양 그대로이고 실제 검사는 지금의 읽기 함수가 한다(단계 9).

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    kind: ProposalKind
    file: Mapping[str, Any]
    reason: str
    proposed_by: str
    submitted_at: dt.datetime
    parent: str | None = None
    card_ids: tuple[str, ...] = ()
    tool_ids: tuple[str, ...] = ()
    # 낸 때의 판과 지문(모델 에이전트, 무작위 제안기). 성적표의 팔이 여기서 나온다.
    version: int | None = None
    prompt_sha256: str | None = None

    def __post_init__(self) -> None:
        ProposalKind(self.kind)
        if not isinstance(self.file, Mapping):
            raise ValueError("file must be an object")
        if self.kind is ProposalKind.SCREENING and self.file.get("format") != "roboframework.screening":
            raise ValueError("a screening proposal must hold a screening file")
        if not isinstance(self.reason, str) or not self.reason.strip() or len(self.reason) > _TEXT_LIMIT:
            raise ValueError(f"reason must be text of 1 to {_TEXT_LIMIT} characters")
        if self.proposed_by not in {f"agent.{name}" for name in PROPOSING_AGENTS}:
            raise ValueError("proposed_by must be agent.convert, agent.model, agent.random or agent.trade")
        if not isinstance(self.submitted_at, dt.datetime) or self.submitted_at.utcoffset() is None:
            raise ValueError("submitted_at must be an aware datetime")
        if self.parent is not None and (not isinstance(self.parent, str) or not _PARENT.fullmatch(self.parent)
                                        or ".." in self.parent):
            raise ValueError("parent must be a short ID that does not start with '-' or hold '..'")
        if any(not isinstance(value, str) or not _CARD_ID.fullmatch(value) for value in self.card_ids):
            raise ValueError("card_ids must be c- and 16 hex digits")
        if any(not isinstance(value, str) or not _TOOL_ID.fullmatch(value) for value in self.tool_ids):
            raise ValueError("tool_ids must be SHA-256 hex digests")
        if self.version is not None and (type(self.version) is not int or not 1 <= self.version <= 999_999):
            raise ValueError("version must be a whole number from 1 to 999999")
        if self.prompt_sha256 is not None and (not isinstance(self.prompt_sha256, str)
                                               or not _TOOL_ID.fullmatch(self.prompt_sha256)):
            raise ValueError("prompt_sha256 must be a SHA-256 hex digest")

    def to_record(self) -> dict[str, Any]:
        """파일에 쓸 내용.

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        return {
            "format": PROPOSAL_FORMAT, "format_version": 1, "kind": str(self.kind), "file": dict(self.file),
            "reason": self.reason, "parent": self.parent, "card_ids": list(self.card_ids),
            "tool_ids": list(self.tool_ids), "proposed_by": self.proposed_by,
            "submitted_at": self.submitted_at.isoformat(),
            # 없으면 칸도 없다. 앞에 쓴 제안의 지문(proposal_tag)이 바뀌지 않는다.
            **{name: value for name in ("version", "prompt_sha256") if (value := getattr(self, name)) is not None},
        }


def proposal_from_record(record: Any) -> Proposal:
    """파일의 내용을 검사해 Proposal로. 판, 모르는 칸, 종류, 모양이 틀리면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    keys = {"format", "format_version", "kind", "file", "reason", "parent", "card_ids", "tool_ids",
            "proposed_by", "submitted_at", "version", "prompt_sha256"}
    if not isinstance(record, dict) or record.get("format") != PROPOSAL_FORMAT or record.get("format_version") != 1:
        raise ValueError("not an agent proposal of version 1")
    if set(record) - keys:
        raise ValueError(f"unknown keys {sorted(set(record) - keys)}")
    try:
        return Proposal(
            kind=ProposalKind(record["kind"]), file=record["file"], reason=record["reason"],
            proposed_by=record["proposed_by"], submitted_at=dt.datetime.fromisoformat(record["submitted_at"]),
            parent=record.get("parent"), card_ids=tuple(_list(record.get("card_ids", []))),
            tool_ids=tuple(_list(record.get("tool_ids", []))),
            version=record.get("version"), prompt_sha256=record.get("prompt_sha256"),
        )
    except (KeyError, TypeError) as error:
        raise ValueError(f"a proposal is missing or has a wrong field: {type(error).__name__}") from None


def refusal(proposal: Proposal) -> str | None:
    """한 주 상한과 상관없이 돌리지 않는 까닭. 에이전트 제안의 검사 파일은 `make_pairs`가 거짓이어야 한다(3.4.1).
    검사 파일의 맨 위 칸은 지금의 검사 파일의 다섯 칸뿐이다. 파일의 어느 깊이에든 이름의 낱말(`_`·`-`·대문자로
    나눔)이 `dir`, `path`, `file`, `folder`, `journal`, `ledger`, `deploy`, `holdout`, `confirm` 따위이거나, 붙여 쓴
    이름에 `earlystart`, `holdout`, `confirm`, `policytest`, `allocationtrial`이 들거나 `dir`, `path`, `file`,
    `folder`, `journal`, `ledger`로 끝나는 칸이 있거나, 어떤 이름 아래든 경로로 보이는 값(절대 경로, `~`, `..`,
    윈도 경로)이 있으면 `forbidden_field`다. 실험 제안의 첫 검증일이 2021-01-04 앞일 수 있으면 `before_open`이다
    (before_open).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    if proposal.kind is ProposalKind.SCREENING and proposal.file.get("make_pairs") is not False:
        return "make_pairs"
    if proposal.kind is ProposalKind.SCREENING and not set(proposal.file) <= _SCREENING_KEYS:
        return "forbidden_field"
    if _has_forbidden_key(proposal.file):
        return "forbidden_field"
    if proposal.kind is ProposalKind.EXPERIMENT and before_open(proposal.file):
        return "before_open"
    return None


def experiment_periods(file: Mapping[str, Any]) -> tuple[Any, Any]:
    """실험 파일의 학습·검증 일 수. 파일의 모양(`periods` 아래, Models.md 11.2)을 읽고, 없으면 맨 위의 칸을 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    periods = file.get("periods")
    source = periods if isinstance(periods, Mapping) else file
    return source.get("training_days"), source.get("validation_days")


def before_open(file: Mapping[str, Any]) -> bool:
    """실험 파일의 첫 검증일이 2021-01-04 앞일 수 있는가: 학습 일 수와 예측 기간(`target.params.horizon_days`)의 합이
    DAYS_BEFORE_OPEN 아래이거나, 둘 가운데 하나를 읽을 수 없으면 참이다. 워크포워드가 남는 날을 맨 앞에서 버리므로
    실제 첫 검증일은 이보다 늦을 수만 있다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    training, _ = experiment_periods(file)
    target = file.get("target")
    horizon = (target.get("params") or {}).get("horizon_days") if isinstance(target, Mapping) else None
    if isinstance(training, bool) or not isinstance(training, int) or isinstance(horizon, bool) \
            or not isinstance(horizon, int):
        return True
    return training + horizon < DAYS_BEFORE_OPEN


def _forbidden_name(key: object) -> bool:
    if not isinstance(key, str):
        return True
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).lower()
    if any(word in _FORBIDDEN_WORDS for word in re.split(r"[-_\s./\\]+", words) if word):
        return True
    squeezed = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(part in squeezed for part in _FORBIDDEN_JOINED) or squeezed.endswith(_FORBIDDEN_ENDINGS)


def _has_forbidden_key(value: object, depth: int = 0) -> bool:
    if depth > 32:
        return True
    if isinstance(value, Mapping):
        return any(_forbidden_name(key) or _has_forbidden_key(item, depth + 1) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_forbidden_key(item, depth + 1) for item in value)
    if isinstance(value, str):
        return _PATH_VALUE.search(value) is not None
    return False


@dataclass(frozen=True)
class WeekUsage:
    """이번 주(KST 월~일)에 에이전트 제안이 쓴 것: 새 후보 수, `run` 수, `allocate` 수, 출처마다 새 후보 수,
    `run` 가운데 모델 에이전트의 것(`model_runs`)과 무작위 제안기의 것(`random_runs`).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    new_candidates: int = 0
    runs: int = 0
    allocations: int = 0
    per_source: Mapping[str, int] = field(default_factory=dict)
    model_runs: int = 0
    random_runs: int = 0


def week_of(moment: dt.datetime) -> str:
    """KST로 그 시각이 든 주의 이름(ISO 주, `2027-W02`).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    year, week, _ = moment.astimezone(_KST).isocalendar()
    return f"{year}-W{week:02d}"


def over_weekly_cap(proposal: Proposal, new_keys: int, usage: WeekUsage, settings: AgentSettings,
                    sources: Mapping[str, int] | None = None) -> str | None:
    """이 제안을 돌리면 넘는 이번 주 상한의 이름. 넘지 않으면 None. 새 후보 30(`weekly_cap`), 출처마다 새 후보
    10(`per_source_cap`, sources는 이 제안의 출처마다 새 후보 수), `run` 35, `allocate` 15(`weekly_cap`, 값은 설정의 것),
    `run` 가운데 모델 에이전트의 것 13(`model_weekly_cap`, `model_share`)과 무작위 제안기의 것 12(`random_weekly_cap`,
    `weekly_random_runs`). 한쪽이 덜 써도 다른 쪽이 가져가지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    if isinstance(new_keys, bool) or not isinstance(new_keys, int) or new_keys < 0:
        raise ValueError("new_keys must be a non-negative integer")
    if proposal.kind is ProposalKind.SCREENING:
        if usage.new_candidates + new_keys > settings.weekly_new_candidates:
            return "weekly_cap"
        for source, count in (sources or {}).items():
            if usage.per_source.get(source, 0) + int(count) > settings.weekly_per_source:
                return "per_source_cap"
        return None
    if proposal.kind is ProposalKind.EXPERIMENT:
        if usage.runs + 1 > settings.weekly_runs:
            return "weekly_cap"
        if proposal.proposed_by == "agent.model" and usage.model_runs + 1 > settings.model_share:
            return "model_weekly_cap"
        if proposal.proposed_by == "agent.random" and usage.random_runs + 1 > settings.weekly_random_runs:
            return "random_weekly_cap"
        return None
    return "weekly_cap" if usage.allocations + 1 > settings.weekly_allocations else None


def was_left(mark: Mapping[str, Any] | None) -> bool:
    """사람에게 남긴 표시인가(`started`이고 까닭이 `left_for_person`).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    return mark is not None and mark.get("state") == MarkState.STARTED and \
        str(mark.get("reason")).startswith("left_for_person")


def is_waiting(mark: Mapping[str, Any] | None, now: dt.datetime) -> bool:
    """실행기가 앞으로 돌릴 제안인가: 표시가 없거나 `started`. 사람에게 남긴 것과 앞날로 튄 표시는 아니다. 밀림과 하루
    몫은 이것으로 센다(사람이 볼 때까지 남는 것이 쌓여 에이전트가 영영 멈추지 않게).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    if mark is None:
        return True
    return mark.get("state") == MarkState.STARTED and not was_left(mark) and not _from_future(mark, now)


def left_proposals(paths: AgentPaths, now: dt.datetime) -> list[dict[str, Any]]:
    """사람을 기다리는 제안들(에이전트, 번호, `why`, 까닭): 끊겨 남은 것 `left`, 표시가 깨지거나 앞날로 튄 것
    `broken_mark`, 없거나 깨진 카드를 적은 것 `card`. 읽기만 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    queue, store = ProposalQueue(paths), CardStore(paths)
    found = [{"agent": agent, "number": number, "why": "broken_mark", "reason": None}
             for agent, number in queue.broken_marks(now)]
    for item in queue.pending(now):
        if was_left(item.mark):
            found.append({"agent": item.agent, "number": item.number, "why": "left", "reason": item.mark["reason"]})
            continue
        for card_id in item.proposal.card_ids if item.proposal is not None else ():
            try:
                problem = "unknown_card" if store.read(card_id) is None else None
            except AgentFileError:
                problem = "broken_card"
            if problem is not None:
                found.append({"agent": item.agent, "number": item.number, "why": "card", "reason": problem})
                break
    return sorted(found, key=lambda row: (row["agent"], row["number"]))


@dataclass(frozen=True)
class PendingProposal:
    """아직 끝나지 않은 제안: 쓴 에이전트, 번호, 읽은 제안(깨졌으면 None과 까닭), 지금의 표시.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    agent: str
    number: int
    proposal: Proposal | None
    problem: str | None = None
    mark: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ExecuteOutcome:
    """제안 하나를 어떻게 다뤘는지(실행 기록의 `items.jsonl`에 적음).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    agent: str
    number: int
    state: str
    reason: str | None = None


class ProposalQueue:
    """제안 폴더(`proposals/<에이전트>/<여섯 자리 번호>.json`)와 처리 표시(`<번호>.mark.json`).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    def __init__(self, paths: AgentPaths) -> None:
        self._paths = paths

    @property
    def paths(self) -> AgentPaths:
        """에이전트 폴더의 자리."""
        return self._paths

    def submit(self, agent: str, proposal: Proposal) -> int:
        """제안을 다음 번호로 없을 때만 쓴다. 쓴 번호. 두 프로세스가 함께 써도 번호가 겹치지 않는다.

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        if agent not in PROPOSING_AGENTS or proposal.proposed_by != f"agent.{agent}":
            raise ValueError("a proposal is written by the agent named in proposed_by")
        folder = self._paths.proposals_dir(agent)
        number = max(self._numbers(agent), default=0) + 1
        while not create_json(folder / f"{number:06d}.json", proposal.to_record()):
            number += 1
        return number

    def pending(self, now: dt.datetime | None = None) -> tuple[PendingProposal, ...]:
        """표시가 없거나 started인 제안. 에이전트 이름, 번호 차례. 깨진 제안은 problem에 까닭을 담는다.
        표시가 깨졌거나 now보다 FUTURE_TOLERANCE 넘게 앞선 제안은 넣지 않는다(돌리지 않고 사람이 본다, broken_marks).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        found = []
        for agent in PROPOSING_AGENTS:
            for number in self._numbers(agent):
                try:
                    mark = self.mark(agent, number)
                except AgentFileError:
                    continue
                if mark is not None and now is not None and _from_future(mark, now):
                    continue
                if mark is not None and mark["state"] != MarkState.STARTED:
                    continue
                try:
                    proposal = proposal_from_record(read_json(self._file(agent, number), PROPOSAL_MAX_BYTES))
                    if proposal.proposed_by != f"agent.{agent}":
                        raise ValueError("proposed_by names another agent")
                except (AgentFileError, ValueError) as error:
                    found.append(PendingProposal(agent, number, None, f"broken: {error}"[:200], mark))
                    continue
                found.append(PendingProposal(agent, number, proposal, None, mark))
        return tuple(found)

    def broken_marks(self, now: dt.datetime | None = None) -> tuple[tuple[str, int], ...]:
        """표시가 깨진 제안(에이전트, 번호). now를 주면 표시의 시각이 now보다 FUTURE_TOLERANCE 넘게 앞서거나
        읽을 수 없는 것도 든다(시계가 잠깐 앞으로 튀었을 때 쓴 것). 그 제안은 닫힌 것으로 보고 돌리지 않으며 사람이 본다.

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        found = []
        for agent in PROPOSING_AGENTS:
            for number in self._numbers(agent):
                try:
                    mark = self.mark(agent, number)
                except AgentFileError:
                    found.append((agent, number))
                    continue
                if mark is not None and now is not None and _from_future(mark, now):
                    found.append((agent, number))
        return tuple(found)

    def latest_at(self, now: dt.datetime | None = None) -> dt.datetime | None:
        """읽을 수 있는 표시 가운데 가장 늦은 시각. 시계가 뒤로 가도 한 주를 이것보다 앞으로 세지 않는다.
        now를 주면 now보다 FUTURE_TOLERANCE 넘게 앞선 표시는 넣지 않는다(앞으로 튄 시계가 제안을 멈추지 않게).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        latest = None
        for agent in PROPOSING_AGENTS:
            for number in self._numbers(agent):
                try:
                    mark = self.mark(agent, number)
                    at = dt.datetime.fromisoformat(mark["at"]) if mark is not None else None
                except (AgentFileError, TypeError, ValueError, KeyError):
                    continue
                if at is None or at.utcoffset() is None or (now is not None and at > now + FUTURE_TOLERANCE):
                    continue
                if latest is None or at > latest:
                    latest = at
        return latest

    def mark(self, agent: str, number: int) -> dict[str, Any] | None:
        """처리 표시. 없으면 None. 깨졌으면 AgentFileError(그 제안은 돌리지 않고 사람이 본다).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        content = read_json(self._mark_file(agent, number), PROPOSAL_MAX_BYTES)
        if content is None:
            return None
        if not isinstance(content, dict) or content.get("format") != MARK_FORMAT \
                or content.get("state") not in set(MarkState) or content.get("number") != number \
                or not isinstance(content.get("new_keys", 0), int) or not isinstance(content.get("attempts", 0), int) \
                or not isinstance(content.get("sources") or {}, dict) \
                or not isinstance(content.get("was_started", False), bool) \
                or not isinstance(content.get("result") or {}, dict) \
                or isinstance(content.get("pauses", 0), bool) or not isinstance(content.get("pauses", 0), int) \
                or content.get("pauses", 0) < 0 \
                or not all(isinstance(value, int) for value in (content.get("sources") or {}).values()):
            raise AgentFileError(f"mark {agent}/{number:06d} is broken")
        return content

    def write_mark(self, agent: str, number: int, state: MarkState, *, at: dt.datetime,
                   reason: str | None = None, kind: str | None = None, new_keys: int = 0,
                   sources: Mapping[str, int] | None = None, attempts: int = 0, week: str | None = None,
                   was_started: bool = False, result: Mapping[str, Any] | None = None,
                   pauses: int | None = None) -> None:
        """처리 표시를 쓴다(덮어씀). was_started는 started 뒤에 닫았다는 뜻이다(돌았을 수 있어 한 주의 셈에 남음).
        result는 executor가 돌려준 허락한 칸의 결과다(16.5, 없으면 null). pauses는 운용 시도를 멈추고 이은 수이고
        (18.11), None이면 칸을 쓰지 않는다(다른 제안의 표시는 앞과 같음).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        write_json(self._mark_file(agent, number), {
            "format": MARK_FORMAT, "format_version": 1, "agent": agent, "number": number,
            "state": str(state), "at": at.isoformat(), "reason": reason, "kind": kind, "new_keys": new_keys,
            "sources": dict(sources or {}), "attempts": attempts, "week": week or week_of(at),
            "was_started": was_started, "result": None if result is None else dict(result),
            **({} if pauses is None else {"pauses": pauses}),
        })

    def week_usage(self, now: dt.datetime) -> WeekUsage:
        """이번 주의 started·done 표시(그리고 started 뒤에 닫은 것, `was_started`)를 더한 것. 앞으로 튄 표시(시각이
        now보다 FUTURE_TOLERANCE 넘게 앞섬)는 돌았을 수 있으므로 표시의 셈대로 지금의 주에 센다. 깨진 표시는 돌았을 수
        있으므로 그 제안 파일의 종류로 넉넉히 센다:
        검사는 알파의 수(모르면 한 주 상한 전부)를 새 후보로, 실험과 운용 시도는 하나로. 주는 표시 파일을 고친 때의
        주다. 제안 파일까지 깨졌으면 세지 않는다(돌 수 없었다).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        week = week_of(now)
        broken = set(self.broken_marks(now))
        new = runs = allocations = model_runs = random_runs = 0
        per_source: dict[str, int] = {}
        for agent in PROPOSING_AGENTS:
            for number in self._numbers(agent):
                if (agent, number) in broken:
                    future = self._future_mark(agent, number)
                    if future is not None:
                        # 앞으로 튄 표시는 돌았을 수 있으므로 지금의 주에 그 표시의 셈대로 센다.
                        new_keys, kind_name, counts = future
                        new += new_keys if kind_name == ProposalKind.SCREENING else 0
                        runs += kind_name == ProposalKind.EXPERIMENT
                        model_runs += kind_name == ProposalKind.EXPERIMENT and agent == "model"
                        random_runs += kind_name == ProposalKind.EXPERIMENT and agent == RANDOM_PROPOSER
                        allocations += kind_name == ProposalKind.ALLOCATION
                        for source, count in counts.items():
                            per_source[source] = per_source.get(source, 0) + count
                        continue
                    counted = self._broken_mark_usage(agent, number, week)
                    if counted is not None:
                        kind, keys = counted
                        new += keys if kind is ProposalKind.SCREENING else 0
                        runs += kind is ProposalKind.EXPERIMENT
                        model_runs += kind is ProposalKind.EXPERIMENT and agent == "model"
                        random_runs += kind is ProposalKind.EXPERIMENT and agent == RANDOM_PROPOSER
                        allocations += kind is ProposalKind.ALLOCATION
                    continue
                mark = self.mark(agent, number)
                counted_states = (MarkState.STARTED, MarkState.DONE)
                if mark is None or mark.get("week") != week or (
                        mark["state"] not in counted_states and not mark.get("was_started")):
                    continue
                kind = mark.get("kind")
                if kind == ProposalKind.SCREENING:
                    new += int(mark.get("new_keys", 0))
                    for source, count in dict(mark.get("sources") or {}).items():
                        per_source[source] = per_source.get(source, 0) + int(count)
                elif kind == ProposalKind.EXPERIMENT:
                    runs += 1
                    model_runs += agent == "model"
                    random_runs += agent == RANDOM_PROPOSER
                elif kind == ProposalKind.ALLOCATION:
                    allocations += 1
        return WeekUsage(new, runs, allocations, per_source, model_runs, random_runs)

    def experiments_since(self, agent: str, moment: dt.datetime) -> int:
        """그 에이전트의 실험 제안 가운데 표시의 시각이 moment 뒤이고 돌기 시작한 것의 수. 깨진 표시는 세지 않는다.

        @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
        """
        found = 0
        for number in self._numbers(agent):
            try:
                mark = self.mark(agent, number)
                found += mark is not None and mark.get("kind") == ProposalKind.EXPERIMENT and \
                    mark["state"] in (MarkState.STARTED, MarkState.DONE, MarkState.FAILED) and \
                    dt.datetime.fromisoformat(mark["at"]) >= moment and \
                    not str(mark.get("reason")).startswith("closed_by_person")
            except (AgentFileError, KeyError, TypeError, ValueError):
                continue
        return found

    def _future_mark(self, agent: str, number: int) -> tuple[int, str, dict[str, int]] | None:
        try:
            mark = self.mark(agent, number)
        except AgentFileError:
            return None
        if mark is None or (mark["state"] not in (MarkState.STARTED, MarkState.DONE) and not mark.get("was_started")):
            return None
        counts = {str(name): int(count) for name, count in dict(mark.get("sources") or {}).items()}
        return int(mark.get("new_keys", 0)), str(mark.get("kind")), counts

    def _broken_mark_usage(self, agent: str, number: int, week: str) -> tuple[ProposalKind, int] | None:
        try:
            changed = dt.datetime.fromtimestamp(os.lstat(self._mark_file(agent, number)).st_mtime, dt.UTC)
            proposal = proposal_from_record(read_json(self._file(agent, number), PROPOSAL_MAX_BYTES))
        except (OSError, AgentFileError, ValueError):
            return None
        if week_of(changed) != week:
            return None
        alphas = proposal.file.get("alphas")
        return proposal.kind, len(alphas) if isinstance(alphas, list) else 10**6

    def _numbers(self, agent: str) -> list[int]:
        try:
            names = os.listdir(self._paths.proposals_dir(agent))
        except FileNotFoundError:
            return []
        return sorted(int(match.group(1)) for name in names if (match := _NAME.fullmatch(name)))

    def _file(self, agent: str, number: int):
        return self._paths.proposals_dir(agent) / f"{number:06d}.json"

    def _mark_file(self, agent: str, number: int):
        return self._paths.proposals_dir(agent) / f"{number:06d}.mark.json"


# executor: 제안 하나를 지금의 명령으로 돌리고 짧은 결과(시도 번호 등)나 허락한 칸의 결과(dict, `summary`가 짧은
# 까닭이 됨)를 돌려준다. 같은 제안을 다시 불러도 앞 결과를 돌려줘야 한다(같은 실험은 앞 결과를 돌려준다, 3.4).
Executor = Callable[[Proposal], "str | Mapping[str, Any] | None"]


class ProposalLeftForPerson(Exception):
    """executor가 내는 예외: 돌렸을 수 있는데 결과를 적지 못했다(기록에 끝나지 않은 시도가 있음 따위). 표시를
    바꾸지 않고(started로 남아 한 주의 셈에 듦) 사람에게 남긴다. 다시 부르지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """


class ProposalFailed(Exception):
    """executor가 내는 예외: 시도가 돌았고 실패로 적혔다. 같은 시도를 다시 돌리지 않도록 바로 failed로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """


class ProposalUnfilled(RuntimeError):
    """executor가 내는 예외: 실험은 돌았는데 1단계의 값을 채우지 못했다. 다시 부르되, 끝내 failed로 닫혀도 한 주의
    셈에 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """


class ProposalRefused(Exception):
    """executor나 prepare가 내는 예외: S64의 표시가 허락하지 않아 배우지 않았거나(실행기나 명령이 봄), 제안이 쓰는 코드 툴을 쓸 수 없다(19.8). 시도 수(`attempts`)를 늘리지 않고 refused로
    닫는다. recorded(멈춘 기록이 있던 시도)면 돌았던 것이라 한 주의 셈에 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """

    def __init__(self, reason: str, *, recorded: bool) -> None:
        super().__init__(reason)
        self.recorded = recorded


class ProposalPaused(Exception):
    """executor가 내는 예외: 운용 시도(GRPO)를 창의 끝에서 바퀴 사이에 멈췄거나, 월 재학습이 잠금을 쥐었거나 S64의
    표시를 읽지 못해 이번에는 부르지 않았다. 표시를 started로 두고 시도 수(`attempts`)를 늘리지 않는다. 멈춘 것(counted 참)은 멈춘 수(`pauses`)를
    늘리고, 부르지 않은 것(counted 거짓)은 늘리지 않는다. 다음 창에 같은 명령으로 잇는다. MAX_PAUSES를 넘으면
    failed로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """

    def __init__(self, reason: str, *, counted: bool = True) -> None:
        super().__init__(reason)
        self.counted = counted


class ProposalRunner:
    """제안 실행기의 한 바퀴. 부르는 쪽이 `locks/execute.lock`을 쥔 채 부른다(두 실행기가 함께 돌지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """

    def __init__(self, queue: ProposalQueue, settings: AgentSettings) -> None:
        self._queue = queue
        self._settings = settings
        self._seen_left: set[tuple[str, int]] = set()  # 사람에게 남긴 것 가운데 이 실행에서 이미 다시 본 것
        self._paused: set[tuple[str, int]] = set()  # 이 실행에서 멈췄거나 실패한 운용 시도(같은 실행에서 다시 부르지 않음)

    def run_once(
        self,
        executor: Executor,
        *,
        now: Callable[[], dt.datetime],
        new_keys: Callable[[Proposal], int],
        sources: Callable[[Proposal], Mapping[str, int]] = lambda proposal: {},
        order: Callable[[Sequence[PendingProposal]], Sequence[PendingProposal]] | None = None,
        limit: int | None = None,
        can_start: Callable[[Proposal, dt.datetime], bool] | None = None,
        prepare: Callable[[Proposal], str | None] | None = None,
    ) -> tuple[ExecuteOutcome, ...]:
        """한 바퀴. 제안마다(이어서 하는 것도) 그 앞에서 `STOP`을 보고 있으면 거기서 끝낸다. 표시가 깨졌거나 하루 넘게
        앞선 제안은 돌리지 않고 `broken_mark`로 알린다. 시각은 본 가장 늦은 시각보다 앞으로 가지 않는다. 제안마다
        `card_ids`에 대한 사람의 결정을 보아, 거절이면 `refused`(`rejected_by_human`)로 닫고 보류면 표시 없이 미룬다
        (started로 이어 하는 것도 같다). 없는 카드나 깨진 카드를 적은 제안은 표시 없이 `left_for_person`으로 남긴다.
        (1) started로 남은 것(앞 실행이 죽음)을 먼저 다시 부른다(셈은 표시의 것을 그대로 씀).
        (2) 깨진 제안과 `make_pairs`는 refused 표시만 쓰고 돌리지 않는다. (3) 나머지를 order의 차례
        (없으면 번호 차례)로, 한 주 상한을 넘는 것은 건너뛰고(표시 없음, 다음 주에 다시) 돌린다. 돌리기 전에
        started 표시(새 후보 수, 출처, 주)를 쓰고, 끝나면 done을 쓴다. executor가 실패하면 started로 두고
        EXECUTE_ATTEMPTS번째에 failed로 닫는다. limit은 이번 바퀴에 돌릴 수. can_start(제안, 지금 시각)가 있으면
        (1)과 (3)의 제안마다 executor를 부르기 바로 앞에 묻고, 거짓이면 표시를 쓰지 않고 이 바퀴를 끝낸다(계산 창과
        끝날 어림을 지금 시각으로 다시 봄, 16.5). executor가 사람에게 남긴 제안은 started 표시에 그 까닭을 적는다.
        prepare는 표시를 쓰기 바로 앞에 부른다. 까닭을 돌려주면 표시 없이 넘어가고, ProposalRefused를 내면 refused로
        닫고 넘어간다. 둘 다 limit에 세지 않는다.

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        outcomes: list[ExecuteOutcome] = []
        check_folders(self._queue.paths)
        started = now()
        outcomes.extend(ExecuteOutcome(agent, number, "broken_mark", "left for a person")
                        for agent, number in self._queue.broken_marks(started))
        pending = self._queue.pending(started)
        resumed = [item for item in pending if item.mark is not None]
        fresh = [item for item in pending if item.mark is None]
        clock = self._clock(now, started)
        for item in resumed:
            if self._stopped():
                return tuple(outcomes)
            left = was_left(item.mark) and item.proposal is not None and \
                item.proposal.kind is not ProposalKind.ALLOCATION
            if left:  # 사람이 기록을 채웠는지 한 실행에 한 번만 다시 본다. 창과 어림을 묻지 않아 다른 제안을 막지 않는다.
                if (item.agent, item.number) in self._seen_left:
                    continue
                self._seen_left.add((item.agent, item.number))
            person = self._person(item, clock(), item.mark)
            if person is not None:
                outcomes.append(person)
                continue
            moment = clock()
            if can_start is not None and not left and item.proposal is not None and \
                    not can_start(item.proposal, moment):
                return tuple(outcomes)
            if prepare is not None and not left:
                stopped = self._prepare(item, prepare, clock, item.mark)
                if stopped is not None:
                    outcomes.append(stopped)
                    continue
                moment = clock()
            outcomes.append(self._execute(item, executor, moment, item.mark))
        runnable = []
        for item in fresh:
            if self._stopped():
                return tuple(outcomes)
            closed = self._close_early(item, clock())
            if closed is None:
                closed = self._person(item, clock(), None)
            if closed is not None:
                outcomes.append(closed)
            else:
                runnable.append(item)
        if order is not None:
            runnable = list(order(runnable))
        ran = 0
        for item in runnable:
            if limit is not None and ran >= limit:
                break
            if self._stopped():
                break
            assert item.proposal is not None
            moment = clock()
            if can_start is not None and not can_start(item.proposal, moment):
                break
            screening = item.proposal.kind is ProposalKind.SCREENING
            keys = new_keys(item.proposal) if screening else 0
            counts = {str(name): int(count) for name, count in sources(item.proposal).items()} if screening else {}
            usage = self._queue.week_usage(moment)
            cap = over_weekly_cap(item.proposal, keys, usage, self._settings, counts)
            if cap is not None:
                outcomes.append(ExecuteOutcome(item.agent, item.number, "skipped", cap))
                continue
            mark = {"kind": str(item.proposal.kind), "new_keys": keys, "sources": counts,
                    "attempts": 0, "week": week_of(moment)}
            if prepare is not None:
                stopped = self._prepare(item, prepare, clock, mark)
                if stopped is not None:
                    outcomes.append(stopped)
                    continue
                moment = clock()
            self._queue.write_mark(item.agent, item.number, MarkState.STARTED, at=moment, **mark)
            outcomes.append(self._execute(item, executor, moment, mark))
            ran += 1
        return tuple(outcomes)

    def _prepare(self, item: PendingProposal, prepare: Callable[[Proposal], str | None],
                 clock: Callable[[], dt.datetime], mark: Mapping[str, Any]) -> ExecuteOutcome | None:
        if item.proposal is None:
            return None
        try:
            reason = prepare(item.proposal)
        except ProposalRefused as error:
            attempts = int(mark.get("attempts", 0))
            self._queue.write_mark(
                item.agent, item.number, MarkState.REFUSED, at=clock(), reason=str(error), kind=mark.get("kind"),
                new_keys=int(mark.get("new_keys", 0)), sources=dict(mark.get("sources") or {}), week=mark.get("week"),
                attempts=attempts, was_started=error.recorded)
            return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, str(error))
        return None if reason is None else ExecuteOutcome(item.agent, item.number, "skipped", reason)

    def _stopped(self) -> bool:
        return self._queue.paths.stopped()

    def _person(self, item: PendingProposal, moment: dt.datetime,
                mark: Mapping[str, Any] | None) -> ExecuteOutcome | None:
        # 제안의 카드에 대한 사람의 결정: 거절이면 닫고(started였으면 was_started로 셈에 남김), 보류나 깨진 결정이면
        # 표시를 바꾸지 않고 미룬다.
        if item.proposal is None or not item.proposal.card_ids:
            return None
        store = CardStore(self._queue.paths)
        held = False
        for card_id in item.proposal.card_ids:
            # 없는 카드나 깨진 카드를 적은 제안은 돌리지 않고 표시 없이 사람에게 남긴다.
            try:
                if store.read(card_id) is None:
                    return ExecuteOutcome(item.agent, item.number, "left_for_person", "unknown_card")
            except AgentFileError:
                return ExecuteOutcome(item.agent, item.number, "left_for_person", "broken_card")
            try:
                decision = store.decision(card_id)
            except AgentFileError:
                held = True
                continue
            if decision is not None and decision.choice is Choice.REJECT:
                keep = {} if mark is None else {
                    "new_keys": int(mark.get("new_keys", 0)), "sources": dict(mark.get("sources") or {}),
                    "week": mark.get("week"), "attempts": int(mark.get("attempts", 0)), "was_started": True}
                self._queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment,
                                       reason="rejected_by_human", kind=str(item.proposal.kind), **keep)
                return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, "rejected_by_human")
            if decision is not None and decision.choice is Choice.HOLD:
                held = True
        if held:
            return ExecuteOutcome(item.agent, item.number, "skipped", "held_by_human")
        return None

    def _clock(self, now: Callable[[], dt.datetime], started: dt.datetime) -> Callable[[], dt.datetime]:
        # 시계가 뒤로 가도 본 가장 늦은 시각(표시와 앞서 읽은 시각)보다 앞으로 세지 않는다. 지금보다 하루 넘게 앞선
        # 표시의 시각은 믿지 않는다(broken_marks).
        latest = [self._queue.latest_at(started)]

        def read() -> dt.datetime:
            moment = now()
            if latest[0] is not None and moment < latest[0]:
                moment = latest[0]
            latest[0] = moment
            return moment

        return read

    def _close_early(self, item: PendingProposal, moment: dt.datetime) -> ExecuteOutcome | None:
        if item.proposal is None:
            reason = item.problem or "broken"
            self._queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment, reason=reason)
            return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, reason)
        reason = refusal(item.proposal)
        if reason is not None:
            self._queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment, reason=reason,
                                   kind=str(item.proposal.kind))
            return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, reason)
        return None

    def _execute(self, item: PendingProposal, executor: Executor, moment: dt.datetime,
                 mark: Mapping[str, Any]) -> ExecuteOutcome:
        keep = {"kind": mark.get("kind"), "new_keys": int(mark.get("new_keys", 0)),
                "sources": dict(mark.get("sources") or {}), "week": mark.get("week")}
        if "pauses" in mark:
            keep["pauses"] = int(mark["pauses"])
        if item.proposal is None:
            self._queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment,
                                   reason=item.problem or "broken")
            return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, item.problem)
        if (item.agent, item.number) in self._paused:
            return ExecuteOutcome(item.agent, item.number, "paused", "paused_in_this_run")
        if item.proposal.kind is ProposalKind.ALLOCATION:
            # 운용 시도는 부르기 전에 멈춘 수를 한 번 미리 센다(18.11). 실행기가 죽어도 그 수가 표시에 남아
            # MAX_PAUSES가 지켜진다. 멈추지 않고 끝나면(또는 세지 않는 멈춤이면) 앞의 표시대로 되돌려 적는다(칸이
            # 없었으면 없이).
            before = int(mark.get("pauses", 0))
            if before + 1 > MAX_PAUSES:
                self._queue.write_mark(item.agent, item.number, MarkState.FAILED, at=moment, reason="too_many_pauses",
                                       attempts=int(mark.get("attempts", 0)) + 1, was_started=True, **keep)
                return ExecuteOutcome(item.agent, item.number, MarkState.FAILED, "too_many_pauses")
            self._queue.write_mark(item.agent, item.number, MarkState.STARTED, at=moment, reason="running",
                                   attempts=int(mark.get("attempts", 0)), **{**keep, "pauses": before + 1})
        # 멈춘 적이 있으면 이미 계산을 썼다. refused나 failed로 닫아도 한 주의 셈에 남긴다(18.11).
        paused_before = int(mark.get("pauses", 0)) > 0
        try:
            result = executor(item.proposal)
        except ProposalLeftForPerson as error:
            reason = str(error)[:200] or "unrecorded"
            if was_left(mark) and \
                    item.proposal.kind is not ProposalKind.ALLOCATION:
                # 앞에서 이미 남긴 것이다. 표시를 새 시각으로 고치면 이 창에서 돈 것으로 세어져 두 팔의 차례가 기운다.
                return ExecuteOutcome(item.agent, item.number, "left_for_person", reason)
            # started로 두되 까닭을 표시에 적어 일지(제안의 보기)에 보이게 한다. 다음 바퀴에 다시 부르지만 같은 시도를
            # 다시 돌리지는 않는다(executor가 기록에서 지문을 먼저 찾음).
            self._queue.write_mark(item.agent, item.number, MarkState.STARTED, at=moment,
                                   reason=f"left_for_person: {reason}"[:200],
                                   attempts=int(mark.get("attempts", 0)), **keep)
            return ExecuteOutcome(item.agent, item.number, "left_for_person", reason)
        except ProposalPaused as error:
            # 미리 센 수는 넘지 않는다(18.11, 넘는 것은 부르기 전에 닫음).
            keep = {**keep, "pauses": int(mark.get("pauses", 0)) + (1 if error.counted else 0)}
            self._paused.add((item.agent, item.number))
            reason = f"paused: {str(error)[:180] or 'window_end'}"
            self._queue.write_mark(item.agent, item.number, MarkState.STARTED, at=moment, reason=reason,
                                   attempts=int(mark.get("attempts", 0)), **keep)
            return ExecuteOutcome(item.agent, item.number, "paused", reason)
        except ProposalRefused as error:
            self._queue.write_mark(item.agent, item.number, MarkState.REFUSED, at=moment, reason=str(error),
                                   attempts=int(mark.get("attempts", 0)), was_started=error.recorded or paused_before, **keep)
            return ExecuteOutcome(item.agent, item.number, MarkState.REFUSED, str(error))
        except ProposalFailed as error:
            self._queue.write_mark(item.agent, item.number, MarkState.FAILED, at=moment,
                                   reason=str(error)[:200] or "failed",
                                   was_started=paused_before or item.proposal.kind is ProposalKind.EXPERIMENT,
                                   attempts=int(mark.get("attempts", 0)) + 1, **keep)
            return ExecuteOutcome(item.agent, item.number, MarkState.FAILED, str(error)[:200])
        except Exception as error:  # executor의 실패는 그 제안만의 실패다(다음 바퀴에 다시).
            if item.proposal.kind is ProposalKind.ALLOCATION:
                self._paused.add((item.agent, item.number))
            attempts = int(mark.get("attempts", 0)) + 1
            state = MarkState.FAILED if attempts >= EXECUTE_ATTEMPTS else MarkState.STARTED
            self._queue.write_mark(item.agent, item.number, state, at=moment, reason=type(error).__name__,
                                   attempts=attempts, was_started=state is MarkState.FAILED and (
                                       paused_before or isinstance(error, ProposalUnfilled)), **keep)
            return ExecuteOutcome(item.agent, item.number, state, type(error).__name__)
        details = dict(result) if isinstance(result, Mapping) else None
        if details is not None:
            reason = str(details.get("summary", ""))[:200] or None
        else:
            reason = str(result)[:200] if result is not None else None
        self._queue.write_mark(item.agent, item.number, MarkState.DONE, at=moment, reason=reason,
                               attempts=int(mark.get("attempts", 0)) + 1, result=details, **keep)
        return ExecuteOutcome(item.agent, item.number, MarkState.DONE, reason)

    def expire(self, *, now: dt.datetime, days: int | None = None) -> tuple[ExecuteOutcome, ...]:
        """표시가 없는 검사 제안 가운데 낸 지 days(처음 값 tool_expire_days, 8주)가 지난 것을 expired로 닫는다(3.4.2).
        모델 에이전트와 무작위 제안기의 실험 제안은 model_expire_days(7일)가 지나면 같이 닫는다(17.6).

        @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
        """
        limit = dt.timedelta(days=self._settings.tool_expire_days if days is None else days)
        model_limit = dt.timedelta(days=self._settings.model_expire_days)
        closed = []
        for item in self._queue.pending():
            if item.mark is not None or item.proposal is None:
                continue
            if item.proposal.kind is ProposalKind.SCREENING:
                expired = now - item.proposal.submitted_at > limit
            else:
                expired = item.agent in ("model", RANDOM_PROPOSER) and item.proposal.kind is ProposalKind.EXPERIMENT and \
                    now - item.proposal.submitted_at > model_limit
            if expired:
                self._queue.write_mark(item.agent, item.number, MarkState.EXPIRED, at=now, reason="backlog",
                                       kind=str(item.proposal.kind))
                closed.append(ExecuteOutcome(item.agent, item.number, MarkState.EXPIRED, "backlog"))
        return tuple(closed)


def _from_future(mark: Mapping[str, Any], now: dt.datetime) -> bool:
    try:
        at = dt.datetime.fromisoformat(mark["at"])
    except (KeyError, TypeError, ValueError):
        return True
    return at.utcoffset() is None or at > now + FUTURE_TOLERANCE


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError("expected a list")
    return value
