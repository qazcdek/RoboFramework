"""시세 밖의 자료로 만든 통계량의 계열 new_data, 자동 검사의 가짜 시장, 실험이 밝히는 자료.

@doc: knowledge/semantic/design/Features.md#115-시험의-차례
"""

import json
from typing import Any

from roboframework.features import DataKind, PartKind, find_part
from roboframework.features.formula_text import EXTERNAL_INPUTS, parse_formula
from roboframework.models import (
    alpha_catalog,
    check_part,
    experiment_from_json,
    new_data_catalog,
    propose_alphas,
)
from roboframework.models.homework import NEW_DATA


class TestNewDataCatalog:
    """계열 new_data: 13개, 공매도 둘은 막음, 공개 목록은 그대로, 숙제는 막은 것을 고르지 않음.

    @doc: knowledge/semantic/design/Features.md#115-시험의-차례
    """

    def test_thirteen_with_the_short_two_blocked(self) -> None:
        catalog = new_data_catalog()
        assert len(catalog) == 13
        assert {item.source for item in catalog} == {NEW_DATA}
        assert [item.priority for item in catalog] == list(range(1, 14))
        blocked = [item.name for item in catalog if item.blocked]
        assert blocked == ["B1_short_share_20", "B2_short_surge"]
        windows = {item.name[:2]: parse_formula(item.choice.params["text"]).window for item in catalog}
        assert windows == {
            "F1": 41, "F2": 26, "F3": 41, "F4": 41, "F5": 81, "B1": 41, "B2": 81,
            "C1": 1, "C2": 83, "L1": 83, "L2": 83, "X1": 60, "X2": 62,
        }
        used = {name for item in catalog for name in parse_formula(item.choice.params["text"]).external_inputs}
        assert used == set(EXTERNAL_INPUTS)

    def test_public_list_is_unchanged(self) -> None:
        assert all(not item.blocked for item in alpha_catalog())
        assert all(not parse_formula(item.choice.params["text"]).external_inputs for item in alpha_catalog())

    def test_homework_skips_the_blocked(self) -> None:
        proposed = propose_alphas(
            new_data_catalog(), set(), [], count=20, sources={"public_list": 1.0, "variation": 0.0},
            level=1, horizon_days=20, seed=1,
        )
        texts = {item.choice.params["text"] for item in proposed}
        assert len(proposed) == 11
        assert all("short_volume" not in text for text in texts)
        assert {item.origin for item in proposed} == {"public_list"}


class TestNewDataChecks:
    """자동 검사(Features.md 8.4)의 가짜 시장에 새 입력이 있어 새 자료의 식도 검사를 지난다.

    @doc: knowledge/semantic/design/Features.md#118-dailyseries의-새-열
    """

    def test_catalog_passes_the_checks(self) -> None:
        texts = [item.choice.params["text"] for item in new_data_catalog()]
        check_part(find_part(PartKind.FEATURE, "formula"), [{"text": text} for text in texts])

    def test_path_with_external_input(self) -> None:
        check_part(
            find_part(PartKind.FEATURE, "formula_path"),
            [{"text": parse_formula("lending_balance/mean(volume,20)").text, "days": 5}],
        )


class TestExperimentData:
    """실험이 밝히는 자료: 새 입력을 쓰면 그 종류와 열 이름, 쓰지 않으면 지금과 같음.

    @doc: knowledge/semantic/design/Features.md#118-dailyseries의-새-열
    """

    def test_old_experiment_is_unchanged(self, experiment_document: dict[str, Any]) -> None:
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert experiment.data == {DataKind.DAILY_BARS, DataKind.RISK_FREE_RATE}
        assert experiment.external_inputs == ()
        assert not experiment.uses_external_data

    def test_new_inputs_are_declared(self, experiment_document: dict[str, Any]) -> None:
        catalog = {item.name[:2]: item for item in new_data_catalog()}
        experiment_document["features"] += [
            {"name": "formula", "params": dict(catalog[key].choice.params)} for key in ("F1", "C2", "L1")
        ]
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert experiment.data == {
            DataKind.DAILY_BARS,
            DataKind.RISK_FREE_RATE,
            DataKind.INVESTOR_FLOWS,
            DataKind.CREDIT,
            DataKind.LENDING,
        }
        assert experiment.external_inputs == ("credit_balance", "foreign_net", "lending_balance")
        assert experiment.uses_external_data
