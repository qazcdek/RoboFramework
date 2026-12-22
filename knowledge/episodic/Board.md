# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T4 → backtest
- 목표: 백테스트의 체결 가격에 무작위성을 주는 체결 모델을 들인다(사용자 결정 E799). 지금은 매매하는 날 시가에 전량 체결된다고 본다(`Backtest.md` 5.2, 상한가·하한가로 잠긴 날만 막힘).
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`(5.2 체결, 다루지 않는 것)와 `Experiments.md`를 먼저 고치고 `backtest/`·`experiments/`와 그 테스트를 고친다. models 파일은 고치지 않는다.
- 완료 조건: (1) 체결 모델을 갈아 끼울 수 있게 한다. `open`(지금처럼 시가, 기본은 아래 결정을 따름), `triangular`(그날 저가·시가·고가의 삼각 분포에서 뽑음), `uniform`(저가~고가 균등)이다. 종목·날짜·매수와 매도마다 따로 뽑고, 씨앗에서만 나와 같은 씨앗이면 같은 결과다. 저가·고가가 없는 봉이면 시가로 둔다. 상한가·하한가로 잠긴 날의 처리는 그대로다. (2) 주식 수는 결정 때 쓰는 가격(시가)으로 정하고 체결 금액만 뽑은 가격으로 하는지, 뽑은 가격으로 주식 수를 다시 정하는지 정해 설계에 적는다(현금이 음수가 되지 않아야 함). (3) 실험(`run`)·전략 견주기·운용 시도(GRPO 학습과 평가 포함)가 체결 모델과 씨앗을 받는다. 연구 설정이나 실험 파일 가운데 알맞은 곳에 두고 ID에 든다(체결 모델이 바뀌면 새 시도). 기본을 `triangular`로 둘지 `open`으로 둘지는 보고에 추천과 함께 적는다. (4) 평가는 체결 씨앗 여럿(기본 5)으로 돌려 평균과 퍼짐을 결과에 낸다. 순위와 깎기에 쓰는 값이 무엇인지 설계에 적는다. 돌리는 시간이 늘어나는 만큼을 재서 보고한다(가짜 시세). (5) 테스트: 같은 씨앗 같은 체결, 뽑은 가격이 저가~고가 안, `open`은 지금 결과와 같음, 현금이 음수가 되지 않음. (6) `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E799, `Backtest.md` 5.2·5.3, `Experiments.md`, S42.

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
