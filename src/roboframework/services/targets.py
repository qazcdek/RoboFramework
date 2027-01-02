"""목표 서비스: 거래일 아침에 그날의 목표 파일을 만들고 결과를 결과 파일에 적는다.

키, 위험 관리, 계좌 장부, 텔레그램을 모른다. 설정하면 모의 보유 종목 코드만 읽는다.

@doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
"""

import builtins
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.runner import LOGGER_NAME
from roboframework.trading.paper_holdings import PAPER_HOLDINGS_DIR_ENV, paper_holdings_path

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
JOURNAL_DIR_ENV = "ROBOFRAMEWORK_JOURNAL_DIR"
RESEARCH_SETTINGS_ENV = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
TARGETS_DIR_ENV = "ROBOFRAMEWORK_TARGETS_DIR"
# 1층 예측의 시도 번호(Deploy.md 13.7.3). 비면 순위 1위를 쓴다.
# @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
ATTEMPT_ENV = "ROBOFRAMEWORK_TARGETS_ATTEMPT"
# 1층을 "없음"으로 두는 값(목표 명령의 `--attempt none`, 목표 파일의 chosen_by와 같은 글).
# @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
NO_LAYER1 = "none"
# 합격한 1층을 모든 날로 다시 배우게 하는 값(`on`)과, 그때 읽는 1층 확인 장부와 홀드아웃 장부의 폴더.
# @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
FULL_HISTORY_ENV = "ROBOFRAMEWORK_TARGETS_FULL_HISTORY"
CONFIRMATION_DIR_ENV = "ROBOFRAMEWORK_CONFIRMATION_DIR"
HOLDOUT_DIR_ENV = "ROBOFRAMEWORK_HOLDOUT_DIR"
# 3층 운용 정책(Deploy.md 13.7.1). 번호가 비면 지금 동작 그대로다.
ALLOCATION_TRIAL_ENV = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
ALLOCATION_DIR_ENV = "ROBOFRAMEWORK_ALLOCATION_DIR"
MODELS_DIR_ENV = "ROBOFRAMEWORK_TARGETS_MODELS_DIR"
ALLOCATION_START_ENV = "ROBOFRAMEWORK_ALLOCATION_START"
PAPER_HOLDINGS_APPLY_ENV = "ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY"
# 가리키는 파일(current.json)이 든 다시 학습의 live 폴더. 비면 끈다.
# @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
POLICY_POINTER_ENV = "ROBOFRAMEWORK_POLICY_POINTER"
# 가리키는 파일의 이름과 목표 파일의 allocation.source(실험 쪽 policy_pointer, targets와 같은 글).
_POINTER_FILE = "current.json"
_POINTER_OVERLAY = "deploy/compose.trading.policy-pointer.yaml"
_DEPLOYED = "deployed"
# 실전의 가리키는 파일의 kind(실험 쪽 PointerKind와 같은 글).
_CASH = "cash"
_PILOT = "pilot"
_LIVE_KINDS = ("policy", _PILOT, "rule", _CASH)
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")

# 이 서비스의 계좌. 비면 이름을 적지 않고 모의로 본다. 주문 명령과 목표 명령도 같은 변수를 읽는다.
# @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
ACCOUNT_ENV = "ROBOFRAMEWORK_ACCOUNT"
PAPER, LIVE = "paper", "live"
# 실전의 가리키는 파일의 폴더와 장부의 폴더(실전 주문 명령과 같은 이름).
# @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
LIVE_POINTER_ENV = "ROBOFRAMEWORK_LIVE_POLICY_POINTER"
# @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
LIVE_LEDGER_ENV = "ROBOFRAMEWORK_LIVE_LEDGER_DIR"

