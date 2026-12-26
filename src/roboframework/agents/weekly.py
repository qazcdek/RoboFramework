"""주 1회 텔레그램 요약의 엔진 쪽(M5-T2, 8.2와 10절의 6단계): 믿는 코드가 지난주(KST 월~일)의 기록에서 짧은 글과
버튼을 만들고, 버튼과 명령을 결정 파일과 `STOP`으로 옮긴다. LLM을 부르지 않는다.

글은 코드가 만든 숫자와 정해 둔 말뿐이고, 카드의 제목처럼 바깥에서 온 글은 다듬어(허락한 글자만 남기고 링크·주소·
전화번호꼴의 낱말을 지우고 80자로 자름) 「」로 묶어 넣는다. 확인과 홀드아웃의 결과는 읽지도 쓰지도 않는다. 보낸 기록에는 주와 글의 SHA-256만 남긴다.

@doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
"""

import datetime as dt
import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.agents.actions import decide, resume, stop
from roboframework.agents.cards import CardStatus, CardStore, Choice
from roboframework.agents.confirm_advice import advice_between
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, read_json, read_lines, trim_unfinished_line
from roboframework.agents.paths import AGENT_NAMES, AgentPaths, keep_control
from roboframework.agents.proposals import ProposalQueue, WeekUsage, left_proposals, week_of
from roboframework.agents.runner import (
    ITEM_FAILURES_TO_GIVE_UP,
    _revived,
    _run_dirs,
    given_up_items,
)
from roboframework.agents.scores import summarize
from roboframework.agents.settings import load_settings

# 보낸 기록(control 폴더 안). 줄마다 주, 단계(`handing`, `handed`), 시각, 글의 SHA-256만.
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
WEEKLY_SENT_FILE = "weekly_sent.jsonl"
# 확인을 돌린 횟수의 요약(experiments가 1층 확인 장부의 폴더에 씀). 수만 있다.
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
LEAKS_SUMMARY_NAME = "leaks_summary.json"
# 카드 제목의 길이 한도와 거절 버튼을 붙이는 카드 수.
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
TITLE_LIMIT = 80
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
REJECT_BUTTONS = 3
# 버튼의 `callback_data`의 앞(64바이트 안). 버튼에는 `:<주>`가 붙고 거절은 `:<주>:<카드 ID>`다.
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
BUTTON_STOP = "ag:stop"
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
BUTTON_RESUME = "ag:resume"
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
BUTTON_REJECT_PREFIX = "ag:reject:"
# 건너뛴 회차를 적는 실행기(`runs/<이름>/skipped.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
SKIPPED_AGENTS = ("model", "random", "trade")
# 한 일로도, 건너뛴 회차로도 세지 않는 까닭(꺼 두었거나 주말이라 돌지 않음).
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
IDLE_SKIPS = ("off", "weekend")
# 건너뛴 것이 아니라 답을 받지 못했거나 실패한 회차의 까닭. 요약에 줄을 따로 적는다.
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
FAILED_ROUNDS = ("no_answer", "failed_after_answer", "child_failed", "refused", "failed", "lock_failed")
# 숙제 때문에 창을 열지 못한 날이 지난주에 이만큼 이상이면 한 줄로 알린다(execute의 `closed.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
CLOSED_DAYS_TO_SHOW = 2
# 제목에 남기는 문장 부호(한글, 영문, 숫자, 빈칸 밖에).
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
TITLE_PUNCTUATION = " .,:;!?'-%&+"
# 거절 버튼을 붙이는 카드의 상태(아직 넘어가는 중인 것).
# @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
REJECTABLE = (CardStatus.READY, CardStatus.APPROVED, CardStatus.TAKEN, CardStatus.CONVERTED, CardStatus.SCREENED,
              CardStatus.IN_EXPERIMENT)
_KST = dt.timezone(dt.timedelta(hours=9))
_CARD_ID = re.compile(r"c-[0-9a-f]{16}")
# 주소꼴: 점 바로 뒤에 영문 둘 이상(`evil.com`, `evil-.com`), 글자와 점과 글자(`t.me`), 점이 둘 이상인 숫자(주소).
_DOMAIN = re.compile(r"\.[A-Za-z]{2,}|[A-Za-z가-힣][.][0-9A-Za-z가-힣]|[0-9][.][0-9]+[.][0-9]")
# 전화번호꼴: 숫자와 사이 글자(빈칸 . - , : / · ( ) ~ + & % ' ; ! ? 와 긴 줄표)가 이어진 곳.
_PHONE = re.compile(r"[+(]?[0-9][0-9 .,:/·()~+&%';!?\-–—∼]{5,}[0-9]")
_PHONE_DIGITS = 9
# 1~3자리 숫자만 한 글자로 이어진 기간(`5/10/20/60/120일`)은 전화번호로 보지 않는다(한국 전화번호에는 4자리 묶음이 있음).
_SHORT_GROUPS = re.compile(r"[0-9]{1,3}(?:[/·~\-–—∼][0-9]{1,3})+")
_BETWEEN_DIGITS = re.compile(r"(?<=[0-9])\s*[~·/–—∼]\s*(?=[0-9])")
_STATUS_WORDS = {"ready": "기다림", "taken": "변환 중", "converted": "검사 기다림", "screened": "검사 통과",
                 "in_experiment": "실험 중", "failed": "실패", "given_up": "포기", "expired": "기한 지남",
                 "rejected_by_human": "사람이 거절", "held": "보류", "approved": "승인"}
