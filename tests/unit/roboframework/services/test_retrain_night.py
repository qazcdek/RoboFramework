"""다시 학습의 저녁과 밤(Deploy.md 18.9): 골라 까는 단위, 때와 한도, 환경 가르기, 켜기 앞의 점검.

진짜 systemd에 설치하지 않는다. 임시 홈 폴더와 가짜 systemctl만 쓰고, 배우지 않는다.

@doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
"""

import datetime as dt
import fcntl
import json
import math
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents.env import AGENT_ENV
from roboframework.agents.execute import OVERRUN_SECONDS
from roboframework.agents.retrain_change import check_at
from roboframework.agents.retrain_state import RetrainPlaces, retrain_night
from roboframework.allocation import KisCostModel
from roboframework.backtest import ResearchSettings
from roboframework.backtest.external import EXTERNAL_COLUMNS
from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services import agent_schedule as schedule
from roboframework.services import retrain_notices, retrain_ready
from roboframework.services.docker_cleanup import CommandResult

KST = dt.timezone(dt.timedelta(hours=9))
SETTINGS = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal(10_000_000),
                            calibrated_architectures=()).to_json()
TIMER, SERVICE = "roboframework-agent-retrain.timer", "roboframework-agent-retrain.service"
EVENING = ("roboframework-agent-retrain-evening.timer", "roboframework-agent-retrain-evening.service")
OWN = {"ROBOFRAMEWORK_RETRAIN_DIR", "ROBOFRAMEWORK_RETRAIN_SWAP"}
NOW = dt.datetime(2027, 1, 4, 15, tzinfo=KST)
MORNING = dt.datetime(2027, 1, 5, 7, tzinfo=KST)


class FakeSystemctl:
    """부른 명령을 적고, 정한 하위 명령에서 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """

    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        failed = self.fail is not None and self.fail in args
        return CommandResult(1, "", "no") if failed else CommandResult(0, "", "")


@pytest.fixture
def on(tmp_path: Path) -> dict[str, str]:
    """에이전트의 예약에 필요한 것과, 다시 학습의 폴더와 그 코드가 읽는 자리를 모두 준 환경.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    for name in ("home", "agents", "journal", "screenings", "llm", "homework", "trading", "confirmations", "holdouts",
                 "gate", "allocations", "data/marketdata/daily_raw/KR"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "homework" / "compute.lock").touch(mode=0o600)
    (tmp_path / "research.json").write_text(SETTINGS, encoding="utf-8")
    (tmp_path / "holidays.json").write_text(json.dumps({"2026": [], "2027": []}), encoding="utf-8")
    store = SecretPaths(key_file=tmp_path / "agentkeys" / "secrets.key", store_file=tmp_path / "agentkeys" / "secrets.json")
    SecretStore(store).set("GEMINI_FREE_API_KEY", "not-a-real-key")
    folders = {"AGENTS": "agents", "DATA": "data", "JOURNAL": "journal", "SCREENING": "screenings", "LLM": "llm",
               "RETRAIN": "retraining", "TRADE_GATE": "gate", "TRADING": "trading", "CONFIRMATION": "confirmations",
               "HOLDOUT": "holdouts"}
    return {
        "HOME": str(tmp_path / "home"),
        "PATH": "/usr/bin:/bin",
        **{f"ROBOFRAMEWORK_{name}_DIR": str(tmp_path / folder) for name, folder in folders.items()},
        "ROBOFRAMEWORK_RETRAIN_SWAP": "off",
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(tmp_path / "research.json"),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(tmp_path / "holidays.json"),
        "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE": str(store.key_file),
        "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(store.store_file),
    }


def without(on: Mapping[str, str]) -> dict[str, str]:
    """다시 학습의 두 변수를 뺀 환경.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    return {name: value for name, value in on.items() if name not in OWN}


def units(on: Mapping[str, str]) -> dict[str, str]:
    """가짜 파이썬 경로로 만든 단위 파일.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    return schedule.build_units(on, python="/venv/bin/python", working_dir=Path("/repo"))


def cli(action: str, on: Mapping[str, str], runner: FakeSystemctl, *, job: str | None = None,
        now: dt.datetime = NOW) -> tuple[int, str]:
    """가짜 systemctl로 run_cli를 부른 종료 코드와 출력.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    lines: list[str] = []
    code = schedule.run_cli(action, job=job, environ=on, runner=runner, now=now, say=lines.append,
                            python="/venv/bin/python", working_dir=Path("/repo"), platform="linux")
    return code, "\n".join(lines)