TARGETS_TIME = time(7, 30)
# 개장 뒤 이만큼 지나면 그날은 더 하지 않는다. 매매 서비스의 건너뛰기 기준과 같다.
DEADLINE_AFTER_OPEN = timedelta(minutes=30)
CHECK_INTERVAL = timedelta(seconds=30)
# 묵은 종가로 거부된 날을 다시 만드는 까닭과 마지막 시각(13.7.2). 개장 전에 승인에 답할 시간을 남긴다.
RETRYABLE_REASONS = frozenset({"stale_calendar", "stale_adjusted"})
# 까닭마다 기다리는 것(13.7.2). 실패의 글과 매매 서비스의 기다림 알림에 쓴다.
WAITED_FOR = {"stale_calendar": "직전 거래일의 종가", "stale_adjusted": "마지막 날의 수정주가"}
RETRY_STOP_BEFORE_OPEN = timedelta(minutes=30)
WAITING = "waiting"
# 휴장일 목록이 틀렸다는 꼴의 stale_calendar(13.7.2). 기다리지 않고 바로 실패다.
CALENDAR_WRONG = "휴장일 목록이 틀려 기다리지 않음"
_PREVIOUS_DAY_LOOKBACK = 30
# full_history.problem에서 갈래로 옮길 예외의 이름. 글의 일부를 이름으로 읽지 않게 아는 끝만 본다.
_ERROR_NAME = re.compile(r"(?:^|; )([A-Za-z_]\w*(?:Error|Exception|Refused|Stopped|Exit|Interrupt))(?=:|;|$)")
_PROBLEM_NAMES = 3
# 승인 글에 적는 예외 이름 하나의 길이 한도.
_ERROR_NAME_LIMIT = 40
# 틀린 계좌의 이름을 알릴 때 보이는 길이.
_ACCOUNT_SHOWN = 20
# 그날 앞의 가장 늦은 KOSPI 종가를 찾을 때 보는 기간.
_CLOSE_LOOKBACK = timedelta(days=60)


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetsServiceSettings:
    """목표 서비스의 설정.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """

    data_dir: Path
    journal_dir: Path
    research_settings: Path
    targets_dir: Path
    holidays_file: Path
    allocation: "AllocationSettings | None" = None
    # 시도 번호, NO_LAYER1(현금만), None(순위 1위)
    attempt: int | str | None = None
    full_history: "FullHistorySettings | None" = None
    # 계좌의 이름(PAPER, LIVE). None이면 명령에도 파일에도 적지 않는다(13.7.6).
    account: str | None = None
    # 실전의 목표를 만드는 길. 실전일 때만 있다.
    live: "LiveTargetsSettings | None" = None
    paper_holdings_file: Path | None = None
    apply_paper_holdings: bool = False
    transition_config: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TargetsServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
        """
        journal_dir = existing_path(environ, JOURNAL_DIR_ENV, folder=True)
        raw_targets = environ.get(TARGETS_DIR_ENV, "").strip()
        targets_dir = (
            existing_path(environ, TARGETS_DIR_ENV, folder=True)
            if raw_targets
            else journal_dir.parent / "targets"
        )
        account = chosen_account(environ)
        holdings = environ.get(PAPER_HOLDINGS_DIR_ENV, "").strip()
        if holdings and account == LIVE:
            raise ValueError(f"{PAPER_HOLDINGS_DIR_ENV} can only be used for paper targets")
        apply_holdings = environ.get(PAPER_HOLDINGS_APPLY_ENV, "off").strip()
        if apply_holdings not in ("on", "off"):
            raise ValueError(f"{PAPER_HOLDINGS_APPLY_ENV} must be on or off")
        if apply_holdings == "on" and (account == LIVE or not holdings):
            raise ValueError(f"{PAPER_HOLDINGS_APPLY_ENV} requires {PAPER_HOLDINGS_DIR_ENV} and the paper account")
        if apply_holdings == "on":
            account = PAPER
        if account == LIVE and not raw_targets:
            raise ValueError(f"{TARGETS_DIR_ENV} is required; the default folder is of the {PAPER} account")
        live = LiveTargetsSettings.from_env(environ, targets_dir) if account == LIVE else None
        attempt = layer1_attempt(environ)
        from roboframework.services.targets_transition import TRANSITION_CONFIG_ENV

        raw_transition = environ.get(TRANSITION_CONFIG_ENV, "").strip()
        transition_config = existing_path(environ, TRANSITION_CONFIG_ENV, folder=False) if raw_transition else None
        if transition_config is not None and attempt == NO_LAYER1:
            raise ValueError(f"{TRANSITION_CONFIG_ENV} cannot be used with {ATTEMPT_ENV}={NO_LAYER1}")
        if transition_config is not None and apply_holdings == "on":
            raise ValueError(f"{TRANSITION_CONFIG_ENV} cannot be used with {PAPER_HOLDINGS_APPLY_ENV}=on (v1 targets only)")
        return cls(
            data_dir=existing_path(environ, DATA_DIR_ENV, folder=True),
            journal_dir=journal_dir,
            research_settings=existing_path(environ, RESEARCH_SETTINGS_ENV, folder=False),
            targets_dir=targets_dir,
            holidays_file=existing_path(environ, HOLIDAYS_ENV, folder=False),
            # 1층이 없으면 운용 정책을 쓰지 않는다. 그 설정이 틀려도 보유를 파는 날을 막지 않게 읽지도 않는다.
            allocation=None if attempt == NO_LAYER1 else AllocationSettings.from_env(environ, journal_dir),
            attempt=attempt,
            full_history=FullHistorySettings.from_env(environ, attempt),
            account=account,
            live=live,
            paper_holdings_file=paper_holdings_path(environ),
            apply_paper_holdings=apply_holdings == "on",
            transition_config=transition_config,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveTargetsSettings:
    """실전 목표의 설정. 1층과 3층은 실전의 가리키는 파일만 정한다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """

    pointer: Path
    allocation_dir: Path
    models_dir: Path
    confirmation_dir: Path
    holdout_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str], targets_dir: Path) -> "LiveTargetsSettings":
        """모자란 폴더, 가리키는 파일 말고 1층이나 3층을 정하는 변수, 모의의 목표 폴더는 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
        """
        from roboframework.services.live_start import targets_problem

        others = (ATTEMPT_ENV, ALLOCATION_TRIAL_ENV, ALLOCATION_START_ENV, POLICY_POINTER_ENV, FULL_HISTORY_ENV)
        if given := [name for name in others if environ.get(name, "").strip()]:
            raise ValueError(
                f"{', '.join(given)} cannot be used for the {LIVE} account; only {LIVE_POINTER_ENV} says what it holds"
                " -> 실전의 설정에서 그 줄을 비우세요"
            )
        if (problem := targets_problem(targets_dir)) is not None:
            raise ValueError(problem)
        existing_path(environ, LIVE_LEDGER_ENV, folder=True)  # 목표 명령이 환경에서 읽는다
        return cls(
            pointer=existing_path(environ, LIVE_POINTER_ENV, folder=True),
            allocation_dir=existing_path(environ, ALLOCATION_DIR_ENV, folder=True),
            models_dir=existing_path(environ, MODELS_DIR_ENV, folder=True),
            confirmation_dir=existing_path(environ, CONFIRMATION_DIR_ENV, folder=True),
            holdout_dir=existing_path(environ, HOLDOUT_DIR_ENV, folder=True),
        )

    def args(self) -> list[str]:
        """목표 명령에 더할 인자.

        @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
        """
        return [
            "--live", str(self.pointer),
            "--allocation-dir", str(self.allocation_dir),
            "--models-dir", str(self.models_dir),
            "--confirmation-dir", str(self.confirmation_dir),
            "--holdout-dir", str(self.holdout_dir),
        ]  # fmt: skip

    def shown(self) -> str:
        """시작 로그에 적을, 가리키는 것의 종류. 맞는지는 목표 명령이 날마다 본다.

        @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
        """
        path = self.pointer / _POINTER_FILE
        if not path.exists():
            return "nothing yet; no targets are made until live enter"
        return _live_kind(_content(path)) or "unreadable"


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationSettings:
    """3층 운용 정책으로 목표를 만들 때의 설정: 운용 시도의 번호나 가리키는 파일의 폴더 가운데 하나. 둘 다 없으면 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """

    trial: int | None = None
    allocation_dir: Path
    models_dir: Path
    roll_start: date | None = None
    # live 폴더. 있으면 이 폴더의 가리키는 파일이 1층, 정책, 굴리기의 첫날을 정하고 trial과 roll_start는 없다.
    pointer: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str], journal_dir: Path) -> "AllocationSettings | None":
        """번호와 가리키는 파일이 모두 비면 None이다. 틀린 번호·날짜, 없는 폴더, 함께 줄 수 없는 설정은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
        """
        pointer = _pointer_folder(environ)
        trial = None if pointer is not None else positive_number(environ, ALLOCATION_TRIAL_ENV)
        if trial is None and pointer is None:
            return None
        allocation_dir = (
            existing_path(environ, ALLOCATION_DIR_ENV, folder=True)
            if environ.get(ALLOCATION_DIR_ENV, "").strip()
            else journal_dir.parent / "allocations"
        )
        if not allocation_dir.is_dir():
            raise ValueError(f"{ALLOCATION_DIR_ENV}: allocation folder {allocation_dir} does not exist")
        start = environ.get(ALLOCATION_START_ENV, "").strip()
        try:
            roll_start = date.fromisoformat(start) if start else None
        except ValueError:
            raise ValueError(f"{ALLOCATION_START_ENV}={start!r} must be a date like 2026-10-01") from None
        return cls(
            trial=trial,
            allocation_dir=allocation_dir,
            models_dir=existing_path(environ, MODELS_DIR_ENV, folder=True),
            roll_start=roll_start,
            pointer=pointer,
        )

    def args(self) -> list[str]:
        """목표 명령에 더할 인자.

        @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
        """
        chosen = ("--allocation", str(self.trial)) if self.pointer is None else ("--policy-pointer", str(self.pointer))
        args = [
            *chosen,
            "--allocation-dir", str(self.allocation_dir),
            "--models-dir", str(self.models_dir),
        ]  # fmt: skip
        if self.roll_start is not None:
            args += ["--roll-start", self.roll_start.isoformat()]
        return args


@dataclass(frozen=True, slots=True, kw_only=True)
class FullHistorySettings:
    """합격한 1층을 모든 날로 다시 배울 때 목표 명령이 자격을 보는 두 장부의 폴더. 읽기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """

    confirmation_dir: Path
    holdout_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str], attempt: int | str | None) -> "FullHistorySettings | None":
        """비었거나 `off`면 None이다. 켰는데 1층 번호나 폴더가 없거나 다른 값이면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
        """
        raw = environ.get(FULL_HISTORY_ENV, "").strip()
        if raw in ("", "off"):
            return None
        if raw != "on":
            raise ValueError(f"{FULL_HISTORY_ENV}={raw!r} must be on or off")
        # 가리키는 파일을 쓰면 그 파일이 합격한 시도의 번호를 준다(13.7.5).
        if not isinstance(attempt, int) and not (attempt is None and environ.get(POLICY_POINTER_ENV, "").strip()):
            raise ValueError(f"{FULL_HISTORY_ENV}=on needs the number of the accepted attempt in {ATTEMPT_ENV}")
        return cls(
            confirmation_dir=existing_path(environ, CONFIRMATION_DIR_ENV, folder=True),
            holdout_dir=existing_path(environ, HOLDOUT_DIR_ENV, folder=True),
        )

    def args(self) -> list[str]:
        """목표 명령에 더할 인자.

        @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
        """
        return [
            "--full-history",
            "--confirmation-dir", str(self.confirmation_dir),
            "--holdout-dir", str(self.holdout_dir),
        ]  # fmt: skip


def _pointer_folder(environ: Mapping[str, str]) -> Path | None:
    """가리키는 파일의 폴더. 비면 None이다. 그 파일을 읽을 수 없거나 번호와 함께 있으면 ValueError다."""
    if not environ.get(POLICY_POINTER_ENV, "").strip():
        return None
    # 목표 명령처럼 빈칸만 든 값도 있는 것으로 본다. 여기서 넘기면 07:30에 가서야 거절된다.
    both = [name for name in (ALLOCATION_TRIAL_ENV, ALLOCATION_START_ENV, ATTEMPT_ENV) if environ.get(name)]
    if both:
        raise ValueError(f"{POLICY_POINTER_ENV} cannot be used with {', '.join(both)}; empty one side")
    try:
        folder = existing_path(environ, POLICY_POINTER_ENV, folder=True)
    except ValueError as error:
        raise ValueError(f"{error}; in a container, add {_POINTER_OVERLAY} to the compose files") from None
    try:
        (folder / _POINTER_FILE).read_bytes()
    except OSError as error:
        raise ValueError(
            f"{POLICY_POINTER_ENV}: cannot read {folder / _POINTER_FILE}: {type(error).__name__}"
        ) from None
    return folder


def pointed_text(folder: Path) -> str:
    """시작 로그에 적을, 가리키는 파일의 1층 번호와 정책의 달. 맞는지는 목표 명령이 날마다 본다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    content = _content(folder / _POINTER_FILE) or {}
    prediction = content.get("prediction")
    attempt = prediction.get("attempt") if isinstance(prediction, Mapping) else None
    month = _month_text(content.get("month"))
    if type(attempt) is not int or month is None:
        return "unreadable"
    return f"attempt {attempt}, policy of {month}"


