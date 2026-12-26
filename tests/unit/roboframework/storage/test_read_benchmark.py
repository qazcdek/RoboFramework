"""일봉 읽기를 재는 스크립트의 시험.

@doc: knowledge/semantic/design/Data.md#181-재는-방법
"""

import json
from pathlib import Path

import pytest

from roboframework.storage.read_benchmark import main, make_data, run_phase


def test_make_refuses_a_folder_that_is_not_empty(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#181-재는-방법"""
    folder = tmp_path / "marketdata" / "daily_raw" / "KR"
    folder.mkdir(parents=True)
    kept = folder / "2025.parquet"
    kept.write_bytes(b"real data")
    with pytest.raises(ValueError, match="not empty"):
        make_data(tmp_path, symbols=5, first_year=2025, last_year=2025)
    assert kept.read_bytes() == b"real data"
    assert main(["make", str(tmp_path), "--symbols", "5"]) == 2
    assert kept.read_bytes() == b"real data"


def test_make_and_run_small(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#181-재는-방법"""
    data = tmp_path / "made"
    make_data(data, symbols=12, first_year=2019, last_year=2025)
    start = run_phase(data, "start", batch=5)
    columns = run_phase(data, "columns", batch=5)
    assert start["count"] == columns["count"] > 0
    assert run_phase(data, "daily", days=3)["count"] > 0
    assert main(["run", str(data), "--phase", "daily", "--days", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] > 0
