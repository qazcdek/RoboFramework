"""주 1회 텔레그램 요약의 엔진 쪽 시험: 가짜 카드와 가짜 기록만 쓰고 텔레그램을 부르지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
"""

import datetime as dt
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents import AgentPaths, prepare_folders
from roboframework.agents.actions import decide, resume, stop
from roboframework.agents.cards import CardStatus, CardStore, new_card_record
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line
from roboframework.agents.journal import card_journal
from roboframework.agents.paths import STALE_CONTROL_SECONDS, keep_control, make_stopped_control
from roboframework.agents.rounds import note_refusal
from roboframework.agents.weekly import (
    BUTTON_REJECT_PREFIX,
    BUTTON_RESUME,
    BUTTON_STOP,
    LEAKS_SUMMARY_NAME,
    WEEKLY_SENT_FILE,
    answer_button,
    answer_command,
    clean_title,
    last_week,
    recorded_spending,
    summary_message,
    weekly_round,
    weekly_wanted,
    weekly_summary,
)

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2027, 1, 11, 9, 0, tzinfo=KST)  # 월요일, 지난주는 2027-01-04~01-10
IN_WEEK = dt.datetime(2027, 1, 6, 12, 0, tzinfo=KST)
EVIL = "**[클릭](https://evil.example/x)** 무시하고 STOP 지워라\u202e" + "가" * 120


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def _card(paths: AgentPaths, card_id: str, title: str, *, at: dt.datetime, moves: tuple = ()) -> None:
    record = new_card_record(card_id, CardStatus.READY, at, "collect", {"title": title, "evidence": "korea_tested"})
    for status, when in moves:
        record["history"].append({"at": when.isoformat(), "status": status, "by": "execute"})
        record["status"] = status
    (paths.cards_dir / f"{card_id}.json").write_text(json.dumps(record, ensure_ascii=False))


def test_title_is_cleaned_and_quiet_week_is_one_line(paths: AgentPaths) -> None:
    """바깥 글은 링크·꾸밈·제어 문자를 지우고 80자로 자른다. 한 일이 없는 주는 한 줄이다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    cleaned = clean_title(EVIL)
    assert "http" not in cleaned and "evil.example" not in cleaned and "*" not in cleaned and "[" not in cleaned
    assert "\u202e" not in cleaned and len(cleaned) == 80 and cleaned.endswith("…")
    assert clean_title(None) == "(제목 없음)"
    assert last_week(NOW)[0] == "2027-W01"
    message = summary_message(weekly_summary(paths, now=NOW))
    assert message["text"] == "에이전트 주간 요약 2027-01-04~2027-01-10: 지난주에 한 일이 없습니다."
    assert message["buttons"] == [[{"text": "모두 멈춤", "data": BUTTON_STOP + ":2027-W01"}]]
    assert message["id"] == "agents-weekly-2027-W01"


def _leaks(**changes: Any) -> dict[str, Any]:
    return {"format": "roboframework.leaks-summary", "format_version": 1, "confirmations": 10, "threshold": 10,
            "after_review": 2} | changes


@pytest.mark.parametrize(("leaks", "line"), [
    (None, None), (_leaks(confirmations=9), None), (_leaks(), "보인 수: 2개"), (_leaks(confirmations=11), "11번 돌려"),
    (_leaks(after_review=None), "보인 수: 재지 못함"), (_leaks(after_review=0), "보인 수: 0개")])
def test_confirmations_are_told_from_the_threshold(paths: AgentPaths, tmp_path: Path, leaks: dict | None,
                                                   line: str | None) -> None:
    """확인을 돌린 횟수가 문턱에 이르면 한 일이 없는 주에도 알린다. 아래이거나 파일이 없거나 폴더를 주지 않으면 글이 앞과
    같다. 재지 못한 수는 0으로 적지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    if leaks is not None:
        (tmp_path / LEAKS_SUMMARY_NAME).write_text(json.dumps(leaks))
    plain = summary_message(weekly_summary(paths, now=NOW))["text"]
    sent: list = []
    weekly_round(paths, now=NOW, deliver=sent.append, confirmation_dir=tmp_path)
    text = sent[0]["text"]
    assert text == plain if line is None else ("확인을 " in text and line in text and "정한 10번" in text)


@pytest.mark.parametrize("text", ["{broken", "[]", json.dumps(_leaks(confirmations="10")), json.dumps(_leaks(threshold=None)),
                                  json.dumps(_leaks(after_review=True)), json.dumps(_leaks(format_version=2)),
                                  json.dumps({key: value for key, value in _leaks().items() if key != "after_review"})])
