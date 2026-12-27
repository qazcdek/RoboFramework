"""실전 연습의 상자(`deploy/practice/`)의 막, 시계, 줄의 계획. Docker를 부르지 않고 모든 자리와 값은 지어낸다.

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.trading import practice
from roboframework.trading.rehearsal_rows import Round, rows_of

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "deploy" / "practice"))
import box as practice_box  # noqa: E402
import rows as practice_rows  # noqa: E402

AT = datetime(2027, 3, 1, 20, 0, tzinfo=practice_box.SEOUL)
NOON = datetime(2026, 12, 27, 12, 0, tzinfo=practice_box.SEOUL)


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> practice_box.Box:
    """지어낸 뿌리와, 해시를 맞춘 지어낸 시계 라이브러리.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    import hashlib

    root = tmp_path / "root"
    practice.make_box(root, {}, at=AT)
    (root / practice_box.CLOCK_LIBRARY).write_bytes(b"made up")
    monkeypatch.setattr(practice_box, "CLOCK_SHA256", hashlib.sha256(b"made up").hexdigest())
    return practice_box.Box(root)


def _service(name: str, root: Path) -> dict[str, Any]:
    aliases = {"aliases": [practice_box.NAMES[name]]} if name in practice_box.NAMES else None
    volumes = [{"type": "bind", "source": str(root / "box"), "target": "/practice"}]
    return {"environment": dict(practice_box.PRACTICE_ENV), "networks": {"default": aliases}, "volumes": volumes}


def _config(root: Path) -> dict[str, Any]:
    services = {name: _service(name, root) for name in (*practice_box.SERVICES, "probe")}
    return {"networks": {"default": {"internal": True}}, "services": services}


def _outside(config: dict[str, Any], root: Path) -> None:
    config["services"]["trading"]["volumes"][0]["source"] = "/somewhere"


