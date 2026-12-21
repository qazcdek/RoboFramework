# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → engine
- 목표: Rust 3단계(E644). 같은 실험을 다시 재 보니 `features/series.py`의 `DailySeries._from_aligned`가 198초를 쓴다. `QuoteColumns.align`이 낸 맞춘 값(길이 `stop − first`)에서 그날 행의 값(`closes[row − first]` 등)을 Python 생성식으로 6.6억 번 골라 튜플을 만들기 때문이다. Rust가 이미 그 값을 들고 있으니 `align`이 행의 값(1단계 `window`가 내던 종가·거래량·시가·고가·저가 튜플)도 함께 내게 한다.
- 범위: engine의 쓰는 곳 안에서 `Native.md`를 먼저 고치고 `rust/`, `_native*`, `tests/unit/roboframework/native/`를 고친다. `features/`는 읽기만 한다. models가 `_from_aligned`를 바꾸는 일은 다음에 맡긴다.
- 완료 조건: (1) `align`의 항목이 행의 값도 담는다. 모양은 권장하는 안으로 정하고 보고 본문에 적는다(예: 앞쪽에 `window`의 `(열, 행, 종가, 거래량, 시가, 고가, 저가)`를 그대로 두고 뒤에 맞춘 9개 값을 붙여, `window` 항목과 맞춘 값을 한 번에 줌). 지금 `align`을 쓰는 곳(`_from_aligned`, backtest의 `QuoteHistory`)이 깨지지 않게 바꾸는 순서를 보고에 적는다(예: 새 메서드나 키워드로 내고 옛 모양은 다음 단계에서 없앰). (2) Rust와 대체 구현 모두 행의 값이 `window`와 비트까지 같다는 테스트가 있다. (3) 행의 값 튜플을 만드는 비용이 `_from_aligned`의 Python 반복보다 작다는 것을 잰 값으로 보인다. (4) `projinit check`가 모두 통과한다.
- 참고: E644, E632, `Native.md` 5, 6절, 공유 요약 "실험 시간 재기(3차)".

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