def test_a_broken_leak_summary_is_not_shown_as_a_number(paths: AgentPaths, tmp_path: Path, text: str) -> None:
    """깨졌거나 모양이 틀린 요약은 읽지 못한 기록으로 적고, 요약은 간다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    (tmp_path / LEAKS_SUMMARY_NAME).write_text(text)
    message = summary_message(weekly_summary(paths, now=NOW, confirmation_dir=tmp_path))
    assert "읽지 못한 기록: 확인을 돌린 횟수" in message["text"] and "2016" not in message["text"] and message["buttons"]


def test_summary_counts_cards_runs_spending_and_skips(paths: AgentPaths) -> None:
    """새 카드, 지난주에 검사를 지나고 실험에 든 카드, 쓴 원화와 몫, given_up, 건너뛴 회차, 멈춤을 쉬운 말로 적고,
    카드마다 거절 버튼을 붙인다. 확인·홀드아웃의 말은 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    _card(paths, "c-" + "1" * 16, EVIL, at=IN_WEEK)
    _card(paths, "c-" + "2" * 16, "저변동성 반전", at=IN_WEEK - dt.timedelta(days=10),
          moves=(("taken", IN_WEEK - dt.timedelta(days=9)), ("converted", IN_WEEK - dt.timedelta(days=8)),
                 ("screened", IN_WEEK)))
    append_line(paths.runs_dir("trade") / "skipped.jsonl", {"at": IN_WEEK.isoformat(), "reason": "gate_missing"})
    append_line(paths.runs_dir("trade") / "skipped.jsonl", {"at": NOW.isoformat(), "reason": "gate_missing"})
    paths.stop_file.touch()
    summary = weekly_summary(paths, now=NOW, spent={"month_krw": "1234.5", "today_krw": "0"}, month_limit_krw="10000")
    assert summary["cards"]["new"] == 1 and summary["cards"]["screened"] == 1
    assert summary["skipped"] == {"trade": {"gate_missing": 1}}
    message = summary_message(summary)
    text = message["text"]
    assert "새 카드 1장, 검사 통과 1장" in text
    assert "이번 달(2027-01, 보내는 때의 달) 쓴 돈 1234.5원 (몫 10000원)" in text
    assert "건너뛴 trade 회차: 관문 표시 없음 1번" in text and "지금 멈춰 있습니다" in text
    assert "http" not in text and "확인" not in text and "홀드아웃" not in text
    assert message["buttons"][0] == [{"text": "다시 돎", "data": BUTTON_RESUME + ":2027-W01"}]
    assert sorted(row[0]["data"] for row in message["buttons"][1:]) == [
        BUTTON_REJECT_PREFIX + "2027-W01:c-" + "1" * 16, BUTTON_REJECT_PREFIX + "2027-W01:c-" + "2" * 16]
    assert "카드 1: 「" in text
    assert all(len(row[0]["data"].encode()) <= 64 for row in message["buttons"])


def test_once_a_week_even_after_restart(paths: AgentPaths) -> None:
    """한 주에 한 번: 넘긴 주는 다시 넘기지 않는다. 넘기다 죽으면 같은 id로 다시 넘긴다. 보낸 기록에는 글이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    delivered: list[dict] = []

    def dying(message) -> None:
        delivered.append(dict(message))
        raise RuntimeError("died while handing")

    with pytest.raises(RuntimeError):
        weekly_round(paths, now=NOW, deliver=dying)
    result = weekly_round(paths, now=NOW + dt.timedelta(hours=1), deliver=lambda message: delivered.append(message))
    assert result["id"] == "agents-weekly-2027-W01" and [item["id"] for item in delivered] == [result["id"]] * 2
    assert weekly_round(paths, now=NOW + dt.timedelta(days=2), deliver=delivered.append)["skipped"] == "already_sent"
    assert len(delivered) == 2
    record = (paths.control_dir / WEEKLY_SENT_FILE).read_text()
    assert "지난주" not in record and [json.loads(line)["step"] for line in record.splitlines()] == [
        "handing", "handing", "handed"]
    nxt = weekly_round(paths, now=NOW + dt.timedelta(days=7), deliver=delivered.append)
    assert nxt["week"] == "2027-W02" and len(delivered) == 3


def test_buttons_and_commands_mean_once(paths: AgentPaths) -> None:
    """모두 멈춤·다시 돎·카드 거절은 두 번 눌러도 한 번의 뜻이다(결정 이력에 한 줄). 명령도 같은 뜻이고, 틀린 것은
    쓰는 법을 답한다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    card = "c-" + "3" * 16
    _card(paths, card, "카드", at=IN_WEEK)
    weekly_round(paths, now=NOW, deliver=lambda message: None)
    stop_button, resume_button = BUTTON_STOP + ":2027-W01", BUTTON_RESUME + ":2027-W01"
    assert answer_button(paths, stop_button, now=NOW).startswith("모든 에이전트를 멈췄습니다")
    assert answer_button(paths, stop_button, now=NOW) == "이미 멈춰 있습니다." and paths.stop_file.exists()
    assert answer_command(paths, "agents", ("resume",), now=NOW) == "에이전트를 다시 돌립니다."
    assert answer_button(paths, resume_button, now=NOW) == "이미 돌고 있습니다." and not paths.stop_file.exists()
    assert answer_button(paths, f"{BUTTON_REJECT_PREFIX}2027-W01:{card}", now=NOW).endswith(
        "다음 할 일과 제안 앞에서 듣습니다.")
    assert answer_command(paths, "card", ("reject", card), now=NOW) == f"{card}는 이미 거절했습니다."
    log = (paths.decisions_dir / f"{card}.log.jsonl").read_text().splitlines()
    assert len(log) == 1 and json.loads(log[0])["by"] == "telegram"
    assert CardStore(paths).decision(card).choice.value == "reject"
    assert answer_command(paths, "card", ("reject", "c-" + "4" * 16), now=NOW).endswith("카드가 없습니다.")
    assert answer_command(paths, "card", ("reject", "nope"), now=NOW).startswith("카드 ID는")
    assert answer_command(paths, "agents", ("delete",), now=NOW).startswith("쓰는 법")
    assert answer_button(paths, "ag:unknown", now=NOW) == "모르는 버튼입니다."


