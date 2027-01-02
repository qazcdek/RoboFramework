"""실전의 정지를 컨테이너 밖에서도 바로 보는지. 한도 파일이 가리키는 `halt/HALT`는 호스트에서 늘 비어 있다.

@doc: knowledge/semantic/design/EngineRisk.md#9-테스트
@doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
"""

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.broker import AccountMode
from roboframework.risk import RiskGate
from roboframework.risk.cli import main
from roboframework.risk.live_halt import look_at_live_halt

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
LIMITS = """account = "live"
halt_file = "halt/HALT"
max_daily_loss = "0.03"
max_total_loss = "0.15"
max_order_value = "1"
max_daily_order_value = "1"
max_position_weight = "0.2"
max_daily_order_count = 1
max_price_deviation = "0.05"
max_account_value = "1"
"""


@pytest.fixture
def host(tmp_path: Path) -> SimpleNamespace:
    """호스트의 자리: 한도 폴더의 빈 `halt`와, 봇이 정지 파일을 쓰는 따로 된 폴더.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    (tmp_path / "risk" / "halt").mkdir(parents=True)
    (tmp_path / "halts").mkdir()
    file = tmp_path / "risk" / "risk.toml"
    file.write_text(LIMITS, encoding="utf-8")
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(file), "ROBOFRAMEWORK_LIVE_HALT_DIR": str(tmp_path / "halts")}
    return SimpleNamespace(
        env=env, file=file, halt=tmp_path / "halts" / "HALT", inside=tmp_path / "risk" / "halt" / "HALT",
        gate=lambda: RiskGate.from_env(env, AccountMode.LIVE),
    )  # fmt: skip


def _unset(host) -> None:
    host.env.pop("ROBOFRAMEWORK_LIVE_HALT_DIR")


def _loop(host) -> None:
    folder = host.halt.parent
    folder.rmdir()
    folder.symlink_to(folder)


SEEN = {
    "nothing": (lambda host: None, False),
    "the bot halted": (lambda host: host.halt.touch(), True),
    "only the file of the settings": (lambda host: host.inside.touch(), True),
    "a cut link": (lambda host: host.halt.symlink_to("gone"), True),
    "not set": (_unset, None),
    "empty": (lambda host: host.env.update(ROBOFRAMEWORK_LIVE_HALT_DIR=" "), None),
    "relative": (lambda host: host.env.update(ROBOFRAMEWORK_LIVE_HALT_DIR="halts"), None),
    "no folder": (lambda host: host.halt.parent.rmdir(), None),
    "a loop": (_loop, None),
    "not set but seen": (lambda host: (_unset(host), host.inside.touch()), True),
    "broken limits": (lambda host: host.file.write_text("x", encoding="utf-8"), None),
    "broken limits but halted": (lambda host: (host.file.write_text("x", encoding="utf-8"), host.halt.touch()), True),
}


@pytest.mark.parametrize("name", list(SEEN))
def test_what_the_gate_says(host, name: str, monkeypatch) -> None:
    """켜짐을 하나라도 보면 켜짐, 두 자리 모두 없는 것을 본 때만 꺼짐, 나머지는 까닭이 있는 모름이다. 모름은 주문을 막는다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    change, state = SEEN[name]
    monkeypatch.chdir(host.halt.parent.parent)  # 상대 경로가 마침 있는 폴더여도 모름이다
    change(host)
    gate = host.gate()
    assert gate.halt_state() is state and gate.is_halted() is (state is not False)
    assert (gate.live_halt().problem is None) is (state is not None)


def test_a_folder_that_cannot_be_seen_is_unknown(host) -> None:
    """볼 권한이 없으면 모름이다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    if os.geteuid() == 0:
        pytest.skip("root sees everything")
    host.halt.parent.chmod(0)
    try:
        assert host.gate().halt_state() is None
    finally:
        host.halt.parent.chmod(0o700)


def test_orders_are_rejected_by_the_halt_of_the_bot(host, monkeypatch) -> None:
    """판정도 같은 자리를 본다. 모름이면 막는다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    from roboframework.risk import gate as module
    from roboframework.risk.review import AccountState
    from roboframework.market import Currency

    asked: list[bool] = []
    monkeypatch.setattr(module, "review_orders", lambda *_, halted: asked.append(halted) or ())
    state = AccountState(currency=Currency.KRW, equity=Decimal(1), cash=Decimal(1), day_start_equity=Decimal(1), baseline_equity=Decimal(1))
    host.gate().review(state, [])
    host.halt.touch()
    host.gate().review(state, [])
    host.halt.unlink()
    _unset(host)
    host.gate().review(state, [])
    assert asked == [False, True, True]


