"""설명서 JSON 파일 쓰기와 읽기 테스트.

@doc: knowledge/semantic/design/Models.md#7-설명서-파일
"""

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from roboframework.market import Currency, Market
from roboframework.models import (
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ManifestFormatError,
    ModelKind,
    ModelManifest,
    Period,
    manifest_from_json,
    manifest_to_json,
    read_manifest,
    write_manifest,
)

_SEOUL = ZoneInfo("Asia/Seoul")


@pytest.fixture
def full_manifest(make_manifest: Callable[..., ModelManifest]) -> ModelManifest:
    """모든 선택 필드를 채운 설명서.

    @doc: knowledge/semantic/design/Models.md#71-형식
    """
    return make_manifest(
        markets={Market.US, Market.KR},
        holding_period=HoldingPeriod(minimum=timedelta(minutes=30), maximum=timedelta(days=90)),
        training_period=Period(
            start=datetime(2020, 1, 1, tzinfo=_SEOUL), end=datetime(2023, 1, 1, tzinfo=_SEOUL)
        ),
        evaluations=[
            Evaluation(
                split=EvaluationSplit.HOLDOUT,
                period=Period(
                    start=datetime(2024, 1, 1, tzinfo=_SEOUL),
                    end=datetime(2025, 1, 1, tzinfo=_SEOUL),
                ),
                metrics={"total_return": 0.08, "trade_count": 40},
            )
        ],
        description="국내 모멘텀",
    )


def _document(manifest: ModelManifest) -> dict[str, Any]:
    return json.loads(manifest_to_json(manifest))


