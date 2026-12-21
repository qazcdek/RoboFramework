# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → models
- 목표: 사용자가 정한 잇는 방식(E632)대로, `DailySeries`가 Rust `QuoteColumns.align`이 낸 맞춘 결과를 비공개로 들고, `align_all`(과 `StockTrack`)이 그것이 있으면 다시 계산하지 않고 쓰게 한다. 공개 `compute_selected_features(trading_days, series, ...)`의 모양은 바꾸지 않는다.
- 범위: models의 쓰는 곳 안에서 `Features.md`를 먼저 고치고 `features/series.py`, `features/history.py`(필요한 곳)와 그 테스트를 고친다. 맞춘 결과의 모양은 `Native.md` 6절과 `_native_fallback.py`의 `QuoteColumns.align`·`align_columns`(열마다 `(열, 행, 9개 값)`: 종가, 거래량, 거래대금, 마지막 거래일, 배율 바뀐 날, 일수익률, 시가, 고가, 저가)를 읽어 맞춘다.
- 완료 조건: (1) `DailySeries`에 맞춘 결과를 함께 받는 비공개 생성 경로(지금의 `_from_window`를 넓히거나 새 경로)와, 그 결과가 어느 거래일 목록·구간·`max_stale_days`에 맞춘 것인지 확인해 맞을 때만 쓰는 규칙이 있다. 맞지 않으면 지금처럼 계산한다. (2) `align_all`과 `StockTrack`이 들고 있는 결과를 쓸 때와 계산할 때 결과가 비트까지 같다는 테스트가 있다(Rust와 Python 대체 구현 둘 다). (3) 들고 있지 않은 `DailySeries`(공개 생성자로 만든 것)는 지금과 똑같이 동작한다. (4) backtest가 다음에 부를 이름과 인자를 보고 본문에 적는다. (5) `projinit check`가 모두 통과한다.
- 참고: E632, E616, `Native.md` 6절, `Features.md` 3.1·3.2절.

### M2-T12 → engine
- 목표: 평가자가 짚은 대로(E631), 1단계 테스트 `test_native.py`가 이제 `QuoteColumns` 위에 지은 `QuoteHistory.series`와 견주므로 같은 것끼리 견준다. 비교 기준을 Decimal로 다시 만든 `DailySeries`(backtest의 `test_history.py`가 쓰는 기준)로 바꾼다.
- 범위: engine의 쓰는 곳 안에서 `tests/unit/roboframework/native/`와 `Native.md` 7절만 고친다. 동작은 바꾸지 않는다.
- 완료 조건: (1) Rust와 대체 구현의 `window`가 Decimal로 만든 `DailySeries`와 같다는 비교가 있다. (2) `projinit check`가 모두 통과한다.
- 평가: 간단
- 참고: E631, `tests/unit/roboframework/backtest/test_history.py`.

## 공유 요약

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
