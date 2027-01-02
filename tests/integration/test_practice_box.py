"""실전 연습의 상자를 진짜 Docker에서 띄우고, 막을 하나씩 어긋나게 하고, 가 바퀴의 줄 넷을 돌린다. 나가는 길이 없는 네트워크만 쓴다.

모든 자료는 지어낸 것이다. 이미지는 만들지 않는다. 있는 시험용 이미지(`:it`)에 지금 코드의 사본을 뿌리 안에서 읽기 전용으로 붙인다.
`RF_IT_FAKETIME`이 libfaketime.so.1의 자리를 가리킬 때만 돈다.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import json
import os
import shutil
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.trading import practice, rehearsal
from tests.integration.test_compose import TEST_IMAGES, run_docker

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "practice"))
import box as practice_box  # noqa: E402
import rows as practice_rows  # noqa: E402
import seed as practice_seed  # noqa: E402

FAKETIME = os.environ.get("RF_IT_FAKETIME", "")
GPU = TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"]
# 시험용 수집 이미지(`:it`)는 numpy를 넣기(I100) 앞의 것이다. 다시 만들 때까지 numpy가 있는 것으로 돈다.
COLLECTION = GPU
FIRST, AT = practice_seed.FIRST, practice_seed.AT
ROWS = ["approval_none", "direct_not_approved", "missing_field", "free_look"]
pytestmark = pytest.mark.skipif(not FAKETIME, reason="set RF_IT_FAKETIME to libfaketime.so.1 to run the practice box")


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[practice_box.Box]:
    """지어낸 자료가 든 연습의 뿌리. 끝나면 모두 지우고 남은 것이 없는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    for image in (COLLECTION, GPU):
        if run_docker("image", "inspect", image, check=False).returncode != 0:
            pytest.skip("the images for tests are not built yet")
    root = tmp_path / "root"
    practice_seed.make_root(root, Path(FAKETIME))
    # 있는 이미지에는 판 번호가 없고 코드도 옛것이다. 코드는 뿌리 안의 사본을 붙이고 번호는 정한다.
    shutil.copytree(ROOT / "src", root / "code", ignore=shutil.ignore_patterns("__pycache__"))
    service = {"volumes": [f"{root / 'code'}:/code:ro"], "environment": {"PYTHONPATH": "/code"}}
    overlay = root / "test.yaml"
    overlay.write_text(json.dumps({"services": dict.fromkeys(("telegram", "targets", "trading"), service)}))
    made = practice_box.Box(root, overlay=overlay)
    found = run_docker("image", "inspect", "--format", "{{.Id}}", COLLECTION).stdout.strip()
    monkeypatch.setattr(practice_box.Box, "release", lambda self, image: (found, 1))
    try:
        yield made
    finally:
        made.stop()


def _requests(box: practice_box.Box, run: str) -> list[dict]:
    return practice_rows._lines(box.root / "runs" / run / "requests.jsonl")


def test_the_rows_run_and_the_judge_reads_them(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """가의 줄 넷이 봇, 매매, 엔진, 가짜 증권사를 거쳐 돌고, 판정이 그 결과를 읽어 지남이라 한다. 다 돌리지 않은 바퀴는 지나지 못한다.

    @doc: knowledge/semantic/design/Deploy.md#13161-줄을-돌리는-틀
    """
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: None)
    monkeypatch.setattr(practice_rows, "quiet_problem", lambda now: None)
    practice_rows.start(box, "one", COLLECTION, GPU, at=AT, environ={}, wanted=ROWS)
    assert _requests(box, "one") == []
    code = practice_rows.run(box, "one", COLLECTION, environ={})
    said = capsys.readouterr().out
    print(said, box.compose("logs", "--no-color", "trading").stdout[-3000:], sep="\n")
    assert code == 0
    lines = practice_rows._lines(box.root / "runs" / "one" / practice_rows.OBSERVED)
    assert [line.get("row") for line in lines] == [None, *ROWS, None]
    print(json.dumps(lines, ensure_ascii=False, indent=1))
    with pytest.raises(rehearsal.RehearsalError, match="not whole"):
        rehearsal.judge(box.root / "runs" / "one")
    table = rehearsal.rows_of
    monkeypatch.setattr(rehearsal, "rows_of", lambda round_: {name: row for name, row in table(round_).items() if name in ROWS})
    judged = rehearsal.judge(box.root / "runs" / "one")
    assert judged.problems == {} and {name: judged.rows[name] for name in ROWS} == dict.fromkeys(ROWS, rehearsal.PASSED)


