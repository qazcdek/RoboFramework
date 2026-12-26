"""주 1회 텔레그램 요약의 엔진 쪽 시험: 가짜 카드와 가짜 기록만 쓰고 텔레그램을 부르지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
"""

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents import AgentPaths, prepare_folders
from roboframework.agents.cards import CardStatus, CardStore, new_card_record
from roboframework.agents.files import append_line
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
    record = (paths.root / WEEKLY_SENT_FILE).read_text()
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

    (paths.root / WEEKLY_SENT_FILE).write_text("{broken\n")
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
    record = paths.root / WEEKLY_SENT_FILE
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
