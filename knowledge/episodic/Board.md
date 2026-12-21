# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T5 → backtest
- 목표: I49. 홀드아웃 평가를 모델마다 새 프로세스에서 한다. 지금은 부른 쪽의 프로세스에서 계산하므로 트리와 CNN을 이어서 평가하면 프로그램이 죽어 분기에 세 번뿐인 기회 하나를 잃을 수 있다(E425, E310). 홀드아웃을 처음 쓰기 전에 고친다.
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md`(와 필요하면 `Backtest.md`)를 먼저 고치고 `experiments/`(필요하면 `backtest/`)와 그 테스트를 고친다. 실험 실행기가 이미 새 프로세스로 시도를 돌리는 방식(`experiments/runner.py`)을 따른다.
- 완료 조건: (1) 홀드아웃 평가가 모델마다 새 프로세스에서 돌고, 그 프로세스가 죽거나 오류를 내도 부른 쪽은 그 사실을 기록하고 남은 기회 수를 정해진 규칙대로 센다(죽은 평가를 기회로 셀지는 권장 안으로 정해 보고 본문에 적는다). (2) 홀드아웃 값을 미리 읽지 않는다는 지금의 보장과 분기마다 3번(E310)의 제한이 그대로다. (3) 테스트가 정상 평가, 새 프로세스의 오류, 죽음(예: 강제 종료)을 확인한다. 진짜 홀드아웃 기회와 `private/`의 기록은 쓰지 않는다. (4) `projinit check`가 모두 통과한다.
- 참고: I49, E310, E425, `Experiments.md`, `Backtest.md`의 홀드아웃 절.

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
