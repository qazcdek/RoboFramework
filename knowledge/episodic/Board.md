# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T12 → infra
- 목표: 목표 만들기 서비스가 강화학습 3층까지 쓴 목표를 매일 만들게 잇는다(E966, E994). 12월 28일 07:30 전에 쓴다. M3-T8, M3-T6보다 먼저 한다.
- 범위: infra의 쓰는 곳 안에서 Deploy.md를 먼저 고친다. `targets` 컨테이너에 `ROBOFRAMEWORK_ALLOCATION_TRIAL`, `ROBOFRAMEWORK_TARGETS_MODELS_DIR`, `ROBOFRAMEWORK_ALLOCATION_START`를 `.env`에서 넘긴다(비면 지금 동작 그대로). 운용 시도 기록 폴더(`<기록 폴더>/../allocations`)를 읽기 전용으로, 모델 폴더를 쓰기로 붙인다. 이 컨테이너에 위험 관리 폴더, 계좌 폴더, 거래 키는 붙이지 않는다(S51). 거부(종료 코드 4의 `no_policy`, `no_inputs`)와 실패는 고정 규칙으로 바꾸지 않고 지금처럼 그날 주문하지 않고 알린다. 첫 실행 약 4분 20초, 메모리 약 3.1GB(실제로 잰 값)에 맞게 시간과 메모리 한도를 본다. 일봉이 보정되면 모델 폴더를 지워야 한다는 것과 모델을 갈아 끼우는 순서(번호만 바꾸고 다시 띄움, 이미 만든 그날 파일의 처리)를 적는다.
- 완료 조건: (1) Deploy.md에 설정, 폴더, 갈아 끼우는 순서, 되돌리는 법이 있다. (2) 테스트: 번호가 있을 때와 없을 때, 거부될 때 고정 규칙으로 넘어가지 않음. (3) `docker compose config`가 통과하고 services 테스트와 projinit check가 통과한다. 다른 역할이 쓰는 중인 파일의 실패는 이름을 적는다. (4) 리드가 `.env`에 적을 줄과 만들 폴더를 보고에 적는다. 컨테이너는 리드가 띄운다.
- 참고: E966, E994, S51, S54, Experiments.md 5.6.1, Deploy.md 13절.

### M3-T8 → infra
- 목표: 승인 메시지에 전날과 견준 변화를 넣고 작은 틈을 막는다(E980, E997). 12월 29일 08:00 전에 쓴다.
- 범위: infra의 쓰는 곳 안에서 Deploy.md 13절을 먼저 고친다. (가) 전날 회차의 기록이 있으면 전날보다 바뀐 평가금액(원과 %), 새로 사는 종목과 모두 파는 종목의 수와 이름 몇 개를 적는다. 입출금이 있었으면 손익에서 빼고 그 사실을 적는다. 기록이 없으면 넣지 않는다. (나) 해시가 맞는 목표 파일의 사본을 계좌 폴더에 600으로 두고, 미리 보기와 주문이 모두 그 사본을 쓰게 해 해시를 견준 뒤 파일이 바뀌는 틈을 없앤다.
- 완료 조건: (1) Deploy.md에 모양이 있다. (2) 테스트: 전날 기록 있음·없음·입출금 있음, 모두 파는 종목, 원본이 바뀌어도 승인한 사본으로 주문. (3) services 테스트와 projinit check 통과. (4) 보고에 메시지 예를 붙인다.
- 참고: E980, E997, S50, Deploy.md 13절, EngineTrading.md 9절.

