# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → models
- 목표: backtest가 `window_aligned`로 옮겨(E656) 부르는 곳이 없어진 `DailySeries._from_aligned`를 지운다(R32의 순서).
- 범위: models의 쓰는 곳 안에서 `Features.md` 3.1절과 `features/series.py`, 그 테스트를 고친다. 같은 시간에 engine이 `QuoteColumns.align`을 지우므로, models의 테스트도 `align`을 부르지 않게 `window_aligned`로 바꾼다.
- 완료 조건: (1) `_from_aligned`와 그것만을 위한 코드가 없다. (2) `features/`와 그 테스트에서 `QuoteColumns.align`을 부르는 곳이 없다. 맞춘 결과를 쓰는 테스트들은 `_from_window_aligned`로 같은 것을 본다. (3) `projinit check`가 모두 통과한다(engine의 정리가 끝난 뒤 다시 돌린다).
- 평가: 간단
- 참고: E656, R32, `Native.md` 6.5절.

### M2-T12 → engine
- 목표: 부르는 곳이 없어진 `QuoteColumns.align`을 지운다(R32의 순서). `window_aligned`와 `align_columns`는 그대로 둔다.
- 범위: engine의 쓰는 곳 안에서 `Native.md`, `rust/src/lib.rs`, `_native_fallback.py`, 그 테스트를 고친다. 같은 시간에 models가 `features/`에서 `align`을 부르는 곳을 없앤다.
- 완료 조건: (1) Rust와 대체 구현에 `align`이 없고, `window_aligned`의 뒤 9개 값을 `align_columns`와 견주는 테스트로 맞춘 값을 지킨다. (2) 저장소 전체(`src/`, `tests/`)에서 `QuoteColumns.align`을 부르는 곳이 없다(models 정리 뒤). (3) `projinit check`가 모두 통과한다.
- 평가: 간단
- 참고: E656, R32, `Native.md` 6.5, 8절.

## 공유 요약

### 실험 시간 재기(3차)
- 근거: M2-T12, E643. 2단계 뒤 같은 실험: 시세 읽기 130초, 워크포워드 818초(1차 1,756초, 2차 1,027초).
- 누적: `features/selected.py:31` 299초, `backtest/history.py:45 series` 287초, `features/series.py:123 _from_aligned` 198초, `formula_values.py:31 value` 166초, `backtest/stored_data.py:107 quotes` 155초.
- 자기 시간: `formula_values.py:35 _at` 52초, `features/series.py:141 <genexpr>` 43초(6.6억 번), `features/series.py:81 _from_window` 38초, `features/series.py:114 <genexpr>` 34초(3억 번), `features/series.py:140 pick` 32초(2,000만 번), `features/series.py:111 <genexpr>` 24초(3억 번).

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
