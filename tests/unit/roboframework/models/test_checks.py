"""모델 패키지의 값 검사 함수 테스트.

@doc: knowledge/semantic/design/Models.md#3-값-검사
"""

from decimal import Decimal

import pytest

from roboframework.models._checks import require_name, require_real, to_tuple


class TestRequireReal:
    """require_real: int와 float를 float로 받고 나머지를 막는다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """

    def test_accepts_int_and_float(self) -> None:
        assert require_real(3, "x") == 3.0
        assert isinstance(require_real(3, "x"), float)
        assert require_real(-0.25, "x") == -0.25

    @pytest.mark.parametrize("value", [True, Decimal("1"), "1", None])
    def test_rejects_other_types(self, value: object) -> None:
        with pytest.raises(TypeError, match="x"):
            require_real(value, "x")

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_rejects_non_finite(self, value: float) -> None:
        with pytest.raises(ValueError, match="finite"):
            require_real(value, "x")


class TestRequireName:
    """require_name: 소문자·숫자·밑줄 이름만 받는다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """

    @pytest.mark.parametrize("value", ["a", "return_20d", "x1_y2"])
    def test_accepts_snake_case(self, value: str) -> None:
        assert require_name(value, "n") == value

    def test_rejects_non_str(self) -> None:
        with pytest.raises(TypeError):
            require_name(1, "n")

    @pytest.mark.parametrize("value", ["", "Return", "1a", "_a", "a-b", "a b", " a"])
    def test_rejects_bad_shape(self, value: str) -> None:
        with pytest.raises(ValueError, match="n"):
            require_name(value, "n")


class TestToTuple:
    """to_tuple: 문자열이 아닌 반복 가능한 값을 튜플로 바꾼다.

    @doc: knowledge/semantic/design/Models.md#3-값-검사
    """

    def test_converts_collections(self) -> None:
        assert to_tuple([1, 2], "v") == (1, 2)
        assert to_tuple((x for x in "ab"), "v") == ("a", "b")
        assert to_tuple({3}, "v") == (3,)

    @pytest.mark.parametrize("value", ["ab", b"ab", 1, None])
    def test_rejects_strings_and_scalars(self, value: object) -> None:
        with pytest.raises(TypeError, match="v"):
            to_tuple(value, "v")
