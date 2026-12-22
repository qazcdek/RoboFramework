# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → backtest
- 목표: 3층 순서 4의 backtest 몫, GRPO 학습 고리(`Portfolio.md` 11.5, 11.9, 11.11). models의 확정 모양(E760: `AllocationPolicy`, `sample_group`, `GroupOutcome(samples, rewards, rule_rewards)`, `update`, `begin_round`, `GrpoRule`, `to_files`/`from_files`)과 backtest의 `run_allocation(keep_snapshots=True)`, `Snapshot.replay(AllocationDecision)`을 잇는다.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`, `Experiments.md` 5.5를 먼저 고치고 `backtest/`·`experiments/`와 그 테스트를 고친다. models 파일은 고치지 않는다.
- 완료 조건: (1) 한 바퀴: 학습 구간을 굴리며 결정 시점마다 상태를 남기고, 그 시점의 `AllocationInputs`로 `sample_group`(G개)을 뽑아 각각 다음 결정까지 다시 돌린 보상과 단순 규칙 둘의 보상으로 `GroupOutcome`을 만들어 `update`에 넘긴다. 바퀴마다 `begin_round()`. 학습 경로는 정책의 가장 그럴듯한 결정으로 굴린다(설계 11.5와 다르면 설계를 따르고 보고에 적음). (2) 운용 설정의 `rule`에 `grpo`를 더하고 `values`에 GRPO 설정(그룹 크기, 클립, KL, 엔트로피, 단계, 학습률, 바퀴 수, `choose_settings`)을 넣어 ID에 들게 한다. 학습한 정책은 그 운용 시도의 폴더에 저장하고, 평가는 학습 구간 뒤의 검증 구간을 `GrpoRule`로 굴린 결과를 단순 규칙과 같은 모양(`allocation` 결과, √(2 ln N) 깎기)으로 남긴다. 홀드아웃은 열지 않는다(E310). (3) 바퀴마다의 진행(손실, KL, 엔트로피, 클립 몫, 평균 보상과 단순 규칙 평균 보상)을 기록하고, 중간에 멈춰도 마지막 바퀴의 정책에서 이어 갈 수 있게 한다. 여러 프로세스는 이번에 하지 않는다. (4) 테스트(가짜 시세, 작은 G와 몇 바퀴): 학습이 돌고 기록·저장이 됨, 같은 씨앗이면 같은 결과, 보상이 분명한 합성 상황에서 GRPO의 검증 보상이 처음 정책보다 나아짐. (5) 실제 시세로 돌릴 명령(예: `allocate <시도> <grpo 설정>`)과 예상 시간을 보고에 적는다(리드가 돌림). (6) 검사 실패 정보: I64의 비교용 알파 계산에서 `ValueError`·`LookupError`로 비운 열의 오류 내용을 검사 결과의 `references`에 함께 남긴다(평가자 지적 E764, 작은 일). (7) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E723, E726, E740, E760, E763, E764, R43, R47, `Portfolio.md` 11절, `Experiments.md` 5.5절.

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
