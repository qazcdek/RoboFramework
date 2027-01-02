"""실전 매매 서비스의 구성을 지어낸 폴더와 키로 진짜 Docker에서 띄우고 멈춘다. 밖으로 나가는 길이 없는 네트워크만 쓴다.

이미지는 만들지 않는다. 일반 시험은 시험용 이미지(`:it`)에 지금 코드를 읽기 전용으로 붙인다. 배포 후보 시험은
이미지에 설치된 코드로만 두 계좌 구성을 확인한다. 프로젝트의 이름은 무작위다.
가짜 시계의 시험은 `RF_IT_FAKETIME`이 libfaketime.so.1의 자리를 가리킬 때만 돈다. 띄울 이미지에는 넣지 않는다.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.allocation import KisCostModel
from roboframework.backtest import ResearchSettings
from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services.live_start import write_watch
from roboframework.services.secret_split import LIVE_ORDER_NAMES
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_guard import NO_PERMIT
from roboframework.trading.live_ledger import open_ledger
from roboframework.trading.live_permit import record_account
from tests.integration.test_compose import TEST_IMAGES, TRADING_FILE, _host_user, _project_name, run_docker

ROOT = Path(__file__).resolve().parents[2]
LIVE_FILE = ROOT / "deploy" / "compose.trading-live.yaml"
FAKETIME = os.environ.get("RF_IT_FAKETIME", "")
IMAGES = {
    "ROBOFRAMEWORK_LIVE_GPU_IMAGE": TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"],
    "ROBOFRAMEWORK_LIVE_COLLECTION_IMAGE": TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"],
}
FOLDERS = {
    "TRADING_DIR": "account", "TELEGRAM_DIR": "telegram", "LIVE_LEDGER_DIR": "ledger", "LIVE_POLICY_POINTER": "live-account",
    "DATA_DIR": "data", "TARGETS_DIR": "targets", "RISK_DIR": "risk", "LIVE_HALT_DIR": "halt", "LIVE_PERMIT_DIR": "permit",
    "RETRAIN_DIR": "retrain", "JOURNAL_DIR": "attempts", "ALLOCATION_DIR": "allocations", "CONFIRMATION_DIR": "confirmations",
    "PORTFOLIO_CONFIRMATION_DIR": "portfolio-confirmations", "HOLDOUT_DIR": "holdouts", "EXPERIMENTS_DIR": "experiments",
    "TARGETS_MODELS_DIR": "models",
}  # fmt: skip
DAY = "2027-03-02"
SECRET = "made-up-value-1234"


class Live:
    """지어낸 자리들과 그것으로 띄우는 프로젝트 하나.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """

    def __init__(self, root: Path) -> None:
        self.root, self.name = root, _project_name()
        for name in FOLDERS.values():
            (root / name).mkdir(mode=0o700)
        (root / "data" / "services").mkdir()
        (root / "data" / "services" / "token.json").write_text(SECRET)
        (root / "risk" / "halt").mkdir()
        (root / "risk" / "risk.toml").write_text('halt_file = "halt/HALT"\nmax_order_value = "1000000"\n')
        (root / "holidays.json").write_text(json.dumps({"2026": [], "2027": []}))
        settings = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal(10_000_000), calibrated_architectures=())
        (root / "research.json").write_text(settings.to_json())
        self.env = {
            **{f"ROBOFRAMEWORK_{name}": str(root / folder) for name, folder in FOLDERS.items()}, **IMAGES,
            "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(root / "holidays.json"),
            "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(root / "research.json"), "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": "1",
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(root / "secrets.key"),
            "ROBOFRAMEWORK_SECRETS_FILE": str(root / "secrets-trading-live.json"),
            "ROBOFRAMEWORK_COLLECTION_USER": _host_user(), "COMPOSE_DISABLE_ENV_FILE": "1",
        }  # fmt: skip
        store = SecretStore(SecretPaths.from_env(self.env))
        for name in LIVE_ORDER_NAMES:
            store.set(name, SECRET)
        open_ledger(root / "ledger", at=datetime(2027, 1, 4, 18, 30, tzinfo=UTC))
        record_account(AccountPaths(root / "account").account_file, "0" * 64)
        # 구성은 제 이름의 파일이 없으면 듣지 않는다. 사본의 옆에 시험의 이름을 둔다.
        self.file = root / "deploy" / LIVE_FILE.name
        (root / "deploy" / "live-project").mkdir(parents=True)
        self.file.write_bytes(LIVE_FILE.read_bytes())
        (root / "deploy" / "live-project" / f"{self.name}.yaml").write_text("services: {}\n")
        self.overlay = root / "test.yaml"
        self.write_overlay()

    def write_overlay(self, faketime: str = "") -> None:
        """지금 코드와 나가는 길이 없는 네트워크. faketime을 주면 그 안에서만 가짜 시계를 붙인다."""
        volumes = [f"{ROOT / 'src'}:/code:ro"]
        environment = {"PYTHONPATH": "/code", "PYTHONDONTWRITEBYTECODE": "1"}
        if faketime:
            (self.root / "clock").mkdir(exist_ok=True)
            volumes += [f"{faketime}:/faketime.so:ro", f"{self.root / 'clock'}:/clock:ro"]
            environment |= {"LD_PRELOAD": "/faketime.so", "FAKETIME_TIMESTAMP_FILE": "/clock/shift", "FAKETIME_NO_CACHE": "1",
                            "FAKETIME_DONT_FAKE_MONOTONIC": "1"}
        service = {"volumes": volumes, "environment": environment, "restart": "no"}
        self.overlay.write_text(json.dumps(
            {"services": {"targets": service, "trading": service}, "networks": {"default": {"internal": True}}}))

    def set_clock(self, text: str) -> None:
        """가짜 시계를 한국 시각 text로 옮기고, 봇이 그때 보고 있다고 적는다."""
        at = datetime.fromisoformat(f"{text}+09:00")
        file = self.root / "clock" / "shift"
        part = file.with_suffix(".part")
        part.write_text(f"{int((at - datetime.now(UTC)).total_seconds()):+d}")
        part.replace(file)
        self.watch(at)

    def watch(self, at: datetime | None = None) -> None:
        """봇이 보고 있다는 표시."""
        write_watch(self.root / "telegram", self.root / "halt", at or datetime.now(UTC))

    def compose(self, *args: str, check: bool = True, **changed: str) -> subprocess.CompletedProcess[str]:
        """이 프로젝트의 docker compose."""
        files = ("-f", str(self.file), "-f", str(self.overlay), "-p", self.name)
        return run_docker("compose", *files, *args, env=self.env | changed, check=check)

    def up(self, *services: str) -> None:
        """healthy가 될 때까지 기다려 띄운다."""
        self.compose("up", "--no-build", "--detach", "--wait", "--wait-timeout", "60", *services)

    def refused(self, service: str = "trading", **changed: str) -> str:
        """뜨지 않아야 하는 컨테이너의 로그."""
        done = self.compose("run", "--rm", "--no-deps", "--no-TTY", service, check=False, **changed)
        assert done.returncode == 2, done.stdout + done.stderr
        return done.stdout + done.stderr

    def inspect(self, service: str) -> dict[str, Any]:
        """서비스 컨테이너의 상태."""
        return json.loads(run_docker("inspect", self.compose("ps", "--all", "--quiet", service).stdout.strip()).stdout)[0]

    def state(self) -> dict[str, Any]:
        """그날 상태 파일. 아직 없으면 비었다."""
        path = AccountPaths(self.root / "account").service_days_dir / f"{DAY}.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def texts(self) -> list[str]:
        """실전의 보낼 함의 글."""
        found = []
        for path in sorted((self.root / "telegram").rglob("*.json")):
            content = json.loads(path.read_text())
            if isinstance(content, dict) and "text" in content:
                found.append(content["text"])
        return found

    def leftovers(self) -> list[str]:
        """이 프로젝트의 남은 컨테이너, 네트워크, 볼륨."""
        label = f"label=com.docker.compose.project={self.name}"
        return [line for kind in (("ps", "--all"), ("network", "ls"), ("volume", "ls"))
                for line in run_docker(*kind, "--quiet", "--filter", label).stdout.split()]


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Live]:
    """지어낸 실전. 끝나면 모두 지우고, 남은 것이 없는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    for image in IMAGES.values():
        if run_docker("image", "inspect", image, check=False).returncode != 0:
            pytest.skip("the images for tests are not built yet")
    made = Live(tmp_path)
    try:
        yield made
    finally:
        made.compose("down", "--remove-orphans", "--volumes", "--timeout", "20", check=False)
        assert made.leftovers() == []