def _month_text(value: object) -> str | None:
    return value if isinstance(value, str) and _MONTH.fullmatch(value) else None


def chosen_account(environ: Mapping[str, str]) -> str | None:
    """정한 계좌의 이름. 비면 None이고, 두 이름이 아니면 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    name = environ.get(ACCOUNT_ENV, "").strip()
    if name not in ("", PAPER, LIVE):
        raise ValueError(f"{ACCOUNT_ENV}={name!r} must be {PAPER} or {LIVE}")
    return name or None


def another_account(found: Path | Mapping[str, Any], account: str | None) -> str | None:
    """목표 파일이나 결과 파일이 정한 계좌의 것이 아니면 그 까닭, 맞으면 None이다.

    모의(정하지 않은 때도)는 이름이 없는 파일도 자기 것으로 받는다. 실전은 읽을 수 없거나 이름이 없으면 받지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    wanted, content = account or PAPER, _content(found) or {}
    if "account" not in content:
        return None if wanted == PAPER else f"계좌의 이름이 없음(정한 계좌는 {wanted})"
    if content["account"] == wanted:
        return None
    return f"다른 계좌({str(content['account'])[:_ACCOUNT_SHOWN]})의 것임(정한 계좌는 {wanted})"


def layer1_attempt(environ: Mapping[str, str]) -> int | str | None:
    """아침 목표의 1층: 시도 번호, "없음"(NO_LAYER1), 비면 None(순위 1위). 다른 글은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    if environ.get(ATTEMPT_ENV, "").strip() == NO_LAYER1:
        return NO_LAYER1
    try:
        return positive_number(environ, ATTEMPT_ENV)
    except ValueError as error:
        raise ValueError(f"{error} or {NO_LAYER1}") from None


def positive_number(environ: Mapping[str, str], name: str) -> int | None:
    """환경 변수 name의 양의 정수. 비면 None, 틀리면 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    raw = environ.get(name, "").strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) <= 0:
        raise ValueError(f"{name}={raw!r} must be a positive whole number")
    return int(raw)