def test_units_appear_only_with_the_folder(on: dict[str, str]) -> None:
    """폴더를 주지 않으면 열두 개뿐이고, 주면 두 살핌의 넷이 더해지며 다른 열둘은 바이트까지 같다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    plain, more = units(without(on)), units(on)
    assert set(plain) == set(schedule.unit_names()) and set(more) - set(plain) == {TIMER, SERVICE, *EVENING}
    assert {name: more[name] for name in plain} == plain
    timer = more[TIMER].splitlines()
    assert [line for line in timer if line.startswith("OnCalendar")] == ["OnCalendar=*-*-* 20:55:00 Asia/Seoul"]
    assert "Persistent=false" in timer
    evening = more[EVENING[0]].splitlines()
    assert "OnCalendar=*-*-* 18:10:00 Asia/Seoul" in evening and "Persistent=false" in evening
    for name, limit in ((SERVICE, 18300), (EVENING[1], 9300)):
        service = more[name].splitlines()
        assert {"KillMode=control-group", "TimeoutStopSec=60s", f"RuntimeMaxSec={limit}"} <= set(service)
        assert not any(line.startswith(("ExitType", "RemainAfterExit", "SendSIGKILL")) for line in service)
        job = name.removeprefix("roboframework-agent-").removesuffix(".service")
        assert f'ExecStopPost=-"/venv/bin/python" -m roboframework.services agents ended {job}' in service


def test_only_its_unit_gets_the_retraining_names(on: dict[str, str]) -> None:
    """다시 학습의 두 변수는 그 두 단위에만 있고, 두 단위의 환경은 같으며 코드가 자리를 정하는 데 모자람이 없으며 키는 받지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    files = units(on)
    assert [name for name, text in files.items() if any(own in text for own in OWN)] == [EVENING[1], SERVICE]
    given = [[line for line in files[name].splitlines() if line.startswith("Environment=")] for name in (EVENING[1], SERVICE)]
    assert given[0] == given[1] and not any("SECRETS" in line for line in given[0])
    for job in schedule.JOBS:
        assert not OWN & set(schedule.job_environment(job, on))
        assert not OWN & {*schedule.allowed_names(job), *AGENT_ENV[job.agent]}
    assert RetrainPlaces.from_env(schedule.job_environment(schedule.RETRAIN_JOB, on)) == RetrainPlaces.from_env(on)


def test_the_limit_is_after_the_code_cuts_and_before_the_morning() -> None:
    """부르는 때가 정한 밤에 들고, 한도는 코드가 자식을 끊는 01:30보다 뒤, 07:00의 멈춤보다 앞이다(늦게 불려도).

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    (fired,) = schedule.fire_times(schedule.RETRAIN_JOB, NOW.date())
    night = retrain_night(fired, {2026: frozenset(), 2027: frozenset()})
    assert night is not None
    limit = dt.timedelta(seconds=schedule.RETRAIN_JOB.max_seconds)
    assert fired + limit >= night.ends + dt.timedelta(seconds=OVERRUN_SECONDS + 15 * 60)
    assert fired + schedule.GRACE + limit < MORNING - dt.timedelta(hours=1)


def test_the_evening_is_over_before_the_night() -> None:
    """저녁의 살핌은 저녁으로 세는 때에 불리고, 한도는 코드가 계산을 그치는 20:25보다 뒤이며, 가장 늦게 불려 한도와 멈추는
    여유를 다 써도 밤의 20:55 앞에 끝난다(같은 `run.lock`을 쥔다).

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    job = schedule.RETRAIN_EVENING
    (fired,) = schedule.fire_times(job, NOW.date())
    (night,) = schedule.fire_times(schedule.RETRAIN_JOB, NOW.date())
    check = check_at(fired)
    assert check is not None and check.slot.endswith("evening")
    limit = dt.timedelta(seconds=job.max_seconds)
    assert fired + limit > dt.datetime(2027, 1, 4, 20, 25, tzinfo=KST)
    assert fired + job.grace + limit + dt.timedelta(seconds=60) < night