_CLOSED_WORDS = {"homework_lock_missing": "숙제 잠금 파일 없음", "homework_lock_unusable": "숙제 잠금 파일을 열 수 없음",
                 "homework_wanted": "사람이 건 숙제에 비켜 줌"}
_DECISION_WORDS = {"passed": "무작위보다 나음", "not_passed": "지나지 못함", "worse": "무작위보다 못함(사람이 볼 것)",
                   "undecided": "판정 없이 닫음"}
_REASON_WORDS = {"few": "모자람", "failures_differ": "실패가 다름"}
_SKIP_WORDS = {"no_answer": "LLM의 답을 받지 못함", "failed_after_answer": "답을 받은 뒤 실패함",
               "child_failed": "에이전트가 오류로 끝남", "refused": "회차를 시작하지 못함",
               "failed": "돌다 실패", "lock_failed": "잠금 파일을 만들지 못함", "stopped": "멈춰 둠", "journal_missing": "시도 기록이 없음",
               "confirmation_names_not_given": "확인 장부의 자리를 받지 못함",
               "confirmation_names_missing": "확인 장부의 폴더가 없음",
               "confirmation_names_unreadable": "확인 장부의 폴더를 읽지 못함", "broken": "기록을 읽지 못함", "off": "꺼짐",
               "busy": "앞 회차가 아직 돎", "weekend": "주말", "view_failed": "보기를 못 씀", "gate_missing": "관문 표시 없음",
               "gate_broken": "관문 표시 깨짐", "weekly_calls": "이번 주 몫 다 씀", "no_share": "이번 주 몫 다 씀",
               "lists_missing": "고정한 목록이 없음", "lists_broken": "고정한 목록이 깨짐",
               "no_predictions": "이번 분기에 빌릴 예측이 없음", "version_broken": "프롬프트의 판을 읽지 못함", "not_due": "부를 때가 아님"}


def clean_title(text: object) -> str:
    """바깥에서 온 글을 텔레그램 한 줄로 다듬는다.

    1. 전각을 반각으로 맞추고(NFKC) 제어·빈칸 글자를 빈칸으로 바꾼다.
    2. 전화번호꼴(숫자와 빈칸 `.` `-` `,` `:` `/` `·` `(` `)` `~` `+` `&` `%` `'` `;` `!` `?`와 긴 줄표가 이어진 곳에
       숫자가 9개 이상)을 지운다. 1~3자리 숫자만 한 글자로 이어진 기간(`5/10/20/60/120일`)은 남긴다.
    3. 숫자 사이의 `~`, `·`, `/`, `–`, `—`, `∼`는 `-` 하나로 바꾼다(`5~10일` → `5-10일`).
    4. 낱말마다 `@`, `://`, 앞의 `/`, 주소꼴(점 바로 뒤의 영문 둘 이상, `글자.글자`, 점이 둘 이상인 숫자)이 든 것을
       지운다. 허락하지 않은 글자를 뺀 꼴(`evil[.]com`)도 본다. `숫자.숫자` 하나뿐인 소수(`0.5배`)는 남는다.
    5. 허락한 글자(한글, 영문, 숫자, TITLE_PUNCTUATION) 밖은 지우지 않고 빈칸으로 바꾼다.
    6. 바뀐 마지막 글에서 2와 4를 다시 본다(빈칸으로 갈라 숨긴 전화번호와 주소).

    그다음 TITLE_LIMIT자로 자른다. `「」`와 꾸밈 글자는 남지 않으므로 제목이 코드가 묶은 「」를 닫지 못한다. 글이
    아니거나 남은 것이 없으면 `(제목 없음)`.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    if not isinstance(text, str):
        return "(제목 없음)"
    kept = unicodedata.normalize("NFKC", text)
    kept = "".join(" " if unicodedata.category(char)[0] in "CZ" else char for char in kept)
    kept = _BETWEEN_DIGITS.sub("-", _drop_phones(kept))
    kept = _drop_words(kept)
    kept = "".join(char if _allowed(char) else " " for char in kept)
    kept = _drop_words(_drop_phones(kept))
    kept = " ".join(kept.split())
    if len(kept) > TITLE_LIMIT:
        kept = kept[:TITLE_LIMIT - 1].rstrip() + "…"
    return kept or "(제목 없음)"


def _allowed(char: str) -> bool:
    return ("가" <= char <= "힣") or ("ㄱ" <= char <= "ㅣ") or (char.isascii() and char.isalnum()) \
        or char in TITLE_PUNCTUATION


def _drop_phones(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        found = match.group()
        if sum(char.isdigit() for char in found) < _PHONE_DIGITS or _SHORT_GROUPS.fullmatch(found.strip()):
            return found
        return " "

    return _PHONE.sub(replace, text)


def _drop_words(text: str) -> str:
    # 허락하지 않은 글자를 뺀 꼴(`evil[.]com` → `evil.com`)도 본다.
    return " ".join(word for word in text.split() if not any(
        "@" in form or "://" in form or form.startswith("/") or _DOMAIN.search(form)
        for form in (word, "".join(char for char in word if _allowed(char)))))


def last_week(now: dt.datetime) -> tuple[str, dt.datetime, dt.datetime]:
    """now(KST)의 앞 주: (주의 이름, 월요일 0시, 다음 월요일 0시).

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    local = now.astimezone(_KST)
    monday = dt.datetime(local.year, local.month, local.day, tzinfo=_KST) - dt.timedelta(days=local.weekday())
    start = monday - dt.timedelta(days=7)
    return week_of(start), start, monday