### M3-T9 → data
- 목표: 장중에 보유 종목과 지수를 지켜보다가 급락, 하한가, 거래정지를 찾아 알릴 내용을 만드는 부분을 만든다. 알리기만 하고 주문하거나 매매를 멈추지 않는다(장중 긴급 매도는 M10, E861).
- 범위: data의 쓰는 곳 안에서 Data.md를 먼저 고친다. 이미 받는 실시간 체결·호가(`collector/realtime.py`)와 1분봉에서 판정하는 순수한 규칙과, 사건 목록을 내는 감시기를 만든다. 보유 종목은 부르는 쪽이 넘긴다. 규칙의 처음 값은 종목이 전날 종가 대비 -7%와 최근 5분 -3%, 지수가 전날 종가 대비 -2%, 하한가 도달, 거래정지이고 모두 설정으로 바꿀 수 있다. 같은 종목·같은 까닭은 하루 한 번만 알리고, 더 큰 단계(예: -7% 다음 -15%)로 가면 다시 알린다. 다시 켜져도 이미 알린 것을 또 알리지 않는다. 받은 시세가 오래되었거나 끊겼으면 정상으로 여기지 않고 그 사실을 사건으로 낸다. 새 웹소켓 연결을 더 열지 않는다. 텔레그램으로 보내기와 서비스에 잇기는 infra가 이어서 한다.
- 완료 조건: (1) Data.md에 규칙, 값, 사건 모양, 중복 막기, 자료가 끊겼을 때의 처리가 있다. (2) 테스트: 규칙마다 걸리는 경우와 걸리지 않는 경우, 단계가 커짐, 다시 켬, 끊긴 시세, 보유 종목이 바뀜, 전날 종가 없음, 거래정지 종목. (3) 지금 실시간 자료에서 거래정지와 지수를 알 수 있는지 확인해, 없는 것은 무엇을 더 받아야 하는지 보고한다. (4) `uv run pytest -q tests/unit/roboframework/collector tests/unit/roboframework/storage`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (5) 실제 증권사는 부르지 않는다.
- 참고: S12, S43, E861, Data.md의 실시간 절, `src/roboframework/collector/realtime.py`.
- 고칠 점: (평가 뒤 보완, E992) (가) 날이 바뀌면 `set_holdings`와 `set_index_closes`로 받은 전날 종가와 하한가를 비우고, 그날 값이 다시 들어올 때까지 그 값이 필요한 규칙은 판정하지 않고 그 사실을 사건으로 낸다. (나) `listen`이 수신 스레드를 늦추지 않게 5분 창의 최고값을 단조 deque로 계산한다. 테스트로 날 바뀜과 체결이 아주 많은 종목을 덮는다. (다) 알림은 두 번 가더라도 잃지 않게 한다(E1003). 사건을 먼저 파일에 '아직 보내지 않음'으로 적고, 부르는 쪽이 텔레그램 보낼 함에 넣은 뒤 확인(`acknowledge`)을 불러야 '보냄'이 된다. 다시 켜지면 확인되지 않은 사건을 다시 낸다. 확인된 것은 하루 한 번 규칙대로 다시 내지 않는다. 테스트로 적은 뒤 죽음, 돌려준 뒤 죽음, 확인 뒤 다시 켬을 덮는다.

### M3-T6 → infra
- 목표: 매매가 끝나면 투자 이력을 Supabase에 자동으로 올린다(E978).
- 범위: infra의 쓰는 곳 안에서 Deploy.md를 먼저 고친다. 매매 서비스가 그날 회차가 끝난 뒤 `python -m roboframework.trading sync --alias <별칭>`을 부른다(EngineTrading.md 9.7). 별칭은 환경 변수로 받고, 없으면 올리기를 끈다. 실패하면 정한 간격으로 그날 안에 몇 번 다시 하고, 그래도 안 되면 텔레그램으로 하루 한 번 알린다. 로그인이 풀린 것이면 다시 로그인하는 명령을 함께 적는다. 올리기의 실패가 주문, 결과 알림, 다음 날 매매를 막거나 늦추지 않게 한다. 컨테이너에 `SUPABASE_URL`과 `SUPABASE_PUBLISHABLE_KEY`(매매 서비스의 키 파일)를 넘기는 법을 compose와 문서에 적는다. 세션 파일은 계좌 폴더의 것을 그대로 쓴다.
- 완료 조건: (1) Deploy.md에 순서, 설정, 실패 처리, 키 파일을 다시 만드는 명령이 있다. (2) 테스트: 성공, 통신 실패 뒤 다시 함, 로그인 풀림 알림, 하루 한 번만 알림, 별칭 없음, 올리기가 실패해도 매매는 그대로, 주문이 없던 날. (3) services 테스트와 projinit check 통과. (4) 실제 Supabase는 부르지 않는다.
- 참고: E976, E978, S43, S51, EngineTrading.md 9.7, Deploy.md 9.6·13절.

