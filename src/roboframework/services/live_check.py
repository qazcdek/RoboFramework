"""모의와 실전의 설정을 나란히 놓고 폴더, 저장 파일, 구성의 이름이 겹치지 않는지 본다. 읽기만 한다.

키의 값은 읽지 않고, 자리가 아닌 값은 글에 옮기지 않는다. 모르는 것은 통과가 아니다.

@doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
"""

import enum
import os
import re
import stat
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from roboframework.services.engine_api import parse_env
from roboframework.services.secret_split import LIVE_STORE_NAME

# @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
PAPER_ENV_FILE_ENV = "ROBOFRAMEWORK_PAPER_ENV_FILE"
LIVE_COMPOSE_FILE = "compose.trading-live.yaml"
PAPER_COMPOSE_FILE = "compose.trading.yaml"
MAX_ENTRIES = 1_000_000

_ACCOUNT = "ROBOFRAMEWORK_ACCOUNT"
_PROJECT = "COMPOSE_PROJECT_NAME"
_KEY_FILE = "ROBOFRAMEWORK_SECRETS_KEY_FILE"
_STORE = "ROBOFRAMEWORK_SECRETS_FILE"
_TRADING_STORE = "ROBOFRAMEWORK_TRADING_SECRETS_FILE"
_RISK_DIR, _RISK_FILE, _RISK_NAME = "ROBOFRAMEWORK_RISK_DIR", "ROBOFRAMEWORK_RISK_SETTINGS", "ROBOFRAMEWORK_RISK_SETTINGS_NAME"
_COPIES = "ROBOFRAMEWORK_LIVE_TARGETS_DIR"
_RETRAIN = "ROBOFRAMEWORK_RETRAIN_DIR"
_LIVE_ONLY = ("ROBOFRAMEWORK_LIVE_TRADING_DIR", "ROBOFRAMEWORK_LIVE_PERMIT_DIR")
_LIVE_POINTER_NAME = "live-account"
_ORDER_KEY_PREFIX = "KIS_LIVE_ORDER_"
_PAPER_HOLDINGS_DIR = "ROBOFRAMEWORK_PAPER_HOLDINGS_DIR"
_PAPER_HOLDINGS_APPLY = "ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY"

