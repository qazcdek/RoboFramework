"""에이전트 예약(Deploy.md 18절): 단위 파일의 형식, 시각의 셈, 환경, 설치·멈춤·지우기, 부르기(계산 잠금을
쥐지도 만들지도 않음).

진짜 systemd에 설치하지 않는다. 임시 홈 폴더와 가짜 systemctl만 쓴다.

@doc: knowledge/semantic/design/Deploy.md#18-에이전트-예약
"""

import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from roboframework.agents.env import FORBIDDEN_ENV
from roboframework.agents.schedule import HOMEWORK_LOCK_NAME
from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services import agent_schedule as schedule
from roboframework.services.cli import main as cli_main
from roboframework.services.docker_cleanup import CommandResult
from roboframework.services.homework import COMPUTE_LOCK_NAME, ComputeLock

KST = dt.timezone(dt.timedelta(hours=9))


def kst(text: str) -> dt.datetime:
    """한국 시각의 datetime.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    return dt.datetime.fromisoformat(text).replace(tzinfo=KST)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """임시 홈 폴더 안의 폴더들과 Gemini 키만 든 따로의 에이전트 키 보관소.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    home = tmp_path / "home"
    places = {name: tmp_path / name for name in ("agents", "data", "journal", "screenings", "llm")}
    for folder in (home, *places.values()):
        folder.mkdir()
    (tmp_path / "homework").mkdir()
    research = tmp_path / "research.json"
    research.write_text("{}", encoding="utf-8")
    store = SecretPaths(key_file=tmp_path / "agentkeys" / "secrets.key",
                        store_file=tmp_path / "agentkeys" / "secrets.json")
    SecretStore(store).set("GEMINI_FREE_API_KEY", "not-a-real-key")
    return {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "ROBOFRAMEWORK_AGENTS_DIR": str(places["agents"]),
        "ROBOFRAMEWORK_DATA_DIR": str(places["data"]),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(places["journal"]),
        "ROBOFRAMEWORK_SCREENING_DIR": str(places["screenings"]),
        "ROBOFRAMEWORK_LLM_DIR": str(places["llm"]),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(research),
        "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE": str(store.key_file),
        "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(store.store_file),
    }


class FakeSystemctl:
    """부른 명령을 적고, 정한 하위 명령에서 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """

    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        if self.fail is not None and self.fail in args:
            return CommandResult(1, "", "Failed to connect to bus")
        if "show" in args:
            return CommandResult(0, "ActiveState=active\nNextElapseUSecRealtime=x\nResult=success\n", "")
        return CommandResult(0, "", "")


def units(env: dict[str, str]) -> dict[str, str]:
    """가짜 파이썬 경로와 저장소 폴더로 만든 단위 파일.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    return schedule.build_units(env, python="/venv/bin/python", working_dir=Path("/repo"))


def sections(text: str) -> dict[str, list[tuple[str, str]]]:
    """단위 파일을 절 → (키, 값) 목록으로 읽는다. 키=값이 아닌 줄이 있으면 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    found: dict[str, list[tuple[str, str]]] = {}
    current = None
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("["):
            current = line.strip("[]")
            found[current] = []
            continue
        key, _, value = line.partition("=")
        assert current is not None and key and value, line
        found[current].append((key, value))
    return found


# ── 단위 파일의 형식 ────────────────────────────────────────────────────


