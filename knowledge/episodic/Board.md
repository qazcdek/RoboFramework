# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T8 → infra
- 목표: 승인 메시지에 전날과 견준 변화를 넣고 작은 틈을 막는다(E980, E997). 12월 29일 08:00 전에 쓴다.
- 범위: infra의 쓰는 곳 안에서 Deploy.md 13절을 먼저 고친다. (가) 전날 회차의 기록이 있으면 전날보다 바뀐 평가금액(원과 %), 새로 사는 종목과 모두 파는 종목의 수와 이름 몇 개를 적는다. 입출금이 있었으면 손익에서 빼고 그 사실을 적는다. 기록이 없으면 넣지 않는다. (나) 해시가 맞는 목표 파일의 사본을 계좌 폴더에 600으로 두고, 미리 보기와 주문이 모두 그 사본을 쓰게 해 해시를 견준 뒤 파일이 바뀌는 틈을 없앤다.
- 완료 조건: (1) Deploy.md에 모양이 있다. (2) 테스트: 전날 기록 있음·없음·입출금 있음, 모두 파는 종목, 원본이 바뀌어도 승인한 사본으로 주문. (3) services 테스트와 projinit check 통과. (4) 보고에 메시지 예를 붙인다.
- 참고: E980, E997, S50, Deploy.md 13절, EngineTrading.md 9절.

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

### M10-T2 → models
- 목표: 공개된 지수 예측 모델이 KOSPI200의 등락을 최근 5거래일 평균과 늘 0% 예측보다 잘 맞히는지 재는 도구를 만든다(S60, E1022). 넘는 모델만 I74의 기준값과 정책 입력에 쓴다.
- 범위: models의 쓰는 곳 안에서 Models.md를 먼저 고친다. (가) 지수 예측의 작은 인터페이스: 그날까지의 종가를 받아 앞으로 1·5·20거래일 누적 로그 수익률의 평균과 표준편차를 낸다. 견줄 대상으로 5거래일 평균, 늘 0%, 지난 전체 평균을 같은 인터페이스로 만든다. (나) Chronos-2와 Kronos를 잇는다. 카드에 새 판(Chronos-3)이 있다고 적혀 있으니 있으면 그것도 본다. 판(리비전 해시)을 고정하고, 라이선스와 학습 자료의 마지막 날짜를 공식 카드와 논문에서 확인한다. 원격 코드를 그대로 실행하는 방식(`trust_remote_code`)은 쓰지 않고 safetensors만 읽는다. 무거운 패키지는 선택 의존성으로 두고 없으면 까닭을 밝히며 멈춘다. `pyproject.toml`에 더할 것은 보고에 적는다(engine의 몫). (다) 재는 명령: 날짜마다 그날까지의 자료만 넘겨 예측하고 RMSE, 표본 밖 R²(늘 0%와 5거래일 평균에 대해), 방향 적중, 예측한 불확실성의 맞음, 겹치는 기간을 고려한 유의성을 표와 JSON으로 낸다. 끝 날짜 인자를 꼭 받고 2025-05-23 이후를 넘기면 거부한다(E310).
- 완료 조건: (1) Models.md에 인터페이스, 모델, 합격 규칙이 있다. (2) 테스트: 미래 종가를 바꿔도 예측이 그대로임, 기준 셋을 손으로 계산한 값과 견줌, 합격과 불합격, 홀드아웃 날짜 거부, 패키지 없음, 모델은 가짜로 대신함(테스트는 내려받지 않음). (3) models 테스트와 projinit check 통과(다른 역할이 쓰는 중인 파일의 실패는 이름을 적음). (4) 리드가 실제 자료로 돌릴 명령, 내려받을 크기, 예상 시간과 GPU 메모리를 보고에 적는다.
- 참고: S60, E310, E1020, E1021, E1022, `reference/research/지수예측모델검토.md`, `reference/research/강화학습운용기준값조사.md`. 종가 파일은 열이 `day`, `close`인 Parquet이다. 견줄 값(KOSPI200, 2020-01-02~2025-05-22, 앞 252일을 뺌)은 1거래일 RMSE가 5거래일 평균 1.311%, 늘 0% 1.181%다.

