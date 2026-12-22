# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I64 → models
- 목표: 사용자 결정 E744(S41). 약한 알파 풀에 넣을 때 이미 풀에 든 알파와의 겹침을 다시 잰다. 지금 `weak_pool`은 같은 검사 안의 값 상관만 알고, 다른 검사에서 풀에 든 알파와는 상관을 몰라 0으로 본다.
- 범위: models의 쓰는 곳 안에서 `Models.md` 13.12절을 먼저 고치고 `models/screening.py`와 그 테스트를 고친다.
- 완료 조건: (1) `screen_alphas`가 비교용 알파(이미 풀에 든 알파의 정의)를 받아, 그 값을 같은 날들로 계산해 후보와의 값 순위 상관만 잰다. 비교용 알파는 후보가 아니어서 판정·시도 수 M·탐색에 들지 않는다. (2) 검사 결과에 후보와 비교용 알파의 상관이 남아, `weak_pool`이 따로 `overlaps`를 받지 않아도 그 상관으로 |ρ| ≥ 0.7인 후보를 뺀다. 비교용 알파를 계산할 수 없으면(자료 부족 등) 그 사실을 결과에 남긴다. (3) 테스트: 앞선 검사의 풀 알파와 같은 값을 가진 새 후보가 풀에 들지 않음, 비교용 알파가 M을 바꾸지 않음. (4) 새 인자와 결과 모양을 보고 본문에 적는다. 실험 쪽(`experiments/screening.py`가 풀의 정의를 넘기는 일)은 backtest가 다음에 한다. (5) `projinit check`가 모두 통과한다.
- 참고: E744, S41, E743, `Models.md` 13.12절.
- 진행: 작업자가 보고했다(E748). 완료 조건 (5)는 backtest의 순서 3이 끝난 뒤 리드가 다시 돌려 함께 평가한다.

### M2-T8 → backtest
- 목표: 3층 순서 3. (가) 3층 백테스트를 models의 확정 모양으로 맞춘다(E744): `run_allocation`이 결정 시점에 `AllocationInputs`(포트폴리오마다 `PortfolioInput`: 명세, 맡긴 비중, 지금 하이퍼파라미터, 밝힌 하이퍼파라미터, `settings_locked_days`, 놀람; `MarketState`; 현금; 무위험; 비용)를 만들어 `AllocationRule.decide`를 부르고 `AllocationDecision`을 받는다. 자체 배분안 모양(`_Choice`, `make_choice`, `equal_choice`, `Any`)을 없앤다. `Snapshot.replay`도 `AllocationDecision`을 받는다. (나) 운용 시도 기록 `allocations/`(E726: 시도 기록과 같은 모양, 씨앗을 뺀 설정의 해시가 ID, 그룹 크기·안정화 값이 설정에 듦, 운용 시도 수는 실험 시도와 따로 셈)와 단순 규칙 둘을 돌리는 실험 명령.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`, `Experiments.md`(필요하면 `Portfolio.md`는 읽기만)를 먼저 고치고 `backtest/allocation_run.py`, `experiments/`와 그 테스트를 고친다. models의 파일은 고치지 않는다.
- 완료 조건: (1) 놀람(명세의 줄에서 계산한 평균과 표준편차)과 시장 상태 셋(지수 변동성, 추세, 평균 상관)을 계산해 넘긴다. 계산법을 설계에 적는다. 모르면 None. (2) `EqualWeightRule`과 `InverseVolatilityRule`로 포트폴리오 셋(예측 상위, 저변동성, 시장 전체)을 실제로 돌릴 수 있다(테스트는 가짜 시세). (3) `allocations/` 기록과 명령(예: `allocate`)으로 단순 규칙의 결과를 남기고, 운용 시도 수와 √(2 ln N) 깎기를 보인다. 홀드아웃은 열지 않는다(E310, 사용자가 고른 판 하나만 나중에). (4) 옛 단일 포트폴리오 결과와 `test_allocation_run.py`의 뜻은 그대로다. (5) `projinit check`가 모두 통과하고 진짜 `private/`에 시도를 더하지 않는다. 같은 시간에 engine이 백테스트의 느린 계산을 재고 Rust로 옮길 설계를 한다(backtest 파일은 engine이 고치지 않음).
- 참고: E726, E738, E743, E744, E310, `Portfolio.md` 11절, `Backtest.md` 6.15절.

### M2-T14 → engine
- 목표: 백테스트에 남은 느린 계산을 재서 Rust로 옮긴다(사용자 요청 E742). 3층 GRPO 그룹 하나가 실제 시세에서 포트폴리오·일 약 5.5밀리초다(E740). 남은 시간의 대부분은 모의 계좌마다의 자금 배분과 평가(`backtest/runner.py`의 `trade` 등), 전략의 결정이다(E734).
- 범위: engine의 쓰는 곳 안에서 `Native.md`를 먼저 고치고 `rust/`, `src/roboframework/_native*`, `tests/unit/roboframework/native/`를 고친다. backtest·allocation·models 파일은 읽기만 한다(같은 시간에 backtest가 `allocation_run.py`를 고친다). 이을 곳(backtest 쪽에서 부를 함수와 대체 경로)은 설계에 적어 두면 리드가 backtest에 맡긴다.
- 완료 조건: (1) 리드가 돌릴 수 있는 재기 명령을 만들거나 `group_timing`을 cProfile로 돌린 결과를 보고 본문에 적는다(시세 폴더는 읽지 못하므로 가짜 시세로, 실제 시세 재기는 리드가 함). (2) 옮길 후보를 시간 몫 순서로 고르고, 각각 Python과 Rust의 경계(넘기는 값의 모양)와 결과가 같은지 보는 방법을 `Native.md`에 적는다. 결과가 바뀌면 안 된다(Decimal과 정수 주식 수의 반올림 포함). (3) 첫 후보 하나 이상을 Rust와 Python 대체 경로로 만들고, 같은 입력에서 두 경로가 같은 값을 내는 테스트를 둔다. (4) 빌드와 `projinit check`가 모두 통과한다. 공개 모양이 바뀌면 보고 본문에 적는다.
- 참고: E742, E740, E734, I60, M2-T12(`Native.md`), R25, R26, R29.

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
