# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T8 → infra
- 목표: 승인 메시지에 사용자가 고른 표현과 빠진 정보를 넣고, 내용을 다 보지 못한 채 승인하는 길을 막는다(E980, E981). (가)~(사)는 12월 28일 08:00 전, (아)는 12월 29일 08:00 전에 쓴다. (가)~(사)를 끝내면 먼저 보고한다.
- 범위: infra의 쓰는 곳 안에서 Deploy.md 13절을 먼저 고친다. (가) 매매 서비스가 보내는 모든 메시지의 머리말을 계좌 종류로 나눈다: 모의 계좌면 `[모의매매]`, 실계좌면 `[매매]`. 종류는 받아들인 계좌의 기록(journal의 adopted 줄의 mode)에서 읽고, 알 수 없으면 `[매매: 계좌 종류 모름]`으로 적으며 승인 요청을 보내지 않는다. (나) "오늘 주문을 승인할까?"를 "오늘 주문을 승인할까요?"로 바꾼다. (다) 큰 주문마다 평가금액에서 차지하는 비중(%)을 적고, 이미 든 종목의 주문은 `(5주 → 7주)`처럼 전후 수량을 적는다. (라) 경고, 기준가, 목표 방법 줄을 막힌 주문 목록보다 앞에 두고 막힌 주문은 몇 개만 적은 뒤 "외 n건"으로 줄여, 요약이 길이 한도에서 잘리지 않게 한다. 그래도 넘으면 자르지 말고 승인 요청을 보내지 않는다. (마) 요약에 앞서 보낸 주문 목록 메시지의 수를 적는다. (바) 미리 보기에 쓴 목표 파일의 SHA-256을 하루 상태에 적고, 주문 회차 바로 전에 같은지 본다. 다르면 주문하지 않고 알린다. 승인이 필요 없는 날에도 같다. (사) `allocation` 키를 Experiments.md 5.6에 적힌 이름으로 맞춘다. (아) 전날 회차의 기록이 있으면 전날보다 바뀐 평가금액(원과 %), 새로 사는 종목과 모두 파는 종목의 수와 이름 몇 개를 적는다. 입출금이 있었으면 손익에서 빼고 그 사실을 적는다. 기록이 없으면 넣지 않는다.
- 완료 조건: (1) Deploy.md에 모양과 규칙이 있다. (2) 테스트: 모의·실계좌·모름 머리말, 바뀐 문장, 비중과 전후 수량, 막힌 주문이 수십 건일 때 경고가 남음, 너무 길면 승인 요청 없음, 목록 수, 목표 파일이 승인 뒤 바뀌면 주문 없음, `allocation`이 있는 목표, 전날 기록 있음·없음·입출금 있음. (3) `uv run pytest -q tests/unit/roboframework/services`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과(다른 역할이 쓰는 중인 문서의 실패는 이름을 적고 완료로 보고한다). (4) 보고에 메시지 예를 붙인다. 컨테이너와 텔레그램은 리드가 한다.
- 참고: E961, E979, E980, E981, S43, S50, Deploy.md 13절, EngineTrading.md 9절, Experiments.md 5.6.