def test_a_late_call_does_not_start_the_night(on: dict[str, str]) -> None:
    """정한 때에는 `night`와 `evening`을 부르고, 늦게 켜진 컴퓨터의 부름(자정 뒤 포함)은 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    calls: list[tuple[list[str], dict[str, str]]] = []

    def spawn(argv: Sequence[str], child: Mapping[str, str]) -> int:
        calls.append((list(argv), dict(child)))
        return 7

    def run(day: int, hour: int, minute: int, name: str = "retrain") -> tuple[int, str]:
        lines: list[str] = []
        moment = dt.datetime(2027, 1, day, hour, minute, tzinfo=KST)
        code = schedule.run_job(name, on, now=moment, spawn=spawn, python="python", say=lines.append)
        return code, "".join(lines)

    assert run(4, 20, 55) == (7, "")
    ((argv, child),) = calls
    assert argv == ["python", "-m", "roboframework.agents.retrain", "night"]
    assert child["ROBOFRAMEWORK_RETRAIN_DIR"] == on["ROBOFRAMEWORK_RETRAIN_DIR"]
    assert not any("SECRETS" in name for name in child)
    for late in ((4, 20, 54), (4, 21, 16), (5, 0, 5), (5, 7, 10)):
        code, line = run(*late)
        assert code == 0 and line.startswith("skipped: late")
    assert len(calls) == 1
    assert run(4, 18, 14, "retrain-evening") == (7, "")
    assert calls[1] == ([*argv[:-1], "evening"], child)
    code, line = run(4, 18, 15, "retrain-evening")
    assert code == 0 and "within 5 minutes" in line and len(calls) == 2


def test_install_stop_quiet_and_uninstall_take_it_along(on: dict[str, str]) -> None:
    """깔았으면 켜기, 상태, 멈춤, 07:00의 멈춤, 지우기가 두 살핌의 단위도 다루고 파일이 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    runner = FakeSystemctl()
    assert cli("install", on, runner)[0] == 0 and {TIMER, EVENING[0]} <= set(runner.calls[-1])
    assert (schedule.unit_dir(on) / SERVICE).stat().st_mode & 0o777 == 0o600
    shown = cli("status", on, FakeSystemctl())[1]
    assert "retrain-evening: 18:10" in shown and "retrain: 20:55" in shown
    assert cli("stop", on, runner)[0] == 0 and {TIMER, SERVICE, *EVENING} <= set(runner.calls[-1])
    assert cli("quiet", on, runner, now=MORNING)[0] == 0 and {SERVICE, EVENING[1]} <= set(runner.calls[-1])
    assert cli("uninstall", on, runner)[0] == 0
    assert {TIMER, EVENING[0]} <= set(runner.calls[-3]) and {SERVICE, EVENING[1]} <= set(runner.calls[-2])
    assert list(schedule.unit_dir(on).iterdir()) == []


