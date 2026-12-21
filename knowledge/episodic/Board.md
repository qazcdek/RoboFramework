# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → backtest
- 목표: `Portfolio.md` 8절 순서 5의 backtest 몫. 전략이 고른 통계량(예: 저변동성과 크기 비례 전략의 `volatility_60d`)을 백테스트가 함께 계산해 `PortfolioInputs.observation`에 넣어, 지금 `ValueError`로 거부되는 두 전략을 `compare-strategies`로 돌릴 수 있게 한다.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`, `Experiments.md`를 먼저 고치고 `backtest/`, `experiments/`와 그 테스트를 고친다. models의 파일은 고치지 않는다. 전략이 필요한 통계량을 밝히는 방법이 models 쪽에 없거나 모자라면 막힘으로 올린다.
- 완료 조건: (1) 전략이 필요로 하는 통계량을 예측 모델의 통계량과 함께(또는 따로) 그날까지의 자료로 계산해 넘긴다. 미래를 읽지 않는다는 테스트가 있다. (2) `LowVolatilityStrategy`와 `ForecastSizeWeightStrategy`가 전략 파일로 `compare-strategies`에서 돈다는 테스트가 있다. (3) 지금 정책과 이미 되던 전략의 결과는 그대로다. (4) `projinit check`가 모두 통과한다. 진짜 `private/`의 시도 기록에 시도를 더하지 않는다.
- 참고: `Portfolio.md` 5, 8절, E544, E563, `Experiments.md` 5.3절.

### M2-T8 → models
- 목표: `Portfolio.md` 8절 순서 6의 models 몫. 4절의 속도(목표 비중으로 조금씩 옮기기)를 전략에 넣는다.
- 범위: models의 쓰는 곳 안에서 `Portfolio.md`를 먼저 맞추고 `models/`와 그 테스트를 고친다. backtest의 파일은 고치지 않는다.
- 완료 조건: (1) 4절의 속도를 만든다. 4.1의 예를 그대로 테스트로 두고, 무작위 여러 날에서 옮기는 일이 끝난다는 테스트를 둔다. (2) 속도를 정해 두지 않을 값이면 지금의 하이퍼파라미터 어휘처럼 강화학습이 고를 수 있게 밝힌다(E538). 새 공개 이름이 생기면 보고 본문에 적는다. (3) 지금 전략의 기본 동작은 그대로다. (4) `projinit check`가 모두 통과한다.
- 참고: `Portfolio.md` 4, 8절, E538, E544, S34.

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