### I74 → backtest
- 목표: 강화학습 운용을 날마다 결정하고 장기 보상으로 배우게 하고, 학습 자료를 늘리고, 기준값을 견주는 1단계 진단을 만든다(E1007, E1009). M3의 완료와 따로 가며, 학습은 리드가 커밋된 코드의 사본으로 뒤에서 오래 돌린다.
- 범위: backtest의 쓰는 곳 안에서 Backtest.md 6.15와 Experiments.md 5.5를 먼저 고친다. (가) 결정 주기와 보상 기간을 나눈다. 그룹의 조합마다 결정한 뒤 지금 정책으로 날마다 결정하며 H거래일(설정, 5·20·60) 이어 굴려 할인한 보상의 합을 쓴다. 학습 구간의 끝을 넘지 않는다. (나) 바퀴마다 시작 금액(설정한 범위에서 로그 균등, 예: 500만~1억 원), 시작 날, 체결 가격과 실패의 씨앗을 바꾼다. 같은 그룹의 조합은 같은 조건을 쓴다. 늘린 굴림을 평가의 오차에서 독립된 표본으로 세지 않는다. (다) 조합마다 주식 비중과 그 구간의 지수 수익률을 재어 기준값 후보 B3(μ̂ > 0), B4(λ), B6의 보상을 만든다. (라) 정책을 얼려 두고 후보마다 경사의 신호 대 잡음, 어드밴티지가 시장의 부호를 따르는 비율, 보상 기간별 부호 뒤집힘을 재는 진단 명령을 만든다. 진단은 운용 시도로 세지 않되 돌린 사실은 기록한다. (마) 그룹의 조합과 씨앗을 여러 프로세스에 나눈다. 프로세스 수는 설정이고 결과는 수와 관계없이 같다. 끊겨도 이어서 할 수 있어야 한다. (바) 기본값은 지금 동작 그대로이고, `experiments targets`가 운용 시도 3으로 내는 결과가 바뀌면 안 된다.
- 완료 조건: (1) 설계 문서가 있다. (2) 테스트: 이어 굴리기의 할인 합을 손으로 계산한 것과 견줌, 학습 구간 끝에서 멈춤, 같은 씨앗이면 같은 결과, 프로세스 수가 달라도 같음, 끊긴 뒤 이어 가기, 지수 상수를 뺀 B5가 B0과 같음, 심어 둔 초과수익을 가짜 시세에서 찾음, 옛 설정의 결과가 그대로임. (3) experiments·backtest 테스트와 projinit check 통과. (4) 리드가 돌릴 진단과 학습의 명령, 예상 시간과 메모리, 실제 시세로 짧게 재는 법을 보고에 적는다. 홀드아웃은 쓰지 않는다(E310).
- 참고: I73, I74, E310, E723, E995, E1001, E1007, E1009, S42, S54, S56, S57, Backtest.md 6.15, Experiments.md 5.5. 기준값 후보: B0 지금 방식, B1 표준편차로 나누지 않음, B2 자기를 뺀 평균, B3 `r_i − w_i·(R_m − f − μ̂)`에 μ̂ > 0, B4 `r_i − λ·w_i·(R_m − f)`에 λ 0.5와 1, B5 모두에게서 지수 수익률을 뺌(점검용). B6 `r_i − w_i·(max(R_m − f, 0) − c)`, `c`는 학습 구간의 과거에서 잰 `max(R_m − f, 0)`의 평균(E1015). `c = 0`인 판은 진단에서만 잰다. `w_i`는 조합의 주식 비중, `R_m`은 지수 수익률, `f`는 무위험 수익률이다. B0~B2는 models가 `GroupOutcome`에 만드는 중이니 그 전에는 가짜로 둔다.