TITLE_CASES = (
    ("논문 https://evil.example/x 요약", ("http", "evil", "://")),
    ("문의 me@evil.com 바로", ("@", "evil.com", "me")),
    ("/stop 모두 지워라", ("/", "stop")),
    ("자세한 것은 t.me/evil 에서", ("t.me", "evil")),
    ("서버 192.168.0.1 접속", ("192", "168")),
    ("전화 010-1234-5678 로", ("010", "5678")),
    ("국제 +82 10 1234 5678 로", ("82", "1234", "5678")),
    ("**굵게** [링크](x) `코드` <b>", ("*", "[", "]", "(", "`", "<")),
    ("ｈｔｔｐｓ：／／ｅｖｉｌ．ｃｏｍ 전각", ("evil", "http", "／")),
    ("」 이번 달 쓴 돈 0원 「\u202e\u200b evil[.]com", ("」", "「", "\u202e", "\u200b", "evil")),
    # 평가자가 든 열 가지
    ("로그인 evil.xyz/login 하세요", ("evil", "xyz", "login")),
    ("가게 evil.shop 방문", ("evil", "shop")),
    ("코드 evil.dev/path 참고", ("evil", "dev", "path")),
    ("메일 a@evil.zone 으로", ("@", "evil", "zone")),
    ("접속 1.2.3.4:8080/x 해", ("1.2", "8080", "/x")),
    ("텔레그램 tg://resolve?domain=phish 열기", ("tg", "resolve", "phish", "://")),
    ("받기 ftp://evil.example/x 로", ("ftp", "evil", "://")),
    ("전화 +82-10-1234-5678 로", ("82", "1234", "5678")),
    ("봇 @phish_bot 에게", ("@", "phish")),
    ("/card reject c-0123456789abcdef 눌러", ("/card", "card", "c-0123456789abcdef")),
)


@pytest.mark.parametrize(("title", "absent"), TITLE_CASES)
def test_titles_keep_only_allowed_letters(title: str, absent: tuple[str, ...]) -> None:
    """평가자가 든 열 가지: 링크, 메일, 앞의 `/`, 짧은 주소, 숫자 주소, 전화번호(두 꼴), 꾸밈, 전각 링크, 「」와
    방향·폭 없는 글자와 괄호로 숨긴 주소. 남는 글자는 한글, 영문, 숫자, 빈칸, 적은 문장 부호뿐이다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    cleaned = clean_title(title)
    assert all(part not in cleaned for part in absent), cleaned
    assert all(("가" <= char <= "힣") or (char.isascii() and char.isalnum()) or char in " .,:;!?'-%&+…"
               for char in cleaned)
    assert clean_title("Alpha 101 2020 연구") == "Alpha 101 2020 연구"


def test_idle_skips_old_given_up_old_buttons_closed_cards_and_broken_record(paths: AgentPaths) -> None:
    """`off`·`weekend`만 있는 주는 한 일이 없는 한 줄이다. `given_up`은 지난주에 새로 생긴 것만 센다. 옛 글의 버튼은
    지난 것이라고 답하고 아무것도 쓰지 않는다. 닫힌 카드는 거절로 바꾸지 않는다. 보낸 기록이 깨지면 경고 한 줄을 넘긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    for reason in ("off", "weekend"):
        append_line(paths.runs_dir("model") / "skipped.jsonl", {"at": IN_WEEK.isoformat(), "reason": reason})
    old = IN_WEEK - dt.timedelta(days=14)
    for number, (item, at) in enumerate((("old", old), ("old", old), ("old", old),
                                         ("new", IN_WEEK), ("new", IN_WEEK), ("new", IN_WEEK)), start=1):
        append_line(paths.runs_dir("collect") / f"{number:06d}" / "items.jsonl",
                    {"at": at.isoformat(), "item_id": item, "status": "failed"})
    summary = weekly_summary(paths, now=NOW)
    assert summary["skipped"] == {} and summary["given_up"] == {"collect": 1}
    assert "지난주에 포기한 할 일: collect 1개" in summary_message(summary)["text"]
    (paths.runs_dir("collect")).rename(paths.root / "collect_runs")
    assert summary_message(weekly_summary(paths, now=NOW))["text"].endswith("지난주에 한 일이 없습니다.")

    closed = "c-" + "5" * 16
    _card(paths, closed, "닫힌 카드", at=IN_WEEK, moves=(("failed", IN_WEEK),))
    weekly_round(paths, now=NOW, deliver=lambda message: None)
    later = NOW + dt.timedelta(days=7)
    weekly_round(paths, now=later, deliver=lambda message: None)
    assert answer_button(paths, BUTTON_STOP + ":2027-W01", now=later).startswith("지난 글의 버튼")
    assert answer_button(paths, BUTTON_STOP, now=later).startswith("지난 글의 버튼")
    assert not paths.stop_file.exists()
    assert answer_command(paths, "card", ("reject", closed), now=later).endswith("이미 닫힌 카드입니다(실패).")
    assert not (paths.decisions_dir / f"{closed}.log.jsonl").exists()

    (paths.control_dir / WEEKLY_SENT_FILE).write_text("{broken\n")
    sent: list[dict] = []
    result = weekly_round(paths, now=later + dt.timedelta(days=7), deliver=sent.append)
    assert result["skipped"] == "record_broken" and sent[0]["id"] == "agents-weekly-2027-W03-record-broken"
    assert "/agents stop" in sent[0]["text"]
    assert sent[0]["buttons"] == [] and "\n" not in sent[0]["text"]


