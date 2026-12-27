"""실전 서비스의 구성과 뜨기 앞의 거절, 실전 목표의 인자.

@doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
"""

import json
import re
import threading
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.secrets.store import SecretPaths, SecretStore
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.live_start import WATCH_FILE, WATCH_KEEP, watch_problem, write_watch
from roboframework.services.secret_split import LIVE_ORDER_NAMES
from roboframework.services.targets import (
    LiveTargetsSettings,
    TargetsLoop,
    TargetsServiceSettings,
    _follows,
    read_result,
    used_attempt,
)
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_live import LiveDesk
from roboframework.services.trading import TradingServiceSettings
from roboframework.trading.accounts import AccountPaths

DEPLOY = Path(__file__).resolve().parents[4] / "deploy"
NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
DAY = date(2027, 1, 4)
KST = Market.KR.timezone


def _live_text() -> str:
    return (DEPLOY / "compose.trading-live.yaml").read_text(encoding="utf-8")


def _service(text: str, name: str) -> str:
    found = re.search(rf"^  {name}:\n((?:    .*\n|\n)+)", text, flags=re.M)
    assert found is not None
    return found[1]


def _mounts(service: str) -> dict[str, tuple[str, bool]]:
    """안의 자리마다 (호스트의 자리를 주는 변수, 읽기 전용인가)."""
    found = {}
    for block in service.split("- type: bind\n")[1:]:
        source, target = re.search(r"source: \$\{([A-Z_]+)", block), re.search(r"target: (\S+)", block)
        assert source is not None and target is not None
        found[target[1]] = (source[1], "read_only: true" in block.split("- type:")[0].split("environment:")[0])
    return found


# ---- 구성


def test_the_live_compose_file_gives_only_its_own_places() -> None:
    """실전의 구성은 쓰는 곳이 정한 것뿐이고, 모의의 것과 시세용 키를 붙이지 않으며, 이름이 모의의 것과 겹치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    text = _live_text()
    targets, trading = _mounts(_service(text, "targets")), _mounts(_service(text, "trading"))
    assert {place for place, (_, is_closed) in targets.items() if not is_closed} == {"/targets", "/models"}
    assert {place for place, (_, is_closed) in trading.items() if not is_closed} == {
        "/trading", "/telegram", "/live-ledger", "/live-policy"}
    assert trading["/risk/halt"] == ("ROBOFRAMEWORK_LIVE_HALT_DIR", True) and trading["/live-permit"][1]
    assert trading["/retrain"] == ("ROBOFRAMEWORK_RETRAIN_DIR", True)
    assert not {"/trading", "/telegram", "/risk", "/live-permit", "/run/roboframework/secrets.json"} & set(targets)
    lines = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for word in ("KIS_", "SUPABASE", "TELEGRAM_BOT", "APPROVAL_DAYS", "SYNC_ALIAS", "BUNDLE_SETTLE", "env_file", "container_name"):
        assert word not in lines
    assert lines.count("ROBOFRAMEWORK_ACCOUNT: live") == 2 and "- /data/services" in lines
    assert re.findall(r"^name: (.*)$", text, flags=re.M) == ["roboframework-trading-live"]
    others = "".join(path.read_text(encoding="utf-8") for path in DEPLOY.glob("*.yaml") if path.name != "compose.trading-live.yaml")
    images = set(re.findall(r"^\s+image: (.*)$", lines, flags=re.M))
    assert len(images) == 2 and all(image.endswith(":live}") and image not in others for image in images)


def test_another_project_name_finds_no_file() -> None:
    """실전의 구성은 이름의 파일을 부르고, 그 폴더에는 실전의 이름의 빈 파일 하나뿐이다. 적은 명령은 모두 이름을 준다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    text = _live_text()
    assert "\ninclude:\n  - ./live-project/${COMPOSE_PROJECT_NAME}.yaml\n" in text
    (name,) = re.findall(r"^name: (.*)$", text, flags=re.M)
    (guard,) = (DEPLOY / "live-project").iterdir()
    assert guard.name == f"{name}.yaml"
    assert [line for line in guard.read_text(encoding="utf-8").splitlines() if not line.startswith("#")] == ["services: {}"]
    document = (DEPLOY.parent / "knowledge/semantic/design/Deploy.md").read_text(encoding="utf-8")
    commands = [line for line in (text + document).splitlines() if "docker compose" in line and "-f deploy/compose.trading-live.yaml" in line]
    assert len(commands) >= 2 and all(f"docker compose -p {name} " in line for line in commands)