def test_unit_files_have_the_expected_sections_and_keys(env: dict[str, str]) -> None:
    """서비스와 타이머의 절과 키, KillMode, Persistent=false, 시간대. quiet는 Conflicts로 멈추지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    files = units(env)
    assert sorted(files) == sorted(schedule.unit_names())
    assert len(files) == 12
    for job in schedule.JOBS:
        service = dict(sections(files[job.service])["Service"])
        assert service["KillMode"] == "control-group"
        assert service["Type"] == "exec"
        assert service["ExecStart"] == f'"/venv/bin/python" -m roboframework.services agents run {job.name}'
        assert service["ExecStopPost"] == f'-"/venv/bin/python" -m roboframework.services agents ended {job.name}'
        assert service["RuntimeMaxSec"] == str(job.max_seconds)
        timer = sections(files[job.timer])
        calendars = [value for key, value in timer["Timer"] if key == "OnCalendar"]
        assert calendars == list(job.on_calendar())
        assert all(value.endswith(" Asia/Seoul") for value in calendars)
        assert dict(timer["Timer"])["Persistent"] == "false"
        assert dict(timer["Timer"])["Unit"] == job.service
        assert timer["Install"] == [("WantedBy", "timers.target")]
    quiet = sections(files["roboframework-agent-quiet.service"])
    assert "Conflicts" not in dict(quiet["Unit"])
    assert dict(quiet["Service"])["ExecStart"].endswith("agents quiet")
    assert "07:00:00" in files["roboframework-agent-quiet.timer"]


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not installed")
def test_systemd_reads_every_calendar() -> None:
    """systemd-analyze calendar가 모든 OnCalendar 값을 읽는다(설치하지 않음).

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    values = [value for job in schedule.JOBS for value in job.on_calendar()]
    done = subprocess.run(["systemd-analyze", "calendar", *values], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_values_are_escaped_and_bad_values_refused(env: dict[str, str]) -> None:
    """%는 %%로 쓰고, 따옴표나 상대 경로는 이름을 담은 오류다.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    env["ROBOFRAMEWORK_LLM_DIR"] = env["ROBOFRAMEWORK_LLM_DIR"] + "/100%"
    assert '/100%%"' in units(env)["roboframework-agent-collect.service"]
    env["ROBOFRAMEWORK_LLM_DIR"] = '/tmp/a"b'
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_LLM_DIR"):
        units(env)
    env["ROBOFRAMEWORK_LLM_DIR"] = "relative/llm"
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_LLM_DIR"):
        units(env)


# ── 시각의 셈 ────────────────────────────────────────────────────────────


def test_fire_times_follow_the_table() -> None:
    """예약표의 때.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    day = dt.date(2027, 1, 4)
    clock = {job.name: [f"{moment:%H:%M}" for moment in schedule.fire_times(job, day)] for job in schedule.JOBS}
    assert clock["collect"] == ["17:10", "19:10"]
    assert clock["convert"] == ["19:40"]
    assert clock["model"] == ["09:30", "20:30"]
    assert clock["trade"] == ["18:25"]  # 월요일
    assert clock["execute"] == ["00:05"] + [f"{hour}:05" for hour in range(10, 24)]


def test_no_time_falls_in_the_morning_or_market_hours() -> None:
    """01:00~10:00에는 휴장일의 모델 회차(09:30) 말고 어떤 때도 없고, 저녁의 셋은 막는 때에 걸리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    for job in schedule.JOBS:
        for moment in job.times:
            if (job.name, moment) == ("model", dt.time(9, 30)):
                assert schedule.blocked_reason(dt.datetime.combine(dt.date(2027, 1, 9), moment, KST), {}) is None
                continue
            assert not dt.time(1, 0) <= moment < dt.time(10, 0), (job.name, moment)
            assert schedule.blocked_reason(dt.datetime.combine(dt.date(2027, 1, 4), moment, KST), {}) is None \
                or job.name == "execute"


def test_execute_times_inside_market_hours_are_blocked_on_market_days() -> None:
    """개장일 장중과 매일 07:00~09:10은 막고, 휴장일과 주말의 장중 시각은 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    assert schedule.blocked_reason(kst("2027-01-04 10:05"), {}) == "market"
    assert schedule.blocked_reason(kst("2027-01-04 15:30"), {}) is None
    assert schedule.blocked_reason(kst("2027-01-09 10:05"), {}) is None  # 토요일
    holidays = {2027: frozenset({dt.date(2027, 1, 4)})}
    assert schedule.blocked_reason(kst("2027-01-04 10:05"), holidays) is None
    for text in ("2027-01-09 07:00", "2027-01-09 09:09", "2027-01-04 08:30"):
        assert schedule.blocked_reason(kst(text), {}) == "morning"
    assert schedule.blocked_reason(kst("2027-01-09 09:10"), {}) is None


def test_due_slot_skips_late_calls() -> None:
    """정한 때에서 20분 넘게 늦으면 부르지 않는다(놓친 회차를 몰아 돌지 않음).

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    collect = schedule.job_named("collect")
    assert schedule.due_slot(collect, kst("2027-01-04 17:10")) == kst("2027-01-04 17:10")
    assert schedule.due_slot(collect, kst("2027-01-04 17:29")) == kst("2027-01-04 17:10")
    assert schedule.due_slot(collect, kst("2027-01-04 17:30")) is None
    assert schedule.due_slot(collect, kst("2027-01-05 08:00")) is None  # 켜진 뒤의 몰아 돌기는 없다
    execute = schedule.job_named("execute")
    assert schedule.due_slot(execute, kst("2027-01-05 00:20")) == kst("2027-01-05 00:05")
    assert schedule.next_fires(collect, kst("2027-01-04 19:10")) == [
        kst("2027-01-05 17:10"), kst("2027-01-05 19:10"), kst("2027-01-06 17:10")]
    with pytest.raises(ValueError):
        schedule.job_named("nobody")


# ── 환경 ─────────────────────────────────────────────────────────────────


def test_units_hold_only_allowed_names(env: dict[str, str]) -> None:
    """단위 파일에는 허락한 이름만 들고 금지한 변수와 원래 키 저장소는 빠진다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    for name in FORBIDDEN_ENV:
        env[name] = "/somewhere"
    env["ROBOFRAMEWORK_SECRETS_KEY_FILE"] = "/main/secrets.key"
    env["ROBOFRAMEWORK_SECRETS_FILE"] = "/main/secrets.json"
    env["KIS_APP_KEY"] = "secret"
    files = units(env)
    for job in schedule.JOBS:
        names = [value.strip('"').split("=", 1)[0] for key, value in sections(files[job.service])["Service"]
                 if key == "Environment"]
        assert set(names) <= set(schedule.allowed_names(job))
        for forbidden in (*FORBIDDEN_ENV, "ROBOFRAMEWORK_SECRETS_KEY_FILE", "ROBOFRAMEWORK_SECRETS_FILE",
                          "KIS_APP_KEY"):
            assert forbidden not in names
    model = files["roboframework-agent-model.service"]
    assert "ROBOFRAMEWORK_JOURNAL_DIR" in model and "ROBOFRAMEWORK_DATA_DIR" not in model
    assert "ROBOFRAMEWORK_AGENTS_SECRETS_FILE" not in files["roboframework-agent-execute.service"]


def test_job_environment_maps_the_agent_store_for_collect(env: dict[str, str]) -> None:
    """수집은 에이전트 보관소를 원래 이름으로 바꿔 받고, 회차는 그대로 받는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    env["ROBOFRAMEWORK_TRADING_DIR"] = "/trading"
    child = schedule.job_environment(schedule.job_named("collect"), env)
    assert child["ROBOFRAMEWORK_SECRETS_FILE"] == env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]
    assert "ROBOFRAMEWORK_AGENTS_SECRETS_FILE" not in child
    assert "ROBOFRAMEWORK_TRADING_DIR" not in child
    model = schedule.job_environment(schedule.job_named("model"), env)
    assert model["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"] == env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]
    assert "ROBOFRAMEWORK_SECRETS_FILE" not in model


def test_check_environment_refuses_missing_and_wrong(env: dict[str, str], tmp_path: Path) -> None:
    """없는 변수, 다른 숙제 폴더, Gemini 밖의 키가 든 보관소는 오류다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    schedule.check_environment(env)
    broken = dict(env)
    del broken["ROBOFRAMEWORK_RESEARCH_SETTINGS"]
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_RESEARCH_SETTINGS"):
        schedule.check_environment(broken)
    other = dict(env, ROBOFRAMEWORK_HOMEWORK_DIR=str(tmp_path / "elsewhere"))
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_HOMEWORK_DIR"):
        schedule.check_environment(other)
    schedule.check_environment(dict(env, ROBOFRAMEWORK_HOMEWORK_DIR=str(tmp_path / "homework")))
    SecretStore(SecretPaths(key_file=Path(env["ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE"]),
                            store_file=Path(env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]))).set("KIS_APP_KEY", "x")
    with pytest.raises(ValueError, match="allowed LLM key names"):
        schedule.check_environment(env)