def test_paper_looks_only_at_its_own_file(tmp_path: Path) -> None:
    """모의는 실전의 폴더가 환경에 있어도 자기 한도 파일의 정지만 본다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    (tmp_path / "risk.toml").write_text("", encoding="utf-8")
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "HALT").touch()
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(tmp_path / "risk.toml"), "ROBOFRAMEWORK_LIVE_HALT_DIR": str(tmp_path / "live")}
    gate = RiskGate.from_env(env)
    assert gate.halt_state() is False and gate.is_halted() is False
    assert main(["halt"], environ=env, now=NOW) == 0 and (tmp_path / "HALT").exists() and gate.is_halted()
    assert main(["resume"], environ=env) == 0 and (tmp_path / "live" / "HALT").exists()


def test_the_command_on_the_host(host, capsys) -> None:
    """실전의 한도 파일을 주면 봇의 정지를 보고, 같은 자리에 켜고 끈다. 한도 파일이 가리키는 빈 자리에는 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    assert main(["status"], environ=host.env) == 0 and "halted: no" in capsys.readouterr().out
    host.halt.write_text("telegram: x", encoding="utf-8")
    assert main(["status"], environ=host.env) == 0
    out = capsys.readouterr().out
    assert "halted: yes" in out and "halt note: telegram: x" in out and str(host.halt) in out and "account: live" in out
    assert main(["resume"], environ=host.env) == 0 and not host.halt.exists()
    assert main(["halt", "--reason", "y"], environ=host.env, now=NOW) == 0
    assert json.loads(host.halt.read_text(encoding="utf-8"))["reason"] == "y" and not host.inside.exists()
    host.inside.touch()  # 앞서 잘못 만든 것도 함께 푼다
    host.halt.touch()
    capsys.readouterr()
    assert main(["resume"], environ=host.env) == 0 and not host.inside.exists() and not host.halt.exists()
    out = capsys.readouterr().out
    assert f"resumed: {host.inside}" in out and f"resumed: {host.halt}" in out


@pytest.mark.parametrize("name", ["not set", "relative", "no folder"])
def test_the_command_does_not_guess_the_place(host, name: str, capsys) -> None:
    """어디인지 모르면 켜졌다고도 꺼졌다고도 하지 않고 2다. `halt`는 한도 파일의 자리에라도 쓰고 말하며, `resume`은 지우지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    SEEN[name][0](host)
    assert main(["status"], environ=host.env) == 2
    seen = capsys.readouterr()
    assert "halted: unknown" in seen.out and "볼 수 없다" in seen.err
    assert main(["halt"], environ=host.env, now=NOW) == 2
    seen = capsys.readouterr()
    assert "not confirmed" in seen.err and f"halted: {host.inside}" in seen.out and host.inside.exists()
    assert main(["resume"], environ=host.env) == 2
    seen = capsys.readouterr()
    assert "풀지 못했다" in seen.err and seen.out == "" and host.inside.exists() and not host.halt.exists()


def test_paper_settings_under_the_live_name_are_told(host, capsys) -> None:
    """이름은 실전인데 모의의 한도 파일을 주면 실전의 정지가 아니라고 말한다. 이름이 없으면 조용하다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    host.file.write_text("", encoding="utf-8")
    host.halt.touch()
    assert main(["status"], environ=host.env) == 0 and capsys.readouterr().err == ""
    assert main(["status"], environ={**host.env, "ROBOFRAMEWORK_ACCOUNT": "live"}) == 0
    assert "실전의 긴급 정지가 아니다" in capsys.readouterr().err


WRONG = {
    "absolute": lambda paper: str(paper / "HALT"),
    "up": lambda paper: "../paper/HALT",
    "up through the right folder": lambda paper: "halt/../../paper/HALT",
    "beside the settings": lambda paper: "HALT",
    "not written": lambda paper: None,
    "a link": lambda paper: "halt/HALT",
}