def test_without_it_no_command_names_it(on: dict[str, str]) -> None:
    """깔지 않은 컴퓨터에서는 어느 명령도 그 이름을 systemctl에 주지 않고 상태에도 없다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    off, runner = without(on), FakeSystemctl()
    assert cli("install", off, runner)[0] == 0
    assert "retrain" not in cli("status", off, runner)[1]
    assert cli("stop", off, runner)[0] == 0
    assert cli("quiet", off, runner, now=MORNING)[0] == 0
    assert cli("uninstall", off, runner)[0] == 0
    assert not any("retrain" in word for call in runner.calls for word in call)


def test_install_refuses_a_forgotten_timer_and_a_wrong_place(on: dict[str, str]) -> None:
    """타이머가 깔린 채 변수만 지웠거나 폴더가 에이전트 폴더 안이면 2이고 아무것도 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    runner = FakeSystemctl()
    inside = {**on, "ROBOFRAMEWORK_RETRAIN_DIR": on["ROBOFRAMEWORK_AGENTS_DIR"] + "/retraining"}
    assert cli("install", inside, runner)[0] == 2 and runner.calls == []
    assert cli("install", on, runner)[0] == 0
    folder = schedule.unit_dir(on)
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    count = len(runner.calls)
    code, text = cli("install", without(on), runner)
    assert code == 2 and "agents uninstall" in text and len(runner.calls) == count
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_failed_install_leaves_no_retrain_timer(on: dict[str, str]) -> None:
    """이미 깐 컴퓨터에 더하다 실패하면 새 타이머만 끄고 지운다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    assert cli("install", without(on), FakeSystemctl())[0] == 0
    runner = FakeSystemctl(fail="enable")
    assert cli("install", on, runner)[0] == 1
    assert ["systemctl", "--user", "disable", "--now", EVENING[0], TIMER] in runner.calls
    assert sorted(path.name for path in schedule.unit_dir(on).iterdir()) == sorted(schedule.unit_names())


def test_a_failure_is_told_once_and_not_where_agents_read(on: dict[str, str]) -> None:
    """다시 학습의 실패는 다시 학습 폴더에 단위마다 하루 한 번 적혀 봇이 사람에게 알릴 글이 되고, 에이전트 폴더에는 적지
    않는다. 잘 끝났거나 멈추라는 말을 듣고 끝난 것은 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    failed = {**on, "SERVICE_RESULT": "timeout", "EXIT_STATUS": "TERM"}
    root = Path(on["ROBOFRAMEWORK_RETRAIN_DIR"])
    for result, status in (("success", "0"), ("exit-code", "143")):
        assert cli("ended", {**on, "SERVICE_RESULT": result, "EXIT_STATUS": status}, FakeSystemctl(), job="retrain")[0] == 0
    assert not root.exists()
    for now in (NOW, NOW + dt.timedelta(hours=1), NOW + dt.timedelta(days=1)):
        for name in ("retrain", "retrain-evening"):
            assert cli("ended", failed, FakeSystemctl(), job=name, now=now)[0] == 0
    assert root.stat().st_mode & 0o777 == 0o700
    texts = [retrain_notices.write_up(notice, root, is_auto=False)[0] for notice in retrain_notices.NoticeReader(root).read(math.inf)]
    assert len(texts) == 4 and all("시간 한도" in text for text in texts)
    assert "저녁(18:10)" in texts[1] and "roboframework-agent-retrain-evening" in texts[1]
    assert list(Path(on["ROBOFRAMEWORK_AGENTS_DIR"]).iterdir()) == []
    assert cli("ended", without(failed), FakeSystemctl(), job="retrain")[0] == 1


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not here")
def test_systemd_accepts_the_unit_files(on: dict[str, str], tmp_path: Path) -> None:
    """임시 폴더에 쓴 단위 파일을 `systemd-analyze verify`로 읽힌다. 설치하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    files = schedule.build_units(on, python=shutil.which("true") or "/bin/true", working_dir=tmp_path)
    paths = [tmp_path / name for name in (SERVICE, TIMER, *EVENING)]
    for path in paths:
        path.write_text(files[path.name], encoding="utf-8")
    done = subprocess.run(["systemd-analyze", "verify", "--user", "--man=no", *map(str, paths)],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0 and "retrain" not in done.stderr, done.stderr


# ── 켜기 앞의 점검 ───────────────────────────────────────────────────


def look(on: Mapping[str, str]) -> dict[str, retrain_ready.Found]:
    """점검한 줄을 이름으로. 그 앞뒤로 파일이 더해지거나 없어지지 않았는지도 본다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    base = Path(on["ROBOFRAMEWORK_AGENTS_DIR"]).parent
    before = sorted(base.rglob("*"))
    found = {item.name: item for item in retrain_ready.check_retrain(on, now=NOW, gpus=lambda: "GPU 0: x")}
    assert sorted(base.rglob("*")) == before
    return found


def test_the_check_is_ready_without_making_anything(on: dict[str, str]) -> None:
    """다 갖췄으면 문제가 없고(관문이 닫힌 것은 알림) 아무것도 만들지 않으며, 남이 계산 잠금을 쥐고 있어도 된다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    lock = Path(on["ROBOFRAMEWORK_JOURNAL_DIR"]).parent / "homework" / "compute.lock"
    with lock.open("r+b") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        found = look(on)
    assert [item for item in found.values() if item.state == "problem"] == []
    assert found["관문"].state == "note" and "gate_missing" in found["관문"].detail
    assert found["GPU"].state == "note"
    lines: list[str] = []
    assert retrain_ready.run_check(on, now=NOW, as_json=True, say=lines.append, gpus=lambda: "") == 0
    assert json.loads(lines[0])["ready"] is True


def test_the_check_tells_what_to_fix(on: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """열린 폴더, 없는 잠금 파일, 모르는 해, 모자란 디스크, 읽을 것이 없음은 문제이고 1이다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    base = Path(on["ROBOFRAMEWORK_AGENTS_DIR"]).parent
    Path(on["ROBOFRAMEWORK_RETRAIN_DIR"]).mkdir()
    os.chmod(on["ROBOFRAMEWORK_RETRAIN_DIR"], 0o755)
    (base / "homework" / "compute.lock").unlink()
    (base / "holidays.json").write_text(json.dumps({"2027": []}), encoding="utf-8")
    (base / "allocations").rmdir()
    data = base / "data" / "marketdata"
    (data / "daily_raw" / "KR" / "2026.parquet").write_bytes(b"x" * 100)
    (data / "minute").mkdir()
    (data / "minute" / "big").write_bytes(b"x" * 10_000)
    usage = shutil.disk_usage(base)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=199))
    found = look(on)
    assert {name for name, item in found.items() if item.state == "problem"} == {
        "다시 학습 폴더", "계산 잠금", "휴장일 파일", "운용 시도 폴더", "남은 디스크"}
    assert "2026" in found["휴장일 파일"].detail
    assert retrain_ready.run_check(on, now=NOW, say=lambda line: None, gpus=lambda: "") == 1
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=200))
    assert look(on)["남은 디스크"].state == "ok"
    # 아직 등록하지 않았으면 있을 수 있는 자료를 모두 센다.
    (data / "flow" / "KR" / "short").mkdir(parents=True)
    (data / "flow" / "KR" / "short" / "2026.parquet").write_bytes(b"x")
    flow = look(on)["남은 디스크"]
    assert (flow.state == "ok") == ("short" not in {column.dataset.value for column in EXTERNAL_COLUMNS.values()})
    assert "등록된 정책이 없어" in flow.detail


