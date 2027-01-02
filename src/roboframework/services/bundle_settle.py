"""매매 서비스가 지난달의 묶음의 결과를 저녁마다 굳혀 보고 짧게 알리는 단계. 켤 때만 가져온다.

세고 굳히는 일은 `python -m roboframework.trading bundle`이 새 프로세스로 한다. 여기서는 부르는 때와 알리는 글만 정한다.

@doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
"""

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

from roboframework.services.asked_targets import is_writable
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.market_days import MarketCalendar
from roboframework.services.runner import LOGGER_NAME

# 켜는 변수. 비었거나 off면 끈다.
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
BUNDLE_SETTLE_ENV = "ROBOFRAMEWORK_BUNDLE_SETTLE"
# 견줌에 드는 시세가 확정되고 시도의 수를 세는 때(EngineTrading.md 9.12).
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
SETTLE_TIME = time(18, 10)
# 달마다 이만큼의 저녁까지만 부른다.
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
SETTLE_ATTEMPTS = 10
# 명령 하나의 시간 한도(초). 기록을 읽기만 하고 계좌를 굴리지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
SETTLE_TIMEOUT = 300.0

PENDING, DONE, STOPPED = "pending", "done", "stopped"
# 한 번만 알리는 것(기록의 told).
_COMPARE, _DECIDE, _RECORDS, _SETTLED, _STOPPED = "compare", "decide", "records", "settled", "stopped"
# 홀드아웃 장부에서 정책 시험의 이름(실험 쪽 policy_test의 POLICY_MODEL_NAME). 매매 서비스는 실험 쪽을 가져오지 않는다.
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
POLICY_MODEL_NAME = "allocation-policy"
# 정책 시험 하나의 결과 파일(실험 쪽 policy_test의 TEST_FILE)과, 시험의 ID에서 폴더 이름으로 쓰는 길이.
# @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
POLICY_TEST_FILE = "policy_test.json"
_POLICY_FOLDER_LENGTH = 12
_ANSWER_VERSIONS = 100
_RECORD_NAME = re.compile(r"[0-9a-f]{64}")
# 사람이 정해야 하는 달에 명령이 말해 주는 선택(EngineTrading.md 9.12).
_DECIDE_HINT = "--never-qualified"
_NAMES = {
    "one_bundle": "한 묶음으로 돌기",
    "full_history": "모든 날로 배운 목표",
    "qualified": "자격",
    "policy_allowed": "3층에 대한 사용자의 답",
    "days": "매매한 날",
    "problems": "매매 기록의 문제 풀기",
    "net_return": "실전 묶음과의 순수익 견줌",
    "fills_reviewed": "체결의 견줌",
    "not_closed": "닫히지 않은 묶음",
}
_LOG = logging.getLogger(LOGGER_NAME)


