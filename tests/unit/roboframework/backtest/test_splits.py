"""검증 구간: 홀드아웃 20%와 간격, 분기 경계, 워크포워드.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from datetime import date, timedelta

import pytest

from roboframework.backtest import (
    HOLDOUT_COUNT_FROM,
    HoldoutSplit,
    split_holdout,
    walk_forward,
)

DAYS = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(200)]


class TestSplitHoldout:
    """split_holdout: 분기마다 다시 계산하는 경계.

    @doc: knowledge/semantic/design/Backtest.md#61-홀드아웃-경계
    """

    def test_last_fifth_is_locked_after_a_gap(self) -> None:
        # 4월 1일 앞은 90일: 홀드아웃 18일, 간격 7일, 열린 구간 65일
        split = split_holdout(DAYS, as_of=date(2026, 5, 20), gap_days=7)

        assert split == HoldoutSplit(
            open_start=DAYS[0],
            open_end=DAYS[64],
            holdout_start=DAYS[72],
            holdout_end=DAYS[89],
            gap_days=7,
        )

    def test_boundary_moves_only_with_the_quarter(self) -> None:
        def split_on(as_of: date) -> HoldoutSplit:
            return split_holdout(DAYS, as_of=as_of, gap_days=7)

        assert split_on(date(2026, 4, 1)) == split_on(date(2026, 6, 30))
        assert split_on(date(2026, 7, 1)).holdout_end == date(2026, 6, 30)

    def test_days_before_2020_do_not_move_the_boundary(self) -> None:
        """2016년부터의 시세를 받아도 같은 분기의 홀드아웃, 간격, 열린 구간의 끝은 2020년부터만 줄 때와 같다."""
        weekdays = [date(2016, 1, 4) + timedelta(days=n) for n in range(3950)]
        weekdays = [day for day in weekdays if day.weekday() < 5]
        recent = [day for day in weekdays if day >= HOLDOUT_COUNT_FROM]
        long = split_holdout(weekdays, as_of=date(2026, 12, 20), gap_days=210)
        short = split_holdout(recent, as_of=date(2026, 12, 20), gap_days=210)
        assert HOLDOUT_COUNT_FROM == date(2020, 1, 2)
        assert long.open_start == weekdays[0] and short.open_start == recent[0]
        assert (long.open_end, long.holdout_start, long.holdout_end) == (
            short.open_end, short.holdout_start, short.holdout_end
        )
        # 그날부터의 날이 없는 가짜 자료는 받은 날을 모두 센다.
        old = [day for day in weekdays if day.year == 2017]
        locked = -(-len(old) // 5)
        assert split_holdout(old, as_of=date(2018, 1, 2), gap_days=10).holdout_start == old[-locked]

    def test_holdout_is_never_shorter_than_a_fifth(self) -> None:
        split = split_holdout(DAYS[:11], as_of=date(2026, 4, 1), gap_days=2)

        assert (split.holdout_end - split.holdout_start).days + 1 == 3

    @pytest.mark.parametrize(
        ("days", "changes", "error"),
        [
            ([], {}, ValueError),
            (DAYS, {"as_of": date(2026, 1, 1)}, ValueError),
            (DAYS, {"gap_days": 72}, ValueError),
            (DAYS, {"gap_days": 0}, ValueError),
            (DAYS, {"gap_days": True}, TypeError),
            (DAYS[::-1], {}, ValueError),
        ],
    )
    def test_invalid_input_is_rejected(self, days: list, changes: dict, error: type) -> None:
        arguments = {"as_of": date(2026, 4, 1), "gap_days": 6}
        with pytest.raises(error):
            split_holdout(days, **(arguments | changes))

    def test_split_days_must_be_in_order(self) -> None:
        with pytest.raises(ValueError):
            HoldoutSplit(
                open_start=DAYS[0],
                open_end=DAYS[5],
                holdout_start=DAYS[5],
                holdout_end=DAYS[9],
                gap_days=1,
            )


class TestWalkForward:
    """walk_forward: 이어지는 검증 구간.

    @doc: knowledge/semantic/design/Backtest.md#62-워크포워드
    """

    def test_validations_are_contiguous_and_end_on_the_last_day(self) -> None:
        folds = walk_forward(DAYS[:24], training_days=10, validation_days=4, gap_days=2)

        positions = [
            tuple(
                DAYS.index(day)
                for day in (
                    fold.training_start,
                    fold.training_end,
                    fold.validation_start,
                    fold.validation_end,
                )
            )
            for fold in folds
        ]
        assert positions == [(0, 9, 12, 15), (4, 13, 16, 19), (8, 17, 20, 23)]

    def test_leftover_days_are_dropped_from_the_front(self) -> None:
        folds = walk_forward(DAYS[:19], training_days=10, validation_days=4, gap_days=2)

        assert len(folds) == 1
        assert folds[0].training_start == DAYS[3]
        assert folds[0].validation_end == DAYS[18]

    @pytest.mark.parametrize(
        "changes", [{"training_days": 100}, {"validation_days": 0}, {"gap_days": 0}]
    )
    def test_invalid_lengths_are_rejected(self, changes: dict) -> None:
        arguments = {"training_days": 10, "validation_days": 4, "gap_days": 2}
        with pytest.raises(ValueError):
            walk_forward(DAYS[:20], **(arguments | changes))