def _linked(config: dict[str, Any], root: Path) -> None:
    (root / "out").symlink_to("/usr")
    config["services"]["trading"]["volumes"][0]["source"] = str(root / "out")


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda config, root: None, ""),
        (_outside, "뿌리 밖의 것"),
        (_linked, "뿌리 밖의 것"),
        (lambda config, root: config["services"]["trading"]["volumes"][0].update(source=str(root)), "뿌리 밖의 것"),
        (lambda config, root: config["services"]["trading"]["volumes"][0].update(type="volume"), "뿌리 밖의 것"),
        (lambda config, root: config["networks"]["default"].update(internal=False), "나가는 길"),
        (lambda config, root: config["networks"].update(other={"internal": True}), "나가는 길"),
        (lambda config, root: config["networks"]["default"].update(external=True), "나가는 길"),
        (lambda config, root: config["services"]["targets"].update(networks={"other": None}), "다른 네트워크"),
        (lambda config, root: config["services"]["trading"].update(ports=["80:80"]), "쓰지 않는 것"),
        (lambda config, root: config["services"]["trading"].update(network_mode="host"), "쓰지 않는 것"),
        (lambda config, root: config["services"]["trading"].update(extra_hosts=["api.telegram.org:1.2.3.4"]), "쓰지 않는 것"),
        (lambda config, root: config["services"]["targets"].update(deploy={"resources": {"reservations": {"devices": [1]}}}), "GPU"),
        (lambda config, root: config["services"]["trading"]["environment"].update(SSL_CERT_FILE="/etc/ssl/all.pem"), "SSL_CERT_FILE"),
        (lambda config, root: config["services"]["targets"]["environment"].pop("LD_PRELOAD"), "LD_PRELOAD"),
        (lambda config, root: config["services"]["fake-kis"].update(networks={"default": None}), "네트워크 이름"),
        (lambda config, root: config["services"]["trading"].update(networks={"default": {"aliases": ["a"]}}), "네트워크 이름"),
        (lambda config, root: config["services"].update(more=_service("more", root)), "서비스가"),
        (lambda config, root: config["services"].pop("fake-kis"), "서비스가"),
    ],
)  # fmt: skip
def test_a_config_that_can_meet_the_real_side_is_refused(tmp_path: Path, change: Callable[..., object], words: str) -> None:
    """풀어 쓴 구성의 붙임, 네트워크, 이름, 환경이 하나라도 다르면 까닭을 말한다. 맞으면 비었다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    config = _config(tmp_path)
    change(config, tmp_path)
    found = practice_box.config_problems(config, tmp_path)
    assert (found == []) if not words else any(words in problem for problem in found), found


def test_a_made_container_is_looked_at_again(tmp_path: Path) -> None:
    """만들어진 컨테이너의 붙임, 네트워크, 장치, 이미지, 환경을 구성과 따로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """

    def look(**changed: Any) -> list[str]:
        found = {
            "Name": "/a", "Image": "sha256:1",
            "Mounts": [{"Type": "bind", "Source": str(tmp_path / "box"), "Destination": "/practice"}],
            "HostConfig": {"NetworkMode": "n"}, "NetworkSettings": {"Networks": {"n": {}}},
            "Config": {"Env": [f"{name}={value}" for name, value in practice_box.PRACTICE_ENV.items()]},
        } | changed  # fmt: skip
        return practice_box.container_problems(found, tmp_path, ["sha256:1"], "n")

    assert look() == []
    for changed, words in (
        ({"Mounts": [{"Type": "bind", "Source": "/etc", "Destination": "/x"}]}, "뿌리 밖"),
        ({"Mounts": [{"Type": "volume", "Source": str(tmp_path / "box"), "Destination": "/x"}]}, "뿌리 밖"),
        ({"HostConfig": {"NetworkMode": "host"}}, "네트워크"),
        ({"NetworkSettings": {"Networks": {"n": {}, "bridge": {}}}}, "네트워크"),
        ({"HostConfig": {"NetworkMode": "n", "DeviceRequests": [{"Driver": "nvidia"}]}}, "DeviceRequests"),
        ({"HostConfig": {"NetworkMode": "n", "ExtraHosts": ["a:1.2.3.4"]}}, "ExtraHosts"),
        ({"Image": "sha256:2"}, "이미지"),
        ({"Config": {"Env": []}}, "SSL_CERT_FILE"),
    ):
        assert any(words in problem for problem in look(**changed)), changed


@pytest.mark.parametrize("case", ["morning", "secret in the shell", "place in the shell", "foreign key", "another value", "extra name",
                                  "bound", "mounts unknown", "real side", "not a box"])  # fmt: skip
def test_one_broken_barrier_stops_before_docker(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    """시각, 셸의 값, 열쇠, 붙인 자리, 진짜 쪽의 구성이 하나라도 아니면 Docker를 한 번도 부르지 않고 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    monkeypatch.setattr(practice_box.subprocess, "run", lambda *args, **more: pytest.fail("docker was called"))
    monkeypatch.setattr(practice_box, "_read_mounts", lambda: [(Path("/"), "8:1", Path("/"))])
    environ: dict[str, str] = {}
    box.check(environ, now=NOON)
    now, store = NOON, box.root / practice.STORE_FILE
    secrets = practice_box.SecretStore(practice_box.SecretPaths(key_file=box.root / practice.KEY_FILE, store_file=store))
    match case:
        case "morning":
            now = NOON.replace(hour=7, minute=30)
        case "secret in the shell":
            environ = {"KIS_LIVE_ORDER_APP_KEY": "made-up"}
        case "place in the shell":
            environ = {"ROBOFRAMEWORK_TRADING_DIR": "/somewhere"}
        case "foreign key":
            practice.make_box(tmp_path / "stranger", {}, at=AT)
            store.write_bytes((tmp_path / "stranger" / practice.STORE_FILE).read_bytes())
        case "another value":
            secrets.set("KIS_LIVE_ORDER_APP_KEY", "made-up")
        case "extra name":
            secrets.set("TELEGRAM_BOT_TOKEN", "made-up")
        case "bound":
            monkeypatch.setattr(practice_box, "_read_mounts", lambda: [(box.root / "data", "8:1", Path("/elsewhere"))])
        case "mounts unknown":
            monkeypatch.setattr(practice_box, "_read_mounts", lambda: None)
        case "real side":
            monkeypatch.setattr(practice_box, "REAL_SIDE_WORDS", ("ROBOFRAMEWORK_LIVE_HALT_DIR",))
        case "not a box":
            (box.root / practice.MARK_FILE).unlink()
    with pytest.raises(practice_box.BoxRefused):
        box.start("one", "image", "image", at=AT, environ=environ, now=lambda: now)
    assert not (box.root / "box").exists()