def settle_enabled(environ: Mapping[str, str]) -> bool:
    """켜는 설정. 모르는 값은 변수 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    value = environ.get(BUNDLE_SETTLE_ENV, "").strip().lower()
    if value not in ("", "on", "off"):
        raise ValueError(f"{BUNDLE_SETTLE_ENV} must be on or off")
    return value == "on"


@dataclass(frozen=True, slots=True, kw_only=True)
class SettleRecord:
    """한 달을 몇 번 불렀고 무엇을 알렸는지. `<계좌 폴더>/service/bundle/<달>.json`이다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """

    month: str
    status: str = PENDING
    attempts: int = 0
    # 마지막으로 부른 날. 하루에 한 번만 부른다.
    last_day: str | None = None
    told: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordFolders:
    """`bundle` 명령이 자격을 보려고 읽는 폴더들. 주지 않은 것(None)은 명령이 모름으로 두므로 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """

    attempts: Path | None = None
    trials: Path | None = None
    first: Path | None = None
    second: Path | None = None
    locked: Path | None = None
    policy_tests: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RecordFolders":
        """명령과 같은 변수와 기본값(EngineTrading.md 9.12)으로 정한다.

        @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
        """

        def folder(name: str) -> Path | None:
            value = environ.get(f"ROBOFRAMEWORK_{name}_DIR", "").strip()
            return Path(value) if value else None

        attempts = folder("JOURNAL")
        beside = None if attempts is None else attempts.parent
        return cls(
            attempts=attempts,
            trials=folder("ALLOCATION") or (None if beside is None else beside / "allocations"),
            first=folder("CONFIRMATION"),
            second=folder("PORTFOLIO_CONFIRMATION"),
            locked=folder("HOLDOUT"),
            policy_tests=None if beside is None else beside / "policy_tests",
        )


class BundleSettler:
    """지난달을 굳히는 단계. `due`인 저녁에 `run`을 한 번 부른다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """

    def __init__(
        self,
        trading_dir: Path,
        calendar: MarketCalendar,
        run_module: RunModule,
        post: Callable[[str], bool],
        stop: threading.Event,
        records: RecordFolders | None = None,
    ) -> None:
        self._trading_dir = Path(trading_dir)
        self._calendar = calendar
        self._run_module = run_module
        self._post = post
        self._stop = stop
        self._records = records or RecordFolders()
        self._told: set[tuple[str, str]] = set()

    def path(self, month: str) -> Path:
        """그달의 기록 파일."""
        return self._trading_dir / "service" / "bundle" / f"{month}.json"

    def read(self, month: str) -> SettleRecord:
        """그달의 기록. 없거나 깨졌으면 처음부터다(굳힌 달을 다시 굳혀도 한 줄이라 안전하다)."""
        try:
            data = json.loads(self.path(month).read_text(encoding="utf-8"))
            found = SettleRecord(**{**data, "told": tuple(data["told"])})
            if found.month != month or found.status not in (PENDING, DONE, STOPPED) or type(found.attempts) is not int:
                raise ValueError("wrong values")
        except FileNotFoundError:
            return SettleRecord(month=month)
        except (OSError, ValueError, KeyError, TypeError) as error:
            _LOG.warning("the settling record of %s is unreadable: %s", month, type(error).__name__)
            return SettleRecord(month=month)
        return found

    def due(self, day: date) -> bool:
        """거래일 day의 저녁에 지난달을 부를지. 첫 거래일이 지난 뒤부터이고 하루 한 번이다. 달력을 모르면 MarketCalendarError다."""
        first = day.replace(day=1)
        while not self._calendar.is_trading_day(first):
            first += timedelta(days=1)
        if day <= first:
            return False
        record = self.read(_month_before(day))
        return (
            record.status == PENDING and record.attempts < SETTLE_ATTEMPTS and record.last_day != day.isoformat()
        )

    def run(self, day: date) -> None:
        """지난달을 한 번 굳혀 보고, 세던 달이면 알릴 것을 알린다.

        @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
        """
        month = _month_before(day)
        record = replace(self.read(month), last_day=day.isoformat())
        # 부르기 앞에 날을 적는다. 부르다 죽어도 같은 저녁에 되풀이하지 않는다. 부른 수는 끝난 뒤에 적는다.
        if not is_writable(self.path(month).parent) or not self._write(record):
            _LOG.error("cannot write the settling record of %s; trying again on the next trading day", month)
            return
        counted = replace(record, attempts=record.attempts + 1)
        try:
            found = self._settle(counted)
        except Exception:
            self._write(counted)
            raise
        if found is not None:
            self._write(found)

    def _settle(self, record: SettleRecord) -> SettleRecord | None:
        """굳혀 보고 새 기록을 준다. 멈춤 신호에 끊겼으면 None이다."""
        month = record.month
        files = self._full_history_targets(month)
        # 붙지 않은 폴더는 "기록이 없음"으로 읽혀 틀린 자격이 굳는다. 굳힌 줄은 고칠 수 없으므로 부르기 앞에 본다.
        missing = self._missing_records(files)
        settled = None if missing else self._bundle("settle", month)
        if self._stop.is_set() and settled is not None and settled.code is None:
            return None
        is_settled = settled is not None and settled.code == 0
        _LOG.info("settling %s: %s", month, "done" if is_settled else f"not yet ({missing or 'the command refused'})")
        report: Mapping[str, Any] | None = None
        is_counted = bool(files)
        if is_counted:
            status = self._bundle("status", month)
            if self._stop.is_set() and status.code is None:
                return None
            report = _document(status.stdout) if status.code == 0 else None
            if report is not None and (report.get("bundle") is None or _condition(report, "policy_allowed") is False):
                is_counted = False
        is_last = record.attempts >= SETTLE_ATTEMPTS
        if is_settled:
            if is_counted:
                record = self._tell(record, _SETTLED, _settled_text(month, report))
            # 알리지 못했으면 다음 저녁에 다시 부른다. 굳힌 줄은 그대로다.
            is_told = not is_counted or _SETTLED in record.told
            return replace(record, status=DONE if is_told else STOPPED if is_last else PENDING)
        if is_counted:
            needs_decision = settled is not None and _DECIDE_HINT in settled.stderr
            for key, text in _waiting_texts(month, report, missing, needs_decision=needs_decision).items():
                record = self._tell(record, key, text)
            if is_last:
                record = self._tell(record, _STOPPED, _stopped_text(month, report, missing))
        return replace(record, status=STOPPED) if is_last else record

    def _tell(self, record: SettleRecord, key: str, text: str) -> SettleRecord:
        """달마다 같은 것은 한 번만 알린다. 기록에 적지 못해도 켜져 있는 동안은 기억한다."""
        if key in record.told:
            return record
        if (record.month, key) not in self._told:
            if not self._post(f"[매매] {record.month} 모의 한 달: {text}"):
                return record
            self._told.add((record.month, key))
        return replace(record, told=(*record.told, key))

    def _bundle(self, action: str, month: str) -> CommandResult:
        try:
            return self._run_module(
                "roboframework.trading", ["bundle", action, "--month", month], SETTLE_TIMEOUT, True
            )
        except Exception as error:  # noqa: BLE001 - 부르지 못한 것도 실패한 부름으로 센다
            _LOG.warning("cannot run bundle %s of %s: %s", action, month, type(error).__name__)
            return CommandResult(None, "", "")

    def _full_history_targets(self, month: str) -> list[dict[str, Any]]:
        """그달에 모든 날로 다시 배우는 길의 목표로 주문한 날의 사본. 하루도 없으면 세는 달이 아니다."""
        found = []
        for path in sorted((self._trading_dir / "service" / "targets").glob(f"{month}-*.json")):
            try:
                content = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(content, dict) and content.get("full_history") is not None:
                found.append(content)
        return found

    def _missing_records(self, files: Sequence[Mapping[str, Any]]) -> str:
        """그달의 목표를 만들 때 있었던 것이 뚜렷한데 지금 보이지 않는 기록의 이름. 없으면 빈 글이다.

        모든 날로 배운 목표는 그 실험이 확인과 잠근 시험을 지났을 때만 나온다. 그래서 두 장부에 그 실험의 기록이 있어야 한다.
        잠근 시험의 다른 기록은 2층의 확인이나 정책 시험이 있었다는 증거다. 증거가 없는 것은 "없음"이 맞으므로 막지 않는다.
        """
        folders = self._records
        if not files:
            return ""
        experiments = {str(file.get("experiment_id")) for file in files}
        allocations = [file.get("allocation") for file in files]
        allocations = [item for item in allocations if isinstance(item, dict)]
        first, second = _record_names(folders.first, "*.json"), _record_names(folders.second, "*.json")
        locked = _record_names(folders.locked, "*/*.json")
        tests = {name: _locked_test(path) for name, path in locked.items()}
        unread = {name for name, test in tests.items() if test is None}
        policies = {name: test for name, test in tests.items() if test and test["model_name"] == POLICY_MODEL_NAME}
        attempts = {_folder_name(file.get("attempt")) for file in files}
        trials = {_folder_name(item.get("trial")) for item in allocations if item.get("trial") is not None}
        missing = {
            "시도 기록": folders.attempts is not None and not attempts <= _record_folders(folders.attempts),
            "운용 시도": folders.trials is not None and not trials <= _record_folders(folders.trials),
            "1층 확인 장부": folders.first is not None and not _has_each(experiments, first),
            "홀드아웃 장부": folders.locked is not None and (bool(unread) or not _has_each(experiments, locked)),
            "2층 확인 장부": folders.second is not None
            and folders.first is not None
            and _has_each(experiments, first)  # 1층 장부가 틀렸으면 남은 것이 2층의 것인지 모른다
            and not locked.keys() - policies.keys() - unread <= first.keys() | second.keys(),
            "두 구간 시험": folders.policy_tests is not None
            and any(item.get("rule") == "grpo" for item in allocations)
            and not all(
                (folders.policy_tests / name[:_POLICY_FOLDER_LENGTH] / POLICY_TEST_FILE).is_file()
                for name, test in policies.items()
                if test.get("error") is None  # 예외로 끝난 시험은 결과 파일을 남기지 않는다
            ),
        }
        return ", ".join(name for name, is_missing in missing.items() if is_missing)

    def _write(self, record: SettleRecord) -> bool:
        path = self.path(record.month)
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".bundle-")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(asdict(record), stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as error:
            _LOG.error("cannot write the settling record of %s: %s", record.month, type(error).__name__)
            return False
        return True


def _waiting_texts(
    month: str, report: Mapping[str, Any] | None, missing: str, *, needs_decision: bool
) -> dict[str, str]:
    """아직 굳히지 못한 달에 사람이 할 일의 글."""
    texts = {}
    if missing:
        texts[_RECORDS] = (
            f"있어야 할 기록이 보이지 않아 굳히지 않았다: {missing}. 폴더가 빈 자리이거나 틀린 경로인지 본다. "
            "고치면 그 뒤의 거래일 저녁에 굳힌다."
        )
    elif _has_command(report) and _condition(report, "net_return") is None:
        texts[_COMPARE] = (
            "실전 묶음과의 순수익을 아직 셈하지 않아 결과를 굳히지 못했다. 서버에서 "
            f"`bundle status --month {month}`을 부르고 거기 `comparison`의 `command`를 한 번 돌린다. "
            "그 뒤의 거래일 저녁에 다시 굳힌다."
        )
    if needs_decision:
        texts[_DECIDE] = (
            "이기지 못했는데 모자란 것이 자격뿐이라 저절로 굳히지 않는다. 그달에 자격이 있었으면 "
            f"`bundle close --month {month}`로 닫고, 처음부터 없었으면 "
            f"`bundle settle --month {month} --never-qualified --reason <까닭>`으로 굳힌다."
        )
    return texts


def _settled_text(month: str, report: Mapping[str, Any] | None) -> str:
    """굳힌 달의 글. 수익 수치와 폴더의 자리는 싣지 않는다."""
    if report is None:
        return f"결과를 굳혔다. 내용은 `bundle status --month {month}`로 본다."
    settled = report.get("settled")
    outcome = settled.get("outcome") if isinstance(settled, dict) else None
    status = report.get("status")
    if outcome == "lost":
        text = "결과를 굳혔다. 실전 묶음보다 순수익이 크지 않아 이 묶음은 닫혔다."
    elif status == "met":
        text = "결과를 굳혔다. 조건을 모두 지켰다. 실제 돈에 넣을지는 사람이 정한다."
    elif status == "to_review":
        text = f"결과를 굳혔다. 체결의 견줌만 남았다. 본 뒤 `bundle reviewed --month {month}`을 부른다."
    elif status == "not_met":
        again = report.get("recount_from")
        text = f"결과를 굳혔다. 조건을 채우지 못했다: {_names(report, False)}."
        text += f" 빨라도 {again}부터 새로 센다." if isinstance(again, str) else ""
    elif status in ("closed", "lost"):
        text = "결과를 굳혔다. 닫힌 묶음이라 실제 돈에 넣지 않는다."
    else:
        text = f"결과를 굳혔다. 아직 모르는 조건이 있다: {_names(report, None)}."
    if _has_command(report) and _condition(report, "net_return") is not None:
        text += (
            f" 두 묶음의 순수익은 셈하지 않았다(이 결과에는 들지 않음). 보려면 `bundle status --month {month}`의 "
            "`comparison`에 있는 `command`를 돌린다."
        )
    return text


def _stopped_text(month: str, report: Mapping[str, Any] | None, missing: str) -> str:
    waiting = "" if report is None else f" 모르는 조건: {_names(report, None)}."
    if missing:
        waiting = f" 보이지 않는 기록: {missing}."
    return (
        f"{SETTLE_ATTEMPTS}번 보았지만 결과를 굳히지 못해 그만 본다.{waiting} "
        f"`bundle status --month {month}`로 까닭을 보고 푼 뒤 `bundle settle --month {month}`을 손으로 부른다."
    )


def _names(report: Mapping[str, Any], answer: bool | None) -> str:
    """답이 answer인 조건들의 이름. 모르는 이름의 조건은 싣지 않는다."""
    names = [text for name, text in _NAMES.items() if name in _answers(report) and _answers(report)[name] is answer]
    return ", ".join(names) or "없음"


def _answers(report: Mapping[str, Any]) -> dict[str, Any]:
    items = report.get("conditions")
    if not isinstance(items, list):
        return {}
    return {str(item.get("name")): item.get("is_met") for item in items if isinstance(item, dict)}


def _condition(report: Mapping[str, Any] | None, name: str) -> Any:
    return None if report is None else _answers(report).get(name)


def _has_command(report: Mapping[str, Any] | None) -> bool:
    comparison = None if report is None else report.get("comparison")
    return isinstance(comparison, dict) and bool(comparison.get("command"))


def _record_names(folder: Path | None, pattern: str) -> dict[str, Path]:
    """장부의 기록(이름이 후보나 시험의 ID인 파일)."""
    if folder is None:
        return {}
    return {path.stem: path for path in folder.glob(pattern) if _RECORD_NAME.fullmatch(path.stem)}


def _has_each(experiments: set[str], records: Mapping[str, Path]) -> bool:
    """실험마다 후보의 기록이 있는가. 후보의 이름은 정답의 판마다 다르다(실험 쪽 confirmation_candidate).

    판이 오른 뒤에 지난달을 볼 수 있으므로 어느 판의 이름이든 받는다.
    """
    return all(
        name in records
        or any(
            hashlib.sha256(f"answer-v{version}\n{name}".encode()).hexdigest() in records
            for version in range(2, _ANSWER_VERSIONS)
        )
        for name in experiments
    )


def _record_folders(folder: Path) -> set[str]:
    return {path.parent.name for path in folder.glob("*/proposal.json")}


def _folder_name(number: object) -> str:
    return f"{number:06d}" if type(number) is int else str(number)


def _locked_test(path: Path) -> Mapping[str, Any] | None:
    """잠근 시험의 기록. 읽을 수 없거나 무엇을 시험했는지(model_name) 모르면 None이다."""
    try:
        found = _document(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    return found if found is not None and isinstance(found.get("model_name"), str) else None


def _document(text: str) -> Mapping[str, Any] | None:
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _month_before(day: date) -> str:
    return (day.replace(day=1) - timedelta(days=1)).isoformat()[:7]