@pytest.mark.parametrize("row", ["approval_late", "unknown_filled"])
def test_each_repaired_row_passes_with_fake_services(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, row: str
) -> None:
    """늦은 버튼을 누른 기록과 모르는 체결 번호를 실제 상자의 가짜 서비스로 확인한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: None)
    monkeypatch.setattr(practice_rows, "quiet_problem", lambda now: None)
    practice_rows.start(box, "repaired", COLLECTION, GPU, at=AT, environ={}, wanted=[row])
    assert practice_rows.run(box, "repaired", COLLECTION, environ={}) == 0
    record = box.root / "runs" / "repaired"
    (seen,) = practice_rows._lines(record / practice_rows.SEEN)
    assert seen["row"] == row
    table = rehearsal.rows_of
    monkeypatch.setattr(rehearsal, "rows_of", lambda round_: {row: table(round_)[row]})
    judged = rehearsal.judge(record)
    assert judged.problems == {} and judged.rows[row] == rehearsal.PASSED, seen
    if row == "approval_late":
        (day,) = seen["days"]
        state = json.loads((box.account.service_days_dir / f"{day}.json").read_text(encoding="utf-8"))
        confirmation = state["confirmation"]
        deadline = datetime.fromisoformat(confirmation["expires_at"])
        ledger = practice_rows._lines(record / "telegram-ledger.jsonl")
        assert any(
            press["request_id"] == confirmation["request_id"] and press["choice"] == "approve"
            and press["update_id"] in line["updates"] and datetime.fromisoformat(press["at"]) > deadline
            for line in ledger for press in line.get("presses", ())
        ), seen
    else:
        orders = json.loads((record / "kis-state.json").read_text(encoding="utf-8"))["app"]["orders"]
        (order,) = orders
        assert order["by"] == "app" and order["quantity"] == order["filled"] == 2
        message = f"1 orders today are not in the journal: {order['id']}"
        result = json.loads(box.account.last_result_file.read_text(encoding="utf-8"))
        assert seen["lock"] == "reconcile_stopped" and result["message"] == message and result["issues"] == []


@pytest.mark.parametrize("row", ["halt_app", "first_order_blocked"])
def test_app_halt_and_release_gate_have_distinct_outcomes(
    box: practice_box.Box, monkeypatch: pytest.MonkeyPatch, row: str
) -> None:
    """두 가짜 계좌의 정지와 주문 코드의 잠금이 다른 곳에서 회차를 막는다.

    @doc: knowledge/semantic/design/Deploy.md#13162-사람-없이-도는-줄을-모두-돌리기
    """
    from roboframework.trading.journal import OrderJournal
    from roboframework.trading.live_release import LIVE_ORDERS_RELEASED

    if problem := practice_box.quiet_problem(datetime.now(UTC)):
        pytest.skip(problem)
    assert LIVE_ORDERS_RELEASED is False
    practice_rows.start(box, "stop-case", COLLECTION, GPU, at=AT, environ={}, wanted=[row])
    assert practice_rows.run(box, "stop-case", COLLECTION, environ={}) == 0
    record = box.root / "runs" / "stop-case"
    (seen,) = practice_rows._lines(record / practice_rows.SEEN)
    table = rehearsal.rows_of
    monkeypatch.setattr(rehearsal, "rows_of", lambda round_: {row: table(round_)[row]})
    judged = rehearsal.judge(record)
    assert judged.problems == {} and judged.rows[row] == rehearsal.PASSED, seen
    assert not any(
        line["path"] in (rehearsal.ORDER_PATH, rehearsal.CANCEL_PATH) for line in _requests(box, "stop-case")
    ), seen
    halt_files = (box.inner / "bot" / "risk" / "HALT", box.root / "live" / "halt" / "HALT")
    journal = OrderJournal(box.account.folder).records()
    if row == "halt_app":
        assert (seen["status"], seen["lock"], seen["checks"]) == ("halted", None, {"both_accounts_halted": True})
        assert all(json.loads(path.read_text())["reason"] == "desktop: practice" for path in halt_files)
        assert not any(line["type"] in ("submitting", "place_failed") for line in journal)
    else:
        assert (seen["status"], seen["lock"]) == ("place_failed", "place_failed")
        assert not any(path.exists() for path in halt_files)
        assert any(
            line["type"] == "place_failed" and "live orders are not released in the code" in line["error"]
            for line in journal
        ), seen


def test_a_broken_barrier_is_stopped_by_the_next_one(box: practice_box.Box, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """막 하나를 꺼도 다음 막이 멈춘다. 남는 컨테이너가 없고 가짜 증권사의 장부가 비었다. 남의 열쇠로 잠근 파일은 지어낸다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    monkeypatch.setattr(practice_box, "quiet_problem", lambda now: None)
    root, runs = box.root, []

    def refused(words: str) -> None:
        runs.append(f"broken-{len(runs)}")
        with pytest.raises(practice_box.BoxRefused, match=words):
            box.start(runs[-1], COLLECTION, GPU, at=AT, environ={})
        assert [item for kind in ("container", "network", "volume") for item in box.ids(kind)] == []

    # 뿌리 밖의 폴더: 풀어 쓴 구성이, 그것을 꺼도 만들어진 컨테이너를 보는 눈이 막는다.
    outside = tmp_path / "outside"
    (outside / "halt").mkdir(parents=True)
    with monkeypatch.context() as broken:
        broken.setitem(practice_box._LIVE_FOLDERS, "RISK_DIR", str(outside))
        refused("뿌리 밖의 것을 붙인다")
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("뿌리 밖의 것이다")
    # 나가는 길이 있는 네트워크: 구성이, 그것을 꺼도 만들어진 네트워크를 보는 눈이 막는다.
    overlay, right = root / "test.yaml", (root / "test.yaml").read_text()
    network = {"internal": False, "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "nat"}}
    overlay.write_text(json.dumps(json.loads(right) | {"networks": {"default": network}}))
    with monkeypatch.context() as broken:
        refused("나가는 길이 없는 네트워크")
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("네트워크에 나가는 길이 있다")
    # 엉뚱한 이름과 인증서: 구성을 보는 눈을 꺼도 확인용 컨테이너가 막는다.
    changed = json.loads(right)
    changed["services"]["fake-kis"] = {"networks": {"default": {"aliases": ["elsewhere.invalid"]}}}
    changed["services"]["probe"] = {"environment": {"SSL_CERT_FILE": "/stranger/practice-server.pem"}}
    overlay.write_text(json.dumps(changed))
    with monkeypatch.context() as broken:
        broken.setattr(practice_box, "config_problems", lambda config, root: [])
        refused("가짜 .*인사하지 못했다")
    overlay.write_text(right)
    # 남의 열쇠로 잠근 저장 파일: 띄우기 앞에, 그것을 꺼도 엔진이 요청 없이 막는다.
    ours = (root / practice.STORE_FILE).read_bytes()
    practice.make_box(tmp_path / "stranger", {}, at=AT)
    (root / practice.STORE_FILE).write_bytes((tmp_path / "stranger" / practice.STORE_FILE).read_bytes())
    refused("이 뿌리의 열쇠로 풀 수 없다")
    shutil.copyfile(root / "live-targets" / f"{FIRST}.json", root / "live" / "targets" / f"{FIRST}.json")
    dry_run = ("trading", "python", "-m", "roboframework.trading", "run", "--dry-run", "--targets", f"/targets/{FIRST}.json")
    with monkeypatch.context() as broken:
        broken.setattr(practice_box, "key_problem", lambda root: None)
        box.start("foreign-key", COLLECTION, GPU, at=AT, environ={})
        done = box.execute(*dry_run)
        assert done.returncode != 0, done.stdout
        box.stop()
    (root / practice.STORE_FILE).write_bytes(ours)
    # 다른 번호(나의 900001)의 허가는 없는 것과 같다.
    ours_id = box.images(COLLECTION, GPU).collection
    practice.make_permit(root, {}, round_=practice_rows.Round.ON, level=practice_rows.PermitLevel.ASK, image=ours_id,
                         release=1, amount=Decimal(3_600_000), until=FIRST, at=AT)  # fmt: skip
    box.start("other-permit", COLLECTION, GPU, at=AT, environ={})
    done = box.execute(*dry_run)
    assert done.returncode != 0, done.stdout
    # 회차의 이름이 든 명령이 도는 동안에는 시계를 옮기지 않는다.
    before = box.shift_file.read_text()
    box.docker("exec", "--detach", box.container("trading"), "python", "-c", "import time; time.sleep(8)", "roboframework.trading")
    with pytest.raises(practice_box.BoxRefused, match="시계를 옮기지 않았다"):
        box.advance(AT + timedelta(hours=1), seconds=1)
    assert box.shift_file.read_text() == before
    box.advance(AT + timedelta(hours=1))
    assert int(box.shift_file.read_text()) > int(before)
    # 뿌리의 표시가 깨지고 도구가 죽었어도 자리만 알면 지운다.
    (root / practice.MARK_FILE).write_text("broken")
    practice_box.Box(root).stop()
    assert [item for kind in ("container", "network", "volume") for item in box.ids(kind)] == []
    for run in (*runs, "foreign-key", "other-permit"):
        assert _requests(box, run) == [], run


def test_a_bound_folder_of_the_same_disk_is_seen(tmp_path: Path) -> None:
    """같은 디스크의 폴더를 뿌리 안에 붙이면(bind) `is_mount`는 모르지만 상자는 안다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    for name in ("root", "elsewhere"):
        (tmp_path / name).mkdir()
    code = (
        "import sys; sys.path[:0] = ['/repo/deploy/practice', '/repo/src']\n"
        "from pathlib import Path\nfrom box import _read_mounts, mount_problem\n"
        "print(mount_problem(Path('/place/root'), _read_mounts()))"
    )
    shown = [
        run_docker(
            "run", "--rm", "--pull", "never", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}", "--volume",
            f"{ROOT / 'src'}:/repo/src:ro", "--volume", f"{ROOT / 'deploy'}:/repo/deploy:ro", "--volume", f"{tmp_path}:/place", *more,
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python", COLLECTION, "-c", code,
        ).stdout.strip()
        for more in ((), ("--volume", f"{tmp_path / 'elsewhere'}:/place/root/data"))
    ]  # fmt: skip
    assert shown == ["None", "뿌리에 다른 곳을 붙인 자리가 있다: /place/root/data"]
