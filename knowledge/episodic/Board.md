# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → backtest
- 목표: GRPO 학습과 평가에 검증 구간, 무작위 에피소드, 워크포워드 시험을 들인다(사용자 결정 E796). 지금은 일찍 멈춤이 학습 구간 자신의 보상으로 정해져 과적합을 볼 수 없고(E795: 99%가 한 포트폴리오로), 시험이 한 기간뿐이다.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md` 6.15.2와 `Experiments.md` 5.5를 먼저 고치고 `backtest/allocation_training.py`, `experiments/grpo.py`, `experiments/allocation.py`와 그 테스트를 고친다. models 파일은 고치지 않는다(`Portfolio.md` 11.4·11.5와 다른 점은 보고에 적으면 리드가 맞춘다).
- 완료 조건: (1) 에피소드: 바퀴마다 학습 구간 안에서 길이 L거래일(설정 `episode_days`, 기본 120. 학습 구간이 짧으면 전체)의 기간을 무작위로 뽑아 굴린다. 씨앗과 바퀴 번호로 정해져 같은 씨앗이면 같다. (2) 검증: 학습 구간 끝의 V거래일(설정 `validation_days`, 기본 60)을 떼고 학습과 검증 사이에 `max(20, H)`거래일 간격을 둔다. 바퀴마다 정책의 가장 그럴듯한 결정(`most_likely`)으로 검증 구간을 시작 날 K개(설정 `validation_starts`, 기본 5, 첫 `rebalance_days`일 안에서 고르게)로 굴려 하루 보상의 평균과 표준오차를 잰다. `rounds.jsonl`에 학습 보상과 검증 보상을 함께 적는다. (3) 고르기와 멈춤: 검증 평균이 지금까지의 최선보다 최선의 표준오차 이상 높을 때만 최선으로 바꾸고 그 정책을 `policy/`에 저장한다. 최선이 `patience`(설정, 기본 10)바퀴 동안 바뀌지 않으면 멈춘다. 평가에는 최선 정책을 쓴다. R49의 `reward − rule_reward` 멈춤은 이것으로 바뀐다. (4) 워크포워드 시험: 열린 구간 안에서 3층이 쓸 수 있는 기간(배우지 않은 예측의 명세가 있는 날)을 시간순으로 F개(설정 `folds`, 기본 3) 시험 구간으로 나눈다. 시험 구간 i는 그 앞의 날만으로 학습·검증한다(시험 구간 사이 간격 `max(20, H)`). 구간마다 정책, 바퀴 기록, 결과(GRPO와 처음 정책, `equal_weight`, `inverse_volatility`의 보상)를 남기고, 결과에 구간별 값과 모든 시험 구간을 이은 평균을 낸다. √(2 ln N) 깎기는 이은 값에 한다. 첫 구간의 학습 기간이 너무 짧으면(예: 학습 + 검증 + 간격이 모자람) 분명한 오류다. 홀드아웃은 열지 않는다. (5) 새 설정값(`episode_days`, `validation_days`, `validation_starts`, `patience`, `folds`)은 정규형으로 ID에 든다. 이어 가기(E770)는 구간과 바퀴 단위로 된다. (6) 테스트(가짜 시세, 작은 값): 같은 씨앗 같은 결과, 검증이 나빠지면 최선 정책이 그대로 남음, 워크포워드 구간마다 학습 마지막 날 < 시험 첫날(간격 포함), 셋으로 학습한 정책을 포트폴리오 다섯으로 돌려도 돎(Deep Sets, 풀 크기 테스트). (7) 실제 시세로 돌릴 명령과 예상 시간을 보고에 적는다. `projinit check`가 모두 통과한다. 진짜 `private/`에 시도를 더하지 않는다.
- 참고: E770, E776, E795, E796, R49, `Portfolio.md` 11.4·11.5, `Backtest.md` 6.15.2, `Experiments.md` 5.5.

### M2-T3 → data
- 목표: 2020년 앞의 국내 시세를 어디서 받을 수 있는지 조사한다(사용자 결정 E797). 3층과 모델을 더 긴 기간(목표 약 10년, 2016년 무렵부터)으로 시험하려는 것이다. 코드는 고치지 않는다.
- 범위: 조사 메모 하나를 `reference/research/`에 새로 쓰고(예: `과거시세출처.md`), `Data.md`에 넣을 안을 보고에 적는다. 수집기 코드는 고치지 않는다.
- 완료 조건: (1) 출처마다(한국투자증권 Open API 기간별 시세와 지수, 공공데이터포털, KRX 정보데이터시스템과 KRX Data Marketplace, 그 밖의 무료·유료 출처) 2020년 앞의 원주가 일봉, 수정주가 일봉, **상장폐지 종목**(생존 편향), 상장주식수·액면분할, KOSPI·KOSPI200 지수 종가를 언제부터 주는지, 호출 한도와 이용 조건(재배포·자동 수집 허용 여부)을 출처 링크와 함께 표로 적는다. (2) 지금 저장 구조(원주가와 수정주가를 따로 둠, `Data.md`)에 맞게 채우는 방법과 대략의 호출 수·시간을 적는다. (3) 추천 하나와 다른 선택지를 적는다. (4) 키를 쓰는 실제 호출은 시세 조회만, 몇 번만 한다(주문·계좌 API 금지, 키 값을 남기지 않음). 확인한 응답의 날짜 범위만 적는다. (5) `projinit check`가 모두 통과한다.
- 참고: E424, E797, `Data.md`, `reference/api/`, `reference/research/`.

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