def _skipped(paths: AgentPaths, start: dt.datetime, end: dt.datetime) -> dict[str, dict[str, int]]:
    found: dict[str, dict[str, int]] = {}
    for agent in SKIPPED_AGENTS:
        try:
            lines = read_lines(paths.runs_dir(agent) / "skipped.jsonl", 4 * 1024 * 1024)
        except (AgentFileError, OSError):
            found[agent] = {"broken": 1}
            continue
        for line in lines:
            try:
                at = dt.datetime.fromisoformat(str(line.get("at")))
            except ValueError:
                continue
            reason = str(line.get("reason")).partition(":")[0]  # `:` 뒤는 자세한 것(예외 이름, 종료 코드)
            if at.utcoffset() is not None and start <= at < end and reason not in IDLE_SKIPS:
                found.setdefault(agent, {})[reason] = found.get(agent, {}).get(reason, 0) + 1
    return found


def closed_days(paths: AgentPaths, start: dt.datetime, end: dt.datetime) -> dict[str, int]:
    """제안 실행기가 숙제 때문에 창을 열지 못한 까닭마다 [start, end)의 날(KST) 수. CLOSED_DAYS_TO_SHOW 이상인
    것만. 기록이 깨졌으면 `{"broken": 1}`.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    from roboframework.agents.execute import CLOSED_FILE

    try:
        lines = read_lines(paths.runs_dir("execute") / CLOSED_FILE, 4 * 1024 * 1024)
    except (AgentFileError, OSError):
        return {"broken": 1}
    days: dict[str, set[dt.date]] = {}
    for line in lines:
        try:
            at = dt.datetime.fromisoformat(str(line.get("at")))
        except ValueError:
            continue
        reason = str(line.get("reason"))
        if at.utcoffset() is not None and start <= at < end and reason in _CLOSED_WORDS:
            days.setdefault(reason, set()).add(at.astimezone(_KST).date())
    return {reason: len(found) for reason, found in sorted(days.items()) if len(found) >= CLOSED_DAYS_TO_SHOW}


def new_given_up(paths: AgentPaths, agent: str, start: dt.datetime, end: dt.datetime) -> int:
    """지금 `given_up`인 할 일 가운데 [start, end)에 그렇게 된 것의 수. 된 때는 사람이 살린 뒤의 실패가
    ITEM_FAILURES_TO_GIVE_UP번째가 된 줄(또는 처음 `given_up` 줄)의 시각이다. 시각을 읽지 못하면 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    current = given_up_items(paths, agent)
    if not current:
        return 0
    runs = paths.runs_dir(agent)
    revived = _revived(runs)
    failures: dict[str, int] = {}
    became: dict[str, dt.datetime | None] = {}
    for run_dir in _run_dirs(runs):
        try:
            lines = read_lines(run_dir / "items.jsonl", 64 * 1024 * 1024)
        except AgentFileError:
            continue
        number = int(run_dir.name)
        for line in lines:
            item_id, status = line.get("item_id"), line.get("status")
            if item_id not in current or item_id in became or number <= revived.get(item_id, 0):
                continue
            if status == "failed":
                failures[item_id] = failures.get(item_id, 0) + 1
            if (status == "failed" and failures[item_id] >= ITEM_FAILURES_TO_GIVE_UP) or status == "given_up":
                try:
                    at: dt.datetime | None = dt.datetime.fromisoformat(str(line.get("at")))
                except ValueError:
                    at = None
                became[item_id] = at if at is not None and at.utcoffset() is not None else None
    return sum(1 for at in became.values() if at is not None and start <= at < end)