def _until(what: Callable[[], object], seconds: float = 60) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "it did not come in time"
        time.sleep(0.5)


_CANDIDATE_PROBE = """
import os
import sys
from decimal import Decimal
from pathlib import Path

import roboframework
from roboframework.broker import OrderRequest, OrderSide, OrderType
from roboframework.broker.kis_live import KisLiveBroker, LiveOrderRefusedError
from roboframework.market import AssetClass, Instrument, Market
from roboframework.services.trading import TradingServiceSettings
from roboframework.trading.live_release import LIVE_ORDERS_RELEASED


def reject_transport(request):
    raise AssertionError("the locked broker must not call its transport")


settings = TradingServiceSettings.from_env(os.environ)
assert settings.account == ("live" if sys.argv[1] == "live" else None)
assert settings.sync_alias is None and settings.paper_holdings_file is None
assert Path(roboframework.__file__).is_relative_to("/opt/venv")
assert LIVE_ORDERS_RELEASED is False
if sys.argv[1] == "live":
    keys = Path("/tmp/candidate-keys")
    broker = KisLiveBroker(
        app_key="PSlivekeyEXAMPLE0000000000000000000000",
        app_secret="livesecretEXAMPLE+/0000000000000000000000000000",
        account_number="61234567",
        token_path=keys / "token.json",
        order_journal_path=keys / "orders.json",
        order_permit=lambda: "run",
        allow_live=True,
        http=reject_transport,
    )
    stock = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
    locked = "live orders are not released in the code; the order was not sent"
    for side in OrderSide.BUY, OrderSide.SELL:
        try:
            broker.place_order(OrderRequest(instrument=stock, side=side, quantity=Decimal(1),
                                           order_type=OrderType.MARKET, client_order_id="fake-order"))
        except LiveOrderRefusedError as error:
            assert str(error) == locked
        else:
            raise AssertionError("expected order refusal")
    try:
        broker.cancel_order("0000000001")
    except LiveOrderRefusedError as error:
        assert str(error) == locked
    else:
        raise AssertionError("expected cancellation refusal")
    assert not keys.exists()
"""