def test_only_an_unset_folder_of_the_entry_is_made_by_docker() -> None:
    """빈 폴더로 만들어도 되는 것은 넣기의 자격에만 쓰는 폴더 여섯이다. 나머지는 없으면 뜨지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    made = set()
    for block in _service(_live_text(), "trading").split("- type: bind\n")[1:]:
        if "create_host_path: true" in block:
            made.add(re.search(r"target: (\S+)", block)[1])  # type: ignore[index]
    assert made == {"/retrain", "/research/attempts", "/research/allocations", "/layer1-confirmations",
                    "/layer2-confirmations", "/holdouts"}
    assert "create_host_path: true" not in _service(_live_text(), "targets")


def test_no_usual_file_or_script_starts_the_live_service() -> None:
    """설치 스크립트와 다른 구성은 실전의 구성도 연습의 상자도 부르지 않는다. 연습의 상자는 구성의 자리를 한 번 말해 사본만 만든다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    live, tool = DEPLOY / "compose.trading-live.yaml", DEPLOY / "practice" / "box.py"
    for path in DEPLOY.rglob("*"):
        if not path.is_file() or path.suffix == ".pyc" or path in (live, tool):
            continue
        content = path.read_bytes()
        assert live.name.encode() not in content, path.name
        if path.parent != tool.parent:
            assert b"practice/box.py" not in content and b"practice/compose.yaml" not in content, path.name
    text = tool.read_text(encoding="utf-8")
    assert text.count(live.name) == 1 and f'LIVE_FILE = ROOT / "deploy" / "{live.name}"' in text
    # 원본의 자리는 읽고 베끼는 데에만 쓴다. docker에 주는 것은 뿌리 안의 사본이다.
    uses = [line.strip() for line in text.splitlines() if "LIVE_FILE" in line.replace("LIVE_FILE.name", "") and "LIVE_FILE = " not in line]
    assert uses == ['shutil.copyfile(LIVE_FILE, self.inner / "deploy" / LIVE_FILE.name)']


# ---- 매매 서비스


class Places:
    """실전 매매 서비스가 뜰 수 있는 지어낸 자리들.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        for name in ("account", "targets", "telegram", "ledger", "pointer", "risk/halt", "other", "models", "allocations",
                     "confirmations", "holdouts", "attempts", "experiments", "data"):
            (root / name).mkdir(parents=True)
        (root / "risk" / "risk.toml").write_text('halt_file = "halt/HALT"\n')
        (root / "holidays.json").write_text('{"2027": []}')
        (root / "research.json").write_text("{}")
        self.environ = {
            "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_TRADING_DIR": str(root / "account"),
            "ROBOFRAMEWORK_TARGETS_DIR": str(root / "targets"), "ROBOFRAMEWORK_TELEGRAM_DIR": str(root / "telegram"),
            "ROBOFRAMEWORK_RISK_SETTINGS": str(root / "risk/risk.toml"), "ROBOFRAMEWORK_LIVE_HALT_DIR": str(root / "risk/halt"),
            "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(root / "ledger"), "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(root / "pointer"),
            "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(root / "holidays.json"),
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(root / "key"), "ROBOFRAMEWORK_SECRETS_FILE": str(root / "secrets.json"),
        }
        write_watch(root / "telegram", root / "risk/halt", datetime.now(UTC))

    def why(self, **more: str) -> str:
        """뜨지 않는 까닭. 뜨면 빈 글이다."""
        environ = self.environ | more
        try:
            TradingServiceSettings.from_env(environ)
        except ValueError as error:
            stop = threading.Event()
            stop.set()
            assert main(["run", "trading"], environ=environ, stop=stop) == 2
            return str(error)
        return ""


@pytest.fixture
def places(tmp_path: Path) -> Places:
    """시험마다의 새 자리.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    return Places(tmp_path)