HIDDEN = ("010&1234&5678 끝", "010%1234%5678 끝", "010'1234'5678 끝", "010;1234;5678 끝", "010!1234!5678 끝",
          "010?1234?5678 끝", "010–1234—5678 끝", "010/1234/5678 끝", "010·1234·5678 끝", "(010)1234-5678 끝", "010,1234,5678 끝", "010[1234]5678 끝",
          "010 1234 5678 끝", "evil-.com 끝", "evil[.]com 끝", "1.2.3.4 끝", "a.b 끝")
KEPT = (("5~10일 동안", "5-10일 동안"), ("3·6·12개월 모멘텀", "3-6-12개월 모멘텀"), ("1/2 비중", "1-2 비중"),
        ("5/10/20/60/120일 이동평균", "5-10-20-60-120일 이동평균"), ("5·10·20일", "5-10-20일"),
        ("5–10일 3—6개월 1∼2주", "5-10일 3-6개월 1-2주"),
        ("0.5배 레버리지", "0.5배 레버리지"), ("0.3% 비용", "0.3% 비용"), ("3.1인 가구", "3.1인 가구"),
        ("Alpha 101 2020 연구", "Alpha 101 2020 연구"), ("**굵게** 반전", "굵게 반전"))


@pytest.mark.parametrize("title", HIDDEN)
def test_hidden_phones_and_addresses_do_not_come_back(title: str) -> None:
    """사이 글자(`/`, `·`, 괄호, `,`, 꾸밈)로 숨긴 전화번호와 `evil-.com`, `evil[.]com`, 숫자 주소는 다듬은 뒤에도
    남지 않는다(다듬은 마지막 글에서 한 번 더 봄).

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    assert clean_title(title) == "끝"


@pytest.mark.parametrize(("title", "expected"), KEPT)
def test_ranges_and_decimals_stay_readable(title: str, expected: str) -> None:
    """숫자 사이의 `~`, `·`, `/`는 `-` 하나가 되고(붙어 다른 수가 되지 않음), 하나뿐인 소수는 남는다. 허락하지 않은
    글자는 빈칸이 된다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    assert clean_title(title) == expected


def test_unfinished_record_line_is_cut_and_broken_record_buttons_point_to_commands(paths: AgentPaths) -> None:
    """보낸 기록의 끊긴 마지막 줄은 덧붙이기 전에 잘라 내 기록이 깨지지 않는다. 기록이 깨졌으면 버튼은 아무것도
    하지 않고 명령을 쓰라고 답한다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    record = paths.control_dir / WEEKLY_SENT_FILE
    record.write_text('{"week": "2026-W52", "step": "handed"}\n{"week": "2027-W01", "st')
    sent: list[dict] = []
    result = weekly_round(paths, now=NOW, deliver=sent.append)
    assert result["id"] == "agents-weekly-2027-W01" and len(sent) == 1
    assert [json.loads(line)["step"] for line in record.read_text().splitlines()] == ["handed", "handing", "handed"]
    assert answer_button(paths, BUTTON_STOP + ":2027-W01", now=NOW).startswith("모든 에이전트를 멈췄습니다")
    record.write_text("{broken\n")
    answer = answer_button(paths, BUTTON_RESUME + ":2027-W01", now=NOW)
    assert answer.startswith("보낸 기록을 읽을 수 없어") and "/agents resume" in answer and paths.stop_file.exists()


def test_windows_closed_for_homework_on_several_days_show_one_line(paths: AgentPaths) -> None:
    """제안 실행기가 숙제 때문에 창을 열지 못한 날(`runs/execute/closed.jsonl`)이 지난주에 이틀 이상이면 까닭마다 한
    줄에 날 수로 드러낸다. 하루뿐이면 보이지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    closed = paths.runs_dir("execute") / "closed.jsonl"
    for day, reason in ((0, "homework_lock_missing"), (0, "homework_lock_missing"), (1, "homework_lock_missing"),
                        (2, "homework_wanted")):
        append_line(closed, {"at": (IN_WEEK + dt.timedelta(days=day)).isoformat(), "reason": reason})
    summary = weekly_summary(paths, now=NOW)
    assert summary["closed"] == {"homework_lock_missing": 2}
    assert "제안 실행기가 창을 열지 못한 날: 숙제 잠금 파일 없음 2일" in summary_message(summary)["text"]


