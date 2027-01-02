"""실전의 버튼이 넣기 앞에 다시 보는 자격과 허가, 제안 파일의 모양. 넣고 되돌리는 차례는 다시 학습과 함께 agents의
test_retrain_live가 본다.

@doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
"""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from roboframework.trading import live_buttons, live_change
from roboframework.trading.bundle_month import Qualification
from roboframework.trading.live_guard import PermitLevel
from roboframework.trading.live_ledger import read_ledger
from roboframework.trading.live_offer import OFFER_FILE, OFFER_STAGES, LiveOffer, read_offer

from .test_bundle_month import EXP1, EXP2
from .test_live_change import MONTH, NIGHT, _put, live  # noqa: F401 - 픽스처다
from .test_live_permit import desk  # noqa: F401 - 픽스처다

OFFER = LiveOffer(month="2027-03", policy=f"2027-02-{'a' * 12}", fingerprint="a" * 64, live_fingerprint="b" * 64,
                  offered_at="2027-04-01T18:20:00+09:00", until="2027-04-08")  # fmt: skip


@pytest.fixture
def qualified(live, monkeypatch) -> SimpleNamespace:  # noqa: F811
    """묶음 하나가 든 실전과, 그 묶음으로 만든 마지막 목표의 사본. 자격의 답만 지어낸 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _put(live, EXP1)
    bundle = read_ledger(live.ledger).current.bundle
    asked: list[dict] = []
    found = SimpleNamespace(live=live, answer=Qualification(is_qualified=True), asked=asked, bundle=bundle, made=bundle)
    folder = live.paths.service_targets_dir
    folder.mkdir(parents=True)

    def copy(day: str, **changes: object) -> None:
        (folder / f"{day}.json").write_text(json.dumps({"day": day, "account": "live", "allocation": {"trial": 7}, **changes}))

    def qualify(files):
        asked.append(files)
        return None if found.answer is None else dict.fromkeys(files, found.answer)

    found.copy = copy
    found.check = lambda: live_buttons.require_qualified(live_change.open_desk(live.env, lambda: NIGHT), bundle, 9, "c" * 64,
                                                          day=date(2027, 4, 6))  # fmt: skip
    monkeypatch.setattr(live_buttons, "month_sources", lambda *_: SimpleNamespace(qualify=qualify))
    monkeypatch.setattr(live_buttons, "read_target_bundle", lambda *_: found.made)
    return found


def test_the_qualification_is_asked_today_with_the_new_model(qualified) -> None:
    """실전이 마지막에 쓴 목표에서 정책만 새 모델로 바꿔, 처음 쓰일 날의 자격을 묻는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    qualified.copy("2027-04-01", old=True)
    qualified.copy("2027-04-02")
    qualified.check()
    ((day, file),) = qualified.asked[0].items()
    assert day == date(2027, 4, 6) and file["day"] == "2027-04-02"
    assert file["allocation"] == {"trial": 9, "fingerprint": "c" * 64}