class TestManifestToJson:
    """manifest_to_json: 정해진 키 순서와 표기.

    @doc: knowledge/semantic/design/Models.md#71-형식
    """

    def test_writes_fixed_layout(self, full_manifest: ModelManifest) -> None:
        text = manifest_to_json(full_manifest)
        document = json.loads(text)
        assert list(document) == [
            "format",
            "format_version",
            "name",
            "version",
            "kind",
            "description",
            "features",
            "prediction_name",
            "base_currency",
            "markets",
            "asset_classes",
            "holding_period",
            "data",
            "training_period",
            "evaluations",
        ]
        assert document["format"] == "roboframework.model-manifest"
        assert document["format_version"] == 2
        assert document["base_currency"] is None
        assert document["markets"] == ["KR", "US"]
        assert document["asset_classes"] == ["etf", "stock"]
        assert document["holding_period"] == {"minimum_seconds": 1800, "maximum_seconds": 7776000}
        assert document["data"] == [{"market": "KR", "interval": "1d", "lookback": 60}]
        assert document["training_period"]["start"] == "2020-01-01T00:00:00+09:00"
        assert "국내 모멘텀" in text
        assert text.endswith("}\n")
        assert text.startswith('{\n  "format"')
        assert manifest_to_json(full_manifest) == text

    def test_writes_null_training_period(self, make_manifest: Callable[..., ModelManifest]) -> None:
        assert _document(make_manifest())["training_period"] is None

    def test_writes_policy_base_currency(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        policy = make_manifest(kind=ModelKind.POLICY, base_currency=Currency.USD)
        assert _document(policy)["base_currency"] == "USD"

    def test_rejects_non_manifest(self) -> None:
        with pytest.raises(TypeError, match="ModelManifest"):
            manifest_to_json({"name": "x"})  # type: ignore[arg-type]


class TestManifestFromJson:
    """manifest_from_json: 같은 설명서로 되읽고 형식 오류를 ManifestFormatError로 낸다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """

    def test_round_trip(
        self, full_manifest: ModelManifest, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        policy = make_manifest(kind=ModelKind.POLICY, base_currency=Currency.KRW)
        for manifest in (full_manifest, make_manifest(), policy):
            assert manifest_from_json(manifest_to_json(manifest)) == manifest

    def test_rejects_non_str(self, full_manifest: ModelManifest) -> None:
        with pytest.raises(TypeError, match="str"):
            manifest_from_json(manifest_to_json(full_manifest).encode())  # type: ignore[arg-type]

    @pytest.mark.parametrize("text", ["{", "[]", "null", '"manifest"'])
    def test_rejects_non_object(self, text: str) -> None:
        with pytest.raises(ManifestFormatError):
            manifest_from_json(text)

    @pytest.mark.parametrize(
        "change",
        [
            lambda d: d.update(format="other"),
            lambda d: d.update(format_version=1),
            lambda d: d.update(format_version=3),
            lambda d: d.update(format_version=True),
            lambda d: d.pop("name"),
            lambda d: d.update(nmae="typo"),
            lambda d: d.update(kind="strategy"),
            lambda d: d.pop("base_currency"),
            lambda d: d.update(base_currency="KRW"),
            lambda d: d.update(kind="policy"),
            lambda d: d.update(kind="policy", base_currency="JPY"),
            lambda d: d.update(kind="policy", base_currency=["KRW"]),
            lambda d: d.update(markets=["JP"]),
            lambda d: d.update(markets="KR"),
            lambda d: d.update(features="return_20d"),
            lambda d: d.update(version=1),
            lambda d: d.update(description=None),
            lambda d: d.update(holding_period=[60, 120]),
            lambda d: d["holding_period"].update(minimum_seconds=1.0),
            lambda d: d["holding_period"].pop("maximum_seconds"),
            lambda d: d["data"][0].update(lookback=True),
            lambda d: d["data"][0].update(interval="2d"),
            lambda d: d["data"][0].update(extra=1),
            lambda d: d.update(training_period={"start": "2020-01-01T00:00:00", "end": "2021-01-01T00:00:00"}),
            lambda d: d["training_period"].update(start="yesterday"),
            lambda d: d["training_period"].update(start=0),
            lambda d: d["evaluations"][0].update(metrics=[["total_return", 0.1]]),
            lambda d: d["evaluations"][0]["metrics"].update(total_return="high"),
            lambda d: d["evaluations"][0].update(split="training"),
        ],
    )
    def test_rejects_bad_content(
        self, full_manifest: ModelManifest, change: Callable[[dict[str, Any]], object]
    ) -> None:
        document = _document(full_manifest)
        change(document)
        with pytest.raises(ManifestFormatError):
            manifest_from_json(json.dumps(document))

    def test_rejects_non_finite_metric(self, full_manifest: ModelManifest) -> None:
        text = manifest_to_json(full_manifest).replace("0.08", "NaN")
        with pytest.raises(ManifestFormatError, match="finite"):
            manifest_from_json(text)

    def test_format_error_is_value_error(self) -> None:
        assert issubclass(ManifestFormatError, ValueError)


class TestManifestFiles:
    """write_manifest와 read_manifest: UTF-8 파일로 쓰고 읽는다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """

    def test_write_then_read(self, tmp_path: Path, full_manifest: ModelManifest) -> None:
        path = tmp_path / "manifest.json"
        path.write_text("old", encoding="utf-8")
        write_manifest(full_manifest, path)
        assert path.read_bytes() == manifest_to_json(full_manifest).encode("utf-8")
        assert read_manifest(path) == full_manifest
        assert read_manifest(str(path)) == full_manifest

    def test_write_rejects_non_manifest_without_touching_file(self, tmp_path: Path) -> None:
        path = tmp_path / "manifest.json"
        with pytest.raises(TypeError):
            write_manifest("manifest", path)  # type: ignore[arg-type]
        assert not path.exists()

    def test_write_to_missing_folder(self, tmp_path: Path, full_manifest: ModelManifest) -> None:
        with pytest.raises(OSError):
            write_manifest(full_manifest, tmp_path / "missing" / "manifest.json")

    def test_read_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            read_manifest(tmp_path / "manifest.json")

    def test_read_non_utf8(self, tmp_path: Path) -> None:
        path = tmp_path / "manifest.json"
        path.write_bytes(b"\xff\xfe{")
        with pytest.raises(ManifestFormatError, match="UTF-8"):
            read_manifest(path)
