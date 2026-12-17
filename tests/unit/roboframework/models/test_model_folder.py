"""모델 폴더의 저장과 읽기 테스트.

@doc: knowledge/semantic/design/Models.md#105-저장
"""

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    RISK_FREE_FEATURE,
    RISK_PREMIUM_NAME,
    UNIVERSE_RETURN_FEATURE,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Evaluation,
    EvaluationSplit,
    ModelFileError,
    ModelManifest,
    Observation,
    Period,
    RankLinearModel,
    RiskPremiumModel,
    UniverseReturnFit,
    load_model,
    model_folder,
    save_model,
)


type StoredModel = RankLinearModel | RiskPremiumModel


@pytest.fixture(params=["rank linear", "risk premium"])
def model(
    request: pytest.FixtureRequest, make_manifest: Callable[..., ModelManifest]
) -> StoredModel:
    """짧은 십진수로 떨어지지 않는 계수를 가진, 저장할 수 있는 두 종류의 모델.

    @doc: knowledge/semantic/design/Models.md#105-저장
    """
    period = Period(start=datetime(2020, 1, 2, tzinfo=UTC), end=datetime(2023, 1, 2, tzinfo=UTC))
    evaluation = Evaluation(
        split=EvaluationSplit.TRAINING, period=period, metrics={"mean_rank_correlation": 0.031}
    )
    common = {
        "training_period": period,
        "evaluations": (evaluation,),
        "description": "모멘텀",
    }
    coefficients = {"return_20d": 0.1 / 3, "volume_ratio_5d": -1e-17}
    if request.param == "rank linear":
        return RankLinearModel(manifest=make_manifest(**common), coefficients=coefficients)
    features = (*coefficients, UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE)
    return RiskPremiumModel(
        manifest=make_manifest(features=features, prediction_name=RISK_PREMIUM_NAME, **common),
        coefficients=coefficients,
        universe_return=UniverseReturnFit(
            average_return=0.1 / 7, average_feature=0.2 / 3, slope=-1 / 9
        ),
    )


def _seal(folder: Path, document: dict[str, Any]) -> None:
    """설계의 정의대로 체크섬을 다시 계산해 계수 파일을 쓴다."""
    empty = json.dumps(document | {"sha256": "0" * 64}).encode("utf-8")
    digest = hashlib.sha256((folder / "manifest.json").read_bytes() + empty).hexdigest()
    (folder / "coefficients.json").write_bytes(empty.replace(b"0" * 64, digest.encode()))


def _changed_documents(value: Any) -> Iterator[Any]:
    """값 하나만 다르고 나머지는 같은 JSON 값을 차례로 만든다."""
    if isinstance(value, dict):
        for key, item in value.items():
            for changed in _changed_documents(item):
                yield value | {key: changed}
    elif isinstance(value, list):
        for index, item in enumerate(value):
            for changed in _changed_documents(item):
                yield [*value[:index], changed, *value[index + 1 :]]
    elif isinstance(value, str):
        # 날짜와 버전은 다른 숫자로 바꿔, 형식은 맞고 값만 다른 경우를 만든다.
        yield value.replace("1", "2") if "1" in value else value + "x"
    else:
        yield value + 1
        yield value * 1.0000001