# ── 설치, 멈춤, 지우기 ───────────────────────────────────────────────────


def cli(action: str, env: dict[str, str], runner: FakeSystemctl, **options: object) -> tuple[int, list[str]]:
    """가짜 systemctl로 run_cli를 부르고 종료 코드와 출력 줄을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    lines: list[str] = []
    code = schedule.run_cli(action, environ=env, runner=runner, say=lines.append, python="/venv/bin/python",
                            working_dir=Path("/repo"), platform="linux", **options)  # type: ignore[arg-type]
    return code, lines


def test_dry_run_writes_nothing_and_calls_nothing(env: dict[str, str]) -> None:
    """미리 보기는 파일을 쓰지 않고 systemctl을 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    runner = FakeSystemctl()
    code, lines = cli("install", env, runner, dry_run=True, as_json=True)
    assert code == 0
    assert runner.calls == []
    report = json.loads(lines[0])
    assert sorted(report["files"]) == sorted(schedule.unit_names())
    assert report["commands"][1][:5] == ["systemctl", "--user", "enable", "--now", "roboframework-agent-collect.timer"]
    assert not (Path(env["HOME"]) / ".config").exists()


def test_install_writes_private_units_and_enables_timers(env: dict[str, str]) -> None:
    """설치는 주인만 읽는 단위를 쓰고 타이머를 켜며, 멈추기와 지우기는 이 도구의 단위만 다룬다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    folder = Path(env["HOME"]) / ".config" / "systemd" / "user"
    folder.mkdir(parents=True)
    (folder / "other.service").write_text("mine", encoding="utf-8")
    runner = FakeSystemctl()
    code, _ = cli("install", env, runner)
    assert code == 0
    for name in schedule.unit_names():
        assert (folder / name).stat().st_mode & 0o777 == 0o600
    assert runner.calls == [["systemctl", "--user", "daemon-reload"],
                            ["systemctl", "--user", "enable", "--now", *schedule.timer_names()]]
    code, _ = cli("stop", env, runner)
    assert code == 0
    assert runner.calls[-1][:3] == ["systemctl", "--user", "stop"]
    code, _ = cli("uninstall", env, runner)
    assert code == 0
    assert sorted(path.name for path in folder.iterdir()) == ["other.service"]


def test_failed_install_rolls_back(env: dict[str, str]) -> None:
    """systemctl이 실패하면 쓴 파일을 지우고 1이다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    runner = FakeSystemctl(fail="enable")
    code, lines = cli("install", env, runner)
    assert code == 1
    folder = Path(env["HOME"]) / ".config" / "systemd" / "user"
    assert list(folder.iterdir()) == []
    assert "Failed to connect" in lines[-1]


def test_bad_environment_is_two_and_calls_nothing(env: dict[str, str]) -> None:
    """틀린 환경은 2이고 아무것도 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    del env["ROBOFRAMEWORK_AGENTS_DIR"]
    runner = FakeSystemctl()
    code, lines = cli("install", env, runner)
    assert code == 2 and runner.calls == []
    assert "ROBOFRAMEWORK_AGENTS_DIR" in lines[0]


def test_status_reports_without_changing(env: dict[str, str]) -> None:
    """상태 보기는 다음 때와 systemd의 값, 계산 잠금을 적고 show만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    runner = FakeSystemctl()
    code, lines = cli("status", env, runner, as_json=True, now=kst("2027-01-04 18:00"))
    assert code == 0
    report = json.loads(lines[0])
    assert report["installed"] is False
    assert report["compute_lock"].startswith("파일이 없음")
    assert report["executor_closed"] is None
    collect = report["jobs"][0]
    assert collect["next"][0] == "2027-01-04T19:10:00+09:00"
    assert collect["timer"]["ActiveState"] == "active"
    assert all(call[2] == "show" for call in runner.calls)


