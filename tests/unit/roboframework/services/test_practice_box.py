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
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.trading import practice
from roboframework.trading.rehearsal_rows import Round, rows_of

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "deploy" / "practice"))
import box as practice_box  # noqa: E402
import orders as practice_orders  # noqa: E402
import rows as practice_rows  # noqa: E402
import seed as practice_seed  # noqa: E402
import steps as practice_steps  # noqa: E402
import tour as practice_tour  # noqa: E402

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


@pytest.mark.parametrize(("clock", "is_quiet"), [("06:54", False), ("06:55", True), ("09:09", True), ("09:10", False)])
def test_the_morning_of_the_paper_account_is_left_alone(clock: str, is_quiet: bool) -> None:
    """진짜 시각의 06:55부터 09:10 앞까지는 연습하지 않는다. 시간대가 달라도 한국 시각으로 본다.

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
    [("enter", practice_rows.EXIT_PERSON), ("person_7_open", practice_rows.EXIT_PERSON), ("leave", None)],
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
    monkeypatch.setattr(box, "release", lambda image: ("sha256:1", 1))
    monkeypatch.setattr(box, "running_image", lambda: "sha256:1")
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


def test_the_release_is_read_with_a_clean_docker_and_must_be_of_the_box(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """번호를 읽는 docker에도 셸의 값을 주지 않는다. 읽은 이미지가 상자에서 도는 것이 아니면 줄을 돌리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    image, calls = f"sha256:{'1' * 64}", []

    def call(command: list[str], **more: Any) -> subprocess.CompletedProcess[str]:
        calls.append(more["env"])
        return subprocess.CompletedProcess(command, 0, "3" if "run" in command else image, "")

    monkeypatch.setattr(practice_box.subprocess, "run", call)
    monkeypatch.setenv("DOCKER_HOST", "tcp://elsewhere")
    assert box.release("name") == (image, 3)
    assert len(calls) == 2 and all(set(env) == {"PATH", "HOME", "COMPOSE_DISABLE_ENV_FILE"} for env in calls)
    monkeypatch.setattr(box, "running_image", lambda: f"sha256:{'2' * 64}")
    (box.root / "runs" / "one").mkdir()
    started = {"type": "started", "image": image, "release": 3}
    (box.root / "runs" / "one" / practice_rows.OBSERVED).write_text(json.dumps(started) + "\n")
    with pytest.raises(practice_box.BoxRefused, match="상자의 이미지"):
        practice_rows.run(box, "one", "name", environ={})