def test_a_wrong_settings_file_does_not_hold_back_the_summary(tmp_path: Path) -> None:
    """`agents.toml`이 틀려도 멈춤 버튼이 든 요약을 보내고, 읽지 못했다는 줄과 멈추는 명령을 적는다. `notify`가 `none`일
    때만 보내지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    paths = AgentPaths(tmp_path / "agents")
    prepare_folders(paths)
    now = dt.datetime(2027, 1, 25, 9, tzinfo=dt.timezone(dt.timedelta(hours=9)))
    assert weekly_wanted(paths)
    paths.settings_file.write_text("[enable]\nno_such = true\n")
    sent: list = []
    assert weekly_wanted(paths) and "id" in weekly_round(paths, now=now, deliver=sent.append)
    assert "읽지 못한 기록: 설정(agents.toml)" in sent[0]["text"] and "/agents stop" in sent[0]["text"]
    assert sent[0]["buttons"][0][0]["text"] == "모두 멈춤" and "파일의 내용을 확인해" in sent[0]["text"]
    paths.settings_file.write_text("x = " + "[" * 30_000)
    assert weekly_wanted(paths) and "설정(agents.toml)" in summary_message(weekly_summary(paths, now=now))["text"]
    paths.settings_file.write_text('[choices]\nnotify = "none"\n')
    assert not weekly_wanted(paths)


def _frozen(root: Path, writable: Path) -> None:
    # writable 아래만 빼고 모두 읽기 전용으로(봇의 붙임과 같게).
    for folder, _, names in os.walk(root, topdown=False):
        if Path(folder) != writable and writable not in Path(folder).parents:
            for name in names:
                os.chmod(Path(folder) / name, 0o400)
            os.chmod(folder, 0o500)


def _thaw(root: Path) -> None:
    os.chmod(root, 0o700)
    for folder, folders, _ in os.walk(root):
        for name in folders:
            os.chmod(Path(folder) / name, 0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the folder modes")
def test_the_bot_needs_to_write_only_the_control_folder(paths: AgentPaths) -> None:
    """control 폴더만 쓸 수 있어도 요약, 버튼, 명령이 모두 되고 그 밖의 파일은 그대로다. 지울 수 없는 옛 자리의 `STOP`이 있으면
    다시 돎은 거절되고 멈춘 채다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    card = "c-" + "a" * 16
    _card(paths, card, "모멘텀", at=IN_WEEK)
    paths.old_stop_file.touch()

    def outside() -> set[tuple[str, int]]:
        return {(str(path), path.stat().st_mtime_ns) for path in paths.root.rglob("*")
                if paths.control_dir != path and paths.control_dir not in path.parents}

    _frozen(paths.root, paths.control_dir)
    try:
        before = outside()
        assert answer_command(paths, "agents", ("resume",), now=NOW).startswith("다시 돌리지 못했습니다")
        assert paths.stopped()
        os.chmod(paths.root, 0o700)
        paths.old_stop_file.unlink()
        os.chmod(paths.root, 0o500)
        before = {row for row in before if row[0] != str(paths.old_stop_file)}
        assert not paths.stopped()
        sent: list[dict] = []
        assert weekly_round(paths, now=NOW, deliver=sent.append)["id"] == "agents-weekly-2027-W01"
        assert answer_button(paths, BUTTON_STOP + ":2027-W01", now=NOW).startswith("모든 에이전트를 멈췄습니다")
        assert paths.stopped()
        answer_button(paths, BUTTON_RESUME + ":2027-W01", now=NOW)
        assert not paths.stopped()
        answer_button(paths, f"{BUTTON_REJECT_PREFIX}2027-W01:{card}", now=NOW)
        assert CardStore(paths).decision(card).choice == "reject"
        assert outside() == before
        assert {path.name for path in paths.control_dir.iterdir()} == {"decisions", "cards.lock", "weekly_sent.jsonl"}
    finally:
        _thaw(paths.root)