@pytest.mark.parametrize("name", list(WRONG))
def test_resume_never_lifts_the_halt_of_another_account(host, name: str, tmp_path, capsys) -> None:
    """`halt_file`이 실전의 자리가 아니면 실전의 정지까지 아무것도 지우지 않고 까닭과 2다. `halt`는 실전의 자리에 쓴다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    paper = tmp_path / "paper"
    paper.mkdir()
    if name in ("beside the settings", "not written"):
        # 한도 옆에 HALT 파일을 두는 경우에는 halt 폴더를 쓰지 않는다.
        host.inside.parent.rmdir()
        paper = host.file.parent
    if name == "a link":
        host.inside.parent.rmdir()
        host.inside.parent.symlink_to(paper)
    text = WRONG[name](paper)
    line = "" if text is None else f'halt_file = "{text}"\n'
    host.file.write_text(LIMITS.replace('halt_file = "halt/HALT"\n', line), encoding="utf-8")
    assert main(["halt"], environ=host.env, now=NOW) == 0 and f"halted: {host.halt}" in capsys.readouterr().out
    assert not (paper / "HALT").exists()
    (paper / "HALT").write_text("paper", encoding="utf-8")
    assert main(["resume"], environ=host.env) == 2
    seen = capsys.readouterr()
    assert (paper / "HALT").read_text(encoding="utf-8") == "paper" and host.halt.exists()
    assert seen.out == "" and "풀지 못했다" in seen.err and ("링크" if name == "a link" else "실전의 자리가 아니다") in seen.err


def test_resume_accepts_the_halt_folder_itself(host) -> None:
    """`halt_file`에 정지 폴더의 `HALT`를 절대 경로로 적었거나, 옆의 `halt`가 그 폴더로 가는 링크면 푼다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    host.halt.touch()
    good = host.file.read_text(encoding="utf-8")
    host.file.write_text(good.replace("halt/HALT", str(host.halt)), encoding="utf-8")
    assert main(["resume"], environ=host.env) == 0 and not host.halt.exists()
    host.file.write_text(good, encoding="utf-8")
    host.inside.parent.rmdir()
    host.inside.parent.symlink_to(host.halt.parent)
    host.halt.touch()
    assert main(["resume"], environ=host.env) == 0 and not host.halt.exists()


@pytest.mark.parametrize("written", ["halt/HALT", "absolute", "the halt folder"])
@pytest.mark.parametrize("given", ["risk.toml", "./risk/risk.toml", "risk/risk.toml", "../risk/risk.toml"])
@pytest.mark.parametrize("by", ["argument", "environment"])
def test_the_settings_may_be_given_as_a_relative_path(host, written: str, given: str, by: str, monkeypatch, capsys) -> None:
    """한도 파일을 상대 경로로 주어도 켠 것을 그대로 푼다. 다른 자리의 `halt_file`은 그때도 거절한다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    if given.startswith("..") and written == "absolute":
        pytest.skip("`..`은 풀지 않으므로 까닭을 말하고 거절한다")
    folder = host.file.parent
    monkeypatch.chdir(folder.parent if given.removeprefix("./").startswith("risk/") else folder)
    text = {"halt/HALT": "halt/HALT", "absolute": str(host.inside), "the halt folder": str(host.halt)}[written]
    host.file.write_text(LIMITS.replace("halt/HALT", text), encoding="utf-8")
    words = ["--settings", given] if by == "argument" else []
    env = host.env if by == "argument" else {**host.env, "ROBOFRAMEWORK_RISK_SETTINGS": given}
    assert main([*words, "halt"], environ=env, now=NOW) == 0 and host.halt.exists()
    host.inside.touch()
    assert main([*words, "resume"], environ=env) == 0 and not host.halt.exists()
    assert host.inside.exists() is (written == "the halt folder")
    host.halt.touch()
    host.file.write_text(LIMITS.replace("halt/HALT", "HALT"), encoding="utf-8")
    capsys.readouterr()
    assert main([*words, "resume"], environ=env) == 2 and host.halt.exists()
    assert "실전의 자리가 아니다" in capsys.readouterr().err


@pytest.mark.parametrize("left", ["halt", "inside"])
def test_resume_looks_again(host, left: str, monkeypatch, capsys) -> None:
    """지운 바로 뒤에 봇이 다시 멈췄거나 파일이 남았으면 풀렸다고 끝내지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    from roboframework.risk import cli

    def resume(path: Path) -> bool:
        path.unlink(missing_ok=True)
        if path == host.halt:
            getattr(host, left).touch()
        return True

    monkeypatch.setattr(cli, "resume", resume)
    host.halt.touch()
    assert main(["resume"], environ=host.env) == 2 and "다시 보니" in capsys.readouterr().err


def test_a_halt_that_cannot_be_written_is_not_confirmed(host, monkeypatch, capsys) -> None:
    """실전의 자리에 쓰지 못하면 다른 자리에 썼어도 2이고, 쓴 자리를 말한다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    from roboframework.risk import cli

    real = cli.halt

    def halt(path: Path, **given: object) -> bool:
        if path == host.halt:
            raise PermissionError("no")
        return real(path, **given)

    monkeypatch.setattr(cli, "halt", halt)
    assert main(["halt"], environ=host.env, now=NOW) == 2
    seen = capsys.readouterr()
    assert seen.out == f"halted: {host.inside}\n" and "not confirmed" in seen.err


def test_the_reason_for_telegram_has_no_path(host) -> None:
    """까닭에는 경로가 없고, 터미널의 글에만 있다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    host.halt.parent.rmdir()
    found = host.gate().live_halt()
    assert "/" not in found.problem and str(host.halt.parent) in found.detail


def test_nothing_known_is_unknown() -> None:
    """폴더도 한도 파일도 모르면 모름이다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    assert look_at_live_halt(None, None).state is None