def test_a_right_place_starts_and_each_wrong_one_says_what_to_do(places: Places) -> None:
    """자리가 맞으면 뜬다. 하나씩 틀리면 그 까닭 하나와 할 일을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    assert places.why() == ""
    root = places.root

    def only(words: str, **more: str) -> None:
        text = places.why(**more)
        assert words in text and text.count(" -> ") == 1, text
        assert re.search("[가-힣]", text.split(" -> ")[1])

    only("ROBOFRAMEWORK_TELEGRAM_FEEDBACK is on", ROBOFRAMEWORK_TELEGRAM_FEEDBACK="on")
    only("ROBOFRAMEWORK_SYNC_ALIAS is set", ROBOFRAMEWORK_SYNC_ALIAS="me")
    only("ROBOFRAMEWORK_LIVE_LEDGER_DIR is not a folder", ROBOFRAMEWORK_LIVE_LEDGER_DIR=str(root / "no"))
    (root / "ledger").chmod(0o500)
    only("ROBOFRAMEWORK_LIVE_LEDGER_DIR is not a folder")
    (root / "ledger").chmod(0o700)
    only("is not set", ROBOFRAMEWORK_LIVE_HALT_DIR="")
    (root / "risk/risk.toml").write_text("")  # 기본은 한도 폴더의 HALT다
    only("not HALT of")
    (root / "risk/risk.toml").write_text('halt_file = "halt/HALT"\n')
    (root / "telegram" / WATCH_FILE).unlink()
    only("the bot has not said")


def test_the_bot_must_watch_the_same_halt_folder_now(places: Places) -> None:
    """표시가 오래되었거나, 앞날이거나, 다른 정지 폴더의 것이거나, 깨졌으면 뜨지 않는다. 조금 전의 것이면 된다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    telegram, halt = places.root / "telegram", places.root / "risk/halt"
    for shift, is_fine in ((timedelta(0), True), (-WATCH_KEEP, True), (WATCH_KEEP, True), (-WATCH_KEEP - timedelta(seconds=1), False),
                           (WATCH_KEEP + timedelta(seconds=1), False)):
        write_watch(telegram, halt, NOW + shift)
        assert (watch_problem(telegram, halt, NOW) is None) is is_fine
    write_watch(telegram, places.root / "other", NOW)
    assert "another halt folder" in (watch_problem(telegram, halt, NOW) or "")
    write_watch(telegram, halt, NOW)
    assert "cannot be read" in (watch_problem(telegram, halt / "gone", NOW) or "")
    for broken in ("", "[]", '{"at": 3}', '{"at": "2027-01-04T08:00:00", "halt": []}', '{"at": "x", "halt": []}'):
        (telegram / WATCH_FILE).write_text(broken)
        assert " -> " in (watch_problem(telegram, halt, NOW) or "")