_TRADING, _RISK, _TARGETS, _TELEGRAM = "계좌 폴더", "한도와 긴급 정지의 폴더", "목표 폴더", "보낼 함과 답의 폴더"
_HALT = "정지 파일의 폴더"
_MODELS, _POINTER, _PERMIT, _LEDGER, _KEYS = "1층 모델의 폴더", "가리키는 파일의 폴더", "허가 폴더", "실전 장부", "키 저장 파일"
_PAPER_FOLDERS: Mapping[str, tuple[str, ...]] = {
    _TRADING: ("ROBOFRAMEWORK_TRADING_DIR",),
    _RISK: (_RISK_DIR,),
    _TARGETS: ("ROBOFRAMEWORK_TARGETS_DIR",),
    _TELEGRAM: ("ROBOFRAMEWORK_TELEGRAM_DIR",),
    _MODELS: ("ROBOFRAMEWORK_TARGETS_MODELS_DIR",),
    _POINTER: ("ROBOFRAMEWORK_POLICY_POINTER",),
}
_PAPER_REQUIRED = (_TRADING, _RISK, _TARGETS, _TELEGRAM)
_LIVE_FOLDERS: Mapping[str, tuple[str, ...]] = {
    **_PAPER_FOLDERS,
    _TRADING: ("ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_LIVE_TRADING_DIR"),
    _POINTER: ("ROBOFRAMEWORK_LIVE_POLICY_POINTER", "ROBOFRAMEWORK_POLICY_POINTER"),
    _PERMIT: ("ROBOFRAMEWORK_LIVE_PERMIT_DIR",),
    _LEDGER: ("ROBOFRAMEWORK_LIVE_LEDGER_DIR",),
    _HALT: ("ROBOFRAMEWORK_LIVE_HALT_DIR",),
}
# 모의의 설정에 적힌 실전의 자리. 실전의 설정이 말하는 곳과 같아야 한다.
_POINTS_TO_LIVE = {
    "ROBOFRAMEWORK_LIVE_TRADING_DIR": _TRADING, "ROBOFRAMEWORK_LIVE_PERMIT_DIR": _PERMIT,
    "ROBOFRAMEWORK_LIVE_LEDGER_DIR": _LEDGER, "ROBOFRAMEWORK_LIVE_POLICY_POINTER": _POINTER,
    "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": _TELEGRAM, "ROBOFRAMEWORK_LIVE_HALT_DIR": _HALT,
}  # fmt: skip
# 저장 파일을 바꾸는 변수와 기본 이름(4.1.2의 표).
_PAPER_STORES = {
    _TRADING_STORE: "secrets-trading.json",
    _STORE: "secrets.json",
    "ROBOFRAMEWORK_COLLECTION_SECRETS_FILE": "secrets-collection.json",
    "ROBOFRAMEWORK_REALTIME_SECRETS_FILE": "secrets-realtime.json",
    "ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE": "secrets-telegram.json",
    "ROBOFRAMEWORK_FEEDBACK_SECRETS_FILE": "secrets-feedback.json",
}
# 두 계좌가 함께 써도 되거나 한쪽만 쓰는 그 밖의 자리. 실전의 자리가 이 안에 있으면 안 된다.
_SHARED = (
    "ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_JOURNAL_DIR", "ROBOFRAMEWORK_EXPERIMENTS_DIR", "ROBOFRAMEWORK_RESEARCH_SETTINGS",
    "ROBOFRAMEWORK_CONFIRMATION_DIR", "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR", "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_HOLDOUT_DIR", "ROBOFRAMEWORK_ALLOCATION_DIR", "ROBOFRAMEWORK_SCREENING_DIR", "ROBOFRAMEWORK_HOMEWORK_DIR",
    "ROBOFRAMEWORK_AGENTS_DIR", "ROBOFRAMEWORK_LLM_DIR", "ROBOFRAMEWORK_FEEDBACK_DIR", _RETRAIN, "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR",
    "ROBOFRAMEWORK_TRADE_GATE_DIR", "ROBOFRAMEWORK_MARKET_HOLIDAYS", "ROBOFRAMEWORK_SUPABASE_SESSION",
    "ROBOFRAMEWORK_AGENTS_SECRETS_FILE", "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE", _KEY_FILE,
)  # fmt: skip
# 계좌와 상관없는 경로 변수.
_IGNORED = {
    PAPER_ENV_FILE_ENV, "ROBOFRAMEWORK_ENGINE_ENV_FILE", "ROBOFRAMEWORK_HEARTBEAT_FILE",
    "ROBOFRAMEWORK_DOCKER_CLEANUP_LOG", "ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS",
    # 엔진 API가 표시할 한도 파일이다. 실전 매매의 한도는 별도로 확인한다.
    "ROBOFRAMEWORK_LIVE_RISK_SETTINGS",
    # 모의 보유 분석의 컨테이너 안 경로. 호스트에서는 모의 계좌 폴더를 본다.
    _PAPER_HOLDINGS_DIR,
    _PAPER_HOLDINGS_APPLY,
}  # fmt: skip
KNOWN_NAMES = frozenset(
    {_ACCOUNT, _PROJECT, _KEY_FILE, _RISK_DIR, _RISK_FILE, _RISK_NAME, _COPIES, *_LIVE_ONLY, *_POINTS_TO_LIVE, *_SHARED, *_PAPER_STORES, *_IGNORED}
    | {name for names in (*_PAPER_FOLDERS.values(), *_LIVE_FOLDERS.values()) for name in names}
)
_BASES = ("XDG_DATA_HOME", "XDG_CONFIG_HOME")
# 실전 매매 컨테이너에 통째로 붙는 자격의 폴더. 이 안에 데이터 폴더가 있으면 가려 둔 시세용 접근 토큰이 다른 자리에서 보인다.
_QUALIFYING = (
    _RETRAIN, "ROBOFRAMEWORK_JOURNAL_DIR", "ROBOFRAMEWORK_ALLOCATION_DIR", "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR", "ROBOFRAMEWORK_HOLDOUT_DIR",
)  # fmt: skip
# 연습의 상자(Deploy.md 13.16)에서만 쓰는 것. 진짜 실전에 있으면 가짜 시계와 가짜 증권사를 믿게 된다.
_PRACTICE_NAMES = ("LD_PRELOAD", "SSL_CERT_", "FAKETIME", "ROBOFRAMEWORK_PRACTICE_")
_PRACTICE_PLACE = "/practice"
# 이 끝을 가진 모르는 이름은 새 경로 변수일 수 있다.
_LOOKS_LIKE_A_PLACE = re.compile(r"ROBOFRAMEWORK_\w*_(DIR|FILE|FOLDER|PATH|ROOT|POINTER|SESSION|SETTINGS)")
# Compose와 똑같이 읽는다고 믿는 줄(빈 줄과 `#` 줄 밖). 따옴표는 그 줄에서 닫혀야 한다.
_ENV_LINE = re.compile(r"(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)")
_QUOTED = re.compile(r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')[ \t]*(?:#.*)?""")
# splitlines는 줄로 가르지만 Compose는 가르지 않는 글자.
_ODD_BREAK = re.compile("[\v\f\r\x1c-\x1e\x85\u2028\u2029]")
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


class LiveCheckState(enum.Enum):
    """답 넷. 값은 명령의 종료 코드다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """

    PASSED = 0
    PROBLEM = 1
    UNKNOWN = 3
    NOT_READY = 4


@dataclass(frozen=True, slots=True)
class LiveCheck:
    """본 결과. places는 (자리, 모의의 경로, 실전의 경로)이고 정하지 않은 것은 빈 글이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """

    state: LiveCheckState
    problems: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    places: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _Settings:
    """한쪽의 설정. values에는 아는 이름의 값만, names에는 모든 변수의 이름이 있다."""

    values: Mapping[str, str]
    names: frozenset[str]

    def get(self, name: str) -> str:
        return self.values.get(name, "").strip()


@dataclass(frozen=True, slots=True)
class _Place:
    side: str
    label: str
    path: Path
    real: Path
    # 자신부터 뿌리까지의 (장치, inode). 없는 자리면 있는 조상부터다.
    chain: tuple[tuple[int, int], ...]
    found: os.stat_result | None
    # 파일 시스템 안의 자리. 같은 폴더를 다른 곳에 붙여도 같다.
    source: tuple[str, Path] | None

    @property
    def name(self) -> str:
        return f"{self.side}의 {self.label}"

    @property
    def shown(self) -> str:
        """글에 적을 경로. 첫 폴더부터 없으면 경로가 아닌 값(잘못 붙인 키)일 수 있어 적지 않는다."""
        return str(self.path) if len(self.chain) > 1 or self.found is not None else "(첫 폴더부터 없어 값을 적지 않음)"


@dataclass(slots=True)
class _Report:
    problems: list[str] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def live_check_problem(environ: Mapping[str, str]) -> str | None:
    """environ을 실전의 설정으로 보고, 통과면 None을, 아니면(모름과 준비되지 않음도) 까닭의 글을 돌려준다.

    모의의 설정은 PAPER_ENV_FILE_ENV가 가리키는 파일에서만 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    raw = environ.get(PAPER_ENV_FILE_ENV, "").strip()
    paper = Path(raw) if raw and Path(raw).is_absolute() else None
    found = check_live_settings(paper, None, environ)
    if found.state is LiveCheckState.PASSED:
        return None
    reasons = [*found.problems, *found.unknowns]
    more = f" (그 밖에 {len(reasons) - 3}개)" if len(reasons) > 3 else ""
    return f"{_TITLES[found.state]}: {'; '.join(reasons[:3])}{more}"


def check_live_settings(
    paper_env_file: Path | None,
    live_env_file: Path | None,
    environ: Mapping[str, str],
    *,
    deploy_dir: Path | None = None,
) -> LiveCheck:
    """두 설정을 견준다. live_env_file이 None이면 environ이 실전의 설정이다. 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    report = _Report()
    live = _from_environ(environ) if live_env_file is None else _from_file(live_env_file, "실전", report, environ)
    if live is not None and not report.unknowns and live.get(_ACCOUNT) != "live" and not any(live.get(name) for name in _LIVE_ONLY):
        reason = f"실전의 설정을 아직 정하지 않았다({_ACCOUNT}=live와 {', '.join(_LIVE_ONLY)}가 없음)"
        return LiveCheck(LiveCheckState.NOT_READY, unknowns=(reason,))
    paper = None
    if paper_env_file is None:
        report.unknowns.append(f"모의의 설정을 모른다. {PAPER_ENV_FILE_ENV}에 모의의 환경 변수 파일을 절대 경로로 적는다")
    else:
        # 실전이 환경 변수면 셸이 곧 실전의 설정이라 모의의 파일과 견주지 않는다.
        paper = _from_file(paper_env_file, "모의", report, environ if live_env_file is not None else None)
    if paper_env_file is not None and live_env_file is not None and _is_same_file(paper_env_file, live_env_file):
        report.problems.append("모의와 실전의 환경 변수 파일이 같은 파일이다")
    places: tuple[tuple[str, str, str], ...] = ()
    if live is not None:
        places = _Comparison(paper, live, environ, report, deploy_dir or _DEPLOY).run()
    state = LiveCheckState.PASSED
    if report.problems:
        state = LiveCheckState.PROBLEM
    elif report.unknowns:
        state = LiveCheckState.UNKNOWN
    texts = (tuple(dict.fromkeys(map(_visible, items))) for items in (report.problems, report.unknowns, report.notes))
    return LiveCheck(state, *texts, tuple((label, _visible(left), _visible(right)) for label, left, right in places))


def describe(found: LiveCheck) -> str:
    """사람이 읽는 글. 두 계좌의 자리를 나란히 적고 문제, 모름, 알림을 잇는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    lines = [f"두 계좌의 설정 확인: {_TITLES[found.state]}"]
    for label, paper, live in found.places:
        lines += [f"  {label}", f"    모의: {paper or '(없음)'}", f"    실전: {live or '(없음)'}"]
    for title, items in (("문제", found.problems), ("모름", found.unknowns), ("알림", found.notes)):
        lines += [f"[{title}] {item}" for item in items]
    return "\n".join(lines)


def run_cli(paper: str | None, live: str | None, environ: Mapping[str, str]) -> int:
    """`live-check`를 돌리고 답을 종료 코드로 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    paper_file = Path(paper or environ.get(PAPER_ENV_FILE_ENV, "").strip() or ".env").absolute()
    live_file = Path(live).absolute() if live else None
    found = check_live_settings(paper_file, live_file, environ)
    print(describe(found))
    return found.state.value


_TITLES = {
    LiveCheckState.PASSED: "통과",
    LiveCheckState.PROBLEM: "문제",
    LiveCheckState.UNKNOWN: "모름",
    LiveCheckState.NOT_READY: "준비되지 않음",
}
_DEPLOY = Path(__file__).resolve().parents[3] / "deploy"


# ---- 설정 읽기 ---------------------------------------------------------------------------


def _from_environ(environ: Mapping[str, str]) -> _Settings:
    return _Settings({name: environ[name] for name in environ if name in KNOWN_NAMES}, frozenset(environ))


def _visible(text: str) -> str:
    """파일 이름의 줄바꿈과 제어 문자를 이스케이프로 바꾼다."""
    return "".join(char if char.isprintable() else char.encode("unicode_escape", "surrogatepass").decode() for char in text)


def _unread_lines(text: str) -> list[int]:
    """Compose가 다르게 읽을 수 있는 줄의 번호. 값은 돌려주지 않는다."""
    found = []
    for number, raw in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        line = raw.strip(" \t")
        if _ODD_BREAK.search(line):
            found.append(number)
            continue
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE.fullmatch(line)
        if match is None:
            found.append(number)
            continue
        value = match[2].lstrip(" \t")
        is_quoted = value[:1] in ("'", '"')
        is_ours = match[1] in KNOWN_NAMES or match[1] in _BASES
        if (is_quoted and not _QUOTED.fullmatch(value)) or (
            is_ours and ("\\" in value or value.startswith("#") or (is_quoted and value != match[2]))
        ):
            found.append(number)
    return found


def _from_file(path: Path, side: str, report: _Report, shell: Mapping[str, str] | None) -> _Settings | None:
    """환경 변수 파일 하나. shell을 주면 Compose가 파일보다 먼저 쓸 셸의 값과 견준다."""
    names: set[str] = set()

    def is_wanted(name: str) -> bool:
        names.add(name)
        return name in KNOWN_NAMES or name in _BASES

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        report.unknowns.append(f"{side}의 환경 변수 파일을 읽을 수 없다: {type(error).__name__}")
        return None
    values = parse_env(text, is_wanted)
    if unread := _unread_lines(text):
        lines = ", ".join(map(str, unread[:5])) + (" 등" if len(unread) > 5 else "")
        report.unknowns.append(f"{side}의 환경 변수 파일에 읽지 못한 줄이 있다(줄 번호 {lines}). `이름=값` 꼴로 적는다")
    for name in sorted((KNOWN_NAMES - _IGNORED).intersection(shell or ())):
        if shell is not None and shell[name].strip() != values.get(name, "").strip():
            report.unknowns.append(f"{side}의 {name}가 셸의 값과 다르다. Compose는 셸의 값을 쓴다. 셸에서 지우고 다시 돌린다")
    return _Settings(values, frozenset(names))


def _is_same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


# ---- 견주기 ------------------------------------------------------------------------------


class _Comparison:
    def __init__(
        self, paper: _Settings | None, live: _Settings, environ: Mapping[str, str], report: _Report, deploy: Path
    ) -> None:
        self._paper = paper
        self._live = live
        self._environ = environ
        self._report = report
        self._deploy = deploy
        self._mounts = _read_mounts()
        if self._mounts is None:
            report.unknowns.append("붙인 자리의 목록(/proc/self/mountinfo)을 읽을 수 없어, 같은 폴더를 다른 곳에 붙였는지 모른다")

    def run(self) -> tuple[tuple[str, str, str], ...]:
        self._check_names()
        live = self._own(self._live, "실전", _LIVE_FOLDERS)
        live_shared = self._shared(self._live, "실전")
        paper: dict[str, _Place] = {}
        paper_all: list[_Place] = []
        if self._paper is not None:
            paper = self._own(self._paper, "모의", _PAPER_FOLDERS)
            paper_all = [*paper.values(), *self._paper_stores(self._paper), *self._shared(self._paper, "모의")]
        store = self._live_store()
        owned = [*live.values(), *([store] if store else [])]
        self._check_copies(live.get(_TRADING))
        self._check_pointer(live.get(_POINTER))
        # 함께 쓰는 곳은 같은 것을 두 번 말하지 않는다.
        known = {place.real for place in paper_all}
        extra = [place for place in live_shared if place.real not in known]
        for number, place in enumerate(owned):
            for other in (*owned[number + 1 :], *paper_all, *extra):
                self._compare(place, other)
        for place in paper.values():
            for other in extra:
                self._compare(place, other)
        self._check_pointed(live)
        self._check_qualifying(live_shared)
        for place in owned:
            self._check_owned(place)
        self._check_risk_file(live.get(_RISK))
        others = _outermost([*paper.values(), *(place for place in (*paper_all, *extra) if place.label in _SHARED)])
        self._check_parents(owned)
        self._check_links(live.values(), others, owned)
        self._check_mounts_inside(live.values(), others, owned)
        for place in paper_all:
            self._check_paper_exists(place)
        for place in paper.values():
            if place.found is not None and stat.S_IMODE(place.found.st_mode) & 0o022:
                self._report.notes.append(f"{place.name}에 남이 쓸 수 있다: {place.shown}")
        for place in extra + paper_all:
            if place.label == _KEY_FILE:
                self._check_private(place)
        labels = (*_LIVE_FOLDERS, _KEYS)
        rows = {**live, **({_KEYS: store} if store else {})}
        paper_rows = dict(paper)
        for place in paper_all:
            if place.label == f"{_KEYS}({_TRADING_STORE})":
                paper_rows[_KEYS] = place
        return (*(
            (label, *(row[label].shown if label in row else "" for row in (paper_rows, rows))) for label in labels
        ), ("구성의 이름", *self._check_projects()))  # fmt: skip

    # ---- 자리 모으기 ----

    def _own(self, settings: _Settings, side: str, folders: Mapping[str, tuple[str, ...]]) -> dict[str, _Place]:
        found = {}
        for label, names in folders.items():
            given = [place for name in names if (place := self._place(settings, side, label, name)) is not None]
            is_named = any(settings.get(name) for name in names)
            if label == _RISK:
                file = self._place(settings, side, label, _RISK_FILE)
                is_named = is_named or bool(settings.get(_RISK_FILE))
                if file is not None:
                    folder = self._at(side, label, file.path.parent)
                    given += [folder] if folder else []
            if given:
                found[label] = given[0]
                if any(_relation(given[0], other) != _SAME for other in given[1:]):
                    self._report.problems.append(f"{side}의 {label}를 가리키는 변수들이 서로 다른 곳이다")
            elif not is_named and side == "실전":
                self._report.problems.append(f"실전의 {label}가 빠졌다: {names[0]}")
            elif not is_named and label in _PAPER_REQUIRED:
                self._report.unknowns.append(f"모의의 {label}를 모른다: {names[0]}가 없다")
        return found

    def _shared(self, settings: _Settings, side: str) -> list[_Place]:
        found = [self._place(settings, side, name, name) for name in _SHARED]
        if not settings.get(_KEY_FILE):
            found.append(self._default(settings, side, _KEY_FILE, "XDG_CONFIG_HOME", ".config", "secrets.key"))
        return [place for place in found if place is not None]

    def _paper_stores(self, settings: _Settings) -> list[_Place]:
        found = []
        for name, file in _PAPER_STORES.items():
            label = f"{_KEYS}({name})"
            if settings.get(name):
                found.append(self._place(settings, "모의", label, name))
            else:
                found.append(self._default(settings, "모의", label, "XDG_DATA_HOME", ".local/share", file))
        return [place for place in found if place is not None]

    def _live_store(self) -> _Place | None:
        names = (_STORE, _TRADING_STORE)
        given = [place for name in names if (place := self._place(self._live, "실전", _KEYS, name)) is not None]
        if not given:
            if not any(self._live.get(name) for name in names):
                self._report.problems.append(f"실전의 {_KEYS}이 빠졌다: {_STORE}. 비우면 기존 저장소로 읽힌다")
            return None
        if any(_relation(given[0], other) != _SAME for other in given[1:]):
            self._report.problems.append(f"실전의 {_KEYS}을 가리키는 변수들이 서로 다른 곳이다")
        if given[0].path.name != LIVE_STORE_NAME:
            self._report.problems.append(f"실전의 {_KEYS}의 이름이 {LIVE_STORE_NAME}이 아니다")
        return given[0]

    def _place(self, settings: _Settings, side: str, label: str, name: str) -> _Place | None:
        """변수 하나의 자리. 절대 경로가 아닌 값은 잘못 붙여 넣은 비밀일 수 있어 글에 옮기지 않는다."""
        value = settings.get(name)
        if not value:
            return None
        if "$" in value:
            self._report.unknowns.append(f"{side}의 {name}에 변수가 들어 있어 자리를 모른다")
            return None
        if value == "~" or value.startswith("~/"):
            home = self._environ.get("HOME", "")
            if not home.startswith("/"):
                self._report.unknowns.append(f"{side}의 {name}의 홈 폴더를 모른다")
                return None
            value = home + value[1:]
        if not value.startswith("/") or not value.isprintable():
            self._report.problems.append(f"{side}의 {name}가 절대 경로가 아니다")
            return None
        return self._at(side, label, Path(value))

    def _default(self, settings: _Settings, side: str, label: str, base: str, fallback: str, file: str) -> _Place | None:
        folder = self._environ.get(base, "").strip() or settings.get(base)
        home = self._environ.get("HOME", "")
        if not folder and home.startswith("/"):
            folder = f"{home}/{fallback}"
        if not folder.startswith("/") or "$" in folder:
            self._report.unknowns.append(f"{side}의 {label}의 기본 자리를 모른다(HOME이나 {base})")
            return None
        return self._at(side, label, Path(folder) / "roboframework" / file)

    def _at(self, side: str, label: str, path: Path) -> _Place | None:
        try:
            real = Path(os.path.realpath(path))
            found = _stat(real)
            chain = tuple((item.st_dev, item.st_ino) for step in (real, *real.parents) if (item := _stat(step)) is not None)
        except (OSError, ValueError) as error:
            self._report.unknowns.append(f"{side}의 {label}를 볼 수 없다: {type(error).__name__}")
            return None
        return _Place(side, label, path, real, chain, found, _source(real, self._mounts))

    # ---- 보기 ----

    def _compare(self, place: _Place, other: _Place) -> None:
        relation = _relation(place, other)
        if relation is None:
            return
        if place.label == _POINTER and other.label == _RETRAIN and relation == _INSIDE:
            return  # 가리키는 파일의 폴더는 다시 학습 폴더 안에 있다
        text = {
            _SAME: f"{place.name}와 {other.name}가 같은 곳이다",
            _INSIDE: f"{place.name}가 {other.name} 안에 있다",
            _AROUND: f"{other.name}가 {place.name} 안에 있다",
        }[relation]
        self._report.problems.append(f"{text}: {place.shown}, {other.shown}")

    def _check_owned(self, place: _Place) -> None:
        """실전의 자리 하나가 있고, 링크가 아니고, 종류와 주인과 권한이 맞는지."""
        problems = self._report.problems
        if place.path.is_symlink():
            problems.append(f"{place.name}가 링크다: {place.shown}")
        if place.found is None:
            problems.append(f"{place.name}가 없다: {place.shown}")
        elif place.label == _KEYS:
            self._check_private(place)
        elif not stat.S_ISDIR(place.found.st_mode):
            problems.append(f"{place.name}가 폴더가 아니다: {place.shown}")
        else:
            self._check_mode(place.name, place.shown, place.found, 0o022, "남이 쓸 수 있다")

    def _check_private(self, place: _Place) -> None:
        """키 저장 파일이나 열쇠 파일. 열지 않는다."""
        if place.found is None:
            self._report.problems.append(f"{place.name}이 없다: {place.shown}")
        elif not stat.S_ISREG(place.found.st_mode):
            self._report.problems.append(f"{place.name}이 보통 파일이 아니다: {place.shown}")
        else:
            if place.found.st_nlink != 1:
                self._report.problems.append(f"{place.name}에 다른 이름(하드 링크)이 있다: {place.shown}")
            self._check_mode(place.name, place.shown, place.found, 0o077, "남이 볼 수 있다")

    def _check_mode(self, name: str, path: str, found: os.stat_result, forbidden: int, text: str) -> None:
        if found.st_uid not in (os.geteuid(), 0):
            self._report.problems.append(f"{name}의 주인이 이 사용자가 아니다: {path}")
        if stat.S_IMODE(found.st_mode) & forbidden:
            self._report.problems.append(f"{name}의 권한이 느슨하다({text}): {path}")

    def _check_parents(self, owned: Iterable[_Place]) -> None:
        """남이 부모 폴더를 바꿀 수 있으면 실전의 자리를 통째로 갈아 끼울 수 있다."""
        for step in sorted({step for place in owned for step in (*place.path.parents, *place.real.parents)}):
            try:
                found = _stat(step)
            except OSError as error:
                self._report.unknowns.append(f"실전의 자리의 부모 폴더를 볼 수 없다: {type(error).__name__}")
                continue
            if found is None:
                continue
            is_open = found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX
            if is_open or found.st_uid not in (os.geteuid(), 0):
                self._report.problems.append(f"실전의 자리의 부모 폴더를 남이 바꿀 수 있다: {step}")

    def _check_paper_exists(self, place: _Place) -> None:
        """없는 자리와 견준 것은 견준 것이 아니다. 기본 자리의 저장 파일은 없어도 된다."""
        assert self._paper is not None
        if place.label in _PAPER_FOLDERS:
            if place.found is None or not stat.S_ISDIR(place.found.st_mode):
                self._report.unknowns.append(f"{place.name}가 없거나 폴더가 아니라 견줄 수 없다: {place.shown}")
        elif place.found is None and any(self._paper.get(name) and name in place.label for name in _PAPER_STORES):
            self._report.unknowns.append(f"{place.name}이 없어 견줄 수 없다: {place.shown}")
        elif place.found is None and self._paper.get(place.label):
            self._report.notes.append(f"{place.name}가 없다: {place.shown}")

    def _check_pointer(self, pointer: _Place | None) -> None:
        """실전의 가리키는 파일의 폴더는 다시 학습 폴더의 live-account뿐이다."""
        if pointer is None:
            return
        given = [(self._live, "실전"), *([(self._paper, "모의")] if self._paper is not None else [])]
        roots = [place for settings, side in given if (place := self._place(settings, side, _RETRAIN, _RETRAIN)) is not None]
        if not roots:
            self._report.unknowns.append(f"다시 학습 폴더를 몰라 실전의 {_POINTER}가 맞는지 모른다: {_RETRAIN}")
        for root in roots:
            wanted = self._at("실전", _POINTER, root.path / _LIVE_POINTER_NAME)
            if wanted is not None and _relation(pointer, wanted) != _SAME:
                self._report.problems.append(f"{pointer.name}가 {root.name}의 {_LIVE_POINTER_NAME}가 아니다: {pointer.shown}")

    def _check_risk_file(self, folder: _Place | None) -> None:
        if folder is None or folder.found is None or not stat.S_ISDIR(folder.found.st_mode):
            return
        given = self._live.get(_RISK_FILE)
        name = Path(given).name if given else self._live.get(_RISK_NAME) or "risk.toml"
        if "/" in name or "$" in name:
            self._report.unknowns.append(f"실전의 한도 파일의 이름을 모른다: {_RISK_NAME}")
            return
        try:
            found = os.lstat(folder.path / name)
        except FileNotFoundError:
            self._report.problems.append(f"실전의 한도 파일이 없다: {folder.shown} 안({_RISK_NAME}, {_RISK_FILE})")
            return
        except OSError as error:
            self._report.unknowns.append(f"실전의 한도 파일을 볼 수 없다: {type(error).__name__}")
            return
        # 링크와 하드 링크는 폴더를 훑을 때 말한다.
        if not stat.S_ISREG(found.st_mode) and not stat.S_ISLNK(found.st_mode):
            self._report.problems.append(f"실전의 한도 파일이 보통 파일이 아니다: {folder.shown} 안")
        elif stat.S_ISREG(found.st_mode):
            self._check_mode("실전의 한도 파일", folder.shown, found, 0o022, "남이 쓸 수 있다")

    def _check_copies(self, account: _Place | None) -> None:
        """실전 목표의 사본은 실전 계좌 폴더 안의 정한 자리다."""
        for settings, side in ((self._live, "실전"), (self._paper, "모의")):
            if settings is None or not settings.get(_COPIES):
                continue
            place = self._place(settings, side, "실전 목표의 사본", _COPIES)
            if place is None or account is None:
                continue
            wanted = self._at(side, "", account.path / "service" / "targets")
            if wanted is not None and _relation(place, wanted) != _SAME:
                self._report.problems.append(f"{side}의 {_COPIES}가 실전 계좌 폴더의 service/targets가 아니다: {place.shown}")

    def _check_pointed(self, live: Mapping[str, _Place]) -> None:
        if self._paper is None:
            return
        for name, label in _POINTS_TO_LIVE.items():
            place = self._place(self._paper, "모의", label, name)
            if place is not None and label in live and _relation(place, live[label]) != _SAME:
                self._report.problems.append(f"모의의 {name}가 실전의 {label}와 다른 곳이다: {place.shown}, {live[label].shown}")

    def _check_qualifying(self, shared: Iterable[_Place]) -> None:
        """자격의 폴더가 데이터 폴더이거나 그것을 품지 않는지. 매매 컨테이너에 데이터 폴더의 접근 토큰이 보이지 않게 한다."""
        places = {place.label: place for place in shared}
        data = places.get("ROBOFRAMEWORK_DATA_DIR")
        for name in _QUALIFYING:
            place = places.get(name)
            if data is not None and place is not None and _relation(place, data) in (_SAME, _AROUND):
                self._report.problems.append(f"{place.name} 안에 데이터 폴더가 있어 시세용 접근 토큰이 보인다: {place.shown}")

    def _check_links(self, live: Iterable[_Place], others: Iterable[_Place], owned: Sequence[_Place]) -> None:
        """실전의 폴더 안의 링크와 하드 링크, 모의의 폴더와 함께 쓰는 폴더 안에서 실전의 자리로 이어진 링크."""
        for place in live:
            for entry in self._entries(place):
                if entry.is_symlink():
                    self._report.problems.append(f"{place.name} 안에 링크가 있다: {entry.path}")
                    continue
                try:
                    found = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # 보는 사이에 사라졌다
                except OSError as error:
                    self._report.unknowns.append(f"{place.name} 안을 다 볼 수 없다: {type(error).__name__}")
                    continue
                if stat.S_ISREG(found.st_mode) and found.st_nlink != 1:
                    self._report.problems.append(f"{place.name} 안의 파일에 다른 이름(하드 링크)이 있다: {entry.path}")
        for place in others:
            for entry in self._entries(place):
                if not entry.is_symlink():
                    continue
                target = self._at(place.side, "링크", Path(entry.path))
                for other in owned if target is not None else ():
                    if _relation(target, other) is not None:
                        self._report.problems.append(f"{place.name} 안의 링크가 {other.name}로 이어진다: {entry.path}")

    def _check_mounts_inside(self, live: Iterable[_Place], others: Iterable[_Place], owned: Sequence[_Place]) -> None:
        """폴더 안쪽에 다른 곳을 붙인 것. 실전의 폴더 안에는 없어야 하고, 그 밖의 것은 실전의 자리면 안 된다."""
        points = sorted({mount[0] for mount in self._mounts or ()})
        for place in live:
            for point in points:
                if point != place.real and point.is_relative_to(place.real):
                    self._report.problems.append(f"{place.name} 안에 다른 곳이 붙어 있다: {point}")
        for place in others:
            for point in points:
                if point == place.real or not point.is_relative_to(place.real):
                    continue
                inner = self._at(place.side, "붙인 곳", point)
                for other in owned if inner is not None else ():
                    if _relation(inner, other) is not None:
                        self._report.problems.append(f"{place.name} 안에 {other.name}가 붙어 있다: {point}")

    def _entries(self, place: _Place) -> Iterator[os.DirEntry[str]]:
        """폴더 안의 모든 것. 링크를 따라가지 않는다. 다 보지 못하면 모름을 적는다."""
        if place.found is None or not stat.S_ISDIR(place.found.st_mode):
            return
        waiting = [str(place.real)]
        seen = 0
        while waiting:
            try:
                with os.scandir(waiting.pop()) as entries:
                    for entry in entries:
                        seen += 1
                        if seen > MAX_ENTRIES:
                            self._report.unknowns.append(f"{place.name}에 파일이 많아 링크를 다 보지 못했다: {place.shown}")
                            return
                        if entry.is_dir(follow_symlinks=False):
                            waiting.append(entry.path)
                        yield entry
            except FileNotFoundError:
                continue  # 보는 사이에 사라졌다
            except OSError as error:
                self._report.unknowns.append(f"{place.name} 안을 다 볼 수 없다: {type(error).__name__}, {place.shown}")

    def _check_names(self) -> None:
        report = self._report
        if self._live.get(_ACCOUNT) != "live":
            report.problems.append(f"실전의 {_ACCOUNT}가 live가 아니다")
        if self._paper is not None and self._paper.get(_ACCOUNT) not in ("", "paper"):
            report.problems.append(f"모의의 {_ACCOUNT}가 paper가 아니다")
        if self._live.get(_PAPER_HOLDINGS_DIR):
            report.problems.append(f"실전의 설정에 모의에서만 쓰는 {_PAPER_HOLDINGS_DIR}가 있다. 지운다")
        if self._live.get(_PAPER_HOLDINGS_APPLY) not in ("", "off"):
            report.problems.append(f"실전의 설정에 모의에서만 쓰는 {_PAPER_HOLDINGS_APPLY}가 켜져 있다. 지운다")
        for settings, side in ((self._paper, "모의"), (self._live, "실전")):
            for name in sorted(settings.names if settings is not None else ()):
                if name.startswith(_ORDER_KEY_PREFIX):
                    report.problems.append(f"{side}의 환경 변수에 실전 주문용 키의 이름이 있다: {name}")
                elif settings is self._live and name.startswith(_PRACTICE_NAMES):
                    report.problems.append(f"실전의 설정에 연습에서만 쓰는 {name}가 있다. 지운다")
                elif name not in KNOWN_NAMES and _LOOKS_LIKE_A_PLACE.fullmatch(name):
                    report.unknowns.append(f"{side}의 {name}은 이 확인이 모르는 자리다")

        for name, value in sorted(self._live.values.items()):
            if value == _PRACTICE_PLACE or value.startswith(f"{_PRACTICE_PLACE}/"):
                report.problems.append(f"실전의 {name}가 연습의 자리({_PRACTICE_PLACE})를 가리킨다")

    def _check_projects(self) -> tuple[str, ...]:
        """두 구성의 이름. 우리의 다른 구성과도 견준다."""
        names: dict[str, str] = {}
        for path in sorted(self._deploy.glob("compose*.yaml")):
            try:
                match = re.search(r"^name:[ \t]*(.*?)[ \t]*(?:#.*)?$", path.read_text(encoding="utf-8"), flags=re.M)
            except (OSError, ValueError):
                self._report.unknowns.append(f"구성 파일을 읽을 수 없다: {path.name}")
                continue
            if match:
                names[path.name] = match[1].strip("'\"")
        found = []
        for settings, side, file in ((self._paper, "모의", PAPER_COMPOSE_FILE), (self._live, "실전", LIVE_COMPOSE_FILE)):
            if file not in names:
                self._report.unknowns.append(f"{side}의 구성 파일 deploy/{file}이 없거나 이름이 없어 구성의 이름을 모른다")
            given = settings.get(_PROJECT) if settings is not None else ""
            name = given or names.get(file, "")
            if name and not _PROJECT_NAME.fullmatch(name):
                self._report.unknowns.append(f"{side}의 구성의 이름을 읽을 수 없다")
                name = ""
            found.append(name)
        paper, live = found
        ours = set(names.values())
        others = {name for file, name in names.items() if file != LIVE_COMPOSE_FILE}
        if live and (live == paper or live in others):
            self._report.problems.append(f"실전의 구성의 이름({_PROJECT}나 deploy/{LIVE_COMPOSE_FILE})이 다른 구성과 같다")
        elif live and LIVE_COMPOSE_FILE in names and live != names[LIVE_COMPOSE_FILE]:
            self._report.problems.append(f"실전의 {_PROJECT}가 deploy/{LIVE_COMPOSE_FILE}의 이름과 다르다. 그 줄을 지운다")
        # 구성 파일에 없는 이름은 잘못 붙인 값일 수 있어 적지 않는다.
        return tuple(name if name in ours or not name else f"({_PROJECT}의 값, 구성 파일에 없음)" for name in found)


# ---- 자리 견주기 -------------------------------------------------------------------------

_SAME, _INSIDE, _AROUND = "same", "inside", "around"


def _relation(left: _Place, right: _Place) -> str | None:
    """left가 right와 같은지, 그 안인지, 그것을 품는지. 이름, inode, 파일 시스템 안의 자리로 본다."""
    left_id = left.chain[0] if left.found is not None else None
    right_id = right.chain[0] if right.found is not None else None
    if left.real == right.real or (left_id is not None and left_id == right_id):
        return _SAME
    if left.source is not None and left.source == right.source:
        return _SAME
    if left.real.is_relative_to(right.real) or (right_id is not None and right_id in left.chain) or _is_within(left, right):
        return _INSIDE
    if right.real.is_relative_to(left.real) or (left_id is not None and left_id in right.chain) or _is_within(right, left):
        return _AROUND
    return None


def _outermost(places: Iterable[_Place]) -> list[_Place]:
    """다른 것 안에 든 것을 뺀다. 같은 폴더를 두 번 훑지 않는다."""
    kept: list[_Place] = []
    for place in sorted(places, key=lambda place: len(place.real.parts)):
        if not any(place.real.is_relative_to(other.real) for other in kept):
            kept.append(place)
    return kept


def _is_within(inner: _Place, outer: _Place) -> bool:
    if inner.source is None or outer.source is None or inner.source[0] != outer.source[0]:
        return False
    return inner.source[1].is_relative_to(outer.source[1])


def _stat(path: Path) -> os.stat_result | None:
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _read_mounts() -> tuple[tuple[Path, str, Path], ...] | None:
    """붙인 자리마다 (붙인 곳, 장치, 파일 시스템 안의 뿌리). 읽을 수 없으면 None이다."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        parts = [line.split(" ") for line in lines]
        return tuple((Path(_plain(part[4])), part[2], Path(_plain(part[3]))) for part in parts) or None
    except (OSError, IndexError):
        return None


def _plain(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), text)


def _source(real: Path, mounts: Sequence[tuple[Path, str, Path]] | None) -> tuple[str, Path] | None:
    best: tuple[Path, str, Path] | None = None
    for mount in mounts or ():
        # 같은 곳에 겹쳐 붙였으면 뒤의 것이 보인다.
        if real.is_relative_to(mount[0]) and (best is None or len(mount[0].parts) >= len(best[0].parts)):
            best = mount
    return None if best is None else (best[1], best[2] / real.relative_to(best[0]))
