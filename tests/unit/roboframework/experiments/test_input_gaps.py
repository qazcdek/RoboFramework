"""새 자료의 입력이 빈 비율: 따로 재야 하는 알파의 이름과 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path

import pytest

from roboframework.backtest.input_gaps import MEASURED_INPUTS, GapReason, GapShare, InputGap, InputGaps
from roboframework.experiments import input_gaps
from roboframework.experiments.input_gaps import gap_document, main

DAY = date(2024, 5, 2)


def _gaps(shares: Mapping[str, float]) -> InputGaps:
    def gap(share: float) -> InputGap:
        total = GapShare(share=share, reasons=dict.fromkeys(GapReason, 0.0) | {GapReason.NO_ROW_EVER: share})
        stocks = ("000001",) if share else ()
        return InputGap(total=total, years={DAY.year: total}, days={DAY: share}, without_any_row=stocks)

    return InputGaps(
        universe_sizes={DAY: 200}, days_without_universe=(), early_data=None, unknown_groups=("000009",),
        inputs={name: gap(shares.get(name, 0.0)) for name in MEASURED_INPUTS},
    )  # fmt: skip


def test_alphas_that_read_an_input_over_the_limit() -> None:
    """2%를 넘는 입력을 읽는 알파만 따로 재고, 꼭 2%는 넘은 것이 아니며, 막은 알파는 없다.

    @doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
    """
    found = gap_document(_gaps({"lending_balance": 0.0201, "foreign_net": 0.02, "individual_net": 0.5}))
    assert found["inputs_over_limit"] == ["individual_net", "lending_balance"]
    assert found["alphas_to_measure_separately"] == [
        {"name": "F4_individual_flow_20", "inputs_over_limit": ["individual_net"]},
        {"name": "L1_lending_days", "inputs_over_limit": ["lending_balance"]},
        {"name": "L2_lending_change_20", "inputs_over_limit": ["lending_balance"]},
        {"name": "X2_individual_chasing", "inputs_over_limit": ["individual_net"]},
    ]
    assert found["alphas_to_measure_together"] == [
        "F1_foreign_flow_20", "F2_foreign_flow_5", "F3_institution_flow_20", "F5_pension_flow_60", "C1_credit_ratio",
        "C2_credit_change_20", "X1_foreign_buying_dip",
    ]  # fmt: skip
    lending = found["inputs"]["lending_balance"]
    assert (lending["is_over_limit"], lending["delay_days"], lending["stocks_without_any_row"]) == (True, 3, 1)
    assert lending["years"]["2024"]["reasons"]["no_row_ever"] == 0.0201
    assert "days" not in lending
    assert found["stocks_without_security_group"] == 1


def test_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """결과는 표준 출력, 진행은 표준 오류에 적고, 잴 수 없으면 까닭과 2다. 파일을 만들지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#541-새-자료의-입력이-빈-비율
    """
    command = ["--data-dir", str(tmp_path), "--start", "2024-05-02", "--end", "2024-05-03"]
    assert main(command) == 2
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith("error: no ") and len(said.err.splitlines()) == 1

    def measure(folder: Path, start: date, end: date, *, accept_survivors_only: bool, on_progress: object) -> InputGaps:
        assert (folder, start, end, accept_survivors_only) == (tmp_path, DAY, date(2024, 5, 3), True)
        on_progress("2024: foreign_net")
        return _gaps({"credit_ratio": 0.25})

    monkeypatch.setattr(input_gaps, "measure_input_gaps", measure)
    assert main([*command, "--accept-survivors-only", "--daily"]) == 0
    said = capsys.readouterr()
    assert said.err == "2024: foreign_net\n"
    assert json.loads(said.out)["inputs"]["credit_ratio"]["days"] == {"2024-05-02": 0.25}
    assert not list(tmp_path.iterdir())
