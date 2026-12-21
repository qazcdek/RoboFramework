# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T10 → models
- 목표: I64를 사용자 결정 E730(S40)대로 한다. 알파 검사의 판정을 두 단계로 나눈다. (가) 강한 알파: 기본 지표를 뺀 예측력(검사 4, `adjusted_power.t`)이 지금의 문턱(`null_scale × required_z(M)`, 본페로니)을 넘음. 보고용. (나) 약한 알파 풀: 기본 지표를 뺀 예측력으로 Benjamini–Hochberg FDR q ≤ 0.2를 통과하고, 이미 풀에 있는 알파(와 같은 검사의 더 강한 후보)와 값 순위 상관 |ρ| < 0.7이며, 검사 기간을 앞뒤 둘로 나눠 두 쪽의 방향(부호)이 같음. 모델에 넣을 재료다. 지금 `CandidateResult.passes`는 기본 지표를 빼기 전의 예측력(`power.t`)으로 판정해, 2026-W52 숙제에서 기본 지표의 힘을 물려받은 후보 157개가 통과로 잡혔다(E728).
- 범위: models의 쓰는 곳 안에서 `Models.md` 13절을 먼저 맞추고 `models/screening.py`와 그 테스트를 고친다(필요하면 `models/homework.py`의 알파 고르기도).
- 완료 조건: (1) 13절에 두 단계의 뜻과 기준, 그리고 "약한 알파는 하나만으로 근거가 아니며 쓸모는 모델 실험(시도로 셈)과 홀드아웃이 판정한다"를 적는다. (2) 강한 판정은 기본 지표가 아닌 후보는 `adjusted_power.t`로, 기본 지표 자신은 참고로 `power.t`로 한다. `adjusted_power`가 없는 후보(예: 부모에 든 쌍)의 처리를 정한다. (3) FDR은 판정하는 때의 후보 전체(M)의 p값(null_scale로 바꾼 t에서)으로 BH를 적용한다. 기간을 둘로 나눈 방향 검사에 필요한 값이 검사 결과에 없으면 `screen_alphas`가 함께 내게 한다(검사 결과의 모양이 바뀌면 보고 본문에 적는다). (4) 공개 함수: 강한 판정, 약한 풀 판정(풀과 겹침을 받음), 탐색(`explore_candidates`)이 고르는 대상의 정의(문턱을 못 넘은 것 → 풀에도 들지 못한 것)를 맞춘다. 모양은 보고 본문에 적는다. (5) 테스트: power는 크지만 adjusted가 작은 후보는 어느 단계도 통과 못함, BH의 예, 겹침으로 빠짐, 방향이 바뀌면 빠짐. (6) `projinit check`가 모두 통과한다. backtest 쪽(`judge`, 숙제의 알파 칸)은 다음에 맞추니, 깨지는 테스트가 있으면 보고에 적는다.
- 참고: E730, S40, E400, E677, E728, `Models.md` 13.2, 13.5, 13.9절.

### M2-T8 → backtest
- 목표: 3층 만드는 순서 2(`Portfolio.md` 11.9). 여러 포트폴리오를 함께 돌리는 백테스트와 명세 역사를 만든다. 모양은 사용자가 확정했다(E726): `AllocationInputs`, `AllocationDecision`, `AllocationRule.decide`(models가 순서 1로 만들 것, 설계 11.1~11.3의 모양을 따른다).
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`를 먼저 고치고 `backtest/`와 그 테스트를 고친다. models의 파일은 고치지 않는다. `AllocationRule` 같은 models 쪽 모양은 설계 11절을 약속으로 삼고, 테스트는 가짜 규칙으로 한다.
- 완료 조건: (1) 계좌 하나에서 여러 포트폴리오를 함께 돌린다: 날마다 각 포트폴리오의 목표와 3층 비중을 받아 계좌 목표 = Σ 비중 × 포트폴리오 목표 + 현금으로 합치고, 자금 배분을 계좌 전체에 한 번 부른다(반대 매매를 지움, 11.7). 실제 비용과 아낀 비용을 줄에 적는다. (2) 포트폴리오마다 명세 역사(날마다의 6.2 명세 줄)를 남겨 3층이 읽을 수 있게 한다. 배우지 않은 날의 줄만 쓰고 홀드아웃 줄은 만들지 않는다(E310, 11.4). (3) 결정 시점의 상태를 저장하고 거기서 다음 결정까지 여러 배분안을 다시 돌릴 수 있게 한다(GRPO 그룹용, 11.5와 11.9 순서 4). 한 그룹(포트폴리오 셋, G=18)을 실제 시세로 다시 돌리는 시간을 재서 보고에 적는다(평가자가 계산량 어림의 근거가 약하다고 짚음, E725). (4) 지금 단일 포트폴리오 백테스트의 결과는 그대로다. (5) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E726, E723, E725, E310, `Portfolio.md` 6, 7, 11절, `Backtest.md`.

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