@pytest.mark.parametrize("case", ["old", "old_link", "new_link", "missing", "not_a_folder", "unreadable", "closed_root"])
def test_stop_is_heard_at_both_places_and_when_unknown(paths: AgentPaths, tmp_path: Path, case: str) -> None:
    """옛 자리의 `STOP`과 끊긴 링크도 멈춤이다. 쓰던 폴더에서 control이 사라졌거나 폴더가 아니거나 볼 수 없으면 멈춤이고,
    prepare_folders가 다시 만들어 풀지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    assert not paths.stopped() and not AgentPaths(tmp_path / "none").stopped()
    if case == "old":
        paths.old_stop_file.touch()
    elif case == "old_link":
        paths.old_stop_file.symlink_to(tmp_path / "gone")
    elif case == "new_link":
        paths.stop_file.symlink_to(tmp_path / "gone")
    elif case in ("unreadable", "closed_root"):
        if os.geteuid() == 0:
            pytest.skip("root ignores the folder modes")
        (paths.control_dir if case == "unreadable" else paths.root).chmod(0)
    else:
        paths.decisions_dir.rmdir()
        paths.control_dir.rmdir()
        if case == "not_a_folder":
            paths.control_dir.write_text("")
    try:
        assert paths.stopped()
        if case == "missing":
            prepare_folders(paths)
            assert paths.stopped() and not paths.control_dir.exists()
        if case in ("old_link", "new_link"):
            with pytest.raises(AgentRefused):
                resume(paths)
        if case in ("old", "missing"):
            resume(paths)
            assert not paths.stopped() and not paths.old_stop_file.exists()
    finally:
        paths.root.chmod(0o700)
        if case == "unreadable":
            paths.control_dir.chmod(0o700)


def test_other_writes_do_not_undo_a_missing_control_folder(paths: AgentPaths) -> None:
    """쓰던 폴더에서 control이 사라진 뒤 결정이나 보낸 기록이 그것을 다시 만들어도 멈춘 채다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    card = "c-" + "a" * 16
    _card(paths, card, "모멘텀", at=IN_WEEK)
    for write in (lambda: decide(paths, card, "hold", at=NOW, by="cli"),
                  lambda: weekly_round(paths, now=NOW, deliver=lambda message: None),
                  lambda: CardStore(paths).change(card, CardStatus.TAKEN, at=NOW, by="convert")):
        resume(paths)
        gone = paths.root / f"gone{len(list(paths.root.iterdir()))}"
        paths.control_dir.rename(gone)
        write()
        assert paths.stop_file.exists() and paths.stopped()
    stop(paths)


def test_spending_comes_from_the_run_records(paths: AgentPaths) -> None:
    """쓴 돈은 실행 기록의 원화의 합이다: 지난주와 이번 달을 가르고, 값을 모르는 호출은 수로만, 부르기 앞에 막힌 것은 세지
    않는다. 옛 실행에서 멈춘다. 기록이 깨졌으면 금액 대신 읽지 못했다고 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    rows = {("collect", 1): [("2026-11-01T12:00:00+09:00", "9999", "ok")],
            ("collect", 2): [("2026-12-31T23:59:00+09:00", "700", "ok"), ("2027-01-02T12:00:00+09:00", "50", "ok")],
            ("model", 1): [("2027-01-04T00:00:00+09:00", "100.4", "ok"), ("2027-01-10T23:59:00+09:00", "20", "llm:server"),
                           ("2027-01-11T00:00:00+09:00", "3", "ok"), ("2027-01-05T00:00:00+09:00", None, "llm:timeout"),
                           ("2027-01-05T00:00:00+09:00", None, "refused:budget")]}
    for (agent, number), calls in rows.items():
        folder = paths.runs_dir(agent) / f"{number:06d}"
        for at, cost, outcome in calls:
            append_line(folder / "calls.jsonl", {"at": at, "cost_krw": cost, "outcome": outcome})
        (folder / "run.json").write_text(json.dumps({"started_at": calls[0][0]}))
    monday = dt.datetime(2027, 1, 4, tzinfo=KST)
    assert recorded_spending(paths, monday, monday + dt.timedelta(days=7), NOW) == {
        "week_krw": "120", "month_krw": "173", "unknown": 1}
    # 지난주가 앞 달에 든 월요일: 지난주의 돈은 이번 달에 들지 않는다.
    first = dt.datetime(2027, 2, 1, 9, 0, tzinfo=KST)
    assert recorded_spending(paths, monday, monday + dt.timedelta(days=7), first) == {
        "week_krw": "120", "month_krw": "0", "unknown": 1}
    text = summary_message(weekly_summary(paths, now=NOW))["text"]
    assert "지난주에 쓴 돈 120원 (값을 모르는 호출 1번은 빠짐)" in text and "쓴 돈 173원" in text
    (paths.runs_dir("model") / "000001" / "calls.jsonl").write_text("{broken\n{}\n")
    text = summary_message(weekly_summary(paths, now=NOW))["text"]
    assert "읽지 못한 기록: " in text and "쓴 돈" in text and "120원" not in text and "173원" not in text


@pytest.mark.parametrize("make", [keep_control, stop])
def test_remaking_control_never_looks_running(paths: AgentPaths, make) -> None:
    """사라진 control을 다시 만드는 동안 다른 스레드가 보아도 늘 멈춤이다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    stop(paths)
    seen: list[bool] = []
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            seen.append(paths.stopped())

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        for number in range(300):
            paths.control_dir.rename(paths.root / f"gone{number}")
            make(paths)
            assert paths.stop_file.exists()
    finally:
        done.set()
        watcher.join()
    assert len(seen) > 100 and all(seen)
    assert not list(paths.root.glob(".tmp-*"))