### M3-T9 → data
- 목표: 장중 알림의 남은 틈을 메우고, 장중 수집기가 받은 시세로 감시기를 돌릴 수 있게 한다(E1003, E1023).
- 범위: data의 쓰는 곳 안에서 Data.md 15절을 먼저 고친다. (가) 프로세스가 살아 있는데 `acknowledge`가 오지 않은 사건은 정한 시간(설정, 기본 1분)이 지나면 `check`가 같은 `event_id`로 다시 낸다. 날이 바뀌어도 전날의 확인되지 않은 사건을 놓치지 않는다. (나) `Trade.halted`(Connectors.md 6.4.5)가 True면 거래정지 사건을 낸다. `None`은 정상으로 보지 않되 알림도 내지 않는다. (다) 장중 수집기(`collector/realtime.py`)가 받은 체결과 지수를 감시기에도 넘길 수 있게 선택 인자를 더한다. 감시기의 실패가 수집을 멈추거나 저장을 늦추면 안 된다. 보유 종목의 체결 구독이 수집 종목 밖이면 구독 수 한도 안에서 어떻게 더하는지 정한다. 인자가 없으면 지금 동작 그대로다.
- 완료 조건: (1) Data.md 15절에 다시 내기, 거래정지, 수집기 연결이 있다. (2) 테스트: 확인 없이 시간이 지나면 다시 냄, 확인하면 멈춤, 날이 바뀐 뒤 전날 사건, 거래정지 True와 None, 감시기가 예외를 내도 수집과 저장이 이어짐, 인자가 없을 때 옛 동작. (3) collector·storage 테스트와 projinit check 통과(다른 역할이 쓰는 중인 파일의 실패는 이름을 적음). (4) infra가 서비스에서 이을 때 부를 것과 순서를 보고에 적는다.
- 참고: E861, E992, E1003, E1013, E1023, S12, S43, S58, Data.md 13절과 15절, Connectors.md 6.4.5. 2026-12-28 08:30의 첫 실시간 수집은 이미 떠 있는 판으로 하므로 이 변경은 그 뒤에 띄운다.

### M4-T1 → engine
- 목표: 데스크톱 화면이 엔진의 상태를 읽고 긴급 정지를 걸 수 있는 API를 만든다(E1027).
- 범위: engine의 쓰는 곳 안에서 새 설계 문서 `knowledge/semantic/design/EngineApi.md`를 먼저 쓰고 `src/roboframework/api/`를 만든다. FastAPI와 uvicorn을 쓴다(R67). (가) 읽기: `GET /v1/health`(판, 시각), `GET /v1/account`(매매 종류 paper/live, 총액, 현금, 보유 종목마다 수량·평균가·현재가·평가손익, 잰 시각), `GET /v1/targets/latest`(날짜, 종목 비중, 현금, 포트폴리오별 비중), `GET /v1/orders?from=&to=`(주문, 결과, 체결 수량·평균가), `GET /v1/history?from=&to=`(날마다 총액), `GET /v1/safety`(긴급 정지 여부와 까닭, 하루 한도 사용). 값은 journal, 목표 파일, 위험 관리 상태 파일에서 읽고 증권사를 부르지 않는다. 자료가 없으면 오류가 아니라 비었다고 답하고 값마다 언제 것인지 준다. (나) 쓰기: `POST /v1/safety/stop`만 만든다. 지금 있는 긴급 정지를 그대로 부른다. 정지 해제, 주문, 승인은 이번에 만들지 않는다. (다) 기본은 127.0.0.1에만 열고, 켤 때 만든 토큰 파일(권한 600)의 토큰을 모든 요청에서 확인한다. 응답과 로그에 키, 토큰, 계좌번호를 싣지 않는다. 금액은 문자열로 준다. (라) `python -m roboframework.api`로 켠다.
- 완료 조건: (1) EngineApi.md에 경로마다 응답 예시(JSON), 오류 모양, 인증, 빈 자료의 답이 있다. 화면을 만드는 역할이 이 예시만 보고 만들 수 있어야 하므로 예시를 가장 먼저 쓴다. (2) 테스트: 경로마다 정상·빈 자료·깨진 자료, 토큰 없음과 틀림, 비밀 값이 응답에 없음, 정지가 실제로 걸림, journal을 쓰는 중에 읽어도 매매를 막지 않음. (3) 새 테스트와 projinit check 통과(다른 역할이 쓰는 중인 파일의 실패는 이름을 적음).
- 참고: S43, S51, E1027, R67, Architecture.md 1·2절, EngineTrading.md 3·9절, EngineRisk.md, `knowledge/semantic/design/Desktop.md`. 28일 매매의 주문 경로를 바꾸지 않는다.

