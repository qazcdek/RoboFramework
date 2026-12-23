# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T13 → backtest
- 목표: 숙제를 주 단위 말고 예약한 회차로도 한 번 돌릴 수 있게 실험 쪽 숙제(`experiments/homework.py`)를 넓힌다(사용자 결정 E813). 서비스 쪽(예약 파일, 고리)은 infra가 같은 때 만든다.
- 범위: backtest의 쓰는 곳 안에서 `ExperimentsHomework.md`(또는 숙제 설계가 있는 Experiments 문서)를 먼저 고치고 `experiments/homework.py`, `experiments/cli.py`와 그 테스트를 고친다.
- 완료 조건: (1) 회차 이름으로 주(`2026-W52`)와 함께 예약 회차 `<주>-B<n>`(n은 1부터, 예: `2026-W52-B1`)을 받는다. `plan_week`, `run_week`, `summarize_week`, `HomeworkBook.weeks()`·`week()` 등이 두 모양을 모두 다루고, 이름 순서가 주 → 그 주의 예약 회차 순이 되게 한다. 모르는 모양은 지금처럼 `ValueError`. (2) 예약 회차는 지금 계획(판)으로 정한 할 일(알파 검사 하나와 실험 셋)을 같은 방식으로 정하고, 씨앗은 회차 이름에서 나와 주 회차와 다르다. 모든 검사 후보와 실험은 지금처럼 시도로 센다. 홀드아웃은 쓰지 않는다. (3) 4주 점검의 주 세기와 "지난 주의 남은 할 일을 skipped로 두기"는 주 회차만 센다. 예약 회차의 남은 할 일은 그 예약이 끝날 때까지 이어 하고, 서비스가 정한 끝(아래 infra 계약) 뒤에는 skipped로 둔다. (4) 알파 칸이 앞선 회차의 풀 알파를 고를 때 예약 회차도 앞선 회차로 본다. (5) `homework` 명령(plan/run/summarize)에 예약 회차 이름을 줄 수 있다. (6) 테스트: 두 모양의 이름과 순서, 예약 회차의 계획·실행·요약, 씨앗이 다름, 4주 점검이 예약을 세지 않음. (7) `projinit check`가 모두 통과한다. 진짜 `private/`는 건드리지 않는다.
- 참고: E813, E814, `ExperimentsHomework.md`, `Deploy.md` 12절.

### M2-T13 → infra
- 목표: 숙제 서비스에 일회성 예약을 더한다(사용자 결정 E813). 예약 시각이 되면(지난 예약이면 바로) 주말 창과 상관없이 숙제 한 회차를 돌린다.
- 범위: infra의 쓰는 곳 안에서 `Deploy.md` 12절을 먼저 고치고 `services/homework.py`, 서비스 CLI, 그 테스트를 고친다. 실험 쪽(`experiments/homework.py`)은 backtest가 같은 때 고치며, 회차 이름 `<주>-B<n>`을 `plan(name)`·`run(name, should_stop)`에 넘기면 된다(계약).
- 완료 조건: (1) 예약 명령: `python -m roboframework.services book homework --at "YYYY-MM-DD HH:MM"`(한국 시각, 키가 필요 없음)이 숙제 폴더의 서비스 폴더에 예약을 적고, 회차 이름(`<예약 시각이 든 주>-B<n>`, n은 그 주의 다음 번호)을 표준 출력에 낸다. 같은 시각의 예약이 있으면 새로 적지 않는다. 예약을 지우는 `book homework --cancel <이름>`도 둔다. 도는 중인 서비스가 다시 읽으므로 컨테이너를 다시 띄우지 않아도 된다. (2) 숙제 고리: 할 일을 고를 때 예약 시각이 지났고 끝나지 않은 예약이 있으면 주 회차보다 먼저 `plan(이름)`(아직 정하지 않았으면)과 `run(이름, should_stop)`을 부른다. 예약 회차는 주말 창을 보지 않지만 12시 수집과 겹치는 11:30~12:30과 계획의 `max_hours`(예약 시각부터)는 지킨다. 다 끝나면 상태 파일에 끝난 예약으로 적는다. (3) `status`에 예약(이름, 시각, 상태)을 보인다. (4) 테스트: 예약 적기·중복·지우기, 지난 예약을 바로 돌림, 예약이 주 회차보다 먼저, 창 밖에서도 돎, 끝난 예약을 다시 돌리지 않음, 잘못된 시각은 `2`로 끝남. (5) `projinit check`가 모두 통과한다. 진짜 `private/`는 건드리지 않는다.
- 참고: E813, E814, `Deploy.md` 12절.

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