def test_a_paper_folder_is_not_a_live_one(places: Places) -> None:
    """모의의 목표, 결과, 계좌 폴더로는 뜨지 않는다. 실전의 것과 빈 폴더로는 뜬다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    root, paths = places.root, AccountPaths(places.root / "account")
    (root / "targets/service").mkdir()
    for path in (root / "targets/2027-01-04.json", root / "targets/service/2027-01-04.json"):
        for content in ("{}", '{"account": "paper"}', "{broken"):
            path.write_text(content)
            assert "targets folder is not of the live account" in places.why()
        path.write_text('{"account": "live"}')
        assert places.why() == ""
    paths.service_days_dir.mkdir(parents=True)
    signs = (paths.journal_file, paths.broker_orders_file, paths.service_days_dir / "2027-01-04.json")
    for path in signs:
        path.write_text("{}\n")
        assert "of a paper account" in places.why()
        path.unlink()
    signs[2].write_text('{"account": "live"}')
    assert places.why() == ""
    paths.journal_file.write_text("{}\n")
    paths.account_file.write_text("{}")  # 짝이 있으면 실전의 폴더다. 주문 명령이 키와 견준다
    assert places.why() == ""


def test_the_store_has_only_the_three_live_names(places: Places, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전 주문용 셋만 든 저장 파일이면 뜨고, 다른 이름이 있으면 값도 이름도 말하지 않고 거절한다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    store = SecretStore(SecretPaths.from_env(places.environ))
    for name in LIVE_ORDER_NAMES:
        store.set(name, "made-up-value")
    assert places.why() == ""
    store.set("KIS_PAPER_APP_KEY", "made-up-value")
    text = places.why()
    assert "1 names that are not for live orders" in text and "KIS_PAPER" not in text and "made-up" not in text


# ---- 봇의 표시


def test_the_bot_says_it_watches_once_a_minute(places: Places, monkeypatch: pytest.MonkeyPatch) -> None:
    """봇은 두 폴더를 쓸 수 있을 때만, 1분에 한 번 적는다. 쓰지 못해도 고리가 멎지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    root = places.root
    (root / "paper-telegram").mkdir()
    (root / "paper-risk.toml").write_text("")
    desk = LiveDesk.from_env({
        "ROBOFRAMEWORK_RISK_SETTINGS": str(root / "paper-risk.toml"), "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": str(root / "telegram"),
        "ROBOFRAMEWORK_LIVE_HALT_DIR": str(root / "risk/halt")}, TelegramFolder(root / "paper-telegram"))
    assert desk is not None
    file = root / "telegram" / WATCH_FILE
    file.unlink()
    (root / "risk/halt").chmod(0o500)
    desk.mark_watching(NOW)
    assert not file.exists()
    (root / "risk/halt").chmod(0o700)
    with monkeypatch.context() as patch:
        patch.setattr(LiveDesk, "ready", lambda self: False)
        desk.mark_watching(NOW)
        assert not file.exists()
    desk.mark_watching(NOW)
    assert watch_problem(root / "telegram", root / "risk/halt", NOW) is None
    first = file.read_bytes()
    desk.mark_watching(NOW + timedelta(seconds=59))
    assert file.read_bytes() == first
    desk.mark_watching(NOW + timedelta(seconds=60))
    assert file.read_bytes() != first
    from roboframework.services import telegram_live

    def full(*_: Any) -> None:
        raise OSError("full")

    monkeypatch.setattr(telegram_live, "write_watch", full)
    desk.mark_watching(NOW + timedelta(hours=1))


# ---- 목표 서비스


def _targets(places: Places, **more: str) -> dict[str, str]:
    root = places.root
    return {
        "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_DATA_DIR": str(root / "data"),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(root / "research.json"), "ROBOFRAMEWORK_JOURNAL_DIR": str(root / "attempts"),
        "ROBOFRAMEWORK_TARGETS_DIR": str(root / "targets"), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(root / "holidays.json"),
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(root / "ledger"), "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(root / "pointer"),
        "ROBOFRAMEWORK_ALLOCATION_DIR": str(root / "allocations"), "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(root / "models"),
        "ROBOFRAMEWORK_CONFIRMATION_DIR": str(root / "confirmations"), "ROBOFRAMEWORK_HOLDOUT_DIR": str(root / "holdouts"), **more,
    }