def test_stop_tells_when_there_was_nothing(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """뿌리의 자리를 잘못 적어 아무것도 지우지 못한 것을 지웠다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    left = ["1"]

    def docker(self: practice_box.Box, *args: str, **more: Any) -> subprocess.CompletedProcess[str]:
        shown = "\n".join(left) if args[0] == "ps" else ""
        if args[0] == "rm":
            left.clear()
        return subprocess.CompletedProcess(args, 0, shown, "")

    monkeypatch.setattr(practice_box.Box, "docker", docker)
    assert practice_box.main(["stop", "--root", str(box.root)], {}) == 0
    assert "상자를 지웠다" in capsys.readouterr().out
    assert practice_box.main(["stop", "--root", str(box.root)], {}) == 0
    assert "없었다" in capsys.readouterr().out


def test_the_watch_removes_the_box_in_the_morning_and_ends_with_it(box: practice_box.Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """06:55가 되면 지키는 프로세스가 상자를 지운다. `stop`이 표시를 지우면 아무것도 하지 않고 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    box.inner.mkdir()
    stopped, times = [], [NOON.replace(hour=6, minute=54), *[NOON.replace(hour=6, minute=55)] * 2]
    monkeypatch.setattr(box, "stop", lambda: stopped.append(1))
    monkeypatch.setattr(practice_box.time, "sleep", lambda seconds: None)
    box.watch(now=lambda: times.pop(0))
    assert stopped == [1] and times == []
    monkeypatch.setattr(practice_box.time, "sleep", lambda seconds: (box.inner / "watch.pid").unlink())
    box.watch(now=lambda: NOON)
    assert stopped == [1]


def test_a_command_that_meets_the_morning_removes_the_box(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """기다리거나 시계를 옮기는 사이에 06:55가 되면 더 하지 않고 상자를 지운 뒤 1로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    box.shift_file.parent.mkdir(parents=True)
    box.set_clock(AT, is_first=True)
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: "아침이다")
    stopped = []
    monkeypatch.setattr(practice_box.Box, "stop", lambda self: stopped.append(1))
    monkeypatch.setattr(practice_box.Box, "container", lambda self, name: name)
    with pytest.raises(practice_box.BoxTooLate):
        box.wait(lambda: False, "")
    assert practice_box.main(["clock", "--root", str(box.root), "--at", "2027-03-02T09:05"], {}) == 1
    assert stopped == [1] and "돌던 상자는 지웠다" in capsys.readouterr().err


def test_a_server_that_does_not_start_shows_the_end_of_its_log(box: practice_box.Box, monkeypatch: pytest.MonkeyPatch) -> None:
    """가짜 서버가 스스로 끝났으면 끝까지 기다리지 않고 그 로그의 끝을 까닭으로 보인다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    monkeypatch.setattr(practice_box.time, "sleep", lambda seconds: pytest.fail("waited"))
    monkeypatch.setattr(
        box, "compose", lambda *args: subprocess.CompletedProcess(args, 0, "bad config: cash" if args[0] == "logs" else "", "")
    )
    with pytest.raises(practice_box.BoxRefused, match="bad config: cash"):
        box._wait_server("fake-kis")


def test_a_row_can_follow_the_day_before_it_or_start_on_a_closed_day() -> None:
    """이어 도는 줄은 앞 줄의 마지막 날을 쓰고, 쉬는 날의 줄은 첫날만 쉬는 날이다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    calendar = practice_rows.MarketCalendar(ROOT / "deploy" / "market-days-kr.json")
    plan = practice_rows.make_plan(calendar, ["ended_permit", "direct_twice", "free_trading_day", "missing_field"], AT)
    assert plan == {
        "ended_permit": [date(2027, 3, 2), date(2027, 3, 3)],
        "direct_twice": [date(2027, 3, 3)],
        "free_trading_day": [date(2027, 3, 6), date(2027, 3, 8)],
        "missing_field": [date(2027, 3, 9)],
    }


def test_every_row_is_run_or_waits_for_a_person_and_the_design_says_which() -> None:
    """가의 줄은 모두 돌리거나 사람의 차례다. 설계의 표 셋이 도구와 같은 이름을 적고, 겹치거나 빠진 것이 없다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    table = rows_of(Round.OFF)
    run = [row for group in practice_tour.GROUPS.values() for row in group.rows]
    assert set(run) <= set(table) and set(practice_tour.not_run()) == set(table) - set(run)
    assert all(practice_tour.not_run().values())
    text = (ROOT / "knowledge" / "semantic" / "design" / "Deploy.md").read_text(encoding="utf-8")
    text = text.partition("#### 13.16.2 ")[2].partition("\n## ")[0]
    named = [name for name in re.findall(r"^\| `(\w+)` \|", text, re.MULTILINE)]
    assert sorted(named) == sorted(table)


def test_a_press_chooses_the_button_of_its_own_day() -> None:
    """앞의 줄이 답하지 않고 둔 글에도 단추가 남아 있다. 날짜까지 고르지 않으면 그것을 눌러 이 줄이 답을 받지 못한다(실제로 그랬다).

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    days = [date(2027, 3, 2), date(2027, 3, 3), date(2027, 3, 4)]
    presses = [
        (name, fault)
        for name, step in practice_rows.STEPS.items()
        for fault in step.faults(days).get("telegram", [])
        if fault["do"] == "press"
    ]
    assert len(presses) > 20
    for name, fault in presses:
        assert fault["request"] == ("trade-" if name == "approval_paper_button" else "live-trade-2027-03-02-"), name


def test_a_row_is_compared_with_the_table_of_the_judge() -> None:
    """정한 것과 다른 곳을 판정과 같은 말로 준다. 주문이 하나라도 있으면 다르다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    line = {"row": "direct_twice", "requests_before": 0, "last_request": 0, "status": "already_ran", "lock": None, "checks": {}}
    assert practice_tour.differences(line, []) == []
    assert "status: done, not already_ran" in practice_tour.differences(line | {"status": "done"}, [])
    order = {
        "number": 1, "at": "2027-03-02T09:01:00+09:00", "method": "POST", "path": "/uapi/domestic-stock/v1/trading/order-cash",
        "code": practice_box._setup().order_codes()["buy"],
        "order": {"symbol": "001000", "side": "buy", "quantity": "1", "price": "10000"}, "answer": "ok",
        "same_key": True, "same_account": True,
    }  # fmt: skip
    assert any("orders: 1" in problem for problem in practice_tour.differences(line | {"last_request": 1}, [order]))


@pytest.mark.parametrize(("closed", "bad_request"), [(True, False), (True, True), (False, False), (False, True)])
def test_row_records_the_fault_window_in_both_files(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, closed: bool, bad_request: bool
) -> None:
    """판정에 고장 구간을 넘겨 정상 아침 조회는 빼고, 고장 중에는 아침 요청도 센다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    record = box.root / "runs" / "one"
    record.mkdir()
    box.inner.mkdir()
    row = "direct_late"
    (record / practice_rows.OBSERVED).write_text(json.dumps({"type": "started", "image": "sha256:1", "release": 1}) + "\n")
    (box.inner / "plan-one.json").write_text(json.dumps({row: ["2027-03-02"]}))
    monkeypatch.setattr(box, "now", lambda: AT)
    monkeypatch.setattr(box, "release", lambda image: ("sha256:1", 1))
    monkeypatch.setattr(box, "running_image", lambda: "sha256:1")
    monkeypatch.setattr(box, "busy", lambda: False)
    def wait(check: Callable[[], bool], *args: object) -> None:
        assert not check()
        assert check()

    monkeypatch.setattr(box, "wait", wait)
    monkeypatch.setattr(box, "docker", lambda *args, **options: pytest.fail("docker was called"))
    monkeypatch.setattr(practice_rows, "quiet_problem", lambda now: None)
    monkeypatch.setattr(practice_rows.Play, "status", lambda self, **options: "live_refused")

    def query(number: int, at: str) -> None:
        practice_rows._add(record / "requests.jsonl", {
            "number": number, "at": at, "method": "GET",
            "path": "/uapi/domestic-stock/v1/trading/inquire-balance",
            "code": "TTTC8434R", "order": None, "answer": "ok", "same_key": True, "same_account": True,
        })

    def step(play: practice_rows.Play) -> dict[str, bool]:
        query(1, "2027-03-02T08:00:00+09:00")
        play.mark_fault_start()
        if bad_request:
            query(2, "2027-03-02T08:01:00+09:00")
        if closed:
            play.mark_fault_end()
            query(2 + bad_request, "2027-03-03T08:00:00+09:00")
        return {}

    monkeypatch.setitem(practice_rows.STEPS, row, practice_rows.Step(play=step))
    assert practice_rows.run(box, "one", "image", environ={}) == 0
    records = practice_rows._lines(record / practice_rows.OBSERVED)
    seen = practice_rows._lines(record / practice_rows.SEEN)[0]
    assert records[1]["fault_from"] == seen["fault_from"] == 1
    assert records[1]["fault_until"] == seen["fault_until"] == 1 + bad_request
    assert records[1]["last_request"] == seen["last_request"] == 1 + bad_request + closed
    problems = practice_tour.differences(seen, practice_rows._lines(record / "requests.jsonl"))
    assert problems == (["requests: 1, not 0"] if bad_request else [])


def test_the_made_up_root_is_one_the_box_takes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """지어낸 자료와 받아들인 뒤의 자리가 든 뿌리를 막이 받는다. 쓰다 만 시세의 폴더는 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    monkeypatch.setattr(practice_box, "_read_mounts", lambda: [(Path("/"), "8:1", Path("/"))])
    library = tmp_path / "library"
    library.write_bytes(b"made up")
    root = tmp_path / "root"
    practice_seed.make_root(root, library, held={practice_seed.stock(1): 3})
    box = practice_box.Box(root)
    box.check({}, now=NOON)
    kinds = [item["type"] for item in practice_rows.OrderJournal(box.account.folder).records()]
    assert kinds == ["adopted"] and sorted(path.name for path in tmp_path.iterdir()) == ["library", "root"]
    practice_seed.make_paper(root)
    box.check({}, now=NOON)


@pytest.mark.parametrize("location", ["work", "later", "later-source"])
def test_tour_preflight_leaves_existing_files_and_all_roots_alone(tmp_path: Path, location: str) -> None:
    """이미 파일이 있으면 첫 묶음도 만들기 전에 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    work = tmp_path / "work"
    occupied = work if location == "work" else work / location
    occupied.mkdir(parents=True)
    marker = occupied / "keep"
    marker.write_bytes(b"keep this")
    with pytest.raises(practice.PracticeRefused, match=re.escape(str(occupied))):
        practice_tour._work_roots(work, ["first", "later"])
    assert marker.read_bytes() == b"keep this" and not (work / "first").exists()


@pytest.mark.parametrize("kind", ["folder", "file", "symlink"])
def test_seeding_refuses_an_occupied_source_before_writing(tmp_path: Path, kind: str) -> None:
    """뿌리 옆에 있는 파일과 링크, 폴더의 파일을 모두 보존한다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    root, source, outside = (tmp_path / name for name in ("root", "root-source", "outside"))
    root.mkdir(mode=0o700)
    if kind == "folder":
        source.mkdir()
        marker = source / "keep"
    elif kind == "file":
        marker = source
    else:
        outside.mkdir()
        source.symlink_to(outside, target_is_directory=True)
        marker = outside / "keep"
    marker.write_bytes(b"keep this")
    with pytest.raises(practice.PracticeRefused, match="빈 폴더"):
        practice_seed.make_root(root, tmp_path / "unused-library")
    assert marker.read_bytes() == b"keep this" and list(root.iterdir()) == []
    if kind == "symlink":
        assert source.is_symlink()


def test_seeding_keeps_an_existing_empty_source(tmp_path: Path) -> None:
    """빈 옆 폴더도 보존하고 새로 만든 임시 자료만 지운다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    work = tmp_path / "work"
    roots = [work / "first", work / "later"]
    assert practice_tour._work_roots(work, ["first", "later"]) == roots and not work.exists()
    work.mkdir(mode=0o700)
    assert practice_tour._work_roots(work, ["first", "later"]) == roots
    root, source, library = roots[0], work / "first-source", tmp_path / "library"
    source.mkdir(mode=0o700)
    inode = source.stat().st_ino
    library.write_bytes(b"fake clock")
    practice_seed.make_root(root, library)
    assert source.stat().st_ino == inode and list(source.iterdir()) == []
    assert set(work.iterdir()) == {root, source}


@pytest.mark.parametrize(
    "case", ["accepted", "missing", "other_request", "other_day", "early", "no_update", "no_notice", "wrong_chat", "no_button"]
)
def test_approval_late_requires_the_delivered_press_for_this_request(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """안내만 가거나 다른 요청 또는 다른 때의 버튼을 누른 줄은 통과하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    day = date(2027, 3, 2)
    request = f"live-trade-{day}-ours"
    success = {"event": "request", "token": "match", "answer": {"kind": "ok", "status": 200, "applied": True}}
    events = []
    if case != "no_button":
        events.append(success | {"call": "sendMessage", "at": f"{day}T08:00:00+09:00", "message": {
            "chat": "match", "message_id": 1, "buttons": [{"data": f"a:{request}"}],
        }})  # fmt: skip
    confirmation = {"request_id": request, "expires_at": f"{day}T09:00:00+09:00"}
    press_day = day - timedelta(days=1) if case == "other_day" else day
    pressed = "08:59:00" if case == "early" else "09:01:00"
    if case != "missing":
        press = {
            "fault": practice_steps._late_fault(day)["name"],
            "request_id": f"live-trade-{day}-other" if case == "other_request" else request,
            "at": f"{press_day}T{pressed}+09:00",
            "choice": "approve",
            "chat": "other" if case == "wrong_chat" else "match",
            "update_id": 7,
        }
        events.append(success | {"call": "getUpdates", "at": f"{day}T09:02:00+09:00",
                                 "updates": [8] if case == "no_update" else [7], "presses": [press]})  # fmt: skip
    play = SimpleNamespace(days=[day], state=lambda day: {"confirmation": confirmation}, telegram_events=lambda: events, notes=[])
    monkeypatch.setattr(practice_steps, "_asked", lambda play: True)
    monkeypatch.setattr(practice_steps, "_run_day", lambda play, *words: case != "no_notice")
    monkeypatch.setattr(practice_steps, "_within", lambda play, check: bool(check()))
    assert practice_steps._pressed_late(play) == {"reason_told": case == "accepted"}


def test_the_row_reads_the_public_live_stop_and_reports_unreadable_files(
    box: practice_box.Box, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """잠금의 상태를 읽고, 내용이 깨졌으면 판정에 unreadable을 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    box.account.folder.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(box, "now", lambda: AT)
    play = practice_rows.Play(box, tmp_path, [AT.date()], "practice-image", 1, {})
    assert play.lock() is None
    stop = practice_rows.LiveStop(box.account)
    assert stop.arm("run-one", AT)
    stop.lock("run-one", "reconcile_stopped", "made up", AT)
    assert play.lock() == "reconcile_stopped"
    box.account.live_stop_file.write_text("{", encoding="utf-8")
    assert play.lock() == "unreadable"


@pytest.mark.parametrize("wrong_halt", [False, True])
def test_app_stop_uses_both_of_the_practice_halt_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong_halt: bool
) -> None:
    """두 정지 파일과 계좌별 성공을 보고, 모의의 정지 자리가 다르면 시작하기 전에 거절한다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    box = practice_box.Box(tmp_path / "root")
    paper = box.inner / "bot" / "risk" / "HALT"
    live = box.root / "live" / "halt" / "HALT"
    paper.parent.mkdir(parents=True, exist_ok=True)
    live.parent.mkdir(parents=True, exist_ok=True)
    (box.inner / "paper").mkdir(exist_ok=True)
    box.account.folder.mkdir(parents=True, exist_ok=True)
    risk = 'max_order_value = "1000000"\n'
    if wrong_halt:
        risk += 'halt_file = "other-HALT"\n'
    (paper.parent / "risk.toml").write_text(risk, encoding="utf-8")
    monkeypatch.setattr(box, "now", lambda: AT)
    approved: list[object] = []
    times: list[tuple] = []
    played: list[tuple[str, ...]] = []
    monkeypatch.setattr(practice_steps, "_approved", approved.append)
    monkeypatch.setattr(practice_steps, "_within", lambda *args: True)
    monkeypatch.setattr(practice_steps, "_run_day", lambda play, *words: played.append(words))
    play = SimpleNamespace(box=box, days=[AT.date()], clock=lambda *args: times.append(args), notes=[])

    if wrong_halt:
        with pytest.raises(practice_box.BoxRefused, match="정지할 파일의 자리"):
            practice_steps._halt_app(play)
        assert not approved and not times and not played
        assert not any(path.exists() for path in (paper, live, paper.with_name("other-HALT")))
        return
    assert practice_steps._halt_app(play) == {"both_accounts_halted": True}
    assert approved == [play] and times == [(AT.date(), practice_steps._NOON)] and played == [("halted",)]
    assert [json.loads(path.read_text(encoding="utf-8"))["reason"] for path in (paper, live)] == ["desktop: practice"] * 2
    assert not box.account.live_stop_file.exists() and not paper.samefile(live)


@pytest.mark.parametrize("case", ["accepted", "not_fired", "position_mismatch", "wrong_order", "not_filled"])
def test_unknown_filled_requires_the_actual_order_check(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """같은 잠금 상태라도 보유 차이, 다른 주문, 체결이 없으면 통과하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    day = date(2027, 3, 2)
    (fault,) = practice_rows.STEPS["unknown_filled"].faults([day])["kis"]
    assert fault["when"]["call"] == "orders" and fault["app_order"]["result"] == "filled"
    at = f"{day}T09:01:00+09:00"
    order = {"id": "0000000010", "symbol": practice_seed.stock(1).symbol, "day": day.strftime("%Y%m%d"),
             "by": "app", "side": "buy", "quantity": 2, "filled": 0 if case == "not_filled" else 2,
             "remaining": 0, "price": 10_000}  # fmt: skip
    (tmp_path / "kis-state.json").write_text(json.dumps({"app": {"orders": [order]}}), encoding="utf-8")
    message = "1 orders today are not in the journal: " + ("0000000011" if case == "wrong_order" else order["id"])
    result = {"dry_run": False, "at": at, "status": "reconcile_stopped", "message": message, "issues": []}
    if case == "position_mismatch":
        result.update(message="1 reconcile issues", issues=[{"kind": "position_mismatch"}])

    def run_day(play: SimpleNamespace, *words: str) -> None:
        ledger = {"event": "request", "at": at, "call": "orders", "answer": {"kind": "ok", "applied": True},
                  "faults": [] if case == "not_fired" else [fault["name"]]}  # fmt: skip
        practice_rows._add(tmp_path / "kis-ledger.jsonl", ledger)
        play.results.append(result)

    monkeypatch.setattr(practice_steps, "_approved", lambda play: None)
    monkeypatch.setattr(practice_steps, "_run_day", run_day)
    play = SimpleNamespace(days=[day], record=tmp_path, notes=[], results=[])
    if case == "accepted":
        assert practice_steps._unknown_filled(play) == {} and play.notes == [message]
    else:
        with pytest.raises(practice_box.BoxRefused, match="모르는 앱 체결을 확인하지 못했다"):
            practice_steps._unknown_filled(play)


def test_orders_overlay_barrier_1_keeps_file_only_inside_box_and_stop_removes_it(
    box: practice_box.Box, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """막 1: 나 바퀴용 덮어 붙이기는 뿌리 안 box/orders/에만 생기고, stop이 지운다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    target = "/opt/venv/lib/python3.12/site-packages/roboframework/trading/live_release.py"
    made = practice_orders.write_orders_overlay(box.root, target_path=target)
    assert made.release_file.is_file() and made.compose_file.is_file()
    assert practice_orders.orders_path_problem(made.release_file, box.root) is None
    assert practice_orders.orders_path_problem(tmp_path / "outside.py", box.root) is not None
    link = practice_orders.orders_folder(box.root) / "link.py"
    link.symlink_to(made.release_file)
    assert practice_orders.orders_path_problem(link, box.root) is not None
    link.unlink()
    with pytest.raises(practice.PracticeRefused):
        practice_orders.write_orders_overlay(box.root, target_path="/etc/passwd")
    monkeypatch.setattr(box, "docker", lambda *_, **__: subprocess.CompletedProcess([], 0, stdout="", stderr=""))
    monkeypatch.setattr(box, "ids", lambda *_: [])
    box.stop()
    assert not practice_orders.orders_folder(box.root).exists()


@pytest.mark.parametrize("case", ["ok", "wrong_id", "wrong_check", "wrong_format", "missing_mark", "symlink_mark", "wrong_cert"])
def test_orders_overlay_barrier_2_and_3_check_mark_and_cert_at_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """막 2·3: 덮어 붙인 live_release.py는 연습 표시와 인증서 환경이 모두 맞을 때만 열리고 번호는 PRACTICE_RELEASE다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    from roboframework.trading.live_permit import PRACTICE_RELEASE
    from roboframework.trading.live_release import LIVE_RELEASE

    assert LIVE_RELEASE != PRACTICE_RELEASE == 900_001
    box_id, check = "practice-box-1", "a" * 64
    mark_path = tmp_path / "run.json"
    real_mark = {"format": "roboframework.practice", "format_version": 1, "id": box_id, "account_check": check}
    if case == "wrong_id":
        real_mark["id"] = "other-box"
    elif case == "wrong_check":
        real_mark["account_check"] = "b" * 64
    elif case == "wrong_format":
        real_mark["format"] = "other"
    if case == "symlink_mark":
        target = tmp_path / "target.json"
        target.write_text(json.dumps(real_mark), encoding="utf-8")
        mark_path.symlink_to(target)
    elif case != "missing_mark":
        mark_path.write_text(json.dumps(real_mark), encoding="utf-8")
    cert_file, cert_dir = "/practice/certs/practice-authority.pem", "/practice/certs/no-certificates"
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/ca.pem" if case == "wrong_cert" else cert_file)
    monkeypatch.setenv("SSL_CERT_DIR", cert_dir)
    source = practice_orders.render_orders_release(box_id, check, mark_path=str(mark_path), cert_file=cert_file, cert_dir=cert_dir)
    namespace: dict[str, Any] = {}
    if case == "ok":
        exec(compile(source, "<practice-live-release>", "exec"), namespace)
        assert namespace["LIVE_ORDERS_RELEASED"] is True and namespace["LIVE_RELEASE"] == PRACTICE_RELEASE
    else:
        with pytest.raises((RuntimeError, OSError)):
            exec(compile(source, "<practice-live-release>", "exec"), namespace)


def test_release_file_path_runs_clean_docker_and_validates_output() -> None:
    """이미지 안 live_release.py 경로는 네트워크·키·붙임 없이 읽고, 경로 모양을 검사한다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    image_id = f"sha256:{'c' * 64}"
    found_path = "/opt/venv/lib/python3.12/site-packages/roboframework/trading/live_release.py"
    seen: list[list[str]] = []

    def fake_call(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=(image_id if command[2] == "inspect" else found_path) + "\n", stderr="")

    assert practice_orders.release_file_path("robo:test", call=fake_call) == found_path
    run_cmd = seen[1]
    assert "--network" in run_cmd and "none" in run_cmd and "--read-only" in run_cmd and "--pull" in run_cmd and "never" in run_cmd
    assert "--cap-drop" in run_cmd and "ALL" in run_cmd and "no-new-privileges" in run_cmd

    def bad_call(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, stdout=(image_id if command[2] == "inspect" else "/tmp/../etc/passwd") + "\n", stderr="")

    with pytest.raises(practice.PracticeRefused):
        practice_orders.release_file_path("robo:test", call=bad_call)


def test_steps_on_covers_every_round_b_only_row_and_validates_faults(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """나 바퀴 전용 19개 줄이 STEPS_ON에 빠짐없이 등록되고, 가짜 증권사 고장 모양과 막 1~3이 모두 유효하다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    import steps_on as practice_steps_on

    sys.path.insert(0, str(ROOT / "tests" / "rehearsal"))
    import fake_kis

    round_on_only = set(rows_of(Round.ON)) - set(rows_of(Round.OFF))
    assert set(practice_steps_on.STEPS_ON) == round_on_only and len(round_on_only) == 19

    # 모든 나 바퀴 KIS 고장이 FakeKis 설정 검증을 통과하는지 확인한다.
    days = [date(2027, 3, 2), date(2027, 3, 3), date(2027, 3, 4)]
    kis_faults = [
        item
        for name, step in practice_steps_on.STEPS_ON.items()
        for item in step.faults(days[: step.days]).get("kis", ())
    ]
    from roboframework.broker.kis_live import LIVE_ORDER_CALLS

    order_codes = {
        ("buy" if tr_id.endswith("0012U") else "sell" if tr_id.endswith("0011U") else "cancel"): tr_id
        for _, tr_id, _ in LIVE_ORDER_CALLS
    }
    fake_kis.FakeKis({
        "app_key": "PRACTICE-app-key",
        "app_secret": "PRACTICE-app-secret",
        "account_number": "00000001",
        "order_codes": order_codes,
        "cash": 3_000_000,
        "prices": {practice_seed.stock(1).symbol: 10_000},
        "faults": kis_faults,
    })

    # 막 1~3이 모두 stopped=True를 돌려주는지 확인한다.
    monkeypatch.setattr(box, "now", lambda: AT)
    (box.root / "runs" / "b").mkdir(parents=True, exist_ok=True)
    play = practice_rows.Play(box, box.root / "runs" / "b", days[:1], f"sha256:{'a' * 64}", 900_001, {}, round_=Round.ON)
    assert practice_steps_on.STEPS_ON["barrier_1_file"].play(play) == {"stopped": True}
    assert practice_steps_on.STEPS_ON["barrier_2_mark"].play(play) == {"stopped": True}
    assert practice_steps_on.STEPS_ON["barrier_3_release"].play(play) == {"stopped": True}

    # make_plan이 나 바퀴 단계의 days를 실제로 반영하는지 확인한다.
    from roboframework.services.market_days import MarketCalendar

    calendar = MarketCalendar(ROOT / "deploy" / "market-days-kr.json")
    plan = practice_rows.make_plan(
        calendar,
        ["order_rejected", "order_cut", "run_changed_bundle"],
        AT,
        steps=practice_steps_on.STEPS_ON,
    )
    assert len(plan["order_rejected"]) == 2
    assert len(plan["order_cut"]) == 2
    assert len(plan["run_changed_bundle"]) == 3