### M3-T6 → connectors
- 목표: 증권사가 주문마다 합쳐 주는 체결을 담도록 Supabase 표를 더한다(E986, E1026).
- 범위: connectors의 쓰는 곳 안에서 새 마이그레이션 파일을 더한다. 이미 적용한 파일은 고치지 않는다. `trading_fills`에 누적 수량, 평균가, 체결 금액, 어림한 비용, 증권사 주문 번호, 원주문 번호를 더하고 수수료와 세금은 모르면 비울 수 있게 한다. 같은 주문의 같은 누적 수량은 한 번만 들어간다. 지금 표에는 자료가 없다. 행 수준 보안은 지금 규칙을 지킨다.
- 완료 조건: (1) Connectors.md 10절에 바뀐 표가 있다. (2) 스키마 테스트가 새 열, 중복 막기, 남의 자료를 못 봄을 확인한다. (3) 사용자가 Supabase SQL 편집기에서 한 번 실행할 파일 하나이고, 두 번 돌려도 망가지지 않는다. (4) 관련 테스트와 projinit check 통과.
- 참고: S53, E973, E986, E1026, Connectors.md 10절, `src/roboframework/trading/fills.py`의 줄 모양.

### M4-T5 → connectors
- 목표: 계좌 상태와 투자 이력을 보는 데스크톱 화면을 만든다(E1027). 앞의 `M3-T6 → connectors`를 먼저 끝낸다.
- 범위: connectors의 쓰는 곳 안에서 Desktop.md를 먼저 고친다. (가) 엔진 API(EngineApi.md의 응답 예시)를 부르는 일은 Electron 주 프로세스가 맡고, preload의 `contextBridge`로 필요한 함수만 화면에 준다. 토큰은 주 프로세스만 알고 화면에 넘기지 않는다. (나) 화면: 총액과 오늘 바뀐 금액, 현금 비중, 총액 그래프, 보유 종목 표, 오늘 목표와 실제 비중의 차이, 주문과 체결 목록, 안전 상태. 모의매매와 매매를 늘 크게 구별한다. 자료의 시각을 보이고, 엔진에 닿지 못하면 마지막 자료와 함께 알린다. (다) 긴급 정지 단추는 한 번 더 확인받는다. (라) 엔진 없이 볼 수 있게 예시 자료로 켜는 방식을 둔다.
- 완료 조건: (1) Desktop.md에 화면 구성, 주 프로세스와의 나눔, 상태마다의 모습이 있다. (2) 테스트: 금액과 비율의 표시, 빈 자료, 연결 실패, 모의와 실제의 구별, 정지 확인, 토큰이 화면으로 가지 않음. (3) `npm test`, `npm run typecheck`, `npm run build`와 projinit check 통과. (4) 예시 자료로 켜는 명령과, 화면을 그림 파일로 남기는 방법을 보고에 적는다. 리드가 사용자에게 보여 준다.
- 참고: E1027, Architecture.md 1·7·8절, Desktop.md, EngineApi.md.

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