class TestModelFolder:
    """save_model, load_model: 폴더 하나에 쓰고 읽는다.

    @doc: knowledge/semantic/design/Models.md#105-저장
    """

    def test_loaded_model_predicts_the_same(
        self, tmp_path: Path, model: StoredModel, as_of: datetime
    ) -> None:
        folder = tmp_path / "models" / "momentum-kr" / "1.0.0"
        save_model(model, folder)
        loaded = load_model(folder)
        assert type(loaded) is type(model)
        assert loaded.manifest == model.manifest
        assert loaded.coefficients == model.coefficients
        rows = {
            Instrument(market=Market.KR, symbol=str(n), asset_class=AssetClass.STOCK): {
                "return_20d": n * 7 % 5,
                "volume_ratio_5d": n * 3 % 7,
                UNIVERSE_RETURN_FEATURE: 0.1,
                RISK_FREE_FEATURE: 0.0027,
            }
            for n in range(20)
        }
        observation = Observation(as_of=as_of, features=rows)
        assert loaded.predict(observation) == model.predict(observation)
        assert sorted(path.name for path in folder.iterdir()) == [
            "coefficients.json",
            "manifest.json",
        ]
        assert [path.name for path in folder.parent.iterdir()] == ["1.0.0"]

    def test_interrupted_save_leaves_nothing(
        self, tmp_path: Path, model: StoredModel, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write = model_folder._write_durably

        def fail_on_second(path: Path, content: bytes) -> None:
            if path.name == "coefficients.json":
                raise KeyboardInterrupt
            write(path, content)

        monkeypatch.setattr(model_folder, "_write_durably", fail_on_second)
        with pytest.raises(KeyboardInterrupt):
            save_model(model, tmp_path / "1.0.0")
        assert list(tmp_path.iterdir()) == []
        with pytest.raises(FileNotFoundError):
            load_model(tmp_path / "1.0.0")

    def test_does_not_overwrite(self, tmp_path: Path, model: StoredModel) -> None:
        (tmp_path / "1.0.0").mkdir()
        with pytest.raises(FileExistsError):
            save_model(model, tmp_path / "1.0.0")
        assert list((tmp_path / "1.0.0").iterdir()) == []

    @pytest.mark.parametrize(
        "change",
        [
            {"format": "other"},
            {"format": ["roboframework.rank-linear-model"]},
            {"universe_return": None},
            {"universe_return": {"average_return": 0.1, "slope": 0.1}},
            {"format_version": 2},
            {"format_version": True},
            {"name": "other"},
            {"version": "1.0.1"},
            {"extra": 1},
            {"coefficients": None},
            {"coefficients": {"return_20d": 1.0}},
            {"coefficients": {"return_20d": 1.0, "volume_ratio_5d": "1"}},
            {"coefficients": {"return_20d": 1.0, "volume_ratio_5d": float("nan")}},
            {"coefficients": {"return_20d": 1.0, "volume_ratio_5d": 10**400}},
        ],
    )
    def test_rejects_wrong_content(
        self, tmp_path: Path, model: StoredModel, change: dict[str, Any]
    ) -> None:
        save_model(model, tmp_path / "m")
        document = json.loads((tmp_path / "m" / "coefficients.json").read_text("utf-8"))
        _seal(tmp_path / "m", document)
        assert load_model(tmp_path / "m").coefficients == model.coefficients
        # 체크섬이 맞아도 내용이 설명서와 맞지 않으면 거부한다.
        _seal(tmp_path / "m", document | change)
        with pytest.raises(ModelFileError):
            load_model(tmp_path / "m")

    @pytest.mark.parametrize("name", ["coefficients.json", "manifest.json"])
    def test_rejects_broken_files(
        self, tmp_path: Path, model: StoredModel, name: str
    ) -> None:
        save_model(model, tmp_path / "m")
        path = tmp_path / "m" / name
        content = path.read_bytes()
        for broken in (content[: len(content) // 2], b"\xff\xfe", b"[]", b""):
            path.write_bytes(broken)
            with pytest.raises(ModelFileError):
                load_model(tmp_path / "m")
        path.unlink()
        with pytest.raises(FileNotFoundError):
            load_model(tmp_path / "m")

    @pytest.mark.parametrize("name", ["coefficients.json", "manifest.json"])
    def test_detects_every_changed_value(
        self, tmp_path: Path, model: StoredModel, name: str
    ) -> None:
        save_model(model, tmp_path / "m")
        path = tmp_path / "m" / name
        document = json.loads(path.read_text("utf-8"))
        changes = list(_changed_documents(document))
        assert len(changes) >= 7
        for changed in changes:
            assert changed != document
            path.write_text(json.dumps(changed, ensure_ascii=False, indent=2) + "\n", "utf-8")
            with pytest.raises(ModelFileError):
                load_model(tmp_path / "m")
        # 같은 방법으로 원래 값을 쓰면 읽힌다. 위의 오류가 쓰는 방법 때문이 아님을 보인다.
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", "utf-8")
        assert load_model(tmp_path / "m").manifest == model.manifest

    @pytest.mark.parametrize(
        ("name", "old", "new"),
        [
            ("manifest.json", b"2023-01-02", b"2023-01-03"),
            ("manifest.json", b'"lookback": 60', b'"lookback": 61'),
            ("manifest.json", b"0.031", b"0.032"),
            ("coefficients.json", b"0.0333", b"0.0334"),
            ("coefficients.json", b"-1e-17", b"1e-17"),
        ],
    )
    def test_valid_looking_change_fails_by_checksum(
        self, tmp_path: Path, model: StoredModel, name: str, old: bytes, new: bytes
    ) -> None:
        save_model(model, tmp_path / "m")
        path = tmp_path / "m" / name
        content = path.read_bytes()
        assert old in content
        path.write_bytes(content.replace(old, new))
        with pytest.raises(ModelFileError, match="checksum"):
            load_model(tmp_path / "m")

    @pytest.mark.parametrize("name", ["coefficients.json", "manifest.json"])
    def test_detects_every_changed_byte(
        self, tmp_path: Path, model: StoredModel, name: str
    ) -> None:
        save_model(model, tmp_path / "m")
        path = tmp_path / "m" / name
        content = path.read_bytes()
        for index, byte in enumerate(content):
            path.write_bytes(content[:index] + bytes([byte ^ 1]) + content[index + 1 :])
            with pytest.raises(ModelFileError):
                load_model(tmp_path / "m")

    def test_rejects_other_models(self, tmp_path: Path) -> None:
        with pytest.raises(TypeError):
            save_model(None, tmp_path / "m")  # type: ignore[arg-type]
        assert list(tmp_path.iterdir()) == []
