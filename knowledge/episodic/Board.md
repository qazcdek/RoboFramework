# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T13 → backtest
- 목표: 사용자가 정한 자기개선 순환(E692, S38)의 설계 문서를 쓴다. 매주 알파 검사 한 번과 모델 변형 실험 셋을 숙제로 저절로 돌리고, 4주마다 숙제 결과를 점검해 숙제 자체를 고친다. 이번에는 **설계만** 하고 코드는 다음에 역할별로 나눠 맡긴다.
- 범위: backtest의 쓰는 곳 안에서 새 설계 문서 `knowledge/semantic/design/ExperimentsHomework.md`를 쓰고, `Experiments.md`에서 링크한다. 코드는 쓰지 않는다.
- 완료 조건: 설계에 다음을 적는다. (1) 숙제의 계획 파일: 무엇을 몇 개(알파 검사 수, 모델 변형 수), 후보를 어디서 만드는지, 주기. 4주 점검이 이 파일을 고친다. (2) 알파 후보 만들기: 공개 알파 목록(`reference/research/공개알파목록.md`)에서 아직 검사하지 않은 것, 이미 검사한 식의 변형(창 길이, 연산자 바꾸기). 검사 뒤 문턱을 넘은 것과 탐색으로 고른 것(E690)을 실험에 넣는 규칙. (3) 모델 변형 만들기: 지금 가장 나은 실험(순위 기준)에서 하이퍼파라미터, 구조, 통계량 조합을 조금 바꾼 변형. 변형의 폭과 무작위 씨앗을 기록한다. (4) 시도 세기와 홀드아웃: 숙제의 검사와 실험은 모두 M과 시도 수에 든다(E400, E563). 홀드아웃은 숙제가 쓰지 않는다(E310). (5) 결과 요약: 주마다 무엇을 시험했고 무엇이 순위를 바꿨는지. (6) 4주 점검: 보고(나아진 것, 문턱을 넘은 비율, 숙제가 정체했는지 재는 지표: 예를 들어 4주 동안 순위 1위가 바뀌지 않음, 변형의 효과 크기가 줄어듦, 같은 종류의 변형만 되풀이됨)와 숙제 계획을 고치는 규칙(정체하면 더 넓은 변형이나 새 구조 숙제로 넘어감). 지금은 규칙과 사람의 검토로 하고, M5의 에이전트가 생기면 에이전트가 진단해 새 숙제를 내는 자리를 남긴다. (7) 실행: 주말에 돌고 수집 서비스와 겹치지 않는 시간, 컴퓨터 사용 한도, 중간에 멈추면 이어서 하는 방법. 수집처럼 서비스로 돌린다(infra가 만든다). (8) 역할 나누기: 후보 만들기(models), 숙제 실행·기록·요약·점검 보고(backtest), 주기 실행 서비스(infra). 각 역할이 만들 함수와 파일의 모양을 권장 안으로 적는다. (9) 정할 것은 권장 안으로 잠정 결정하고 보고 본문에 따로 적는다. (10) `projinit check`가 모두 통과한다.
- 참고: E692, S38, E684, E690, E400, E563, E310, `Experiments.md`, `Models.md` 13절, `Deploy.md` 8절(수집 서비스의 모양), `reference/research/공개알파목록.md`.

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