def test_cli_parses_the_agents_command(env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    """명령줄이 agents를 해석한다(미리 보기라 systemctl을 부르지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    assert cli_main(["agents", "install", "--dry-run", "--json"], environ=env) == 0
    assert schedule.UNIT_PREFIX in capsys.readouterr().out


# ── 운용 제안 회차 ───────────────────────────────────────────────────────


def test_trade_round_runs_once_a_week_away_from_the_others(env: dict[str, str]) -> None:
    """월요일 18:25에 한 번이고, 한도까지 돌아도 수집, 모델 회차, 저녁 일봉, 07:00~09:10, 장중에 걸리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    trade = schedule.job_named("trade")
    assert trade.on_calendar() == ("Mon *-*-* 18:25:00 Asia/Seoul",)
    week = [dt.date(2027, 1, 4) + dt.timedelta(days=number) for number in range(7)]
    (start,) = [moment for day in week for moment in schedule.fire_times(trade, day)]
    assert start == kst("2027-01-04 18:25")
    assert schedule.next_fires(trade, start, 2) == [kst("2027-01-11 18:25"), kst("2027-01-18 18:25")]
    assert schedule.due_slot(trade, kst("2027-01-05 18:25")) is None
    slack = dt.timedelta(minutes=2)  # AccuracySec 1분과 TimeoutStopSec 60초
    end = start + dt.timedelta(seconds=trade.max_seconds) + slack
    for name in ("collect", "convert", "model"):
        job = schedule.job_named(name)
        for moment in schedule.fire_times(job, week[0]):
            assert end <= moment or moment + dt.timedelta(seconds=job.max_seconds) + slack <= start, (name, moment)
    assert end <= kst("2027-01-04 20:30")  # 저녁 일봉
    assert start - kst("2027-01-04 18:10") >= dt.timedelta(minutes=15)  # 재학습 설계가 잡아 둔 때(10여 분)
    for holidays in ({}, {2027: frozenset({week[0]})}):
        assert schedule.blocked_reason(start, holidays) is None


def test_trade_round_gets_only_its_folders(env: dict[str, str]) -> None:
    """설치와 부르기 모두 에이전트, 시도 기록, LLM 폴더와 에이전트 키 보관소만 준다. 매매 관문, 확인 장부, 자료, 운용
    시도, 휴장일, 원래 키 저장소, 금지한 변수는 설치하는 셸과 서비스의 환경에 있어도 주지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.env import BASE_ENV, TRUSTED_ONLY_ENV

    given = {"ROBOFRAMEWORK_AGENTS_DIR", "ROBOFRAMEWORK_JOURNAL_DIR", "ROBOFRAMEWORK_LLM_DIR",
             "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE", "ROBOFRAMEWORK_AGENTS_SECRETS_FILE"}
    trade = schedule.job_named("trade")
    env |= {name: f"/kept/{name.lower()}" for name in (
        *TRUSTED_ONLY_ENV, *FORBIDDEN_ENV, "ROBOFRAMEWORK_ALLOCATION_DIR", "ROBOFRAMEWORK_MARKET_HOLIDAYS",
        "ROBOFRAMEWORK_SECRETS_KEY_FILE", "ROBOFRAMEWORK_SECRETS_FILE", "KIS_APP_KEY", "GEMINI_API_KEY")}
    env["ROBOFRAMEWORK_RETRAIN_SWAP"] = "auto"  # 이 둘의 값만 받는다
    assert set(schedule.allowed_names(trade)) == {*BASE_ENV, *given}
    text = units(env)[trade.service]
    assert "RETRAIN" not in text
    assert "/kept/" not in text and all(f'"{name}=' in text for name in given)
    child = schedule.job_environment(trade, env)
    assert set(child) - set(BASE_ENV) == given and "/kept/" not in " ".join(child.values())


def test_real_trade_round_rests_without_failing(env: dict[str, str]) -> None:
    """진짜 회차를 자식으로 부른다. 꺼져 있거나 고정한 목록이 없으면(`lists_missing`) 종료 코드 0이라 단위가 실패로 남지
    않고, 까닭은 건너뛴 회차의 기록에만 적힌다. LLM은 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    agents = Path(env["ROBOFRAMEWORK_AGENTS_DIR"])
    for settings, reason in (("false", "off"), ("true", "lists_missing")):
        (agents / "agents.toml").write_text(f"[enable]\ntrade_agent = {settings}\n", encoding="utf-8")
        code = schedule.run_cli("run", job="trade", environ=env, now=kst("2027-01-04 18:26"), say=lambda _: None)
        lines = (agents / "runs" / "trade" / "skipped.jsonl").read_text(encoding="utf-8").splitlines()
        assert code == 0 and json.loads(lines[-1])["reason"] == reason
    spent = [path for path in Path(env["ROBOFRAMEWORK_LLM_DIR"]).rglob("*") if path.is_file()]
    assert spent == []


def test_model_agent_without_a_fixed_layer1_is_told(env: dict[str, str], tmp_path: Path) -> None:
    """모델 에이전트를 켰거나 켤 준비를 했는데 1층 번호가 없거나 틀리면 install과 status가 알린다. 막지는 않는다.
    번호가 있거나 켜지 않았으면 아무 말도 없고, 번호는 어느 단위와 회차의 환경에도 들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    name = "ROBOFRAMEWORK_TARGETS_ATTEMPT"

    def told(environ: dict[str, str]) -> list[str]:
        code, lines = cli("install", environ, FakeSystemctl(), dry_run=True)
        assert code == 0
        shown = [line.removeprefix("# ") for line in lines if name in line]
        _, (text,) = cli("install", environ, FakeSystemctl(), dry_run=True, as_json=True)
        assert ([json.loads(text)["layer1_notice"]] if shown else []) == shown
        _, (state,) = cli("status", environ, FakeSystemctl())
        assert (name in state) == bool(shown)
        assert not any(name in text for text in units(environ).values())
        assert not any(name in schedule.job_environment(job, environ) for job in schedule.JOBS)
        return shown

    assert told(env) == []
    settings = Path(env["ROBOFRAMEWORK_AGENTS_DIR"]) / "agents.toml"
    settings.write_text("[enable]\nmodel_agent = true\n", encoding="utf-8")
    (line,) = told(env)
    assert line.startswith("warning: the model agent is on but ROBOFRAMEWORK_TARGETS_ATTEMPT is not set")
    (line,) = told({**env, name: "top"})
    assert "must be a positive whole number" in line
    assert told({**env, name: "33"}) == told({**env, name: "none"}) == []
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and any(name in line for line in lines) and lines[-1].startswith("installed 12 units")

    settings.write_text("[enable]\nmodel_agent = false\n", encoding="utf-8")
    assert told(env) == []
    (line,) = told({**env, "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR": str(tmp_path / "confirmations")})
    assert "is being prepared" in line


def _install_before_trade(env: dict[str, str]) -> Path:
    # 이 예약을 더하기 앞의 판으로 설치한 컴퓨터.
    assert cli("install", env, FakeSystemctl())[0] == 0
    folder = schedule.unit_dir(env)
    for name in ("service", "timer"):
        (folder / f"{schedule.UNIT_PREFIX}trade.{name}").unlink()
    return folder


def test_a_computer_without_the_trade_timer_works_as_before(env: dict[str, str]) -> None:
    """더하기 앞에 설치했거나 설치하지 않은 컴퓨터에서는 멈춤, quiet, 지우기가 그 이름을 systemctl에 주지 않는다. 없는
    단위의 이름이 있으면 systemctl이 실패하기 때문이다. 상태는 설치됨으로 두고 빠진 것을 알린다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    for installed in (False, True):
        if installed:
            _install_before_trade(env)
        runner = FakeSystemctl()
        assert cli("stop", env, runner)[0] == 0
        assert cli("quiet", env, runner, now=kst("2027-01-04 07:01"))[0] == 0
        assert cli("uninstall", env, runner)[0] == 0
        assert len(runner.calls) == 5 and not any("trade" in word for call in runner.calls for word in call)
    _install_before_trade(env)
    _, (text,) = cli("status", env, FakeSystemctl())
    assert "에이전트 예약: 설치됨" in text
    (line,) = [line for line in text.splitlines() if "단위 파일이 없음" in line]
    assert line.startswith("  trade: 매주 월 18:25")


def test_installed_trade_timer_is_stopped_and_removed(env: dict[str, str]) -> None:
    """설치했으면 켜기, 멈춤, quiet, 지우기가 운용 회차도 다루고 파일이 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    timer, service = "roboframework-agent-trade.timer", "roboframework-agent-trade.service"
    runner = FakeSystemctl()
    assert cli("install", env, runner)[0] == 0 and timer in runner.calls[-1]
    assert "단위 파일이 없음" not in cli("status", env, FakeSystemctl())[1][0]
    assert cli("stop", env, runner)[0] == 0 and {timer, service} <= set(runner.calls[-1])
    assert cli("quiet", env, runner, now=kst("2027-01-04 07:01"))[0] == 0 and service in runner.calls[-1]
    assert cli("uninstall", env, runner)[0] == 0
    assert timer in runner.calls[-3] and service in runner.calls[-2]
    assert list(schedule.unit_dir(env).iterdir()) == []


def test_failed_upgrade_turns_off_only_the_new_timer(env: dict[str, str]) -> None:
    """이미 설치한 컴퓨터에서 다시 설치하다 실패하면 새로 생긴 타이머만 끄고 지우며, 있던 단위는 앞의 내용 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    folder = _install_before_trade(env)
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    env["LANG"] = "ko_KR.UTF-8"
    runner = FakeSystemctl(fail="enable")
    assert cli("install", env, runner)[0] == 1
    assert ["systemctl", "--user", "disable", "--now", "roboframework-agent-trade.timer"] in runner.calls
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


# ── 1층 확인 장부의 폴더 ─────────────────────────────────────────────────

NAMES = "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"
ATTEMPT = "ROBOFRAMEWORK_TARGETS_ATTEMPT"


def test_install_makes_the_empty_ledger_folder_once(env: dict[str, str], tmp_path: Path) -> None:
    """없으면 권한 700의 빈 폴더를 만들고, 모델 회차의 점검이 그것을 '확인한 것이 없음'으로 읽는다. 다시 설치해도 그대로다.
    변수는 모델 회차의 단위에만 든다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.model_round import check_round

    ledger = tmp_path / "confirmations"
    env[ATTEMPT] = "33"  # 1층 번호의 알림(13.7.3)은 여기서 보지 않는다.
    env[NAMES] = str(ledger)
    before = os.umask(0o022)
    try:
        code, lines = cli("install", env, FakeSystemctl())
    finally:
        os.umask(before)
    assert code == 0 and "made, empty" in lines[0]
    assert ledger.stat().st_mode & 0o777 == 0o700 and list(ledger.iterdir()) == []
    shown = check_round(enabled=False, journal_dir=Path(env["ROBOFRAMEWORK_JOURNAL_DIR"]), confirmation_dir=ledger)
    assert shown["ready"] is True and shown["confirmation_names"] == "empty" and shown["confirmed"] == 0

    made = ledger.stat()
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and "left as it is" in lines[0] and not any("warning" in line for line in lines)
    assert (ledger.stat().st_ino, ledger.stat().st_mtime_ns) == (made.st_ino, made.st_mtime_ns)
    cli("uninstall", env, FakeSystemctl())
    assert ledger.is_dir()

    files = units(env)
    assert [name for name, text in files.items() if NAMES in text] == ["roboframework-agent-model.service"]
    assert f'Environment="{NAMES}={ledger}"' in files["roboframework-agent-model.service"]
    for job in schedule.JOBS:
        assert (NAMES in schedule.job_environment(job, env)) is (job.name == "model")


def test_existing_ledger_is_not_changed_and_a_wide_mode_is_told(env: dict[str, str], tmp_path: Path) -> None:
    """이미 있는 폴더는 내용과 권한을 바꾸지 않고, 권한이 넓으면 까닭과 고치는 명령을 알리고 설치를 이어 간다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    ledger = tmp_path / "confirmations"
    ledger.mkdir()
    ledger.chmod(0o755)
    record = ledger / ("a" * 64 + ".json")
    record.write_text("{}", encoding="utf-8")
    env[ATTEMPT] = "33"  # 1층 번호의 알림(13.7.3)은 여기서 보지 않는다.
    env[NAMES] = str(ledger)
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and lines[-1].startswith("installed 12 units")
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "mode 755" in warning and f"chmod 700 {ledger}" in warning
    assert ledger.stat().st_mode & 0o777 == 0o755
    assert [path.name for path in ledger.iterdir()] == [record.name] and record.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한과 상관없이 읽는다")
@pytest.mark.parametrize("closed", ["confirmations", "."])
def test_unreadable_ledger_is_told(env: dict[str, str], tmp_path: Path, closed: str) -> None:
    """있는 폴더나 그 위 폴더를 읽을 수 없으면 회차가 쉴 까닭을 알리고, 바꾸지 않고 설치를 이어 간다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    ledger = tmp_path / "keep" / "confirmations"
    ledger.mkdir(parents=True, mode=0o700)
    shut = (tmp_path / "keep" / closed).resolve()
    env[ATTEMPT] = "33"  # 1층 번호의 알림(13.7.3)은 여기서 보지 않는다.
    env[NAMES] = str(ledger)
    shut.chmod(0)
    try:
        dry, shown = cli("install", env, FakeSystemctl(), dry_run=True, as_json=True)
        code, lines = cli("install", env, FakeSystemctl())
        assert shut.stat().st_mode & 0o777 == 0
    finally:
        shut.chmod(0o700)
    assert dry == code == 0 and lines[-1].startswith("installed 12 units")
    for told in (json.loads(shown[0])["confirmation_ledger"], lines):
        (warning,) = [line for line in told if line.startswith("warning:")]
        assert "PermissionError" in warning and "confirmation_names_unreadable" in warning
    assert list(ledger.iterdir()) == []


@pytest.mark.parametrize("folder", ["llm", "screenings", "journal", "data", "allocations"])
@pytest.mark.parametrize("way", ["same", "inside", "above", "link", "linked_folder"])
def test_ledger_in_a_folder_the_rounds_get_is_refused(
    env: dict[str, str], tmp_path: Path, folder: str, way: str
) -> None:
    """회차가 받는 폴더와 같음, 안에 듦, 담음, 링크로 닿음(장부 쪽이든 그 폴더 쪽이든)은 겹치는 변수의 이름과 함께 2다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    names = {"llm": "ROBOFRAMEWORK_LLM_DIR", "screenings": "ROBOFRAMEWORK_SCREENING_DIR",
             "journal": "ROBOFRAMEWORK_JOURNAL_DIR", "data": "ROBOFRAMEWORK_DATA_DIR",
             "allocations": "ROBOFRAMEWORK_ALLOCATION_DIR"}
    outer = tmp_path / "outer"
    place = outer / folder
    place.mkdir(parents=True)
    env[names[folder]] = str(place)
    ledger = {"same": place, "inside": place / "ledger", "above": outer, "link": tmp_path / "way" / "ledger",
              "linked_folder": place / "ledger"}[way]
    if way == "link":
        (tmp_path / "way").symlink_to(place)
    if way == "linked_folder":
        (tmp_path / "alias").symlink_to(place)
        env[names[folder]] = str(tmp_path / "alias")
    env[NAMES] = str(ledger)
    runner = FakeSystemctl()
    code, lines = cli("install", env, runner)
    assert code == 2 and names[folder] in lines[-1] and NAMES in lines[-1] and runner.calls == []
    assert not (Path(env["HOME"]) / ".config").exists() and list(place.iterdir()) == []


def test_ledger_next_to_the_other_folders_is_fine(env: dict[str, str], tmp_path: Path) -> None:
    """나란히 둔 자리와, 이름의 앞부분만 같은 자리는 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    for name in ("confirmations", "journal-confirmations", "data2"):
        env[NAMES] = str(tmp_path / name)
        assert cli("install", env, FakeSystemctl())[0] == 0 and (tmp_path / name).is_dir()


def test_dry_run_only_tells_about_the_ledger(env: dict[str, str], tmp_path: Path) -> None:
    """미리 보기는 폴더를 만들지 않고 할 일만 적는다. 변수가 없으면 칸도 줄도 없다(이 기능 전과 같은 출력).

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    (tmp_path / "agents" / "control").mkdir(mode=0o700)  # control/을 만든다는 줄은 여기서 보지 않는다.
    _, lines = cli("install", env, FakeSystemctl(), dry_run=True, as_json=True)
    assert list(json.loads(lines[0])) == ["unit_dir", "files", "commands"]
    _, lines = cli("install", env, FakeSystemctl(), dry_run=True)
    assert len(lines) == 13 and not any("ledger" in line for line in lines)
    _, lines = cli("install", env, FakeSystemctl())
    assert len(lines) == 1

    env[NAMES] = str(tmp_path / "confirmations")
    _, lines = cli("install", env, FakeSystemctl(), dry_run=True, as_json=True)
    assert "would be made" in json.loads(lines[0])["confirmation_ledger"][0]
    _, lines = cli("install", env, FakeSystemctl(), dry_run=True)
    assert any("would be made" in line for line in lines)
    assert not (tmp_path / "confirmations").exists()


@pytest.mark.parametrize("place", ["agents/ledger", "agents", "", "missing/ledger", "file", "link"])
def test_wrong_ledger_place_is_refused_before_anything(env: dict[str, str], tmp_path: Path, place: str) -> None:
    """에이전트 폴더와 겹침(안, 같음, 위), 위 폴더가 없음, 폴더가 아님은 2이고 아무것도 쓰거나 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    (tmp_path / "file").write_text("", encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "nowhere")
    env[NAMES] = str(tmp_path / place)
    runner = FakeSystemctl()
    code, lines = cli("install", env, runner)
    assert code == 2 and NAMES in lines[-1] and runner.calls == []
    assert not (Path(env["HOME"]) / ".config").exists()
    assert list((tmp_path / "agents").iterdir()) == [] and not (tmp_path / "missing").exists()


def test_documented_check_command_drops_every_forbidden_name() -> None:
    """Deploy.md의 점검 명령은 금지한 변수를 하나도 빠뜨리지 않고 뺀다(남으면 점검이 거절한다).

    @doc: knowledge/semantic/design/Deploy.md#187-켜는-차례
    """
    text = (Path(__file__).parents[4] / "knowledge/semantic/design/Deploy.md").read_text(encoding="utf-8")
    from roboframework.agents.env import TRUSTED_ONLY_ENV

    blocks = text.split("uv run --env-file .env env -u")[1:]
    # 모델 회차는 확인 장부의 이름을 읽고, 운용 회차는 확인 장부도 매매 관문도 받지 않는다.
    for module, names in (("model_round", set(FORBIDDEN_ENV)), ("trade_round", {*FORBIDDEN_ENV, *TRUSTED_ONLY_ENV})):
        (command,) = [block.split("python -m", 1)[0] for block in blocks if f"{module} --check" in block.split("```", 1)[0]]
        words = ("-u " + command).replace("\\", " ").split()
        # 1층 번호(13.7.3), 2층 확인 장부(17.4), 가리키는 파일(13.7.5)도 뺀다. 금지한 변수의 목록에 들기 앞이든 뒤든 맞다.
        expected = {*names, ATTEMPT, "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR", "ROBOFRAMEWORK_POLICY_POINTER"}
        assert {words[at + 1] for at, word in enumerate(words) if word == "-u"} == expected


# ── 부르기(잠금은 실행기 혼자 쥔다) ───────────────────────────────────────────────────


class Spawned:
    """가짜 자식: 받은 인자와 환경을 적고, 띄운 때 남(숙제)이 계산 잠금을 쥐고 있었는지 보고 7로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """

    def __init__(self, lock: Path | None = None) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.lock = lock
        self.lock_was_held: bool | None = None

    def __call__(self, argv: Sequence[str], child_env: dict[str, str]) -> int:
        self.calls.append((list(argv), dict(child_env)))
        if self.lock is not None:
            self.lock_was_held = ComputeLock(self.lock.parent).held_by_other()
        return 7


def run(name: str, env: dict[str, str], now: str, spawn: Spawned) -> tuple[int, list[str]]:
    """가짜 자식으로 run_job을 부른다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    lines: list[str] = []
    code = schedule.run_job(name, env, now=kst(now), spawn=spawn, python="/venv/bin/python", say=lines.append)
    return code, lines


def test_run_passes_the_child_code_and_a_fresh_environment(env: dict[str, str]) -> None:
    """자식의 종료 코드로 끝나고 자식 환경에 금지한 변수가 없다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    env["ROBOFRAMEWORK_HOLDOUT_DIR"] = "/holdout"
    spawn = Spawned()
    code, _ = run("convert", env, "2027-01-04 19:41", spawn)
    assert code == 7
    argv, child = spawn.calls[0]
    assert argv == ["/venv/bin/python", "-m", "roboframework.agents.convert"]
    assert "ROBOFRAMEWORK_HOLDOUT_DIR" not in child


def test_run_skips_late_and_blocked(env: dict[str, str]) -> None:
    """늦은 부르기와 막는 때는 건너뛰고 0이다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    spawn = Spawned()
    assert run("collect", env, "2027-01-05 08:00", spawn) == (0, [
        "skipped: late (no collect time within 20 minutes)"])
    assert run("execute", env, "2027-01-04 10:06", spawn) == (0, ["skipped: blocked (market)"])
    assert spawn.calls == []


def test_run_never_holds_or_makes_the_compute_lock(env: dict[str, str], tmp_path: Path) -> None:
    """부르는 명령은 어느 요일에도 계산 잠금을 쥐지도 만들지도 않는다. 숙제가 쥐고 있어도 실행기를 띄운다
    (쥘지는 실행기가 본다).

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    lock = tmp_path / "homework" / COMPUTE_LOCK_NAME
    for moment in ("2027-01-04 21:05", "2027-01-09 00:05", "2027-01-09 12:05"):
        spawn = Spawned()
        assert run("execute", env, moment, spawn)[0] == 7
        assert not lock.exists()
    holder = ComputeLock(lock.parent)
    holder.ensure()
    assert holder.acquire()
    try:
        spawn = Spawned(lock)
        assert run("execute", env, "2027-01-09 00:05", spawn)[0] == 7
        assert spawn.lock_was_held is True
    finally:
        holder.release()


def test_model_runs_at_20_30_on_market_days_and_09_30_on_holidays(env: dict[str, str], tmp_path: Path) -> None:
    """모델 회차는 개장일 20:30, 휴장일(주말 포함) 09:30에만 돌고 휴장일 파일을 받는다.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-01-05"]}), encoding="utf-8")
    env["ROBOFRAMEWORK_MARKET_HOLIDAYS"] = str(holidays)
    spawn = Spawned()
    assert run("model", env, "2027-01-04 20:31", spawn)[0] == 7
    assert spawn.calls[0][1]["ROBOFRAMEWORK_MARKET_HOLIDAYS"] == str(holidays)
    assert run("model", env, "2027-01-04 09:31", spawn) == (0, [
        "skipped: day (the 09:30 model time is for another kind of day)"])
    assert run("model", env, "2027-01-05 20:31", spawn)[1][0].startswith("skipped: day")
    assert run("model", env, "2027-01-05 09:31", spawn)[0] == 7
    assert run("model", env, "2027-01-09 09:31", spawn)[0] == 7
    assert len(spawn.calls) == 3


def test_late_quiet_stops_nothing(env: dict[str, str]) -> None:
    """07:00의 quiet는 제때면 서비스들만 멈추고, 20분 넘게 늦으면 아무것도 멈추지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    runner = FakeSystemctl()
    code, lines = cli("quiet", env, runner, now=kst("2027-01-04 07:01"))
    assert code == 0 and lines == [schedule.QUIET_LINE]
    assert runner.calls == [["systemctl", "--user", "stop", *(job.service for job in schedule.JOBS if job.name != "trade")]]
    late = FakeSystemctl()
    code, lines = cli("quiet", env, late, now=kst("2027-01-04 07:21"))
    assert code == 0 and lines[0].startswith("skipped: late")
    assert late.calls == []


def test_status_shows_why_the_executor_keeps_resting(env: dict[str, str], tmp_path: Path) -> None:
    """실행기가 숙제 때문에 이어서 쉬면(`homework_lock_missing` 등) 상태에 까닭과 이어진 수를 보인다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    record = tmp_path / "agents" / "runs" / "execute" / "closed.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text("".join(json.dumps({"at": f"2027-01-0{day}T00:05:00+09:00", "reason": reason}) + "\n"
                              for day, reason in ((1, "homework_wanted"), (2, "homework_lock_missing"),
                                                  (3, "homework_lock_missing"))), encoding="utf-8")
    code, lines = cli("status", env, FakeSystemctl(), now=kst("2027-01-04 18:00"))
    assert code == 0
    assert any("숙제 잠금 파일이 없음 (2번 이어서" in line for line in lines)