@pytest.mark.parametrize("account", ["paper", "live"])
def test_trading_candidate_in_both_account_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, account: str,
) -> None:
    """같은 배포 후보의 설치 코드로 모의·실전 매매 구성을 격리해 확인한다.

    @doc: knowledge/semantic/design/Deploy.md#13153-모의-검증-이미지의-실전-반영-준비
    """
    image = os.environ.get("RF_TRADING_CANDIDATE_IMAGE_ID", "")
    revision = os.environ.get("RF_TRADING_CANDIDATE_REVISION", "")
    if not image and not revision:
        pytest.skip("set RF_TRADING_CANDIDATE_IMAGE_ID and RF_TRADING_CANDIDATE_REVISION to test the release")
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image), "use a full local image ID"
    assert re.fullmatch(r"[0-9a-f]{40}", revision), "use a full Git revision"
    for name in tuple(os.environ):
        if name.startswith(("COMPOSE_", "ROBOFRAMEWORK_", "KIS_", "SUPABASE_", "TELEGRAM_")):
            monkeypatch.delenv(name)
    built, = json.loads(run_docker("image", "inspect", image).stdout)
    assert built["Id"] == image
    assert built["Config"]["Labels"]["org.opencontainers.image.revision"] == revision

    made = Live(tmp_path)
    made.overlay.write_text(json.dumps({"services": {"trading": {
        "network_mode": "none", "restart": "no", "environment": {"HOME": "/tmp/fake-home"},
    }}}))
    if account == "live":
        made.env["ROBOFRAMEWORK_LIVE_COLLECTION_IMAGE"] = image
        made.watch()
    else:
        made.file = made.file.with_name(TRADING_FILE.name)
        made.file.write_bytes(TRADING_FILE.read_bytes())
        paper_dir = tmp_path / "paper-account"
        paper_dir.mkdir()
        made.env |= {
            "ROBOFRAMEWORK_COLLECTION_IMAGE": image, "ROBOFRAMEWORK_TRADING_DIR": str(paper_dir),
            "KIS_PAPER_APP_KEY": "PSpaperkeyEXAMPLE000000000000000000000",
            "KIS_PAPER_APP_SECRET": "papersecretEXAMPLE+/000000000000000000000",
            "KIS_PAPER_ACCOUNT_NO": "50012345", "TELEGRAM_CHAT_ID": "1",
        }
    try:
        service = json.loads(made.compose("config", "--format", "json").stdout)["services"]["trading"]
        assert service["image"] == image and service["network_mode"] == "none"
        root = tmp_path.resolve()
        assert all(Path(mount["source"]).resolve().is_relative_to(root) for mount in service["volumes"])
        made.compose("up", "--no-deps", "--no-build", "--pull", "never", "--detach", "--wait", "--wait-timeout", "60", "trading")
        found = made.inspect("trading")
        assert found["Image"] == image and found["HostConfig"]["NetworkMode"] == "none"
        assert found["State"]["Health"]["Status"] == "healthy"
        assert all(Path(mount["Source"]).resolve().is_relative_to(root) for mount in found["Mounts"] if mount["Type"] == "bind")
        made.compose("exec", "-T", "trading", "python", "-c", _CANDIDATE_PROBE, account)
    finally:
        made.compose("down", "--remove-orphans", "--volumes", "--timeout", "20", check=False)
        assert made.leftovers() == []