### M3-T12 → backtest
- 목표: 매일 모의 매매의 목표 파일을 세 층으로 만든다. 3층은 학습한 강화학습(GRPO) 정책이고, 나중에 모델만 갈아 끼운다(E966). 되도록 12월 28일 07:30 전에 쓰되, 검사를 줄여 서두르지 않는다.
- 범위: backtest의 쓰는 곳 안에서 Experiments.md 5.6(필요하면 Backtest.md 6.15)을 먼저 고친다. `experiments targets`가 운용 시도 번호를 받으면(선택 인자와 환경 변수) 그 시도의 설정에 있는 포트폴리오들과 저장된 마지막 구간의 정책으로 종목 비중과 현금을 정한다. 예측은 지금처럼 순위 1위나 고른 시도의 것을 쓴다. 정책은 명세를 입력으로 받으므로(S34) 정책을 배운 예측 시도·연구 설정이 지금과 달라도 되지만, 그 사실을 파일에 남긴다. 처음 쓸 것은 운용 시도 3(예측 시도 26, 옛 연구 설정)의 구간 3 정책과 예측 시도 33이다. 매일의 비중은 저장된 시세로 다시 계산해도 같아야 하고(다시 정하는 주기, 맡긴 비중, 포트폴리오의 이력 포함), 결정하는 날 뒤의 값을 보지 않는다. 학습하지 않고 정책의 평균 행동을 쓴다. 목표 파일은 판 1 그대로 두고 `target`의 모양도 바꾸지 않으며, 선택 키 `allocation`(운용 시도 번호, 규칙, 정책의 구간과 지문, 정책이 배운 예측 시도, 포트폴리오마다 비중, 정책이 정한 현금 비중, 마지막으로 다시 정한 날)을 더한다. 번호를 주지 않으면 지금 동작 그대로다. 정책이 없거나 깨졌거나 입력을 만들 수 없으면 고정 규칙으로 몰래 바꾸지 말고 `TargetsRefused`로 거부한다. 주문, 서비스, 배포 파일은 건드리지 않는다.
- 완료 조건: (1) 설계 문서에 고르는 법, 계산, 파일 키, 거부 까닭, 모델을 갈아 끼우는 절차가 있다. (2) 테스트: 종목 비중과 현금의 합이 1, 같은 날 다시 계산하면 같음, 미래 값을 보지 않음, 다시 정하는 날과 아닌 날, 다른 정책으로 바꾸면 그 정책이 쓰임, 정책이 없거나 깨지면 거부, 번호가 없으면 지금과 같은 결과. (3) 실제 저장 시세로 12-24 목표를 임시 폴더에 만들어 걸린 시간과 최대 메모리, 포트폴리오 비중, 현금 비중, 종목 수를 보고한다(`private/targets`와 `private/experiments`에는 쓰지 않는다). 07:30에 시작해 08:00 전에 끝나는지 판단한다. (4) 같은 결정이 백테스트의 `run_allocation`과 맞는지 견준 결과를 보고한다. (5) `uv run pytest -q tests/unit/roboframework/experiments tests/unit/roboframework/backtest`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (6) infra가 이을 때 필요한 것(환경 변수, 읽을 폴더, 메모리)을 보고에 적는다.
- 막힘에 대한 답: 네 까닭은 맞다. 다만 이번 분기의 홀드아웃은 2026-09-30에 끝나므로(시도 33의 `split`) 2026-10-01부터 결정하는 날까지는 홀드아웃도 간격도 아니다. 그 구간의 예측을 워크포워드로 만들어(각 날의 예측은 그 날보다 정답 기간 A 이상 앞에서 끝난 학습만 쓴다) 배우지 않은 기록으로 삼고, 포트폴리오 셋을 2026-10-01부터 `run_allocation`과 같은 방식으로 이어 굴려 결정하는 날의 정책 입력을 만든다. 굴리기의 첫날은 설정값으로 두고 고정한다(분기가 바뀌어도 옮기지 않는다). 홀드아웃 기간의 예측이나 성과는 계산하지 않는다. 그 기간의 시세를 학습에만 쓰는 것은 지금 `make_live_targets`도 하는 일이라 괜찮다. 학습은 예를 들어 20거래일마다 다시 하고, 만든 예측은 저장해 두고 날마다 새 날만 더해도 된다(다시 만들어도 같아야 한다). 이 굴리기의 성과는 정책 입력으로만 쓰고 모델 고르기나 순위에 쓰지 않으며 화면과 목표 파일에 적지 않는다. 기록이 짧아 비는 명세 값은 정책이 학습 때 쓰던 결측 처리를 그대로 따르고, 어떤 값이 비는지 보고한다. 이것이 E310과 부딪히는 점을 더 찾으면 다시 막힘으로 보고한다.
- 실제 시세 검사: 완료 조건 (3)과 (4)는 리드가 돌린다. 작업자는 `private/`를 읽지 않고, 돌릴 명령과 견주는 스크립트의 내용을 보고에 적는다. 나머지 조건은 가짜 시세로 채운다.
- 참고: E962, E963, E966, S34, S35, S42, S47, S49, Portfolio.md 11절, Experiments.md 5.5·5.6, `private/experiments/allocations/000003`.