def test_install_makes_the_control_folder_of_a_new_agents_folder(env: dict[str, str]) -> None:
    """설치가 아직 쓴 적이 없는 에이전트 폴더에 `control/`을 700으로 만든다. 미리 보기는 만들지 않고, 다시 설치하면 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.paths import AgentPaths

    env[ATTEMPT] = "33"
    agents = Path(env["ROBOFRAMEWORK_AGENTS_DIR"])
    code, lines = cli("install", env, FakeSystemctl(), dry_run=True)
    assert code == 0 and any("control: would be made" in line for line in lines) and list(agents.iterdir()) == []
    before = os.umask(0)
    try:
        code, lines = cli("install", env, FakeSystemctl())
    finally:
        os.umask(before)
    assert code == 0 and any("control: made, mode 700" in line for line in lines)
    assert (agents / "control").stat().st_mode & 0o777 == 0o700 and not AgentPaths(agents).stopped()
    (agents / "control" / "STOP").touch()
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and len(lines) == 1 and AgentPaths(agents).stopped()


def test_install_does_not_make_a_lost_control_folder(env: dict[str, str]) -> None:
    """쓰던 폴더에서 `control/`이 사라졌으면 만들지 않고 경고한다(멈춘 채). 권한이 다르면 경고하고, 링크나 파일이면 2다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.paths import AgentPaths

    env[ATTEMPT] = "33"
    agents = Path(env["ROBOFRAMEWORK_AGENTS_DIR"])
    control = agents / "control"
    (agents / "cards").mkdir()
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and any(line.startswith("warning:") and "is missing" in line for line in lines)
    assert not control.exists() and AgentPaths(agents).stopped()

    control.mkdir()
    control.chmod(0o755)
    code, lines = cli("install", env, FakeSystemctl())
    assert code == 0 and any("has mode 755" in line for line in lines) and control.stat().st_mode & 0o777 == 0o755
    control.rmdir()
    control.symlink_to(agents / "cards")
    assert cli("install", env, FakeSystemctl())[0] == 2
    control.unlink()
    control.touch()
    runner = FakeSystemctl()
    assert cli("install", env, runner)[0] == 2 and runner.calls == []