def weekly_wanted(paths: AgentPaths) -> bool:
    """요약을 보낼지: 설정의 `notify`가 `none`일 때만 아니다. 설정을 읽지 못하거나 틀리면 보낸다. 무엇이 틀렸는지 모를 때
    멈춤 버튼이 든 글이 사라지지 않게 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    try:
        return load_settings(paths.settings_file).notify != "none"
    except AgentRefused:
        return True


def recorded_spending(paths: AgentPaths, start: dt.datetime, end: dt.datetime, now: dt.datetime) -> dict[str, Any]:
    """실행 기록(`calls.jsonl`)의 원화의 합: 지난주([start, end))의 `week_krw`, now의 달(KST)의 `month_krw`, 부르고도 값을
    모르는 호출의 수 `unknown`. 비용 기록(LLM 폴더)은 읽지 않으므로 그 폴더가 없는 봇에서도 셈한다. 기록 하나라도
    깨졌으면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    month = now.astimezone(_KST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    week_krw = month_krw = Decimal(0)
    unknown = 0
    for agent in AGENT_NAMES:
        for run_dir in reversed(_run_dirs(paths.runs_dir(agent))):
            for call in read_lines(run_dir / "calls.jsonl", 64 * 1024 * 1024):
                at, cost = _moment(call.get("at")), call.get("cost_krw")
                if at is None or at < min(start, month) or at > now:
                    continue
                if cost is None:
                    unknown += start <= at < end and not str(call.get("outcome")).startswith("refused:")
                    continue
                try:
                    value = Decimal(str(cost))
                except InvalidOperation:
                    raise AgentFileError("calls.jsonl has a wrong cost") from None
                week_krw += value if start <= at < end else 0
                month_krw += value if at >= month else 0
            began = _moment((read_json(run_dir / "run.json", 1024 * 1024) or {}).get("started_at"))
            if began is not None and began < min(start, month):
                break  # 번호는 시작한 차례라 더 앞의 실행은 볼 것이 없다.
    return {"week_krw": str(week_krw.quantize(Decimal(1))), "month_krw": str(month_krw.quantize(Decimal(1))),
            "unknown": unknown}


def _moment(value: object) -> dt.datetime | None:
    try:
        at = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.utcoffset() is not None else None


def _correlation_failures(paths: AgentPaths, start: dt.datetime, end: dt.datetime) -> int:
    # 지난주에 통계량 상관의 사본을 새로 하지 못한 창의 수(execute의 `correlations.jsonl`).
    from roboframework.agents.execute import CORRELATIONS_FILE

    lines = read_lines(paths.runs_dir("execute") / CORRELATIONS_FILE, 4 * 1024 * 1024)
    return sum(line.get("state") == "failed" and start <= dt.datetime.fromisoformat(str(line.get("at"))) < end
               for line in lines)


def read_leaks(confirmation_dir: Path) -> dict[str, Any] | None:
    """확인을 돌린 횟수(`confirmations`), 알릴 문턱(`threshold`), 확인 뒤에 사람이 쓴 것이 에이전트에게 보인 수
    (`after_review`, 재지 못했으면 None). 1층 확인 장부 폴더의 LEAKS_SUMMARY_NAME만 연다. 없으면 None, 깨졌으면
    AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    @doc: knowledge/semantic/design/EngineEvolution.md#34-비트-장부와-표시
    """
    found = read_json(confirmation_dir / LEAKS_SUMMARY_NAME, 64 * 1024)
    if found is None:
        return None
    names = ("confirmations", "threshold", "after_review")
    if not isinstance(found, dict) or found.get("format") != "roboframework.leaks-summary" or \
            found.get("format_version") != 1 or "after_review" not in found or \
            any(type(found.get(name)) is not int or found[name] < 0 for name in names
                if name != "after_review" or found[name] is not None):
        raise AgentFileError(f"{LEAKS_SUMMARY_NAME} has a wrong shape")
    return {name: found[name] for name in names}


def _holiday_counts(paths: AgentPaths, start: dt.datetime, end: dt.datetime) -> dict[str, int]:
    # 지난주의 휴장일에 다시 잰 일의 상태마다 수(execute의 `holiday_done.jsonl`).
    from roboframework.agents.execute import HOLIDAY_DONE_FILE

    first, last = start.date().isoformat(), end.date().isoformat()
    return dict(sorted(Counter(str(line.get("state", "done")) for line in read_lines(
        paths.runs_dir("execute") / HOLIDAY_DONE_FILE, 4 * 1024 * 1024) if first <= str(line.get("day")) < last).items()))


def weekly_summary(paths: AgentPaths, *, now: dt.datetime, spent: Mapping[str, Any] | None = None,
                   month_limit_krw: str | None = None, confirmation_dir: Path | None = None) -> dict[str, Any]:
    """지난주의 숫자: 새 카드, 지금 상태마다의 카드 수, 지난주에 검사를 지난 카드와 실험에 든 카드, 지난주에 돈 검사·
    실험·운용 시도(제안 표시의 셈), 쓴 원화(spent. 주지 않으면 recorded_spending의 값, 보내는 때의 달 `spent_month`)와 한 달 몫,
    `STOP`, 실행기마다 지난주에 새로 생긴 `given_up`의 수(new_given_up), 건너뛴 회차의 까닭마다 수(IDLE_SKIPS 빼고),
    성적표(`scoreboard`, summarize의 값. 없으면 None), 지금 사람을 기다리는 제안의 수(`left`), 통계량 상관의 사본을 만들지 못한 창의 수(`correlations_failed`), 휴장일에 다시 잰 일의 수(`holiday`), 지난주에 정한 확인 추천(`confirm_advice`), 확인을 돌린 횟수(`leaks`, confirmation_dir을 주었을 때만 read_leaks의 값), 거절 버튼을 붙일 카드(최근 것부터 REJECT_BUTTONS개), 읽지 못한 기록(`unreadable`. 그 칸은 비어 있음). 읽기만 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    week, start, end = last_week(now)
    unreadable: list[str] = []

    def read(name: str, reader: Callable[[], Any], empty: Any) -> Any:
        # 어떤 폴더를 읽지 못해도 멈춤 버튼이 든 글은 간다.
        try:
            return reader()
        except Exception:
            unreadable.append(name)
            return empty

    scan = read("카드", CardStore(paths).scan, None)
    statuses: dict[str, int] = {}
    new = screened = in_experiment = 0
    rejectable = []
    for card in scan.cards if scan is not None else ():
        status = scan.status_of(card)
        statuses[str(status)] = statuses.get(str(status), 0) + 1
        new += start <= card.history[0].at < end
        moved = {str(entry.status) for entry in card.history if start <= entry.at < end}
        screened += "screened" in moved
        in_experiment += "in_experiment" in moved
        if status in REJECTABLE:
            rejectable.append((card.since, card.card_id, clean_title(card.record.get("title"))))
    usage = read("제안", lambda: ProposalQueue(paths).week_usage(start + dt.timedelta(days=3)), WeekUsage())
    left = read("사람을 기다리는 제안", lambda: left_proposals(paths, now), [])
    given_up = read("포기한 할 일", lambda: {agent: count for agent in AGENT_NAMES
                                       if (count := new_given_up(paths, agent, start, end))}, {})
    correlations = read("통계량 상관의 기록", lambda: _correlation_failures(paths, start, end), 0)
    holiday = read("휴장일에 다시 잰 기록", lambda: _holiday_counts(paths, start, end), {})
    advice = read("확인 추천의 기록", lambda: advice_between(paths, start, end), None)
    leaks = read("확인을 돌린 횟수", lambda: None if confirmation_dir is None else read_leaks(confirmation_dir), None)
    read("설정(agents.toml)", lambda: load_settings(paths.settings_file), None)
    if spent is None:
        spent = read("쓴 돈", lambda: recorded_spending(paths, start, end, now), None)
    rejectable.sort(reverse=True)
    return {
        "week": week, "start": start.date().isoformat(), "end": (end - dt.timedelta(days=1)).date().isoformat(),
        "cards": {"new": new, "statuses": dict(sorted(statuses.items())), "screened": screened,
                  "in_experiment": in_experiment, "broken": len(scan.broken) if scan is not None else 0},
        "runs": {"screenings": usage.new_candidates, "experiments": usage.runs, "allocations": usage.allocations},
        "spent": None if spent is None else dict(spent), "month_limit_krw": month_limit_krw,
        "spent_month": now.astimezone(_KST).strftime("%Y-%m"),
        "stopped": paths.stopped(),
        "given_up": given_up,
        "skipped": _skipped(paths, start, end),
        "closed": closed_days(paths, start, end),
        "scoreboard": summarize(paths),
        "left": dict(sorted(Counter(row["agent"] for row in left).items())),
        "correlations_failed": correlations,
        "holiday": holiday,
        "confirm_advice": advice,
        "leaks": leaks,
        "unreadable": unreadable,
        "reject": [{"card_id": card_id, "title": title} for _, card_id, title in rejectable[:REJECT_BUTTONS]],
    }


def summary_text(summary: Mapping[str, Any]) -> str:
    """텔레그램 한 통의 글(꾸밈 없는 글로 보냄). 한 일이 없는 주는 한 줄이다. 숫자와 정해 둔 말, 다듬은 카드 제목뿐이다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    cards, runs = summary["cards"], summary["runs"]
    head = f"에이전트 주간 요약 {summary['start']}~{summary['end']}"
    stopped = " 지금 멈춰 있습니다." if summary["stopped"] else ""
    spent = summary.get("spent")
    week_krw = spent.get("week_krw") if isinstance(spent, Mapping) else None
    busy = (week_krw or "0") != "0" or cards["new"] or cards["screened"] or cards["in_experiment"] or any(runs.values())
    board = summary.get("scoreboard")
    try:
        board_news, board_lines = _board_news(board, summary), _board_lines(board)
    except Exception:  # 굳힌 기록의 칸이 모자라거나 틀려도 멈춤 버튼이 든 글은 간다.
        board_news, board_lines = True, [_BROKEN_BOARD]
    left = summary.get("left") or {}
    leak_lines = _leak_lines(summary.get("leaks"))
    unreadable = summary.get("unreadable") or ()
    if not busy and not left and not unreadable and not summary["given_up"] and not summary["skipped"] and not summary.get("closed") \
            and not summary.get("correlations_failed") and not board_news \
            and not summary.get("holiday") and not summary.get("confirm_advice") and not leak_lines:
        return f"{head}: 지난주에 한 일이 없습니다.{stopped}"
    lines = [head]
    if unreadable:
        lines.append("읽지 못한 기록: " + ", ".join(unreadable) + ". 파일과 폴더의 권한, 파일의 내용을 확인해 주세요. 모두 멈추려면 /agents stop")
    if "카드" not in unreadable:
        lines.append(f"새 카드 {cards['new']}장, 검사 통과 {cards['screened']}장, 실험에 든 카드 {cards['in_experiment']}장")
    if "제안" not in unreadable:
        lines.append(f"돌린 것: 검사 후보 {runs['screenings']}개, 실험 {runs['experiments']}번, "
                     f"운용 시도 {runs['allocations']}번")
    shown = [f"{_STATUS_WORDS.get(name, name)} {count}" for name, count in cards["statuses"].items() if count]
    if shown:
        lines.append("지금 카드: " + ", ".join(shown))
    if cards["broken"]:
        lines.append(f"읽지 못한 카드 파일 {cards['broken']}개")
    if week_krw is not None:
        lines.append(f"지난주에 쓴 돈 {week_krw}원"
                     + (f" (값을 모르는 호출 {spent['unknown']}번은 빠짐)" if spent.get("unknown") else ""))
    if isinstance(spent, Mapping) and "month_krw" in spent:
        limit = summary.get("month_limit_krw")
        lines.append(f"이번 달({summary['spent_month']}, 보내는 때의 달) 쓴 돈 {spent['month_krw']}원"
                     + (f" (몫 {limit}원)" if limit else ""))
    elif isinstance(spent, Mapping):
        lines.append("쓴 돈을 읽지 못했습니다")
    if summary["given_up"]:
        lines.append("지난주에 포기한 할 일: " + ", ".join(f"{agent} {count}개" for agent, count in summary["given_up"].items()))
    for agent, reasons in summary["skipped"].items():
        for label, chosen in (("건너뛴", False), ("답을 받지 못했거나 실패한", True)):
            words = [f"{_SKIP_WORDS.get(reason, '그 밖')} {count}번" for reason, count in sorted(reasons.items())
                     if (reason in FAILED_ROUNDS) is chosen]
            if words:
                lines.append(f"{label} {agent} 회차: " + ", ".join(words))
    if summary.get("closed"):
        lines.append("제안 실행기가 창을 열지 못한 날: " + ", ".join(
            f"{_CLOSED_WORDS.get(reason, '기록을 읽지 못함')} {count}일" for reason, count in summary["closed"].items()))
    if summary.get("correlations_failed"):
        lines.append(f"통계량 상관의 사본을 만들지 못한 창: {summary['correlations_failed']}번. 모델 에이전트는 앞의 사본을 씁니다")
    holiday = summary.get("holiday")
    if holiday:
        lines.append(f"휴장일에 다시 잰 것: {holiday.get('done', 0)}개" + (
            f", 재지 못한 것 {holiday['failed']}개" if holiday.get("failed") else "")
            + ". 값은 실행 기록 `runs/execute/<번호>/holiday.json`에 있습니다")
    lines.extend(_advice_lines(summary.get("confirm_advice")))
    lines.extend(leak_lines)
    if left:
        lines.append("사람을 기다리는 제안(끊겼거나 표시가 깨짐): " + ", ".join(f"{agent} {count}개" for agent, count in left.items())
                     + ". 다른 제안은 계속 돕니다. 명령줄 `python -m roboframework.agents proposals left`로 보고 닫습니다")
    lines.extend(board_lines)
    if summary["stopped"]:
        lines.append("지금 멈춰 있습니다. 다시 돌리려면 '다시 돎'을 누릅니다.")
    for index, card in enumerate(summary["reject"], start=1):
        lines.append(f"카드 {index}: 「{card['title']}」")
    return "\n".join(lines)


_BROKEN_BOARD = "성적표의 기록을 읽지 못했습니다. 견줌을 멈췄습니다(제안과 실험은 계속 돕니다)"


def _board_news(board: Mapping[str, Any] | None, summary: Mapping[str, Any]) -> bool:
    # 한 일이 없는 주에도 알릴 것: 성적표를 읽지 못함, 사람이 고를 때까지의 판 추천, 지난주에 끝난 겨룸.
    if not board or board.get("broken"):
        return bool(board)
    if (board.get("last") or {}).get("recommended") is not None:
        return True
    ended = (board.get("last") or {}).get("ended_at")
    if ended is None:
        return False
    return summary["start"] <= dt.datetime.fromisoformat(ended).astimezone(_KST).date().isoformat() <= summary["end"]


def _board_lines(board: Mapping[str, Any] | None) -> list[str]:
    # 성적표의 줄: 팔마다 하나, 겨룸의 수, 마지막 겨룸. 숫자와 정해 둔 말뿐이다.
    if not board:
        return []
    if board.get("broken"):
        return [_BROKEN_BOARD]
    lines = []
    for arm, item in board["arms"].items():
        text = f"성적표 {arm}: 돈 것 {item['n']}개"
        if item["n"]:
            text += (f", 바탕 {item['bases']}개(가장 많은 것 {item['top_base_share']:.0%}), "
                     f"관문 1 통과 {item['passed']}개({item['pass_rate']:.0%}, "
                     f"{item['pass_low']:.0%}-{item['pass_high']:.0%}), 새것 {item['new']}개, "
                     f"값이 없는 것 {item['n'] - item['measured']}개")
        if item["mean_m"] is not None:
            text += f", 평균 m {item['mean_m']:.2f}" + (
                "" if item["error_m"] is None else f"(오차 {item['error_m']:.2f})")
        if item["checked"]:
            text += f", 버린 제안 {item['dropped']}/{item['checked']}개({item['drop_rate']:.0%})"
        if item["spent_krw"]:
            text += f", 쓴 돈 {item['spent_krw']:.0f}원"
        lines.append(text + (f", 줄이 없는 것 {item['unscored']}개" if item["unscored"] else ""))
    last = board["last"]
    if last is None:
        return lines
    counts = board["contests"]
    lines.append(f"겨룸: 마감 앞에 판정 {counts['judged_early']}번, 마감에 판정 {counts['judged_at_end']}번, 판정 없이 닫음 {counts['closed']}번, 진행 중 {counts['open']}번"
                 f"(하나라도 우연히 지날 확률은 많아야 {counts['chance_at_most']:.0%})")
    checks = last["checks"]
    head = f"겨룸 {last['number']}({last['start_week']}부터): "
    if last["state"] == "judged":
        found, reasons = checks[-1]["arms"], checks[-1]["reasons"]
        lines.append(head + ", ".join(
            f"{arm} {_DECISION_WORDS[answer]}(" + (
                _REASON_WORDS[reasons[arm]] if answer == "undecided" else
                f"값이 없는 비율 {found[arm]['missing']:.0%}, 무작위 {found[arm]['missing_control']:.0%}") + ")"
            for arm, answer in checks[-1]["answers"].items()))
    elif last["state"] == "closed":
        why = "사람이 닫음" if last["closed_by"] == "person" else "마감까지 " + ", ".join(
            f"{arm} {_REASON_WORDS[reason]}" for arm, reason in checks[-1]["reasons"].items())
        lines.append(head + f"판정 없이 닫음({why}. 지금 판을 둠)")
    elif checks:
        lines.append(head + f"{len(checks)}번째 분기 끝까지 " + ", ".join(
            f"{arm} {_REASON_WORDS.get(reason, '판정할 수 있음')}" for arm, reason in checks[-1]["reasons"].items()))
    else:
        lines.append(head + "아직 첫 분기 끝 앞")
    if last["recommended"] is not None:
        current, new = (f"model:{version}" for version in last["versions"])
        keep, command = f"model:{last['recommended']}" == current, "python -m roboframework.agents.scores choose"
        lines.append(f"판 추천: {'지금 판을 그대로 둠' if keep else f'{new}로 바꿈'}. "
                     + ("" if keep else f"바꾸려면 `{command} {new}`, ") + f"그대로 두려면 `{command} {current}`. "
                     "고를 때까지 지금 판만 돕니다")
        lines.append(_novelty_line(last["novelty"], current, new))
    return lines


def _leak_lines(leaks: Mapping[str, Any] | None) -> list[str]:
    # 확인을 돌린 횟수가 문턱에 이르렀을 때만 한 줄.
    if leaks is None or leaks["confirmations"] < leaks["threshold"]:
        return []
    after = leaks["after_review"]
    return [f"확인을 {leaks['confirmations']}번 돌려 정한 {leaks['threshold']}번에 이르렀습니다. 2016~2019년의 확인 결과를 계속 "
            "믿을지 정해 주세요. 첫 확인 뒤에 사람이 만든 것이 에이전트에게 보인 수: "
            + ("재지 못함" if after is None else f"{after}개")]


def _advice_lines(record: Mapping[str, Any] | None) -> list[str]:
    # 분기에 한 번의 확인 추천. 알리기만 한다.
    if record is None:
        return []
    try:
        head, found = f"확인 추천({record['quarter']}): ", record["advice"]
        if found is None:
            return [head + f"없음. 돈 실험 {record['ran']}개, 관문 1 통과 {record['passed']}개, "
                    f"시도 {record['reference']}과 너무 닮아 뺀 것 {record['too_close']}개"]
        value = found["correlation_to_reference"]
        return [head + f"시도 {found['attempt']}(m {found['m']:.2f}, 시도 {record['reference']}과의 상관 "
                + ("잴 수 없음" if value is None else f"{value:.2f}")
                + "). 확인을 돌릴지는 직접 정합니다. 확인 장부는 보지 않았으므로 이미 확인한 것인지 먼저 봐 주세요"]
    except (KeyError, TypeError, ValueError):
        return ["확인 추천의 기록을 읽지 못했습니다"]


def _novelty_line(novelty: Mapping[str, Any], current: str, new: str) -> str:
    # 두 판의 새로움. 추천에는 들지 않고 사람이 본다.
    shares = [novelty[arm]["new_share"] for arm in (current, new)]
    text = "새로움(돈 것 가운데 관문 1을 지난 새것): " + ", ".join(
        f"{arm} " + ("돈 것 없음" if share is None else f"{share:.0%}({novelty[arm]['new']}/{novelty[arm]['n']})")
        for arm, share in zip((current, new), shares, strict=True))
    if None not in shares and shares[1] < shares[0]:
        text += ". 새 판의 새로움이 더 나쁩니다"
    return text


def summary_message(summary: Mapping[str, Any]) -> dict[str, Any]:
    """봇에 넘길 한 통: `{"id": "agents-weekly-<주>", "text", "buttons": [[{"text", "data"}], …]}`. 버튼은 모두
    멈춤(또는 다시 돎)과 카드마다 거절이고, `data`에 그 글의 주가 든다(`ag:stop:<주>`, `ag:reject:<주>:<카드 ID>`).
    id가 같으면 봇은 한 번만 보낸다(봇 쪽의 약속).

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    week = summary["week"]
    toggle = {"text": "다시 돎", "data": f"{BUTTON_RESUME}:{week}"} if summary["stopped"] else \
        {"text": "모두 멈춤", "data": f"{BUTTON_STOP}:{week}"}
    rows = [[toggle]]
    rows += [[{"text": f"카드 {index} 거절", "data": f"{BUTTON_REJECT_PREFIX}{week}:{card['card_id']}"}]
             for index, card in enumerate(summary["reject"], start=1)]
    return {"id": f"agents-weekly-{summary['week']}", "text": summary_text(summary), "buttons": rows}


def weekly_round(paths: AgentPaths, *, now: dt.datetime, deliver: Callable[[Mapping[str, Any]], None],
                 spent: Mapping[str, Any] | None = None, month_limit_krw: str | None = None,
                 confirmation_dir: Path | None = None) -> dict[str, Any]:
    """한 주에 한 번: 지난주의 요약을 만들어 deliver(한 통)에 넘긴다. 넘기기 전에 WEEKLY_SENT_FILE에 `handing`, 넘긴
    뒤에 `handed`를 적는다. 그 주가 `handed`면 다시 넘기지 않는다(`already_sent`). `handing`만 있으면(넘기다 죽음)
    같은 id로 다시 넘긴다(봇이 id로 한 번만 보내므로 두 번 가지 않는다). 보낸 기록이 깨졌으면 요약 대신 경고 한 줄
    (`agents-weekly-<주>-record-broken`, 버튼 없음)을 넘기고 기록에는 쓰지 않는다(그 주에 한 번은 봇의 id가 지킴).

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    week = last_week(now)[0]
    record = paths.control_dir / WEEKLY_SENT_FILE
    keep_control(paths)
    try:
        trim_unfinished_line(record)
        lines = read_lines(record, 4 * 1024 * 1024)
    except (AgentFileError, OSError):
        deliver({"id": f"agents-weekly-{week}-record-broken", "buttons": [],
                 "text": f"에이전트 주간 요약({week})을 보내지 못했습니다: 보낸 기록 {WEEKLY_SENT_FILE}을 읽을 수 "
                         "없습니다. 파일을 확인해 주세요. 에이전트를 모두 멈추려면 /agents stop"})
        return {"week": week, "skipped": "record_broken"}
    if any(line.get("week") == week and line.get("step") == "handed" for line in lines):
        return {"week": week, "skipped": "already_sent"}
    message = summary_message(weekly_summary(paths, now=now, spent=spent, month_limit_krw=month_limit_krw,
                                             confirmation_dir=confirmation_dir))
    digest = hashlib.sha256(message["text"].encode("utf-8")).hexdigest()
    append_line(record, {"week": week, "step": "handing", "at": now.isoformat(), "text_sha256": digest})
    deliver(message)
    append_line(record, {"week": week, "step": "handed", "at": now.isoformat(), "text_sha256": digest})
    return {"week": week, "id": message["id"], "text_sha256": digest}


def latest_week(paths: AgentPaths) -> str | None:
    """보낸 기록에서 마지막으로 넘긴(`handing`이나 `handed`) 주. 없으면 None. 기록이 깨졌으면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    lines = read_lines(paths.control_dir / WEEKLY_SENT_FILE, 4 * 1024 * 1024)
    weeks = [str(line.get("week")) for line in lines if line.get("step") in ("handing", "handed")]
    return weeks[-1] if weeks else None


def answer_button(paths: AgentPaths, data: str, *, now: dt.datetime) -> str:
    """버튼 하나의 뜻을 결정 파일과 `STOP`으로 옮기고 답의 글을 준다. 버튼의 주가 마지막으로 넘긴 주(latest_week)가
    아니면(옛 글의 버튼, 주가 없는 옛 모양) 아무것도 하지 않고 지난 버튼이라고 답한다. 같은 버튼을 두 번 눌러도 한
    번의 뜻이다(이미 멈췄으면 그대로, 이미 거절한 카드는 다시 쓰지 않음). 모르는 버튼은 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    if data.startswith(BUTTON_REJECT_PREFIX):
        action, rest = "reject", data[len(BUTTON_REJECT_PREFIX):]
        week, _, card_id = rest.partition(":")
    elif data in (BUTTON_STOP, BUTTON_RESUME) or data.startswith((BUTTON_STOP + ":", BUTTON_RESUME + ":")):
        parts = data.split(":")
        action, week, card_id = parts[1], parts[2] if len(parts) == 3 else "", ""
    else:
        return "모르는 버튼입니다."
    try:
        latest = latest_week(paths)
    except AgentFileError:
        return "보낸 기록을 읽을 수 없어 버튼을 받지 않습니다. 명령(/agents stop, /agents resume, " \
               "/card reject <카드 ID>)을 씁니다."
    if not week or week != latest:
        return "지난 글의 버튼입니다. 가장 최근 요약의 버튼이나 명령(/agents stop, /card reject <카드 ID>)을 씁니다."
    if action == "stop":
        return _stop(paths)
    if action == "resume":
        return _resume(paths)
    return reject_card(paths, card_id, now=now)


def _stop(paths: AgentPaths) -> str:
    already = paths.stop_file.exists() or paths.old_stop_file.exists()
    stop(paths)
    return "이미 멈춰 있습니다." if already else "모든 에이전트를 멈췄습니다. 다음 할 일 앞에서 멈춥니다."


def _resume(paths: AgentPaths) -> str:
    already = not paths.stopped()
    try:
        resume(paths)
    except AgentRefused:
        return "다시 돌리지 못했습니다. 에이전트가 도는 컴퓨터에서 python -m roboframework.agents resume을 실행해 주세요."
    return "이미 돌고 있습니다." if already else "에이전트를 다시 돌립니다."


def reject_card(paths: AgentPaths, card_id: str, *, now: dt.datetime) -> str:
    """카드를 거절한다(`decide(..., by="telegram")`). 이미 거절했으면 다시 쓰지 않는다. 이미 닫힌 카드(REJECTABLE도
    보류도 아닌 상태: 실패, 포기, 기한 지남)는 거절로 바꾸지 않는다. 틀린 ID와 없는 카드는 답의 글로 알린다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    if not _CARD_ID.fullmatch(card_id):
        return "카드 ID는 c-와 16진수 16자입니다."
    store = CardStore(paths)
    try:
        current = store.decision(card_id)
    except AgentFileError:
        current = None
    if current is not None and current.choice is Choice.REJECT:
        return f"{card_id}는 이미 거절했습니다."
    scan = store.scan()
    card = next((item for item in scan.cards if item.card_id == card_id), None)
    if card is not None:
        status = scan.status_of(card)
        if status not in REJECTABLE and status is not CardStatus.HELD:
            return f"{card_id}는 이미 닫힌 카드입니다({_STATUS_WORDS.get(str(status), str(status))})."
    try:
        decide(paths, card_id, "reject", at=now, by="telegram", note="telegram")
    except LookupError:
        return f"{card_id} 카드가 없습니다."
    return f"{card_id}를 거절했습니다. 다음 할 일과 제안 앞에서 듣습니다."


def answer_command(paths: AgentPaths, name: str, args: tuple[str, ...], *, now: dt.datetime) -> str:
    """명령의 답: `/agents stop`, `/agents resume`, `/card reject <카드 ID>`. 그 밖은 쓰는 법을 답한다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    if name == "agents" and args in (("stop",), ("resume",)):
        return _stop(paths) if args[0] == "stop" else _resume(paths)
    if name == "card" and len(args) == 2 and args[0] == "reject":
        return reject_card(paths, args[1], now=now)
    return "쓰는 법: /agents stop, /agents resume, /card reject <카드 ID>"