def existing_path(environ: Mapping[str, str], name: str, *, folder: bool) -> Path:
    """환경 변수 name이 가리키는 이미 있는 폴더나 파일의 절대 경로. 아니면 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """
    raw = environ.get(name, "").strip()
    if not raw:
        raise ValueError(f"{name} is required")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name}={raw!r} must be an absolute path")
    if folder and not path.is_dir():
        raise ValueError(f"{name}={raw!r} is not an existing folder")
    if not folder and not path.is_file():
        raise ValueError(f"{name}={raw!r} is not an existing file")
    return path


def result_path(targets_dir: Path, day: date) -> Path:
    """그날 결과 파일의 경로.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    return Path(targets_dir) / "service" / f"{day.isoformat()}.json"


# 목표 명령이 운용 정책을 쓸 수 없어 거부한 까닭의 이름(실험 쪽 TargetsRefused의 no_policy).
# @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
NO_POLICY = "no_policy"


def read_result(targets_dir: Path, day: date, account: str | None = None) -> dict[str, Any] | None:
    """그날 결과. 아직 없으면 None이고, 깨졌거나 정한 계좌(account)의 것이 아니면 `failed`와 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    path = result_path(targets_dir, day)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return {"status": "failed", "detail": f"결과 파일 {path}을 읽을 수 없음: {type(error).__name__}"}
    ok = isinstance(data, dict) and data.get("day") == day.isoformat()
    if ok and (problem := another_account(data, account)) is not None:
        return {"status": "failed", "detail": f"결과 파일이 {problem}"}
    if ok and data.get("status") == "done" and isinstance(data.get("file"), str):
        return data
    if ok and data.get("status") == WAITING:
        return {
            "status": WAITING,
            "reason": str(data.get("reason") or "stale_calendar"),
            "detail": str(data.get("detail") or "까닭 없음"),
            "retry_until": str(data.get("retry_until") or ""),
        }
    if ok and data.get("status") == "failed":
        found = {"status": "failed", "detail": str(data.get("detail") or "까닭 없음")}
        return {**found, "reason": NO_POLICY} if data.get("reason") == NO_POLICY else found
    return {"status": "failed", "detail": f"결과 파일 {path}의 모양이 틀림"}