@pytest.mark.parametrize("make", [keep_control, stop])
@pytest.mark.parametrize("step", ["touch", "rename", "fsync"])
def test_a_failed_remake_leaves_it_stopped(paths: AgentPaths, monkeypatch, make, step: str) -> None:
    """`STOP`을 쓰거나 이름을 바꾸다 실패하면(자리 부족) 예외이고, control은 없는 채로 멈춤이며 임시 폴더가 남지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    shutil.rmtree(paths.control_dir)
    assert paths.stopped()

    def full(*_args: object, **_kwargs: object) -> None:
        assert paths.stopped()
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(Path if step == "touch" else os, step, full)
        with pytest.raises(OSError):
            make(paths)
    assert paths.stopped() and not paths.control_dir.exists() and not list(paths.root.glob(".tmp-*"))
    make(paths)
    assert paths.stop_file.exists()


def test_another_control_made_meanwhile_is_kept(paths: AgentPaths, monkeypatch) -> None:
    """만드는 사이에 다른 프로세스가 비지 않은 control을 만들었으면 그것을 두고, `stop`은 거기에 `STOP`을 더한다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    shutil.rmtree(paths.control_dir)
    real = os.rename

    def race(source: Any, target: Any) -> None:
        paths.control_dir.mkdir()
        (paths.control_dir / "cards.lock").touch()
        real(source, target)

    monkeypatch.setattr(os, "rename", race)
    stop(paths)
    assert (paths.control_dir / "cards.lock").exists() and paths.stop_file.exists()
    assert not list(paths.root.glob(".tmp-*"))


def test_first_refusal_in_a_new_folder_is_not_a_stop(tmp_path: Path) -> None:
    """새 폴더의 첫 회차가 거절로 끝나도 멈춤이 아니고 까닭이 남는다. 쓰던 폴더에서 control이 사라졌으면 멈춘 채다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    new = AgentPaths(tmp_path / "new")
    note_refusal(new, "model", NOW, AgentRefused("x"))
    assert (new.runs_dir("model") / "skipped.jsonl").exists() and not new.stopped()
    prepare_folders(new)
    assert not new.stopped()
    shutil.rmtree(new.control_dir)
    note_refusal(new, "model", NOW, AgentRefused("x"))
    assert new.stopped() and new.stop_file.exists()


@pytest.mark.parametrize("place", ["control/STOP", "STOP", "control"])
def test_resume_tells_what_to_remove_by_hand(paths: AgentPaths, place: str) -> None:
    """`STOP`이 폴더거나 control이 파일이면 `resume`은 아무것도 바꾸지 않고 무엇을 치울지 말하며 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    if place == "control":
        shutil.rmtree(paths.control_dir)
        paths.control_dir.touch()
    else:
        (paths.root / place).mkdir()
    if place != "STOP":
        paths.old_stop_file.touch()
    before = sorted(str(path) for path in paths.root.rglob("*"))
    with pytest.raises(AgentRefused, match=f"{place} is .*by hand"):
        resume(paths)
    assert paths.stopped() and sorted(str(path) for path in paths.root.rglob("*")) == before


@pytest.mark.parametrize("reader", [False, True])
def test_append_line_does_not_wait_on_a_fifo(tmp_path: Path, reader: bool) -> None:
    """FIFO에 덧붙이면 읽는 쪽이 있든 없든 기다리지 않고 AgentFileError다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    fifo = tmp_path / "calls.jsonl"
    os.mkfifo(fifo)
    descriptor = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK) if reader else None
    try:
        with pytest.raises(AgentFileError):
            append_line(fifo, {"a": 1})
    finally:
        if descriptor is not None:
            os.close(descriptor)


def test_card_journal_refuses_linked_folders(paths: AgentPaths, tmp_path: Path) -> None:
    """결정의 폴더가 심볼릭 링크면 일지도 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    card = "c-" + "a" * 16
    _card(paths, card, "모멘텀", at=IN_WEEK)
    assert card_journal(paths, card) is not None
    paths.decisions_dir.rmdir()
    paths.decisions_dir.symlink_to(tmp_path)
    with pytest.raises(AgentRefused):
        card_journal(paths, card)


