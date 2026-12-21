# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → models
- 목표: `Portfolio.md` 8절 순서 8, 3층(운용 층)의 설계를 쓴다. 여러 포트폴리오와 현금에 돈을 나누는 층이다. 먼저 단순한 규칙(같은 비중, 변동성에 반비례한 비중)을, 그다음 강화학습을 둔다(S34, `Portfolio.md` 7절). 이번에는 **설계만** 하고 코드는 다음에 나눠 맡긴다.
- 범위: models의 쓰는 곳 안에서 `Portfolio.md` 7절을 넓히거나 새 문서(예: `knowledge/semantic/design/PortfolioAllocation.md` 같은 `Portfolio*.md`)를 쓴다. 코드는 쓰지 않는다.
- 완료 조건: 설계에 다음을 적는다. (1) 3층이 받는 것: 포트폴리오마다의 명세(6.2절, 이제 순위 상관·L·전망 오차·고른 날이 참, E719)와 지금 맡긴 비중, 시장 상태, 무위험 금리, 현금. (2) 내는 것: 포트폴리오와 현금의 비중, 그리고 S34대로 포트폴리오 변형의 하이퍼파라미터(공용 어휘 rebalance, band_upper, band_lower, uncalibrated, exit_rank_multiple, speed; 이름마다 머리 하나, 밝히지 않은 이름은 가림, 7.1절). (3) 단순한 규칙 둘과, 강화학습이 고른 뒤의 성적으로 이 둘을 넘지 못하면 쓰지 않는 규칙(7절의 252일). (4) 강화학습: 상태와 보상(비용을 뺀 전체 수익에서 위험을 뺀 것, 식을 정함), 학습 자료(앞 성적의 평균을 깎아 배움, 7절 1~4), 학습과 평가의 기간 나누기와 홀드아웃(E310)을 지키는 방법, 알고리즘의 권장 안(작은 모델, GPU 있음), 시도로 세는 법(E563과 맞춤). (5) 계좌 전체에서 포트폴리오끼리 반대 매매를 지우는 것(7절). (6) 만드는 순서와 역할 나누기(models: 정책과 학습, backtest: 여러 포트폴리오를 함께 돌리는 백테스트와 명세 역사). (7) 정할 것은 권장 안으로 잠정 결정하고 보고 본문에 따로 적는다. 리드는 마일스톤 끝에 모아서 묻는다(S39). (8) `projinit check`가 모두 통과한다.
- 참고: S34, S35, E538, E544, E670, E719, E310, E563, `Portfolio.md` 2.5, 6, 7, 8절, `Backtest.md` 6.13절, `ExperimentsHomework.md`(숙제가 3층도 탐색하게 될 자리).
- 고칠 점: E723(사용자 결정). 11.5의 알고리즘을 PPO에서 GRPO로 바꾼다. 결정 시점(5거래일마다)마다 같은 상태에서 배분안과 하이퍼파라미터 값의 조합을 G개 뽑아 다음 결정까지 백테스트로 정확히 다시 돌려(우리 매매가 가격을 바꾸지 않으므로 가능) 보상을 재고, 어드밴티지 = (보상 − 그룹 평균) ÷ 그룹 표준편차로 한다. 그룹에는 단순 규칙 둘(같은 비중, 변동성 반비례)의 결과를 함께 넣어 기준이 된다. 가치 네트워크는 두지 않는다. 예측된 기대수익을 기준으로 쓰지 않는다(비관적 예측을 고르는 쪽으로 치우침). 예측 대비 실제의 놀람은 상태 정보로만 쓴다. 설계의 그림자 계좌(잠정 결정 4)는 그룹으로 흡수하고, G의 값, 계산량 어림(Rust 백테스트, GPU), 하이퍼파라미터 머리를 그룹 안에서 뽑는 법, KL 등 안정화 항을 권장 안으로 적는다. 잠정 결정 표(11.10)를 맞춘다. 코드는 여전히 쓰지 않는다.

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
