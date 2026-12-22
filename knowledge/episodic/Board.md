# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → backtest
- 목표: 2층 규칙의 판을 전략 시도와 운용 시도의 ID에 넣어, 규칙이 바뀐 뒤의 결과를 새 시도로 센다(사용자 결정 E783). 옛 기록은 그대로 둔다.
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md`(5.3 전략 견주기, 5.5 운용 설정)를 먼저 고치고 `experiments/`와 그 테스트를 고친다. models 파일은 고치지 않는다.
- 완료 조건: (1) `from roboframework.models import PORTFOLIO_RULES_VERSION`(지금 2, `Portfolio.md` 3.6)을 전략 시도(`compare-strategies`)와 운용 시도(`allocate`)의 ID 계산에 넣는다. 기록의 내용에도 판을 적어 사람이 볼 수 있게 한다. (2) 옛 기록(판이 없는 것)은 판 1로 읽고 그대로 보인다(`allocations`, 순위, 전략 견주기 목록이 깨지지 않음). 옛 시도를 같은 설정으로 다시 부르면 새 시도가 생긴다. (3) 끝나지 않은 GRPO 시도를 이어 가는 것(E770)은 같은 판일 때만이다. (4) 테스트: 판이 다르면 ID가 다름, 옛 기록 읽기, 판이 같은 이어 가기. (5) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 평가: 간단
- 참고: E776, E783, E787, `Portfolio.md` 3.6, `Experiments.md` 5.3·5.5.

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