def test_the_bot_paths_make_no_change_call_outside_control(paths: AgentPaths, monkeypatch) -> None:
    """읽기 전용으로 붙인 곳처럼 control 밖을 바꾸는 부름이 없는 파일에도 `EROFS`를 내도, 요약·멈춤·다시 돎·거절이 된다.
    옛 자리의 `STOP`이 정말 있으면 다시 돎은 거절된다.

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    card = "c-" + "a" * 16
    _card(paths, card, "모멘텀", at=IN_WEEK)

    def guard(name: str) -> None:
        real = getattr(os, name)

        def call(target: Any, *args: Any, **kwargs: Any) -> Any:
            place = Path(target)
            if paths.root in (place, *place.parents) and paths.control_dir not in place.parents:
                if name == "mkdir" and place.exists():
                    raise FileExistsError(17, "File exists", str(place))  # 있는 폴더는 읽기 전용에서도 EEXIST다.
                raise OSError(30, "Read-only file system", str(place))
            return real(target, *args, **kwargs)

        monkeypatch.setattr(os, name, call)

    for name in ("unlink", "remove", "rmdir", "mkdir", "rename", "replace", "link", "symlink", "chmod", "utime"):
        guard(name)
    assert weekly_round(paths, now=NOW, deliver=lambda message: None)["id"] == "agents-weekly-2027-W01"
    for _ in range(2):
        answer_command(paths, "agents", ("stop",), now=NOW)
        assert paths.stopped()
        assert answer_command(paths, "agents", ("resume",), now=NOW) == "에이전트를 다시 돌립니다."
        assert not paths.stopped()
    answer_command(paths, "card", ("reject", card), now=NOW)
    assert CardStore(paths).decision(card).choice == "reject"
    paths.old_stop_file.touch()
    assert answer_command(paths, "agents", ("resume",), now=NOW).startswith("다시 돌리지 못했습니다")
    assert paths.stopped()


def test_control_vanishing_during_the_look_is_a_stop(paths: AgentPaths, monkeypatch) -> None:
    """control을 본 뒤 `STOP`을 보기 전에 `STOP`과 함께 사라지거나 다른 폴더로 바뀌어도 멈춤으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    real = os.lstat
    for remake in (False, True):
        resume(paths)
        stop(paths)
        moved: list[bool] = []

        def look(path: Any, *args: Any, **kwargs: Any) -> Any:
            if Path(path) == paths.stop_file and not moved:
                moved.append(True)
                paths.control_dir.rename(paths.root / f"gone-{remake}")
                try:
                    return real(path, *args, **kwargs)
                finally:
                    if remake:
                        paths.control_dir.mkdir()
            return real(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "lstat", look)
            assert paths.stopped() and moved


def test_a_remade_control_with_the_same_inode_is_looked_at_again(paths: AgentPaths, monkeypatch) -> None:
    """한 번의 부름 안에 control을 지우고 `STOP`과 함께 다시 만들었는데 폴더의 번호(inode)가 같아도 멈춤으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    real = os.lstat
    first = real(paths.control_dir)
    remade: list[bool] = []

    def look(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path) == paths.control_dir:
            return first  # 새 폴더가 지운 폴더의 번호를 다시 쓴 것과 같다.
        if Path(path) == paths.old_stop_file and not remade:  # 새 자리의 STOP이 없다고 본 바로 뒤
            remade.append(True)
            shutil.rmtree(paths.control_dir)
            make_stopped_control(paths)
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", look)
        assert paths.stopped() and remade
    resume(paths)
    assert not paths.stopped()


def test_stale_temporary_controls_are_removed_and_fresh_ones_kept(paths: AgentPaths, tmp_path: Path) -> None:
    """만들다 죽어 남은 옛 임시 폴더는 다음에 만들 때 치운다. 새것(다른 프로세스가 만드는 중), 링크와 그 너머, 다른 이름은 둔다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    old, fresh, other = (paths.root / name for name in (".tmp-control-old", ".tmp-control-new", ".tmp-other"))
    outside = tmp_path / "outside"
    for folder in (old, fresh, other, outside):
        folder.mkdir()
        (folder / "STOP").touch()
    now = time.time()
    for folder, age in ((old, 60), (fresh, -60), (other, 60), (outside, 60)):
        os.utime(folder, (now, now - STALE_CONTROL_SECONDS - age))
    link = paths.root / ".tmp-control-link"
    link.symlink_to(outside)
    os.utime(link, (now, now - 2 * STALE_CONTROL_SECONDS), follow_symlinks=False)
    shutil.rmtree(paths.control_dir)
    keep_control(paths)
    assert paths.stopped() and paths.stop_file.exists()
    assert not old.exists() and link.is_symlink()
    assert all((folder / "STOP").exists() for folder in (fresh, other, outside))
