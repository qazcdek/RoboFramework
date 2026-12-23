"""실험의 값, JSON, 실험 ID 테스트.

@doc: knowledge/semantic/design/Models.md#112-실험-파일
"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import DataKind, PartKind, find_part
from roboframework.models import (
    Experiment,
    ExperimentError,
    experiment_from_json,
    experiment_to_json,
    read_experiment,
    write_experiment,
)

type Document = dict[str, Any]


def _load(document: object) -> Experiment:
    return experiment_from_json(json.dumps(document))


class TestExperiment:
    """Experiment: 실험 하나의 값.

    @doc: knowledge/semantic/design/Models.md#112-실험-파일
    """

    def test_derived_values(self, experiment_document: Document) -> None:
        experiment = _load(experiment_document)
        assert (experiment.window, experiment.horizon_days) == (147, 20)
        assert experiment.is_tradable
        assert experiment.prediction_name == "forward_risk_premium_20d"
        assert experiment.data == {DataKind.DAILY_BARS, DataKind.RISK_FREE_RATE}
        assert [column.name for column in experiment.columns] == [
            "return_126d_skip_21d",
            "return_21d",
            "trading_value_60d",
            "volatility_60d",
        ]

    def test_research_target_is_not_tradable(self, experiment_document: Document) -> None:
        experiment_document["target"]["name"] = "forward_excess_return"
        experiment_document["architecture"] = {"name": "rank_linear", "params": {}}
        experiment = _load(experiment_document)
        assert not experiment.is_tradable
        assert experiment.prediction_name == "forward_excess_return_20d"
        assert experiment.data == {DataKind.DAILY_BARS}

    def test_round_trip(self, tmp_path: Path, experiment_document: Document) -> None:
        experiment = _load(experiment_document)
        path = tmp_path / "experiment.json"
        write_experiment(experiment, path)
        assert read_experiment(path) == experiment
        assert experiment_from_json(experiment_to_json(experiment)) == experiment
        with pytest.raises(FileExistsError):
            write_experiment(experiment, path)
        path.write_bytes(b"\xff")
        with pytest.raises(ExperimentError, match="UTF-8"):
            read_experiment(path)


def _reverse_features(document: Document) -> None:
    document["features"].reverse()


def _use_floats(document: Document) -> None:
    document["periods"]["training_days"] = 504.0
    document["features"][0]["params"]["days"] = 126.0


def _change_seed(document: Document) -> None:
    document["seed"] = 7


def _shorten_training(document: Document) -> None:
    document["periods"]["training_days"] = 503


def _shorten_validation(document: Document) -> None:
    document["periods"]["validation_days"] = 125


def _shorten_feature(document: Document) -> None:
    document["features"][0]["params"]["days"] = 125


def _shorten_horizon(document: Document) -> None:
    document["target"]["params"]["horizon_days"] = 19


def _shrink_universe(document: Document) -> None:
    document["universe"]["params"]["size"] = 199


def _drop_feature(document: Document) -> None:
    document["features"].pop()


class TestFormulas:
    """식으로 적은 통계량을 고른 실험.

    @doc: knowledge/semantic/design/Features.md#91-실험-파일에-적는-모양
    """

    def _with(self, document: Document, text: str) -> Document:
        changed = copy.deepcopy(document)
        changed["features"].append({"name": "formula", "params": {"text": text}})
        return changed

    def test_window_bars_and_id(self, experiment_document: Document) -> None:
        plain = _load(experiment_document)
        assert not plain.uses_full_bars
        experiment = _load(self._with(experiment_document, "-delay(close,150)/open"))
        assert experiment.window == 171
        assert experiment.uses_full_bars
        same = _load(self._with(experiment_document, "2 * (delay(close, 150) / open) + 1"))
        assert same.id == experiment.id != plain.id
        assert _load(json.loads(experiment_to_json(experiment))) == experiment
        assert not _load(self._with(experiment_document, "returns")).uses_full_bars

    def test_rejects_wrong_and_repeated_formulas(self, experiment_document: Document) -> None:
        with pytest.raises(ExperimentError, match="unknown input 'price'"):
            _load(self._with(experiment_document, "price/close"))
        with pytest.raises(ExperimentError, match="formula.text must be str"):
            _load(self._with(experiment_document, 3))  # type: ignore[arg-type]
        twice = self._with(self._with(experiment_document, "returns"), "-returns")
        with pytest.raises(ExperimentError, match="must not repeat"):
            _load(twice)


class TestId:
    """Experiment.id: 뜻이 같으면 같고 다르면 다른 ID.

    @doc: knowledge/semantic/design/Models.md#112-실험-파일
    """

    @pytest.mark.parametrize("change", [_reverse_features, _use_floats, _change_seed])
    def test_same_meaning_has_same_id(
        self, experiment_document: Document, change: Callable[[Document], None]
    ) -> None:
        changed = copy.deepcopy(experiment_document)
        change(changed)
        assert _load(changed).id == _load(experiment_document).id

    @pytest.mark.parametrize(
        "change",
        [
            _shorten_training,
            _shorten_validation,
            _shorten_feature,
            _shorten_horizon,
            _shrink_universe,
            _drop_feature,
        ],
    )
    def test_different_meaning_has_different_id(
        self, experiment_document: Document, change: Callable[[Document], None]
    ) -> None:
        changed = copy.deepcopy(experiment_document)
        change(changed)
        assert _load(changed).id != _load(experiment_document).id

    def test_part_revision_changes_id(
        self, experiment_document: Document, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        experiment = _load(experiment_document)
        before = experiment.id
        monkeypatch.setattr(type(find_part(PartKind.FEATURE, "volatility")), "revision", 2)
        assert experiment.id != before
        monkeypatch.undo()
        # 쓰지 않은 부품의 판은 상관없다.
        monkeypatch.setattr(type(find_part(PartKind.FEATURE, "universe_return")), "revision", 2)
        assert experiment.id == before


class TestRejects:
    """틀린 실험 파일.

    @doc: knowledge/semantic/design/Models.md#112-실험-파일
    """

    @pytest.mark.parametrize(
        ("path", "value"),
        [
            (("format",), "other"),
            (("format_version",), True),
            (("format_version",), 2),
            (("extra",), 1),
            (("periods", "training_days"), 0),
            (("periods", "training_days"), 20),
            (("periods", "validation_days"), 20),
            (("periods", "start"), "2024-01-01"),
            (("universe", "name"), "unknown"),
            (("universe", "name"), ["top_trading_value"]),
            (("universe", "params"), None),
            (("features",), []),
            (("features",), {"name": "momentum"}),
            (("features", 0, "params", "days"), 126.5),
            (("features", 1), {"name": "volatility", "params": {"days": 60}}),
            (("features", 0), {"name": "universe_return", "params": {"days": 126}}),
            (("target", "params"), {}),
            (("architecture", "params", "uses_market_trend"), 1),
            (("architecture", "params", "uses_market_trend"), True),
            (("seed",), -1),
            (("seed",), None),
        ],
    )
    def test_rejects(
        self, experiment_document: Document, path: tuple[str | int, ...], value: object
    ) -> None:
        target: Any = experiment_document
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        with pytest.raises(ExperimentError):
            _load(experiment_document)

    @pytest.mark.parametrize("key", ["format", "periods", "features", "seed"])
    def test_rejects_missing_keys(self, experiment_document: Document, key: str) -> None:
        del experiment_document[key]
        with pytest.raises(ExperimentError):
            _load(experiment_document)

    def test_rejects_repeated_keys_and_broken_text(self, experiment_document: Document) -> None:
        text = json.dumps(experiment_document)
        with pytest.raises(ExperimentError, match="repeated"):
            experiment_from_json(text.replace('"seed": 0', '"seed": 0, "seed": 1'))
        with pytest.raises(ExperimentError):
            experiment_from_json(text[:-1])
        with pytest.raises(TypeError):
            experiment_from_json(b"{}")  # type: ignore[arg-type]