@pytest.mark.parametrize("spoil", ["none", "paper", "other", "lost", "unknown", "no answer", "broken", "calendar"])
def test_an_unknown_or_lost_qualification_refuses(qualified, spoil: str) -> None:
    """사본이 없거나, 모의의 것이거나, 다른 묶음이거나, 자격이 없거나 모르면 넣지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    if spoil != "none":
        qualified.copy("2027-04-02", **({"account": "paper"} if spoil == "paper" else {}))
    if spoil == "other":
        qualified.made = qualified.bundle.__class__(**{**{name: getattr(qualified.bundle, name) for name in (
            "rule", "trial", "choices", "setting")}, "experiment_id": EXP2})
    elif spoil == "lost":
        qualified.answer = Qualification(is_qualified=False, reasons=("prediction:gone",))
    elif spoil == "unknown":
        qualified.answer = Qualification(is_qualified=None, unknown=("portfolio:ledger",))
    elif spoil == "no answer":
        qualified.answer = None
    elif spoil == "broken":
        (qualified.live.paths.service_targets_dir / "2027-04-03.json").write_text("{")
    elif spoil == "calendar":
        qualified.live.env.pop("ROBOFRAMEWORK_MARKET_HOLIDAYS")
    with pytest.raises(live_change.NotChanged) as told:
        qualified.check()
    assert spoil not in ("lost", "unknown") or ("gone" in str(told.value) or "portfolio:ledger" in str(told.value))


def test_a_rule_or_no_permit_never_enters_by_the_button(live, monkeypatch, tmp_path) -> None:  # noqa: F811
    """지금 든 것이 규칙이면 이 버튼으로는 넣지 못한다. 오늘 쓸 수 있는 허가가 없거나 팔기만 하는 허가여도 그렇다. 되돌리기는 허가를 보지
    않고 만들지도 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    requests = tmp_path / "requests"
    requests.mkdir()
    _put(live, EXP1)
    (requests / "a.json").write_text(json.dumps({"action": "enter", "month": "2027-03", "fingerprint": "a" * 16, "asked_at": NIGHT.isoformat()}))
    (found,) = live_buttons.answer_requests(live.env, lambda: NIGHT, requests, tmp_path)
    assert found.code == "refused" and "다시 배운 정책이 아니라서" in found.text
    live_buttons.forget_request(requests, "a")
    place = live_change.open_desk(live.env, lambda: NIGHT)
    live.permit(PermitLevel.SELL)
    with pytest.raises(live_change.NotChanged, match="허가가 없다"):
        live_buttons._require_ready_account(place)
    permit = live.desk.folders["permits"] / "live-permit.json"
    permit.unlink()
    with pytest.raises(live_change.NotChanged):
        live_buttons._require_ready_account(place)
    # 규칙의 묶음도 같은 버튼으로 되돌린다.
    assert live_buttons.rollback_button(live.env, lambda: NIGHT) is None  # 앞이 없다
    _put(live, EXP2)
    month, start = live_buttons.rollback_button(live.env, lambda: NIGHT)
    (requests / "b.json").write_text(json.dumps({"action": "rollback", "month": month, "fingerprint": start, "asked_at": NIGHT.isoformat()}))
    assert month == MONTH
    (found,) = live_buttons.answer_requests(live.env, lambda: NIGHT, requests, None)
    assert found.code == "rolled_back" and live.state()[1:] == (EXP1, True) and not permit.exists()


@pytest.mark.parametrize("asked_at", [None, 3, "soon", "2027-04-05T19:00:00", "missing"])
def test_a_request_without_its_time_is_broken(live, tmp_path, asked_at: object) -> None:  # noqa: F811
    """언제 누른 것인지 알 수 없는 요청은 하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    _put(live, EXP1)
    _put(live, EXP2)
    month, start = live_buttons.rollback_button(live.env, lambda: NIGHT)
    asked = {"action": "rollback", "month": month, "fingerprint": start, "asked_at": asked_at}
    if asked_at == "missing":
        del asked["asked_at"]
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "a.json").write_text(json.dumps(asked))
    (found,) = live_buttons.answer_requests(live.env, lambda: NIGHT, requests, None)
    assert found.code == "broken" and live.state()[1:] == (EXP2, True)


def test_the_offer_file(tmp_path) -> None:
    """칸이 하나라도 다르거나, 남이 쓸 수 있거나, 링크면 읽지 않는다. 없으면 없는 것이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    tmp_path.chmod(0o700)
    path = tmp_path / OFFER_FILE
    assert read_offer(tmp_path) is None
    good = OFFER.to_document()
    path.write_text(json.dumps(good))
    path.chmod(0o600)
    assert read_offer(tmp_path) == OFFER and OFFER.is_open and OFFER_STAGES[0] == "open"
    for change in ({"x": 1}, {"until": "soon"}, {"policy": "../x"}, {"stage": "new"}, {"fingerprint": "b" * 64}, {"month": 3},
                   {"format_version": 2}, {"offered_at": "2027-04-01T18:20:00"}, {"live_fingerprint": "b"}):  # fmt: skip
        path.write_text(json.dumps({**good, **change}))
        with pytest.raises(ValueError):
            read_offer(tmp_path)
    path.write_text(json.dumps(good))
    path.chmod(0o666)
    with pytest.raises(ValueError):
        read_offer(tmp_path)
    path.rename(tmp_path / "other")
    path.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        read_offer(tmp_path)