### M3-T9 → data
- 목표: 장중에 보유 종목과 지수를 지켜보다가 급락, 하한가, 거래정지를 찾아 알릴 내용을 만드는 부분을 만든다. 알리기만 하고 주문하거나 매매를 멈추지 않는다(장중 긴급 매도는 M10, E861).
- 범위: data의 쓰는 곳 안에서 Data.md를 먼저 고친다. 이미 받는 실시간 체결·호가(`collector/realtime.py`)와 1분봉에서 판정하는 순수한 규칙과, 사건 목록을 내는 감시기를 만든다. 보유 종목은 부르는 쪽이 넘긴다. 규칙의 처음 값은 종목이 전날 종가 대비 -7%와 최근 5분 -3%, 지수가 전날 종가 대비 -2%, 하한가 도달, 거래정지이고 모두 설정으로 바꿀 수 있다. 같은 종목·같은 까닭은 하루 한 번만 알리고, 더 큰 단계(예: -7% 다음 -15%)로 가면 다시 알린다. 다시 켜져도 이미 알린 것을 또 알리지 않는다. 받은 시세가 오래되었거나 끊겼으면 정상으로 여기지 않고 그 사실을 사건으로 낸다. 새 웹소켓 연결을 더 열지 않는다. 텔레그램으로 보내기와 서비스에 잇기는 infra가 이어서 한다.
- 완료 조건: (1) Data.md에 규칙, 값, 사건 모양, 중복 막기, 자료가 끊겼을 때의 처리가 있다. (2) 테스트: 규칙마다 걸리는 경우와 걸리지 않는 경우, 단계가 커짐, 다시 켬, 끊긴 시세, 보유 종목이 바뀜, 전날 종가 없음, 거래정지 종목. (3) 지금 실시간 자료에서 거래정지와 지수를 알 수 있는지 확인해, 없는 것은 무엇을 더 받아야 하는지 보고한다. (4) `uv run pytest -q tests/unit/roboframework/collector tests/unit/roboframework/storage`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (5) 실제 증권사는 부르지 않는다.
- 참고: S12, S43, E861, Data.md의 실시간 절, `src/roboframework/collector/realtime.py`.
- 고칠 점: (평가 뒤 보완, E992) (가) 날이 바뀌면 `set_holdings`와 `set_index_closes`로 받은 전날 종가와 하한가를 비우고, 그날 값이 다시 들어올 때까지 그 값이 필요한 규칙은 판정하지 않고 그 사실을 사건으로 낸다. (나) `listen`이 수신 스레드를 늦추지 않게 5분 창의 최고값을 단조 deque로 계산한다. 테스트로 날 바뀜과 체결이 아주 많은 종목을 덮는다. 알림을 잃는 쪽과 두 번 보내는 쪽의 선택은 사용자의 답을 기다리므로 건드리지 않는다.

### M3-T6 → infra
- 목표: 매매가 끝나면 투자 이력을 Supabase에 자동으로 올린다(E978).
- 범위: infra의 쓰는 곳 안에서 Deploy.md를 먼저 고친다. 매매 서비스가 그날 회차가 끝난 뒤 `python -m roboframework.trading sync --alias <별칭>`을 부른다(EngineTrading.md 9.7). 별칭은 환경 변수로 받고, 없으면 올리기를 끈다. 실패하면 정한 간격으로 그날 안에 몇 번 다시 하고, 그래도 안 되면 텔레그램으로 하루 한 번 알린다. 로그인이 풀린 것이면 다시 로그인하는 명령을 함께 적는다. 올리기의 실패가 주문, 결과 알림, 다음 날 매매를 막거나 늦추지 않게 한다. 컨테이너에 `SUPABASE_URL`과 `SUPABASE_PUBLISHABLE_KEY`(매매 서비스의 키 파일)를 넘기는 법을 compose와 문서에 적는다. 세션 파일은 계좌 폴더의 것을 그대로 쓴다.
- 완료 조건: (1) Deploy.md에 순서, 설정, 실패 처리, 키 파일을 다시 만드는 명령이 있다. (2) 테스트: 성공, 통신 실패 뒤 다시 함, 로그인 풀림 알림, 하루 한 번만 알림, 별칭 없음, 올리기가 실패해도 매매는 그대로, 주문이 없던 날. (3) services 테스트와 projinit check 통과. (4) 실제 Supabase는 부르지 않는다.
- 참고: E976, E978, S43, S51, EngineTrading.md 9.7, Deploy.md 9.6·13절.

### M3-T9 → connectors
- 목표: 장중 감시가 거래정지와 하한가를 어림하지 않고 알 수 있게, 버리던 값과 조회를 더한다(E984).
- 범위: connectors의 쓰는 곳 안에서 Connectors.md를 먼저 고친다. (가) 실시간 체결 `Trade`에 전날 대비 부호(`PRDY_VRSS_SIGN`)와 거래정지 여부(`TRHT_YN`)를 더한다. 기본값을 두어 이미 쓰는 곳과 저장된 자료가 깨지지 않게 하고, 모르는 값은 정상으로 여기지 않고 `None`으로 둔다. (나) 종목 하나의 거래정지 여부와 그날 하한가·상한가를 읽는 시세 조회를 더한다(주식기본조회의 `tr_stop_yn`, 국내주식기간별시세 `output1`의 `stck_llam`). 시세 조회 키로만 부르고 주문·계좌 API는 부르지 않는다. (다) `OrderFillSummary`에 원주문 번호(`orgn_odno`, 없으면 `None`)를 더한다(E989).
- 완료 조건: (1) Connectors.md에 값과 모양이 있다. (2) 테스트: 부호와 거래정지의 값마다, 모르는 값, 빈 값, 옛 자료 읽기, 조회 성공과 오류, 정정 주문의 원주문 번호. (3) `uv run pytest -q tests/unit/roboframework/marketdata tests/unit/roboframework/broker tests/unit/roboframework/collector tests/unit/roboframework/storage`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 증권사는 부르지 않는다. 문서로 확인한 것과 짐작한 것을 나눠 보고한다.
- 참고: E984, E989, S43, Connectors.md 5.5.8·6.4, Data.md 15.8, `reference/api/kis/`.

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
