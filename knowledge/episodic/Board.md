# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T14 → backtest
- 목표: 백테스트를 빠르게 하는 backtest 몫(E750, `Native.md` 9.3·9.5). (가) `allocation/`의 `allocate`가 조건이 맞으면 Rust `roboframework._native.allocate_shares`를 부르고 아니면 지금의 `_rebalance`로 돈다(조건: 원화 현금 ≥ 0, 비용 모델 타입이 정확히 `RateCostModel`이나 `ZeroCostModel`, 문맥 반올림 HALF_EVEN; `Native.md` 9.5 "이을 곳"). (나) `backtest/runner.py`의 `_Portfolio.equity()`(포트폴리오·일마다 약 36번 다시 셈)와 `weights`를 상태가 바뀔 때만 다시 세게 한다. 문맥 정밀도(28자리, 60자리)마다 따로 둔다.
- 범위: backtest의 쓰는 곳 안에서 `Allocation.md`·`Backtest.md`를 먼저 고치고 `allocation/`, `backtest/runner.py`와 그 테스트를 고친다. `market.py`는 connectors가 같은 시간에 고친다.
- 완료 조건: (1) 결과가 바뀌지 않는다: 옛 값 테스트와 전체 pytest 통과, `allocate`가 Rust 경로와 Python 경로에서 `as_tuple()`까지 같은 결과를 내는 테스트. (2) 캐시가 상태 변화(매매, 가격 표시, 현금)에서 비워짐을 보는 테스트. (3) `group_timing`을 가짜 시세로 전후 재어 보고 본문에 적는다(실제 시세는 리드가 잼). (4) `projinit check`가 모두 통과한다.
- 참고: E750, E752, `Native.md` 9절, `Allocation.md` 4.3절.

### I64 → backtest
- 목표: 풀 겹침 다시 재기의 실험 쪽(E744, E752). 검사(`screen`, 숙제의 검사)를 할 때 앞선 검사들이 쌓은 풀의 알파를 `ReferenceAlpha`로 만들어 `screen_alphas(…, references=…)`에 넘기고(그 열을 `features`에 함께 계산), 결과의 `references`를 검사 기록에 적어 다시 세울 때(`rebuild_screening`) 쓴다. 계산할 수 없는 비교용 알파(`is_computed` 거짓)는 후보를 풀에 넣고 그 사실을 `screen`·`screenings` 출력과 검사 기록에 남긴다(사용자 결정 E752).
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md` 5.4절과 `ExperimentsHomework.md`를 먼저 고치고 `experiments/screening.py`, `experiments/homework.py`와 그 테스트를 고친다. M2-T14 → backtest를 먼저 하고 이어서 한다.
- 완료 조건: (1) 둘째 검사에서 첫 검사의 풀 알파와 값이 같은 후보가 풀에 들지 않는 테스트(손으로 만든 두 검사). (2) 비교용 알파가 시도 수 M에 들지 않음. (3) 계산할 수 없는 비교용 알파가 기록과 출력에 남음. (4) 옛 검사 기록(references 없음)도 그대로 읽힌다. (5) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도나 검사를 더하지 않는다.
- 참고: E744, E748, E752, S41, `Models.md` 13.12절.

### M2-T14 → connectors
- 목표: `Instrument.__hash__`가 백테스트 자기 시간의 39%다(640만 번, 필드 8개의 얼린 dataclass가 부를 때마다 튜플을 새로 만듦, E750). 해시를 객체마다 한 번만 세게 한다. 어림 −18%.
- 범위: connectors의 쓰는 곳 안에서 `market.py`의 `Instrument`(필요하면 같은 모양의 값 타입)와 `test_market.py`, `Connectors.md` 3.3절.
- 완료 조건: (1) 같음(`==`)과 해시의 뜻은 그대로다(같은 값이면 같은 해시, pickle과 복사 뒤에도 맞음, 얼린 객체를 바꿀 수 없음). (2) 테스트: 같은 값의 두 객체가 같은 해시, pickle 왕복, `dataclasses.replace` 뒤 새 해시. (3) 전체 pytest와 `projinit check`가 모두 통과한다. 결과 값은 바뀌지 않는다.
- 참고: E750, `Native.md` 9.3절.

### M2-T8 → models
- 목표: 3층 순서 4의 models 몫(`Portfolio.md` 11.5, 11.9). GRPO의 정책과 갱신 계산을 만든다. 학습 고리(백테스트에서 그룹을 다시 돌리는 일)는 backtest가 다음에 잇는다.
- 범위: models의 쓰는 곳 안에서 `Portfolio.md` 11절을 먼저 맞추고 `models/`에 새 모듈(예: `models/allocation_policy.py`)과 테스트를 만든다. 11.1 표의 놀람 문구를 "모르면 None"으로 맞춘다(E751의 작은 것).
- 완료 조건: (1) 명세(6.2)·맡긴 비중·하이퍼파라미터·시장 상태·놀람을 숫자 묶음으로 바꾸는 함수(포트폴리오 이름과 자리에 무관, None은 값 0과 '없음' 표시 둘로). (2) 정책: 32×32 망(11.10), 포트폴리오마다 같은 망을 써 비중 점수와 현금 점수를 내고 비중을 뽑는 분포(뽑힌 배분의 로그 확률을 셀 수 있어야 함), 그룹의 절반만 하이퍼파라미터를 뽑음. 결과는 `AllocationDecision`. `AllocationRule`을 이어받은 학습된 규칙(`GrpoRule` 등)은 결정할 때 가장 그럴듯한 배분을 낸다. (3) 갱신: 그룹(G=16 뽑음 + 단순 규칙 둘의 결과)의 보상으로 어드밴티지 = 보상 − 그룹 평균(단순 규칙 포함, E723), 클립 ε 0.2, 기준 정책과의 KL β 0.02, 엔트로피 0.01, 가치망 없음. 정책 저장·읽기. (4) 테스트: 합성 그룹에서 보상이 높은 배분의 확률이 오른다, 이름과 자리를 바꿔도 같은 결정, 저장 왕복. GPU가 있으면 쓰되 CPU에서도 테스트가 돈다. (5) 계산량 어림을 실제 값(E740: 포트폴리오·일 5.5밀리초, 그룹 1.49초)으로 고친다. (6) `projinit check`가 모두 통과한다. 공개 모양을 보고 본문에 적는다.
- 참고: E723, E726, E738, E740, E752, R43, `Portfolio.md` 11절.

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