def test_the_check_reads_inside(on: dict[str, str]) -> None:
    """시세 폴더 안의 읽을 수 없는 종류나 파일, 연구 설정이 아닌 파일은 문제다. 배울 때 읽지 않는 분봉은 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    data = Path(on["ROBOFRAMEWORK_DATA_DIR"]) / "marketdata"
    for name in ("minute", "flow", "daily_adjusted/KR"):
        (data / name).mkdir(parents=True)
    file = data / "daily_adjusted" / "KR" / "2026.parquet"
    file.write_bytes(b"x")
    os.chmod(data / "minute", 0)
    assert look(on)["시세 폴더"].state == "ok"
    os.chmod(data / "flow", 0)
    os.chmod(file, 0)
    found = look(on)["시세 폴더"]
    assert found.state == "problem" and str(data / "flow") in found.detail and str(file) in found.detail
    for name in ("minute", "flow"):
        os.chmod(data / name, 0o700)
    for text in ("{", "[]", '{"version": 1}'):
        Path(on["ROBOFRAMEWORK_RESEARCH_SETTINGS"]).write_text(text, encoding="utf-8")
        assert look(on)["연구 설정 파일"].state == "problem"
    assert "GPU가 없어도 된다" in retrain_ready.check_retrain(on, now=NOW, gpus=lambda: "보이지 않음")[-1].detail


def test_the_check_looks_at_the_requests_folder(on: dict[str, str], tmp_path: Path) -> None:
    """봇의 요청 폴더가 없으면 알리기만 하고, 링크나 파일이거나 쓸 수 없으면 문제다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    root = Path(on["ROBOFRAMEWORK_RETRAIN_DIR"])
    root.mkdir(mode=0o700)
    requests = root / "requests"
    assert look(on)["버튼의 요청 폴더"].state == "note"
    requests.mkdir(mode=0o700)
    assert look(on)["버튼의 요청 폴더"].state == "ok"
    os.chmod(requests, 0o500)
    assert look(on)["버튼의 요청 폴더"].state == "problem"
    requests.rmdir()
    requests.symlink_to(tmp_path / "gone")
    assert look(on)["버튼의 요청 폴더"].state == "problem"
    requests.unlink()
    requests.write_text("")
    assert look(on)["버튼의 요청 폴더"].state == "problem"


def test_install_refuses_a_service_left_by_a_cut_install(on: dict[str, str]) -> None:
    """까는 도중에 죽어 서비스의 파일만 남았어도 변수 없이 까는 것은 거절하고, 빼면 지워진다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    folder = schedule.unit_dir(on)
    folder.mkdir(parents=True)
    (folder / EVENING[1]).write_text("[Service]", encoding="utf-8")
    assert cli("install", without(on), FakeSystemctl())[0] == 2
    assert cli("uninstall", without(on), FakeSystemctl())[0] == 0 and list(folder.iterdir()) == []
    assert cli("install", without(on), FakeSystemctl())[0] == 0


def test_the_check_is_two_when_off_or_misplaced(on: dict[str, str]) -> None:
    """켜지 않았거나 자리가 틀렸거나 다른 예약의 이름이면 2다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    runner = FakeSystemctl()
    assert cli("check", without(on), runner, job="retrain")[0] == 2
    assert cli("check", {**on, "ROBOFRAMEWORK_RETRAIN_DIR": "here"}, runner, job="retrain")[0] == 2
    assert cli("check", on, runner, job="collect")[0] == 2
    assert runner.calls == []