@pytest.mark.parametrize(("clock", "is_quiet"), [("06:59", False), ("07:00", True), ("09:09", True), ("09:10", False)])
def test_the_morning_of_the_paper_account_is_left_alone(clock: str, is_quiet: bool) -> None:
    """진짜 시각의 07:00부터 09:10 앞까지는 연습하지 않는다. 시간대가 달라도 한국 시각으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    at = datetime.fromisoformat(f"2026-12-28T{clock}:00+09:00").astimezone(UTC)
    assert (practice_box.quiet_problem(at) is not None) == is_quiet


def test_docker_gets_no_value_of_the_shell(box: practice_box.Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """셸의 구성 이름과 다른 Docker의 자리는 넘기지 않고, 이름은 늘 -p로 준다. 이름은 뿌리마다 다르고 모의와 실전의 이름이 아니다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    calls = []
    monkeypatch.setattr(practice_box.subprocess, "run", lambda command, **more: calls.append((command, more["env"]))
                        or subprocess.CompletedProcess(command, 0, "", ""))  # fmt: skip
    for name in ("COMPOSE_PROJECT_NAME", "DOCKER_HOST", "COMPOSE_FILE", "KIS_LIVE_ORDER_APP_KEY", "ROBOFRAMEWORK_TRADING_DIR"):
        monkeypatch.setenv(name, "roboframework-trading")
    box.compose("up")
    box.stop()
    assert calls[0][0][:4] == ["docker", "compose", "-p", box.name]
    assert all(set(env) == {"PATH", "HOME", "COMPOSE_DISABLE_ENV_FILE"} for _, env in calls)
    assert re.fullmatch(r"roboframework-practice-[0-9a-f]{10}", box.name)
    assert practice_box.Box(box.root / "other").name != box.name
    with pytest.raises(practice_box.BoxRefused):
        practice_box.Box(Path("/tmp/a:b"))


def test_a_new_round_forgets_the_tokens_and_a_resumed_one_keeps_them(box: practice_box.Box) -> None:
    """새 바퀴는 엔진의 토큰 파일과 봇의 상태 파일을 지운다. 이어서 띄우면 남기고 고장의 계획도 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    images = practice_box.Images(collection="sha256:1", gpu="sha256:2")
    box.inner.mkdir()
    fault = {"name": "a", "when": {"call": "balance"}, "do": "http_error"}
    assert box.prepare("one", images, at=AT, faults={"kis": [fault]}) is True
    files = (box.account.token_file, box.inner / "bot" / "telegram" / "bot_state.json")
    config = json.loads((box.inner / "kis" / "config.json").read_text())
    assert config["faults"] == [fault] and config["app_key"].startswith("PRACTICE")
    for path in files:
        path.write_text("made up")
    (box.root / "runs" / "one" / "kis-state.json").write_text("{}")
    assert box.prepare("one", images, at=AT + timedelta(days=1), faults={}) is False
    assert all(path.exists() for path in files)
    assert json.loads((box.inner / "kis" / "config.json").read_text())["faults"] == [fault]
    assert box.prepare("two", images, at=AT, faults={}) is True  # 새 바퀴의 시계는 뒤로 갈 수 있다
    assert not any(path.exists() for path in files)
    # 실전의 환경 변수 파일에는 연습만의 말이 없다(막 7).
    text = (box.inner / "live.env").read_text()
    assert not [word for word in ("LD_PRELOAD", "SSL_CERT_", "FAKETIME", "ROBOFRAMEWORK_PRACTICE_") if word in text]
    # 서버의 개인 키는 매매 컨테이너가 보는 폴더에 없다.
    assert not [path for path in (box.inner / "shared").rglob("*") if path.is_file() and b"PRIVATE KEY" in path.read_bytes()]


def test_a_wrong_clock_library_is_not_used(box: practice_box.Box) -> None:
    """재어 본 라이브러리가 아니면 준비하지 않고 어디서 받는지 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    (box.root / practice_box.CLOCK_LIBRARY).write_bytes(b"other")
    with pytest.raises(practice_box.BoxRefused, match="libfaketime"):
        box.prepare("one", practice_box.Images(collection="a", gpu="b"), at=AT, faults={})