class TargetsLoop:
    """거래일마다 07:30부터 그날 목표를 한 번 만든다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """

    def __init__(
        self,
        settings: TargetsServiceSettings,
        run_module: RunModule,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._run_module = run_module
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._calendar = MarketCalendar(settings.holidays_file)
        self._told: set[date] = set()

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(CHECK_INTERVAL.total_seconds())

    def tick(self) -> None:
        """할 때가 되었고 그날 결과가 없으면 목표를 만든다."""
        now = self._now()
        local = now.astimezone(_KST)
        day = local.date()
        if local.time() < TARGETS_TIME:
            return
        try:
            if not self._calendar.is_trading_day(day):
                return
            opening = datetime.combine(day, self._calendar.open_time(day), _KST)
        except MarketCalendarError as error:
            if day not in self._told:
                self._told.add(day)
                _LOG.error("cannot tell whether %s is a trading day: %s", day, error)
            return
        deadline = opening + DEADLINE_AFTER_OPEN
        if now >= deadline:
            return
        path = result_path(self._settings.targets_dir, day)
        if not path.exists():
            self._make(day, deadline, opening, attempts=0)
            return
        waiting = _read_waiting(path, day)
        # 다른 계좌의 서비스가 기다리는 결과를 덮어쓰지 않는다. 폴더를 나눠 쓴 잘못은 띄울 때 알린다(made_with_another).
        if waiting is not None and another_account(waiting, self._settings.account) is None:
            self._retry(day, deadline, opening, waiting)

    def _retry(self, day: date, deadline: datetime, opening: datetime, waiting: dict[str, Any]) -> None:
        """기다리는 날: 마지막 시각이 지나면 실패로 끝내고, 새 종가가 왔으면 다시 만든다(13.7.2)."""
        retry_until = opening - RETRY_STOP_BEFORE_OPEN
        attempts = int(waiting.get("attempts") or 0)
        if self._now() >= retry_until:
            record = {
                "day": day.isoformat(),
                "at": self._now().isoformat(),
                **self._named(),
                "status": "failed",
                "detail": _gave_up(
                    str(waiting.get("detail") or "stale_calendar"),
                    retry_until,
                    attempts,
                    str(waiting.get("reason") or "stale_calendar"),
                ),
            }
            _LOG.error("targets of %s failed: %s", day, record["detail"])
            _write(result_path(self._settings.targets_dir, day), record)
            return
        mark = stored_data_mark(self._settings.data_dir, day)
        if all(value is None for value in mark.values()):
            return  # 읽지 못하면 이번 차례만 건너뛴다.
        before = waiting.get("last_data")
        if isinstance(before, dict):
            if mark == before:
                return
        elif mark["index"] is None or mark["index"] == waiting.get("last_close"):
            return  # 옛 판의 기다림은 KOSPI 종가의 날만 견준다.
        _LOG.info("new data arrived; making the targets of %s again", day)
        self._make(day, deadline, opening, attempts=attempts)

    def _make(self, day: date, deadline: datetime, opening: datetime, *, attempts: int) -> None:
        settings = self._settings
        if settings.transition_config is not None:
            handled = self._make_transition(day, deadline)
            if handled:
                return
        args = [
            "targets",
            "--date", day.isoformat(),
            "--data-dir", str(settings.data_dir),
            "--journal-dir", str(settings.journal_dir),
            "--settings", str(settings.research_settings),
            "--targets-dir", str(settings.targets_dir),
        ]  # fmt: skip
        if settings.attempt is not None:
            args += ["--attempt", str(settings.attempt)]
        if settings.account is not None:
            args += ["--account", settings.account]
        if settings.paper_holdings_file is not None:
            args += ["--paper-holdings-file", str(settings.paper_holdings_file)]
        if settings.apply_paper_holdings:
            args += ["--apply-paper-holdings"]
        # 거부(no_attempt, no_policy, no_inputs)나 실패여도 번호 없이 다시 부르지 않는다(고정 규칙으로 몰래 바꾸지 않음).
        if settings.allocation is not None:
            args += settings.allocation.args()
        if settings.full_history is not None:
            args += settings.full_history.args()
        if settings.live is not None:
            args += settings.live.args()
        _LOG.info("making the targets of %s", day)
        # 명령이 도는 동안 종가가 와도 놓치지 않게 부르기 전에 읽는다.
        mark = stored_data_mark(settings.data_dir, day)
        last = date.fromisoformat(mark["index"]) if mark["index"] is not None else None
        timeout = (deadline - self._now()).total_seconds()
        result = self._run_module("roboframework.experiments", args, timeout, True)
        if self._stop.is_set() and result.code is None:
            return
        attempts += 1
        name = f"{day.isoformat()}.json"
        now = self._now()
        record: dict[str, Any] = {"day": day.isoformat(), "at": now.isoformat(), **self._named()}
        retry_until = opening - RETRY_STOP_BEFORE_OPEN
        if result.code == 0 and (settings.targets_dir / name).is_file():
            used = used_attempt(settings.targets_dir / name)
            if (problem := another_account(settings.targets_dir / name, settings.account)) is not None:
                record |= {"status": "failed", "detail": f"목표 파일이 {problem}"}
                _LOG.error("targets of %s failed: %s", day, record["detail"])
            elif not _follows(settings, used):
                # 번호를 모르는 명령이나 손댄 파일이다. 굳힌 것과 다른 예측으로 주문하지 않는다.
                detail = _another_targets(settings, used)
                record |= {"status": "failed", "detail": detail}
                _LOG.error("targets of %s failed: %s", day, detail)
            else:
                record |= {"status": "done", "file": name}
                chosen = "the top of the ranking" if settings.attempt is None else f"fixed by {ATTEMPT_ENV}"
                if _pointer(settings) is not None:
                    chosen = f"the policy pointer, policy of {used.month}"
                if settings.live is not None:
                    chosen = f"the live pointer, {used.live_kind}"
                if used.has_no_layer1:
                    chosen += ", only cash"
                _LOG.info("targets of %s are %s, layer 1 attempt %s (%s)", day, name, used.attempt, chosen)
                if used.differs:
                    _LOG.warning(
                        "the allocation policy learned on layer 1 attempt %s, but the targets of %s use attempt %s",
                        used.learned_on, day, used.attempt,
                    )
                for note in full_history_notes(settings.targets_dir / name, whole=True):
                    _LOG.warning("targets of %s: %s", day, note)
        elif refusal_reason(result) == "stale_calendar" and calendar_is_wrong(self._calendar, day, last):
            # 휴장이라는 날에 종가가 있다. 기다려도 낫지 않는다(13.7.2).
            record |= {"status": "failed", "detail": f"{CALENDAR_WRONG}: {targets_failure(result)}"}
            _LOG.error("targets of %s failed: %s", day, record["detail"])
        elif refusal_reason(result) in RETRYABLE_REASONS and now < retry_until:
            record |= {
                "status": WAITING,
                "reason": refusal_reason(result),
                "detail": targets_failure(result),
                "attempts": attempts,
                "last_close": mark["index"],
                "last_data": mark,
                "retry_until": retry_until.isoformat(),
            }
            _LOG.warning("targets of %s wait for a new close: %s", day, record["detail"])
        else:
            detail = targets_failure(result)
            if refusal_reason(result) in RETRYABLE_REASONS:
                # 다시 할 수 있는 거부였지만 마지막 시각이 지났다.
                detail = _gave_up(detail, retry_until, attempts, str(refusal_reason(result)))
            record |= {"status": "failed", "detail": detail}
            if (_pointer(settings) is not None or settings.live is not None) and refusal_reason(result) == NO_POLICY:
                # 다시 배운 정책의 거부다. 매매 서비스가 알림에 되돌리기 버튼을 달게 한다(14.8.4).
                record["reason"] = NO_POLICY
            _LOG.error("targets of %s failed: %s", day, record["detail"])
        _write(result_path(settings.targets_dir, day), record)

    def _make_transition(self, day: date, deadline: datetime) -> bool:
        """전환기 설정이 오늘 활성(또는 만료)이면 합산 목표를 만들고 True를 돌려준다. 시작 전이면 False."""
        from roboframework.services.targets_transition import read_transition_plan, run_transition_targets

        settings = self._settings
        assert settings.transition_config is not None
        now = self._now()
        name = f"{day.isoformat()}.json"
        record: dict[str, Any] = {"day": day.isoformat(), "at": now.isoformat(), **self._named()}
        try:
            plan = read_transition_plan(settings.transition_config)
        except (OSError, ValueError, KeyError, TypeError) as error:
            record |= {"status": "failed", "detail": f"전환기 설정을 읽지 못함: {error}"}
            _LOG.error("targets of %s failed: %s", day, record["detail"])
            _write(result_path(settings.targets_dir, day), record)
            return True
        base_args = [
            "targets",
            "--date", day.isoformat(),
            "--data-dir", str(settings.data_dir),
            "--journal-dir", str(settings.journal_dir),
            "--settings", str(settings.research_settings),
        ]
        if settings.account is not None:
            base_args += ["--account", settings.account]
        if settings.paper_holdings_file is not None:
            base_args += ["--paper-holdings-file", str(settings.paper_holdings_file)]
        if settings.apply_paper_holdings:
            base_args += ["--apply-paper-holdings"]
        if settings.full_history is not None:
            base_args += settings.full_history.args()
        timeout = (deadline - now).total_seconds()
        outcome = run_transition_targets(
            plan,
            day=day,
            base_args=base_args,
            targets_dir=settings.targets_dir,
            allocation_dir=None if settings.allocation is None else settings.allocation.allocation_dir,
            models_dir=None if settings.allocation is None else settings.allocation.models_dir,
            run_module=self._run_module,
            timeout=timeout,
            is_stopping=self._stop,
        )
        if outcome.status == "before_window":
            return False
        if outcome.status == "stopped":
            return True
        if outcome.status == "done":
            record |= {"status": "done", "file": name, "transition": outcome.metadata}
            _LOG.info("blended transition targets of %s are %s (new_share=%s)", day, name, plan.window.new_share)
            if outcome.warning is not None:
                _LOG.warning("targets of %s: %s", day, outcome.warning)
        else:
            record |= {"status": "failed", "detail": outcome.detail}
            _LOG.error("targets of %s failed: %s", day, outcome.detail)
        _write(result_path(settings.targets_dir, day), record)
        return True

    def _named(self) -> dict[str, str]:
        # 명령이 2로 끝나면 출력이 없으므로 이 서비스가 정한 이름을 적는다. 정하지 않았으면 칸이 없다.
        return {} if self._settings.account is None else {"account": self._settings.account}

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")


@dataclass(frozen=True, slots=True)
class UsedAttempt:
    """목표 파일에 적힌 1층 시도의 번호와 운용 정책이 배운 1층 시도의 번호. 모르면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """

    attempt: int | None = None
    learned_on: int | None = None
    is_fixed: bool = False
    # 1층이 "없음"이라 적힌 목표인가(chosen_by). 번호가 비었는지로 보지 않는다.
    has_no_layer1: bool = False
    # "없음"이라 적힌 대로 번호, 종목, 운용 정책이 하나도 없는가. 아니면 깨진 파일이다.
    is_cash: bool = False
    # 모든 날로 다시 배우는 길로 만든 목표인가(시험한 길이로 돌아갔어도 참).
    has_full_history: bool = False
    # 3층(운용 시도나 가리키는 파일)으로 만든 목표인가. 모르는 모양이어도 칸이 있으면 참이다.
    has_allocation: bool = False
    # 가리키는 파일의 다시 배운 정책으로 만든 목표인가(allocation.source)와, 그 정책의 달(YYYY-MM, 모르면 None).
    is_deployed: bool = False
    month: str | None = None
    # 실전의 가리키는 파일로 만든 목표면 그 종류(policy, pilot, rule, cash).
    live_kind: str | None = None
    is_soft_pilot: bool = False

    @property
    def differs(self) -> bool:
        """운용 정책이 다른 1층 시도로 배웠으면 참. 하나라도 모르면 거짓이다."""
        return None not in (self.attempt, self.learned_on) and self.attempt != self.learned_on


def used_attempt(target: Path | Mapping[str, Any]) -> UsedAttempt:
    """목표 파일(또는 그 내용)에서 쓴 1층 시도를 읽는다. 읽을 수 없거나 모르는 모양이면 그 칸이 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    content = _content(target)
    if content is None:
        return UsedAttempt()
    allocation = content.get("allocation")
    source = allocation.get("learned_on") if isinstance(allocation, Mapping) else None
    learned = source.get("attempt") if isinstance(source, Mapping) else None
    is_deployed = isinstance(allocation, Mapping) and allocation.get("source") == _DEPLOYED
    deployed = allocation.get("deployed") if is_deployed and isinstance(allocation, Mapping) else None
    attempt = content.get("attempt")
    has_no_layer1 = content.get("chosen_by") == NO_LAYER1
    return UsedAttempt(
        attempt=attempt if type(attempt) is int else None,
        learned_on=learned if type(learned) is int else None,
        is_fixed=content.get("chosen_by") == "user",
        has_no_layer1=has_no_layer1,
        is_cash=(
            has_no_layer1
            and "attempt" in content
            and attempt is None
            and content.get("allocation") is None
            and not (isinstance(weights := content.get("target"), Mapping) and weights.get("weights"))
        ),
        has_full_history=isinstance(content.get("full_history"), Mapping),
        has_allocation=allocation is not None,
        is_deployed=is_deployed,
        month=_month_text(deployed.get("month")) if isinstance(deployed, Mapping) else None,
        live_kind=_live_kind(content.get("pointer")),
        is_soft_pilot=isinstance(allocation, Mapping) and allocation.get("source") == "soft_pilot",
    )


def _live_kind(pointer: object) -> str | None:
    kind = pointer.get("kind") if isinstance(pointer, Mapping) else None
    return kind if isinstance(kind, str) and kind in _LIVE_KINDS else None


def _content(target: Path | Mapping[str, Any]) -> Mapping[str, Any] | None:
    if isinstance(target, Path):
        try:
            target = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
    return target if isinstance(target, Mapping) else None


def full_history_notes(target: Path | Mapping[str, Any], *, whole: bool = False) -> list[str]:
    """모든 날로 다시 배운 목표에서 사람에게 알릴 줄: 시험한 길이로 돌아감, 두 길이를 견주지 못함. 없으면 빈 목록이다.

    문제는 갈래와 예외의 이름만 적는다. 온 글에는 경로와 예외의 글이 있어 `whole`일 때만(로그) 싣는다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    content = _content(target)
    found = None if content is None else content.get("full_history")
    if not isinstance(found, Mapping):
        return []
    notes = []
    if found.get("used") == "tested":
        notes.append("모든 날로 배운 모델이 뚜렷이 못해, 시험한 길이로 배운 모델로 돌아갔다.")
    problem = found.get("problem")
    if problem is not None:
        text = " ".join(str(problem).split()) if whole else _problem_kinds(str(problem))
        notes.append(f"모든 날로 배운 모델과 시험한 길이의 모델을 견주거나 적지 못했다(목표는 냈다): {text}")
    return notes


def _problem_kinds(problem: str) -> str:
    """`이름: 글; 이름: 글` 꼴의 문제에서 갈래와 예외의 이름만. 이름을 못 찾으면 글을 싣지 않고 로그를 보라고 한다."""
    names = list(dict.fromkeys(_ERROR_NAME.findall(problem)))[:_PROBLEM_NAMES]
    return ", ".join(f"{_error_kind(name)}({_short(name)})" for name in names) or "까닭은 목표 서비스의 로그에 있음"


def _short(name: str) -> str:
    return name if len(name) <= _ERROR_NAME_LIMIT else name[: _ERROR_NAME_LIMIT - 1] + "…"


def _error_kind(name: str) -> str:
    found = getattr(builtins, name, None)
    if isinstance(found, type) and issubclass(found, OSError):
        return "파일이나 연결 문제"
    if found is MemoryError:
        return "메모리 부족"
    return "계산이나 자료 문제"


def _pointer(settings: TargetsServiceSettings) -> Path | None:
    return None if settings.allocation is None else settings.allocation.pointer


def _follows(settings: TargetsServiceSettings, used: UsedAttempt) -> bool:
    """목표 파일이 설정대로 만들어졌는가. 현금을 고르지 않았는데 현금 목표면 거짓이다(그대로 쓰면 보유를 모두 판다)."""
    if settings.live is not None:
        # 지금의 가리키는 파일로 만든 것인지는 목표 명령이 본다. 여기서는 종류와 내용이 맞는지만 본다.
        if used.live_kind == _CASH:
            return used.is_cash
        if used.live_kind == _PILOT:
            return used.is_soft_pilot and used.attempt is not None and not used.has_no_layer1 and not used.has_full_history
        return used.live_kind is not None and used.attempt is not None and not used.has_no_layer1 and not used.is_soft_pilot
    if used.live_kind == _PILOT or used.is_soft_pilot:
        return False
    if settings.attempt == NO_LAYER1:
        return used.is_cash
    if used.has_no_layer1 or used.is_deployed != (_pointer(settings) is not None):
        return False
    if used.is_deployed:
        return used.has_full_history == (settings.full_history is not None)
    # 번호를 준 때는 목표 명령이 다른 번호의 파일을 거절한다. 주지 않으면 남은 파일을 그대로 돌려주므로 여기서 본다.
    if used.has_allocation and settings.allocation is None:
        return False
    if settings.attempt is None:
        return True
    return used.attempt == settings.attempt and used.has_full_history == (settings.full_history is not None)


def _another_targets(settings: TargetsServiceSettings, used: UsedAttempt) -> str:
    if settings.live is not None:
        return "실전의 가리키는 파일로 만들지 않았거나 종류와 내용이 다른 목표"
    if settings.attempt == NO_LAYER1:
        if used.has_no_layer1:
            return "1층이 없다고 적혔는데 시도 번호나 종목이 남은 깨진 목표"
        return f"1층이 없는 현금 목표가 아니라 {used.attempt}번으로 만든 목표"
    if used.has_no_layer1:
        wanted = "순위 1위가" if settings.attempt is None else f"굳힌 1층 시도 {settings.attempt}번이"
        if _pointer(settings) is not None:
            wanted = "가리키는 파일의 1층이"
        return f"{wanted} 아니라 1층이 없는 현금 목표"
    if used.is_deployed != (_pointer(settings) is not None):
        if used.is_deployed:
            return "가리키는 파일을 껐는데 그 정책으로 만든 목표"
        return "가리키는 파일의 정책으로 만들지 않은 목표"
    if used.has_allocation and settings.allocation is None:
        return "운용 시도를 쓰지 않는데 운용 시도로 만든 목표"
    if used.is_deployed or used.attempt == settings.attempt:
        if settings.full_history is None:
            return "모든 날로 다시 배우기를 껐는데 그 길로 만든 목표"
        return "모든 날로 다시 배우지 않은 모델로 만든 목표"
    return f"굳힌 1층 시도 {settings.attempt}번이 아니라 {used.attempt}번으로 만든 목표"


def made_with_another(settings: TargetsServiceSettings, now: datetime) -> str | None:
    """오늘(한국 시각)의 목표 파일이 이미 설정과 다르게 만들어져 있으면 알릴 글. 아니면 None이다.

    굳히지 않은 서비스(순위 1위)는 현금 목표를 만났을 때만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    day = require_aware(now, "now").astimezone(_KST).date()
    path = settings.targets_dir / f"{day.isoformat()}.json"
    for made in (path, result_path(settings.targets_dir, day)):
        if made.exists() and another_account(made, settings.account) is not None:
            return (
                f"{made} is not for the account {settings.account or PAPER} ({ACCOUNT_ENV}); it is not used."
                " Each account needs its own targets folder"
            )
    if not path.exists():
        return None
    found = used_attempt(path)
    if _follows(settings, found):
        return None
    if settings.live is not None:
        return f"the targets of {day} were not made by the live pointer; they are not used. Move {path} away"
    if found.has_no_layer1 and settings.attempt != NO_LAYER1:
        wanted = "the top of the ranking" if settings.attempt is None else settings.attempt
        if _pointer(settings) is not None:
            wanted = "the policy pointer"
        return (
            f"the targets of {day} were already made with layer 1 attempt {NO_LAYER1} (only cash), not {wanted};"
            " if they are used, every holding is sold. Send /auto off to stop the orders of the day;"
            " to make the targets again, follow Deploy.md 13.7.4"
        )
    wants_cash = settings.attempt == NO_LAYER1
    if not wants_cash and found.is_deployed != (_pointer(settings) is not None):
        how = "with" if found.is_deployed else "without"
        state = "off" if found.is_deployed else "on"
        return (
            f"the targets of {day} were already made {how} the policy pointer, but {POLICY_POINTER_ENV} is {state};"
            " it does not change them"
        )
    if not wants_cash and found.has_allocation and settings.allocation is None:
        return (
            f"the targets of {day} were already made with an allocation attempt, but {ALLOCATION_TRIAL_ENV} is not set;"
            " it does not change them"
        )
    is_same = not wants_cash and (found.is_deployed or found.attempt == settings.attempt)
    if is_same and settings.full_history is None:
        return f"the targets of {day} were already made with the full history, but {FULL_HISTORY_ENV} is off"
    if is_same:
        return (
            f"the targets of {day} were already made without the full history; {FULL_HISTORY_ENV} does not change them"
        )
    return (
        f"the targets of {day} were already made with layer 1 attempt {found.attempt}, not {settings.attempt};"
        " the fixed number does not change them"
    )


def refusal_reason(result: CommandResult) -> str | None:
    """목표 명령이 거부한 까닭(출력 JSON의 reason). 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return None
    reason = data.get("reason") if isinstance(data, dict) else None
    return reason if isinstance(reason, str) and reason else None


def calendar_is_wrong(calendar: MarketCalendar, day: date, last_close: date | None) -> bool:
    """가장 늦은 KOSPI 종가의 날이 휴장일 파일로 센 day의 직전 거래일보다 뒤인지. 모르면 거짓이다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    if last_close is None:
        return False
    past = day - timedelta(days=1)
    try:
        for _ in range(_PREVIOUS_DAY_LOOKBACK):
            if calendar.is_trading_day(past):
                return last_close > past
            past -= timedelta(days=1)
    except MarketCalendarError:
        return False
    return False


def stored_data_mark(data_dir: Path, day: date) -> dict[str, str | None]:
    """목표에 필요한 저장된 자료의 표시: KOSPI 종가와 원주가의 마지막 날, 수정주가 파일의 바뀜. 읽지 못한 것은 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    mark: dict[str, str | None] = {"index": None, "raw": None, "adjusted": None}
    try:
        mark["index"] = _day_text(latest_close(data_dir, day))
    except Exception as error:  # noqa: BLE001 - 다시 하기의 기준 하나만 잃는다.
        _LOG.warning("cannot read the KOSPI closes: %s", type(error).__name__)
    try:
        from roboframework.storage import RawDailyBarStore

        days = RawDailyBarStore(data_dir).stored_days(Market.KR, day - _CLOSE_LOOKBACK, day - timedelta(days=1))
        mark["raw"] = _day_text(max(days)) if days else None
    except Exception as error:  # noqa: BLE001
        _LOG.warning("cannot read the raw price days: %s", type(error).__name__)
    try:
        mark["adjusted"] = _adjusted_files_mark(data_dir, day)
    except OSError as error:
        _LOG.warning("cannot read the adjusted price files: %s", type(error).__name__)
    return mark


def _adjusted_files_mark(data_dir: Path, day: date) -> str | None:
    """수정주가 파일들(그해와 앞 해)의 이름·크기·바꾼 시각의 SHA-256. 없으면 None이다.

    마지막 날이 그대로여도 빠진 종목이 채워질 수 있으므로 날이 아니라 파일의 바뀜으로 본다.
    """
    from roboframework.storage.files import market_folder

    # 저장소(Data.md 3절)의 수정주가 폴더 이름.
    folder = market_folder(data_dir, "daily_adjusted", Market.KR)
    entries = []
    for year in (day.year - 1, day.year):
        for path in sorted(folder.glob(f"{year:04d}*")):
            info = path.stat()
            entries.append(f"{path.name}:{info.st_size}:{info.st_mtime_ns}")
    if not entries:
        return None
    return hashlib.sha256("\n".join(entries).encode()).hexdigest()


def latest_close(data_dir: Path, day: date) -> date | None:
    """day 앞의 가장 늦은 KOSPI 종가의 날. 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    from roboframework.storage import IndexCloseStore

    closes = IndexCloseStore(data_dir).read(Market.KR, "KOSPI", day - _CLOSE_LOOKBACK, day - timedelta(days=1))
    return max(closes) if closes else None


def _day_text(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def _gave_up(detail: str, retry_until: datetime, attempts: int, reason: str) -> str:
    when = retry_until.astimezone(_KST).strftime("%H:%M")
    waited = WAITED_FOR.get(reason, WAITED_FOR["stale_calendar"])
    return f"{detail} ({when}까지 {waited}가 오지 않음, {attempts}번 시도)"


def _read_waiting(path: Path, day: date) -> dict[str, Any] | None:
    """기다리는 결과 파일이면 그 내용, 아니면 None이다."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if isinstance(data, dict) and data.get("day") == day.isoformat() and data.get("status") == WAITING:
        return data
    return None


def targets_failure(result: CommandResult) -> str:
    """목표 명령이 실패한 까닭을 한 줄로.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    if result.code is None:
        return "시간 안에 끝나지 않음"
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("reason"):
        return f"{data['reason']}: {data.get('message', '')}".rstrip(": ")
    if result.code == 0:
        return "목표 파일이 없음"
    return f"종료 코드 {result.code}" + (f", {result.last_error_line}" if result.last_error_line else "")


def _write(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".result-")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
