# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → models
- 목표: 3층 만드는 순서 1(`Portfolio.md` 11.9). 사용자가 확정한 모양(E726)대로 `AllocationInputs`, `AllocationDecision`, `AllocationRule`(추상 클래스, `decide`), `EqualWeightRule`, `InverseVolatilityRule`을 만든다(11.1~11.3).
- 범위: models의 쓰는 곳 안에서 `models/`에 새 모듈(예: `models/allocation_layer.py`)과 그 테스트를 만든다. 설계는 `Portfolio.md` 11절이 이미 정본이다(고칠 곳만 맞춤). 같은 시간에 backtest가 이 모양을 약속 삼아 여러 포트폴리오 백테스트를 만든다. I64의 `screening.py` 변경은 작업 트리에 그대로 두고 건드리지 않는다.
- 완료 조건: (1) 11.1의 입력(포트폴리오마다 명세·맡긴 비중·지금 하이퍼파라미터·밝힌 하이퍼파라미터, 현금, 시장 상태 셋, 무위험, 비용, 놀람)과 11.2의 출력(비중과 현금 Decimal 합 1, 포트폴리오마다 하이퍼파라미터, 밝히지 않은 이름은 가림)과 검사. (2) 단순 규칙 둘: 같은 비중, 변동성에 반비례한 비중(명세의 변동성), 현금 0(S35, R43), 하이퍼파라미터는 지금 값 그대로. (3) 테스트: 합이 늘 1, 현금이 음수가 아님, 이름과 자리를 바꿔도 같은 결정(11.1의 원칙), 가림. (4) 모양이 설계와 달라지면 보고 본문에 적는다. (5) `projinit check`가 모두 통과한다(I64로 깨진 실험 테스트 하나는 알려진 것이니 그것만 빼고 본다).
- 참고: E726, E723, S34, S35, R43, `Portfolio.md` 6.2, 7, 11절.
- 고칠 점: (가) `models/allocation_layer.py`의 `report_volatility`가 고른 뒤의 날 수를 `after_choice` 맨 위의 `day_count`로 보는데, 실제 명세(`backtest/portfolio_report.py`의 `_periods`)는 `after_choice = {"all": {...}, "recent_252": {...}, "recent_60": {...}}`이고 `day_count`는 각 창 안에만 있어 늘 고르기 전의 변동성을 쓴다. `after_choice["all"]["day_count"]`(또는 `recent_60`의 `day_count`)로 본다. (나) 테스트의 `_report`가 실제 명세의 창 모양을 쓰게 고쳐 (가)를 잡는 테스트가 되게 한다. 고친 뒤 `projinit check`(알려진 I64 실패 하나는 뺌)를 보고에 적는다(E737).

### M2-T10 → backtest
- 목표: I64의 backtest 몫. models가 만든 두 단계 판정(E731, 작업 트리에 있음: `CandidateResult.judged_t`·`p_value`·`is_strong`, `passes`가 이제 기본 지표를 뺀 예측력, `weak_pool(screening, tested, *, q=0.2, pool=(), overlaps=None)`, `explore_candidates(…, pool=None)`, `POOL_Q`)을 실험 쪽과 숙제에 잇는다. 사용자 결정 E730(S40): 숙제의 알파 칸은 약한 알파 풀에서 여러 개를 한꺼번에 넣어 실험한다.
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md` 5.4절과 `ExperimentsHomework.md`(5.4절 알파를 실험에 넣는 규칙, 8·9절의 판정 지표)를 먼저 고치고 `experiments/screening.py`, `experiments/homework.py`, `experiments/cli.py`와 그 테스트를 고친다. models의 파일은 고치지 않는다.
- 완료 조건: (1) `screen`·`screenings`의 출력이 강한 알파(`strong`)와 약한 알파 풀(`pool`)을 따로 보이고, 탐색(`explored`)은 둘 다 아닌 것에서 고른다. `explore`가 검사 결과를 다시 세울 때 `adjusted_power`와 `adjusted_halves`를 함께 세워 새 판정이 맞게 돌게 한다. 알려진 실패(`test_exploration_is_recorded_and_marked`)가 풀린다. (2) 풀은 검사마다의 결과로 쌓이고(이미 풀에 든 알파와의 겹침을 넘김), 숙제 폴더나 검사 기록에 남는다(모양을 정해 보고 본문에 적는다). (3) 숙제의 알파 칸: 풀에서 아직 실험에 넣지 않은 알파를 겹침이 작은 순서로 여러 개(권장 최대 5개, 계획 파일의 값) 1위 실험에 한꺼번에 더한다. 풀이 비면 탐색한 것, 그것도 없으면 모델 변형. 4주 점검의 알파 지표(넘은 비율 등)는 강한 알파와 풀을 따로 센다. (4) 테스트와 `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E730, S40, E731, E728, E699, `Models.md` 13.12절, `ExperimentsHomework.md` 5, 8, 9절.

### M2-T8 → backtest
- 목표: 3층 만드는 순서 2(`Portfolio.md` 11.9). 여러 포트폴리오를 함께 돌리는 백테스트와 명세 역사를 만든다. 모양은 사용자가 확정했다(E726): `AllocationInputs`, `AllocationDecision`, `AllocationRule.decide`(models가 순서 1로 만들 것, 설계 11.1~11.3의 모양을 따른다).
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`를 먼저 고치고 `backtest/`와 그 테스트를 고친다. models의 파일은 고치지 않는다. `AllocationRule` 같은 models 쪽 모양은 설계 11절을 약속으로 삼고, 테스트는 가짜 규칙으로 한다.
- 완료 조건: (1) 계좌 하나에서 여러 포트폴리오를 함께 돌린다: 날마다 각 포트폴리오의 목표와 3층 비중을 받아 계좌 목표 = Σ 비중 × 포트폴리오 목표 + 현금으로 합치고, 자금 배분을 계좌 전체에 한 번 부른다(반대 매매를 지움, 11.7). 실제 비용과 아낀 비용을 줄에 적는다. (2) 포트폴리오마다 명세 역사(날마다의 6.2 명세 줄)를 남겨 3층이 읽을 수 있게 한다. 배우지 않은 날의 줄만 쓰고 홀드아웃 줄은 만들지 않는다(E310, 11.4). (3) 결정 시점의 상태를 저장하고 거기서 다음 결정까지 여러 배분안을 다시 돌릴 수 있게 한다(GRPO 그룹용, 11.5와 11.9 순서 4). 한 그룹(포트폴리오 셋, G=18)을 실제 시세로 다시 돌리는 시간을 재서 보고에 적는다(평가자가 계산량 어림의 근거가 약하다고 짚음, E725). (4) 지금 단일 포트폴리오 백테스트의 결과는 그대로다. (5) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E726, E723, E725, E310, `Portfolio.md` 6, 7, 11절, `Backtest.md`.

- 진행: 작업자가 보고했다(E734). 실제 시세로 그룹 하나를 재는 일은 리드가 했다(E740: 그룹 1.49초, 포트폴리오·일 5.5밀리초). 평가를 기다린다.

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
