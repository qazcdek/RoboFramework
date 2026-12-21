# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T10 → models
- 목표: 사용자 요청(E684). 알파를 고르는 방식에 탐색을 더한다. 검사에서 문턱을 넘지 못한 후보도 낮은 확률로 무작위로 골라 실험해 볼 수 있게 하는 규칙을 `roboframework.models.screening`에 둔다.
- 범위: models의 쓰는 곳 안에서 `Models.md` 13절을 먼저 고치고 `models/screening.py`와 그 테스트를 고친다.
- 완료 조건: (1) 함수 하나: 검사 결과와 후보 수 M, 탐색 확률(기본 0.05, R36), 무작위 씨앗을 받아 탐색으로 고른 후보의 이름을 낸다. 문턱을 넘은 후보는 고르지 않고(이미 고름), 못 미친 후보마다 따로 그 확률로 고른다. 같은 씨앗이면 늘 같은 결과다. 권장 이름과 모양: `explore_candidates(screening, M, *, rate=0.05, seed) -> tuple[str, ...]`. 확정한 모양은 보고 본문에 적는다(backtest가 같은 시간에 이 모양으로 부르니 바꾸면 이유를 적는다). (2) 설계에 탐색의 원칙을 적는다: 탐색으로 고른 것은 표시해 근거처럼 읽히지 않게 하고, 후보 수 M과 시도 수에서 빼지 않아 우연의 문턱이 느슨해지지 않으며, 씨앗과 고른 것을 기록한다. (3) 테스트: 같은 씨앗이면 같음, 확률 0이면 아무것도 고르지 않음, 확률 1이면 못 미친 것을 모두 고름, 문턱을 넘은 것은 고르지 않음, 많은 후보에서 고른 비율이 확률 근처임. (4) `projinit check`가 모두 통과한다.
- 참고: E684, E400, E563, R36, `Models.md` 13.5절(M을 세는 법).

### M2-T10 → backtest
- 목표: 사용자 요청(E684). 알파 검사의 기록과 명령에 탐색을 잇는다. models가 같은 시간에 `roboframework.models.screening`에 `explore_candidates(screening, M, *, rate=0.05, seed) -> tuple[str, ...]`를 만든다(모양이 바뀌면 models의 보고를 따라 맞춘다).
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md` 5.4절을 먼저 고치고 `experiments/screening.py`, `experiments/cli.py`와 그 테스트를 고친다.
- 완료 조건: (1) `screen`과 `screenings`의 출력에 지금의 M으로 문턱을 넘은 후보(`judged`의 `passes`)와 함께 탐색으로 고른 후보 목록(`explored`)이 나온다. 탐색 확률은 명령의 선택(`--explore-rate`, 기본 0.05)으로 바꿀 수 있다. (2) 검사 기록에 탐색에 쓴 씨앗과 확률, 고른 후보를 남긴다. 씨앗은 검사 기록의 번호와 요청에서 정해지게 해(예: 요청 ID와 번호로) 다시 보아도 같다. 볼 때마다 M이 바뀌어 문턱을 넘는 후보가 달라질 수 있으므로, 고른 시점의 M도 함께 남긴다. (3) 실험 결과에서 탐색으로 고른 알파를 쓴 시도를 알아볼 수 있게 한다(권장: 실험의 통계량이 탐색 목록에 있으면 `run`과 `ranking` 출력에 `explored` 표시). 탐색으로 고른 것도 M과 시도 수에서 빼지 않는다. (4) `projinit check`가 모두 통과한다. 진짜 `private/`의 기록은 건드리지 않는다.
- 참고: E684, E579, R36, `Experiments.md` 5.3, 5.4절, `Models.md` 13.5절.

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