### I74 → models
- 목표: 강화학습 운용의 재학습에 쓸 정책 쪽 기능을 더한다(E1007, E1009). M3의 완료와 따로 간다.
- 범위: models의 쓰는 곳 안에서 Portfolio.md 11절을 먼저 고친다. (가) `GroupOutcome`의 어드밴티지에 방식을 고르는 설정을 더한다: 지금 방식(B0), 표준편차로 나누지 않음(B1), 자기를 뺀 평균(B2). 조합마다 보상에서 뺄 값(B3, B4)은 부르는 쪽이 계산해 넘긴 보상으로 받는다. (나) 정책 입력에 계좌 금액(로그)과 실제로 든 현금 비중, 못 산 비중을 더하는 새 판을 만든다(I73). 옛 판의 정책 파일(운용 시도 3)은 그대로 읽혀 같은 결정을 내야 한다. 28일부터 실제로 쓰기 때문이다. (다) 기본값은 지금 동작 그대로다.
- 완료 조건: (1) Portfolio.md에 방식과 판이 있다. (2) 테스트: 방식마다 손으로 계산한 값, 모두에게 같은 값을 빼면 B0의 어드밴티지가 그대로임, 옛 판 정책의 결정이 바뀌지 않음, 새 입력의 빈 값 처리. (3) `uv run pytest -q tests/unit/roboframework/models`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과(다른 역할이 쓰는 중인 파일의 실패는 이름을 적음).
- 참고: I73, I74, E1001, E1007, E1009, S34, S54, S56, S57, Portfolio.md 11절. 조사 글의 B0~B5 정의는 네가 보고한 것과 같다. 다만 B3의 μ̂ = 0은 B4의 λ = 1과 같은 식이라 따로 세지 않는다.