def test_live_targets_need_every_place_and_nothing_else_to_choose(places: Places) -> None:
    """실전 목표는 자리가 하나라도 없거나, 1층이나 3층을 정하는 다른 변수가 있거나, 모의의 목표 폴더면 뜨지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    read = TargetsServiceSettings.from_env(_targets(places))
    assert read.account == "live" and read.live is not None and read.allocation is None
    assert read.live.shown().startswith("nothing yet")
    for name in ("TARGETS_DIR", "LIVE_LEDGER_DIR", "LIVE_POLICY_POINTER", "ALLOCATION_DIR", "TARGETS_MODELS_DIR",
                 "CONFIRMATION_DIR", "HOLDOUT_DIR"):
        with pytest.raises(ValueError, match=f"ROBOFRAMEWORK_{name}"):
            TargetsServiceSettings.from_env(_targets(places, **{f"ROBOFRAMEWORK_{name}": ""}))
    for name in ("TARGETS_ATTEMPT", "ALLOCATION_TRIAL", "ALLOCATION_START", "POLICY_POINTER", "TARGETS_FULL_HISTORY"):
        with pytest.raises(ValueError, match=f"ROBOFRAMEWORK_{name}.* -> "):
            TargetsServiceSettings.from_env(_targets(places, **{f"ROBOFRAMEWORK_{name}": "1"}))
    (places.root / "targets/2027-01-04.json").write_text("{}")
    with pytest.raises(ValueError, match="not of the live account"):
        TargetsServiceSettings.from_env(_targets(places))


@pytest.mark.parametrize(
    ("kind", "attempt", "is_fine"),
    [("policy", 33, True), ("rule", 33, True), ("cash", None, True), ("cash", 33, False), ("policy", None, False),
     ("other", 33, False), (None, 33, False)],
)
def test_live_targets_follow_the_live_pointer(places: Places, kind: str | None, attempt: int | None, is_fine: bool) -> None:
    """명령에 실전의 가리키는 폴더를 넘기고, 종류와 내용이 맞는 실전 목표만 받는다. 가리키는 것이 없으면 그 까닭을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    settings = TargetsServiceSettings.from_env(_targets(places))
    assert isinstance(settings.live, LiveTargetsSettings)
    calls: list[list[str]] = []
    now = datetime(2027, 1, 4, 7, 30, tzinfo=KST)

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        calls.append(list(args))
        path = settings.targets_dir / f"{DAY}.json"
        path.write_text(json.dumps({
            "account": "live", "day": DAY.isoformat(), "attempt": attempt, "chosen_by": "none" if attempt is None else "pointer",
            "target": {"weights": {} if attempt is None else {"005930": "1"}}, **({"pointer": {"kind": kind}} if kind else {})}))
        return CommandResult(0, json.dumps({"file": str(path)}), "")

    TargetsLoop(settings, run, threading.Event(), clock=lambda: now).tick()
    assert calls[0][calls[0].index("--live") + 1] == str(places.root / "pointer")
    assert calls[0][calls[0].index("--account") + 1] == "live"
    assert not {"--attempt", "--allocation", "--policy-pointer", "--full-history", "--roll-start"} & set(calls[0])
    result = read_result(settings.targets_dir, DAY, "live")
    assert result is not None and (result["status"] == "done") is is_fine, result
    nameless = {"account": "live", "attempt": None, "chosen_by": "pointer", "pointer": {"kind": "policy"},
                "target": {"weights": {"005930": "1"}}}
    assert not _follows(settings, used_attempt(nameless))  # 현금이 아닌데 1층을 모른다


def test_a_live_day_without_a_pointer_says_no_policy(places: Places) -> None:
    """가리키는 것이 없어 거절되면 결과에 `no_policy`를 적는다. 매매 서비스의 되돌리기 단추가 이것을 본다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    settings = TargetsServiceSettings.from_env(_targets(places))
    now = datetime(2027, 1, 4, 7, 30, tzinfo=KST)
    refused = CommandResult(1, json.dumps({"reason": "no_policy", "message": "nothing"}), "")
    TargetsLoop(settings, lambda *_, **__: refused, threading.Event(), clock=lambda: now).tick()
    result = read_result(settings.targets_dir, DAY, "live")
    assert result is not None and result["status"] == "failed" and result["reason"] == "no_policy"