def test_the_clock_waits_for_a_round_and_never_goes_back(box: practice_box.Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """두 서비스를 멈춘 채 보고, 회차나 fills가 돌면 풀어 주고 기다린다. 뒤로는 옮기지 않으며 어떤 때에도 멈춘 채 두지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    class NoonClock(datetime):
        @classmethod
        def now(cls, tz=None) -> datetime:
            return NOON.replace(tzinfo=None) if tz is None else NOON.astimezone(tz)

    monkeypatch.setattr(practice_box, "datetime", NoonClock)
    box.shift_file.parent.mkdir(parents=True)
    box.set_clock(AT, is_first=True)
    calls, running = [], ["7 python -m roboframework.trading fills", "", "8 python -m roboframework.experiments targets", "", "", ""]

    def docker(command: str, *args: str) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, running.pop(0) if command == "top" else "", "")

    monkeypatch.setattr(box, "docker", docker)
    monkeypatch.setattr(box, "container", lambda name: name)
    monkeypatch.setattr(practice_box.time, "sleep", lambda seconds: None)
    before = box.shift_file.read_text()
    box.advance(AT + timedelta(minutes=5))
    assert int(box.shift_file.read_text()) >= int(before) + 299 and re.fullmatch(r"\+\d+", box.shift_file.read_text())
    assert calls == ["pause", "top", "top", "unpause"] * 3
    running += ["", ""]
    with pytest.raises(practice_box.BoxRefused, match="앞으로만"):
        box.advance(AT)
    assert calls[-1] == "unpause"
    running += ["7 python -m roboframework.trading run", ""]
    with pytest.raises(practice_box.BoxRefused, match="끝나지 않아"):
        box.advance(AT + timedelta(days=1), seconds=0)
    assert calls[-1] == "unpause"


def test_the_box_sees_the_same_places_as_the_real_bot() -> None:
    """연습의 봇은 진짜 봇(모의의 구성과 두 덧붙임)과 같은 자리를 보고, 이미지는 밖에 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    text = (ROOT / "deploy" / "practice" / "compose.yaml").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert text.count("image: ") == text.count("pull_policy: never") and "build:" not in text
    assert all("pull_policy: never" in lines[number + 1] for number, line in enumerate(lines) if "image: " in line)
    bot = text.partition("\n  telegram:\n")[2].partition("\n  targets:")[0]
    real = "\n".join((ROOT / "deploy" / name).read_text(encoding="utf-8") for name in
                     ("compose.trading.yaml", "compose.trading.secrets.yaml", "compose.trading.live-telegram.yaml"))  # fmt: skip
    targets = set(re.findall(r"target: (/\S+)", bot)) - {"/practice"}
    real = real.replace("${ROBOFRAMEWORK_RISK_SETTINGS_NAME:-risk.toml}", "risk.toml")
    assert [place for place in targets if f"target: {place}\n" not in real] == [] and {
        "/live-telegram",
        "/live-halt",
        "/telegram",
    } <= targets
    assert "/live-telegram\n        read_only" not in bot and "/trading\n        read_only: true" in bot


def test_the_plan_gives_every_row_its_own_days(tmp_path: Path) -> None:
    """줄마다 다른 거래일을 표의 차례로 주고, 07:00을 지났으면 다음 날부터다. 사람의 차례와 만든 줄은 모두 가의 줄이다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    calendar = practice_rows.MarketCalendar(ROOT / "deploy" / "market-days-kr.json")
    names = ["approval_none", "free_look", "missing_field"]
    plan = practice_rows.make_plan(calendar, names, AT)
    assert plan == {
        "approval_none": [date(2027, 3, 2)],
        "free_look": [date(2027, 3, 3), date(2027, 3, 4)],
        "missing_field": [date(2027, 3, 5)],
    }
    late = datetime(2027, 3, 2, 7, 0, tzinfo=practice_box.SEOUL)
    assert practice_rows.make_plan(calendar, names[:1], late) == {"approval_none": [date(2027, 3, 3)]}
    assert set(practice_rows.STEPS) | set(practice_rows.PERSON) <= set(rows_of(Round.OFF))


@pytest.mark.parametrize(
    ("row", "code"),
    [("enter", practice_rows.EXIT_PERSON), ("killed_after_look", practice_rows.EXIT_PERSON), ("leave", None)],
)
def test_a_row_of_a_person_or_not_made_is_not_written(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], row: str, code: int | None
) -> None:
    """사람의 차례면 칠 명령을 말하고 멈추고, 만들지 않은 줄이면 거절한다. 어느 쪽도 지난 것으로 적지 않고 명령을 치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    record = box.root / "runs" / "one"
    record.mkdir()
    box.inner.mkdir()
    started = json.dumps({"type": "started", "image": "sha256:1", "release": 1}) + "\n"
    (record / practice_rows.OBSERVED).write_text(started)
    (box.inner / "plan-one.json").write_text(json.dumps({row: ["2027-03-02"]}))
    monkeypatch.setattr(practice_rows, "read_image_release", lambda image: ("sha256:1", 1))
    monkeypatch.setattr(practice_rows, "quiet_problem", lambda now: None)
    monkeypatch.setattr(box, "docker", lambda *args, **more: pytest.fail("docker was called"))
    monkeypatch.setattr(box, "container", lambda name: "0" * 64)
    if code is None:
        with pytest.raises(practice_box.BoxRefused, match="아직 만들지 않은"):
            practice_rows.run(box, "one", "image", environ={})
    else:
        assert practice_rows.run(box, "one", "image", environ={}) == code
        assert "사람의 차례" in (said := capsys.readouterr().out) and "python -m roboframework.trading" in said
    assert (record / practice_rows.OBSERVED).read_text() == started