### I74 → backtest
- 목표: 강화학습 운용을 날마다 결정하고 장기 보상으로 배우게 하고, 학습 자료를 늘리고, 기준값을 견주는 1단계 진단을 만든다(E1007, E1009). M3의 완료와 따로 가며, 학습은 리드가 커밋된 코드의 사본으로 뒤에서 오래 돌린다.
- 범위: backtest의 쓰는 곳 안에서 Backtest.md 6.15와 Experiments.md 5.5를 먼저 고친다. (가) 결정 주기와 보상 기간을 나눈다. 그룹의 조합마다 결정한 뒤 지금 정책으로 날마다 결정하며 H거래일(설정, 5·20·60) 이어 굴려 할인한 보상의 합을 쓴다. 학습 구간의 끝을 넘지 않는다. (나) 바퀴마다 시작 금액(설정한 범위에서 로그 균등, 예: 500만~1억 원), 시작 날, 체결 가격과 실패의 씨앗을 바꾼다. 같은 그룹의 조합은 같은 조건을 쓴다. 늘린 굴림을 평가의 오차에서 독립된 표본으로 세지 않는다. (다) 조합마다 주식 비중과 그 구간의 지수 수익률을 재어 기준값 후보 B3(μ̂ > 0), B4(λ), B6의 보상을 만든다. (라) 정책을 얼려 두고 후보마다 경사의 신호 대 잡음, 어드밴티지가 시장의 부호를 따르는 비율, 보상 기간별 부호 뒤집힘을 재는 진단 명령을 만든다. 진단은 운용 시도로 세지 않되 돌린 사실은 기록한다. (마) 그룹의 조합과 씨앗을 여러 프로세스에 나눈다. 프로세스 수는 설정이고 결과는 수와 관계없이 같다. 끊겨도 이어서 할 수 있어야 한다. (바) 기본값은 지금 동작 그대로이고, `experiments targets`가 운용 시도 3으로 내는 결과가 바뀌면 안 된다.
- 완료 조건: (1) 설계 문서가 있다. (2) 테스트: 이어 굴리기의 할인 합을 손으로 계산한 것과 견줌, 학습 구간 끝에서 멈춤, 같은 씨앗이면 같은 결과, 프로세스 수가 달라도 같음, 끊긴 뒤 이어 가기, 지수 상수를 뺀 B5가 B0과 같음, 심어 둔 초과수익을 가짜 시세에서 찾음, 옛 설정의 결과가 그대로임. (3) experiments·backtest 테스트와 projinit check 통과. (4) 리드가 돌릴 진단과 학습의 명령, 예상 시간과 메모리, 실제 시세로 짧게 재는 법을 보고에 적는다. 홀드아웃은 쓰지 않는다(E310).
- 참고: I73, I74, E310, E723, E995, E1001, E1007, E1009, S42, S54, S56, S57, Backtest.md 6.15, Experiments.md 5.5. 기준값 후보: B0 지금 방식, B1 표준편차로 나누지 않음, B2 자기를 뺀 평균, B3 `r_i − w_i·(R_m − f − μ̂)`에 μ̂ > 0, B4 `r_i − λ·w_i·(R_m − f)`에 λ 0.5와 1, B5 모두에게서 지수 수익률을 뺌(점검용). B6 `r_i − w_i·(max(R_m − f, 0) − c)`, `c`는 학습 구간의 과거에서 잰 `max(R_m − f, 0)`의 평균(E1015). `c = 0`인 판은 진단에서만 잰다. `w_i`는 조합의 주식 비중, `R_m`은 지수 수익률, `f`는 무위험 수익률이다. B0~B2는 models가 `GroupOutcome`에 만드는 중이니 그 전에는 가짜로 둔다.

### M3-T6 → engine
- 목표: 실제로 얼마에 체결됐는지를 매매 기록에 남기고 Supabase에 올린다(E973, E986).
- 범위: engine의 쓰는 곳 안에서 EngineTrading.md를 먼저 고친다. (가) `BrokerClient.get_fill_summaries(day)`(Connectors.md 5.2, 주문마다 합친 수량과 평균가)로 그날 체결을 읽어 journal에 더하는 명령을 만든다(예: `trading fills --date`). 여러 번 돌려도 두 번 적지 않고, 수량이 늘었으면 새 줄로 적으며 옛 줄은 고치지 않는다. 우리가 낸 주문 번호와 맞지 않는 체결(정정 주문은 `original_order_id`로 잇는다)은 버리지 않고 문제로 알린다. 읽기만 하고 주문하지 않는다. (나) 증권사가 수수료와 세금을 주지 않으면 0으로 적지 않는다. 비용 모델로 어림한 값은 어림이라고 구별해 적는다. (다) `sync`가 체결을 `trading_fills`에 올린다. 지금 표가 주문마다 합친 평균과 어림한 비용을 담기에 맞지 않으면 표를 고치지 말고(connectors의 몫이고 이미 실제로 적용됨) 필요한 변경을 보고에 적고, 올리기는 그 전까지 끈다.
- 완료 조건: (1) EngineTrading.md에 명령, journal 줄의 모양, 실패 처리가 있다. (2) 테스트: 모두 체결, 일부 체결 뒤 더 체결, 체결 없음, 모르는 주문, 정정 주문, 두 번 돌림, 조회 실패, 어림한 비용의 구별, 옛 journal을 그대로 읽음. (3) `uv run pytest -q tests/unit/roboframework/trading`과 projinit check 통과(다른 역할이 쓰는 중인 파일의 실패는 이름을 적음). (4) 실제 증권사와 Supabase는 부르지 않는다.
- 참고: E973, E986, E989, E1005, S43, S46, EngineTrading.md 8·9절, Connectors.md 5.1·5.2·5.5.8, `supabase/migrations/20261225000000_trading_history.sql`.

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