def test_the_config_refuses_an_unset_live_place(live: Live) -> None:
    """실전의 변수가 하나라도 비면 config부터 실패하고 그 이름을 말한다. 모의의 설정에는 없는 이름이 셋 넘게 있다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    services = json.loads(live.compose("config", "--format", "json").stdout)["services"]
    assert set(services) == {"targets", "trading"}
    for name in ("ACCOUNT", "SECRETS_FILE", *FOLDERS):
        refused = live.compose("config", check=False, **{f"ROBOFRAMEWORK_{name}": ""})
        assert refused.returncode != 0 and f"ROBOFRAMEWORK_{name}" in refused.stderr, name
    assert services["trading"]["environment"]["ROBOFRAMEWORK_ACCOUNT"] == "live"
    changed = json.loads(live.compose("config", "--format", "json", ROBOFRAMEWORK_ACCOUNT="paper").stdout)["services"]
    assert {service["environment"]["ROBOFRAMEWORK_ACCOUNT"] for service in changed.values()} == {"live"}


@pytest.mark.parametrize("how", ["shell", "env file", "-p"])
def test_another_name_starts_and_stops_nothing(live: Live, how: str) -> None:
    """진짜 구성 파일에 다른 이름을 주면 띄우는 명령이 그 이름을 말하며 실패하고 아무것도 생기지 않는다. 문서의 `-p`는 다른 이름을 이긴다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    other = _project_name()
    env_file = live.root / "wrong.env"
    env_file.write_text(f"COMPOSE_PROJECT_NAME={other}\n" if how == "env file" else "\n")
    names = ("-p", other) if how == "-p" else ()
    env = live.env | ({"COMPOSE_PROJECT_NAME": other} if how == "shell" else {})
    files = (*names, "--env-file", str(env_file), "-f", str(LIVE_FILE))
    for command in (("up", "--no-build", "--detach"), ("create", "--no-build"), ("run", "--rm", "trading"), ("config",),
                    *((("down",), ("stop",)) if how == "-p" else ())):  # 환경 변수면 내리는 명령은 구성을 보지 않는다
        done = run_docker("compose", *files, *command, env=env, check=False)
        assert done.returncode != 0 and f"live-project/{other}.yaml" in done.stderr, done.stderr
    right = run_docker("compose", "-p", "roboframework-trading-live", *files[len(names):], "config", env=env).stdout
    assert right.startswith("name: roboframework-trading-live\n")
    label = f"label=com.docker.compose.project={other}"
    assert run_docker("ps", "--all", "--quiet", "--filter", label).stdout == ""


