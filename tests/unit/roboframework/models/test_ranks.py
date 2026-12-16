"""순위 점수와 순위 상관 테스트.

@doc: knowledge/semantic/design/Models.md#101-모델의-식
"""

import pytest

from roboframework.models._ranks import rank_correlation, rank_scores


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([30.0, 10.0, 20.0], [0.5, -0.5, 0.0]),
        ([1.0, 1e12, 2.0, 3.0, 4.0], [-0.5, 0.5, -0.25, 0.0, 0.25]),
        ([5.0, 1.0, 5.0], [0.25, -0.5, 0.25]),
        ([7.0, 7.0], [0.0, 0.0]),
        ([7.0], [0.0]),
        ([], []),
    ],
)
def test_rank_scores(values: list[float], expected: list[float]) -> None:
    """작은 값부터 -0.5에서 0.5까지 펴고, 같은 값은 평균 순위를 받는다.

    @doc: knowledge/semantic/design/Models.md#101-모델의-식
    """
    assert rank_scores(values) == pytest.approx(expected)


def test_rank_correlation() -> None:
    """순서가 같으면 1, 거꾸로면 -1이고, 모두 같은 값이면 없다.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """
    assert rank_correlation([1, 2, 3], [10, 20, 9999]) == pytest.approx(1)
    assert rank_correlation([1, 2, 3], [3, 2, 1]) == pytest.approx(-1)
    # 순위 차이가 0, 1, 1이므로 1 - 6 × 2 / (3 × 8) = 0.5다.
    assert rank_correlation([1, 2, 3], [1, 3, 2]) == pytest.approx(0.5)
    assert rank_correlation([1, 1, 1], [1, 2, 3]) is None
    assert rank_correlation([1, 2, 3], [4, 4, 4]) is None
    assert rank_correlation([1], [2]) is None
