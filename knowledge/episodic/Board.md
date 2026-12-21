# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T13 → models
- 목표: 자기개선 순환(E692, 설계 `ExperimentsHomework.md`, 사용자 확정 E699)의 후보 만들기를 만든다. 설계 5절(알파 후보와 단계 1~4)과 6절(모델 변형), 11절의 models 몫이다.
- 범위: models의 쓰는 곳 안에서 `Models.md`(필요한 절)를 맞추고 `models/`(새 모듈 예: `models/homework.py`)와 그 테스트를 만든다. 공개 알파 목록을 사람이 옮겨 고정한 카탈로그(`alpha_catalog`)도 이 칸의 일이다(설계 5.1, `reference/research/공개알파목록.md`).
- 완료 조건: (1) `alpha_catalog`, `propose_alphas(…, level, …)`(설계 11절의 모양, `ProposedAlpha`의 `origin`과 `parents`), `propose_variants`를 설계대로 만든다. 같은 씨앗이면 같은 결과다. (2) 단계 1~3의 후보 만들기(단계 3의 장세 곱은 식에서 장세 지표를 부르는 길이 없으면 설계대로 묶은 식만 하고 그 까닭을 적는다), 단계 4는 만들지 않음. 210일 상한(E308)을 넘거나 열쇠가 겹치는 후보는 버린다. (3) 계열마다의 단계를 어디에 둘지(평가자가 짚음, E698) 권장 안으로 정해 보고 본문에 적는다(backtest가 계획 파일에 담는다). (4) 모양이 설계와 달라지면 보고 본문에 적는다(backtest가 같은 시간에 이 모양으로 부른다). (5) `projinit check`가 모두 통과한다.
- 참고: E692, E699, S38, `ExperimentsHomework.md` 5, 6, 11절, `Models.md` 13절, E690, R38.

### M2-T13 → backtest
- 목표: 자기개선 순환(E692, 사용자 확정 E699)의 숙제 계획·실행·기록·요약·점검과 `homework` 명령을 설계 `ExperimentsHomework.md`대로 만든다. 설계 3, 4, 7~9, 11절의 backtest 몫이다.
- 범위: backtest의 쓰는 곳 안에서 `experiments/`(새 모듈 예: `experiments/homework.py`)와 그 테스트를 만든다. models가 같은 시간에 `alpha_catalog`, `propose_alphas`, `propose_variants`를 만든다. 설계 11절의 모양으로 부르고, 모양이 바뀌면 models의 보고를 따라 맞춘다. 주기 실행 서비스(infra)는 하지 않는다.
- 완료 조건: (1) `HomeworkPlan`, `HomeworkBook`, `plan_week`, `run_week`, `summarize_week`, `review`와 명령 `homework plan|run|summary|review|accept <판>`을 설계대로 만든다. 저장 구조는 사용자가 확정한 `homework/`(E699). (2) 숙제의 검사와 실험은 M과 시도 수에 들고(`proposed_by=homework`), 홀드아웃은 쓰지 않는다(E310). (3) 4주 점검은 계획을 바로 바꾸지 않고 안을 내며, `accept`로 사람이 확인해야 새 판이 된다(E699). (4) 이어 하기(설계 10절)가 된다. (5) 테스트는 임시 폴더와 가짜 시세만 쓴다. 진짜 `private/`의 시도 기록에 시도를 더하지 않는다. (6) `projinit check`가 모두 통과한다.
- 참고: E692, E699, S38, E310, E400, E563, E690, R38, `ExperimentsHomework.md`.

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
