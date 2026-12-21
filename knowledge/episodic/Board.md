# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T13 → infra
- 목표: 자기개선 순환(E692, E699)의 숙제를 주말마다 저절로 돌리는 서비스 `run homework`를 만든다. 설계 `ExperimentsHomework.md` 10절과 11절의 infra 몫이다.
- 범위: infra의 쓰는 곳 안에서 `Deploy.md`를 먼저 고치고 `services/`, `deploy/`와 그 테스트를 고친다. backtest가 만든 `roboframework.experiments.homework`의 `run_week`(그 `should_stop`과 `clock`이 서비스가 쓸 자리)와 `HomeworkBook`을 부른다. 이 칸은 `Experiments*.md`를 읽을 수 있다.
- 완료 조건: (1) `HomeworkSettings`와 `HomeworkLoop`, 서비스 `python -m roboframework.services run homework`. 설계 10절의 때(토 01:00 ~ 일 22:00, 끝 시각 앞 6시간부터 긴 일을 새로 시작하지 않음, 토·일 11:30~12:30에는 새로 시작하지 않음), 한 번에 하나, 한 주 시간 한도, 멈추면(Ctrl+C, SIGTERM) 하던 일을 끝내거나 표시하고 다음에 이어 함. (2) 수집 서비스와 같은 상태 보기(`status`)에 숙제의 지금 주, 할 일의 진행, 다음 시작 시각이 나온다. (3) 컨테이너 구성: GPU 이미지로 돌고, 데이터 폴더는 읽기 전용, 시도 기록·검사 기록·`homework/` 폴더만 쓰기, 홀드아웃 장부는 붙이지 않음(E310). 재부팅 뒤 이어짐(`restart: unless-stopped`). (4) 숙제 서비스와 수집 서비스가 같은 데이터 폴더를 쓸 때 수집의 잠금과 부딪치지 않는다(수집은 쓰고 숙제는 읽기만 함). (5) 테스트는 가짜 시계와 가짜 `run_week`로 때와 멈춤, 이어 하기를 본다. 진짜 서비스를 켜거나 진짜 `private/`를 쓰지 않는다. (6) `projinit check`가 모두 통과한다. 진짜 숙제 서비스를 켜는 일은 리드가 한다.
- 참고: E692, E699, E310, `ExperimentsHomework.md` 10, 11절, `Deploy.md` 4.2, 8절.

### M2-T11 → models
- 목표: I62. 예측 크기 맞추기(보정, `evidence`)를 시장 전체 지표와 함께 쓸 수 있게 할지 정하고 고친다. 지금 `Experiment._check_calibration`이 "calibration cannot be used with features of the whole universe"로 거부해, 보정을 켠 5일 부스팅에 장세 시장 지표 9개를 넣을 수 없다(E686).
- 범위: models의 쓰는 곳 안에서 `Models.md` 14절(크기 맞추기)과 11.3절을 먼저 고치고 `models/`와 그 테스트를 고친다.
- 완료 조건: (1) 왜 막았는지 찾아 적는다(시장의 몫을 학습 기간 평균으로 두는 보정과, 시장 지표가 시장 수준을 예측할 수 있는 구조가 부딪치는지). (2) 부스팅처럼 시장 지표를 종목 사이의 차이에만 쓰는 구조(정답이 종목군 평균을 뺀 값, E682)에서는 보정과 함께 쓸 수 있게 한다. 다른 구조에서는 그대로 막는다. 어느 구조가 되는지를 설계에 적는다. (3) 시장 지표가 없는 실험과 지금 되는 보정 실험의 ID와 결과는 그대로다. (4) 공개 모양이 바뀌면 보고 본문에 적는다. 리드는 마일스톤 단위로 모아서 묻는다(S39). (5) `projinit check`가 모두 통과한다.
- 참고: I62, E686, E682, E580, `Models.md` 11.3, 14절, `Features.md` 10절.

### M2-T8 → backtest
- 목표: `Portfolio.md` 6.2절 명세에서 아직 비어 있는 값(`rank_correlation`, `outlook.error_per_day`, `kept_periods`(L), `chosen_on`)을 채운다(E567 때 남김).
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`(명세 절)를 먼저 고치고 `backtest/portfolio_report.py` 등과 그 테스트를 고친다. 각 값의 뜻은 `Portfolio.md` 3.4, 6.2절을 따른다. 뜻이 정해지지 않은 값은 권장 안으로 잠정 결정하고 보고 본문에 적는다.
- 완료 조건: (1) 네 값을 계산해 명세에 넣는다. `chosen_on`은 포트폴리오를 고른 날(전략 시도를 처음 고른 날)을 어떻게 정하는지 적는다. 그날 뒤의 성적만 `after_choice`로 나뉜다. (2) 미래를 읽지 않는다(그날까지의 자료). (3) 지금 명세의 다른 값과 옛 결과는 그대로다. (4) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E567, E563, `Portfolio.md` 3.4, 6.2, 7절, `Backtest.md`의 명세 절.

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