def test_units_end_the_whole_group_when_the_executor_dies(env: dict[str, str]) -> None:
    """실행기(자식)만 죽어도 부르는 명령이 끝나 단위가 멈추고, KillMode=control-group이라 남은 손자까지
    SIGTERM, TimeoutStopSec 뒤 SIGKILL로 끝난다. 그것을 막는 설정(ExitType=cgroup, SendSIGKILL=no,
    KillMode=process/none, RemainAfterExit)이 없다.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    files = units(env)
    for job in schedule.JOBS:
        service = dict(sections(files[job.service])["Service"])
        assert service["KillMode"] == "control-group"
        assert service["TimeoutStopSec"] == "60s"
        assert service.get("ExitType", "main") == "main"
        assert service.get("SendSIGKILL", "yes") == "yes"
        assert "RemainAfterExit" not in service


def test_lock_name_matches_the_executor() -> None:
    """잠금 파일의 이름이 실행기의 것과 같다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    assert COMPUTE_LOCK_NAME == HOMEWORK_LOCK_NAME


def test_spawn_child_returns_the_exit_code(tmp_path: Path) -> None:
    """자식의 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    code = schedule.spawn_child(["/bin/sh", "-c", "exit 3"], {"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    assert code == 3


def test_compute_lock_is_exclusive_across_opens(tmp_path: Path) -> None:
    """다른 열기끼리 잠금이 배타적이고 풀면 다시 쥘 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    first, second = ComputeLock(tmp_path), ComputeLock(tmp_path)
    assert first.acquire()
    assert not second.acquire()
    first.release()
    descriptor = os.open(tmp_path / COMPUTE_LOCK_NAME, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(descriptor)