def test_the_live_services_start_and_stop_without_a_way_out(live: Live) -> None:
    """두 컨테이너가 healthy가 되고 정한 곳에만 쓰며, 시세용 토큰을 보지 못하고, 키가 환경과 로그에 없고, 0으로 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    live.watch()
    live.up()
    probe = (
        "import os,sys\nfor p in sys.argv[1:]:\n try:\n  open(p+'/probe','w').close(); os.remove(p+'/probe'); print(p)\n"
        " except OSError: pass\nassert os.listdir('/data/services')==[]"
    )
    places = {"trading": "/trading /telegram /live-ledger /live-policy /data /targets /risk /risk/halt /live-permit /retrain "
                         "/research/attempts /research/allocations /layer1-confirmations /layer2-confirmations /holdouts",
              "targets": "/targets /models /data /research/attempts /research/allocations /live-ledger /live-policy /holdouts"}
    written = {name: live.compose("exec", "-T", name, "python", "-c", probe, *folders.split()).stdout.split()
               for name, folders in places.items()}
    assert written == {"trading": ["/trading", "/telegram", "/live-ledger", "/live-policy"], "targets": ["/targets", "/models"]}
    for name in places:
        found = live.inspect(name)
        assert found["State"]["Health"]["Status"] == "healthy"
        assert SECRET not in json.dumps(found["Config"])
        (network,) = found["NetworkSettings"]["Networks"]
        assert json.loads(run_docker("network", "inspect", network).stdout)[0]["Internal"] is True
    logs = live.compose("logs", "--no-color").stdout
    assert SECRET not in logs and "nothing yet; no targets are made until live enter" in logs
    live.compose("stop")
    assert {live.inspect(name)["State"]["ExitCode"] for name in places} == {0}


def test_wrong_places_do_not_start_and_say_what_to_do(live: Live) -> None:
    """봇의 표시, 정지 파일, 모의의 목표와 계좌 폴더, 쓸 수 없는 장부, 피드백이 틀리면 진짜 컨테이너가 2로 끝나며 할 일을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    root = live.root
    said = {"the mark of the bot": live.refused()}
    live.watch()
    said["feedback"] = live.refused(ROBOFRAMEWORK_TELEGRAM_FEEDBACK="on")
    (root / "risk" / "risk.toml").write_text("")
    said["halt file"] = live.refused()
    (root / "risk" / "risk.toml").write_text('halt_file = "halt/HALT"\n')
    (root / "ledger").chmod(0o500)
    said["ledger"] = live.refused()
    (root / "ledger").chmod(0o700)
    (root / "targets" / f"{DAY}.json").write_text("{}")
    said["targets"] = live.refused()
    said["targets service"] = live.refused("targets")
    (root / "targets" / f"{DAY}.json").unlink()
    paths = AccountPaths(root / "account")
    paths.account_file.unlink()
    paths.journal_file.write_text("")
    said["account"] = live.refused()
    wanted = {
        "the mark of the bot": "the bot has not said that it watches", "feedback": "ROBOFRAMEWORK_TELEGRAM_FEEDBACK is on",
        "halt file": "is not HALT of", "ledger": "ROBOFRAMEWORK_LIVE_LEDGER_DIR is not a folder this service can write",
        "targets": "the targets folder is not of the live account", "targets service": "the targets folder is not of the live account",
        "account": "of a paper account",
    }  # fmt: skip
    for name, words in wanted.items():
        assert words in said[name] and " -> " in said[name], said[name]


@pytest.mark.skipif(not FAKETIME, reason="set RF_IT_FAKETIME to libfaketime.so.1 to run a made-up day")
@pytest.mark.parametrize("case", ["no pointer", "switch off", "no permit"])
def test_a_made_up_day_ends_without_an_order(live: Live, case: str) -> None:
    """가짜 시계의 하루. 가리키는 것이 없거나, 스위치가 꺼졌거나, 켜졌어도 허가가 없으면 정한 말을 남기고 주문 없이 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    live.write_overlay(FAKETIME)
    root, paths = live.root, AccountPaths(live.root / "account")
    if case == "no pointer":
        live.set_clock(f"{DAY}T07:29:55")
        live.up()
        _until(lambda: live.state().get("targets"))
        assert live.state()["targets"]["status"] == "failed"
        made = json.loads((root / "targets/service" / f"{DAY}.json").read_text())
        assert made.get("reason") == "no_policy", made
        words = "목표를 만들지 못해 오늘은 주문하지 않는다"
    else:
        (root / "targets/service").mkdir()
        (root / "targets" / f"{DAY}.json").write_text(json.dumps({"account": "live", "day": DAY}))
        (root / "targets/service" / f"{DAY}.json").write_text(json.dumps(
            {"account": "live", "day": DAY, "status": "done", "file": f"{DAY}.json"}))
        if case == "no permit":
            paths.auto_trading_file.write_text(json.dumps(
                {"enabled": True, "changed_at": f"{DAY}T07:00:00+09:00", "changed_by": "command", "reason": None}))
            paths.auto_trading_file.chmod(0o600)
        live.set_clock(f"{DAY}T08:00:05")
        live.up("trading")
        _until(lambda: live.state().get("confirmation") or live.state().get("order"))
        words = NO_PERMIT  # 스위치와 상관없이 미리 보기부터 허가가 막는다
    texts = live.texts()
    assert any(words in text for text in texts), (texts, live.state(), live.compose("logs", "--no-color").stdout[-3000:])
    live.set_clock(f"{DAY}T09:31:00")
    time.sleep(3)
    live.set_clock(f"{DAY}T18:11:00")
    time.sleep(3)
    assert live.inspect("trading")["State"]["Running"]
    assert not paths.broker_orders_file.exists()
    assert not paths.journal_file.exists() or '"order' not in paths.journal_file.read_text()
    print(case, live.state(), *live.texts(), sep="\n")
    live.compose("stop")
    assert live.inspect("trading")["State"]["ExitCode"] == 0
