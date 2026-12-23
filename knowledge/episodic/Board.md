# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T7 → backtest
- 목표: 사용자 결정(E830)대로 연구 설정의 비용을 한국투자증권 기준으로 바꾼다. 앞서 만든 `KisCostModel`(E828)을 실험·백테스트·운용 시도가 쓰게 한다.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md`·`Experiments.md`·`Allocation.md`를 먼저 고치고 `backtest/`, `experiments/`, `allocation/`과 테스트를 고친다.
- 완료 조건: (1) 연구 설정에 비용 모델의 종류를 둔다(예: `cost_model: "rate"`(지금 비율, 기본·옛 ID 그대로) 또는 `"kis"`(뱅키스 수수료와 날짜별 매도 세율)). `"kis"`면 ID와 저장 JSON에 들고 판을 올린다. (2) `"kis"`에서 백테스트는 거래일마다 그날의 세율을 쓴다(`on(day)` 등). 코스피·코스닥의 매도 세금 합계가 해마다 같으므로, 시장 정보가 없는 종목(상장폐지 등)도 계산되게 한다(주식이면 코스피·코스닥 합계, ETF면 0, 코넥스 등 다르게 알려진 것만 따로). 실험의 종목 가운데 ETF를 어떻게 가리는지 정해 적는다. (3) 실험, 전략 견주기, 운용 시도(GRPO 학습·검증·시험), 홀드아웃이 모두 같은 비용 모델을 받는다. (4) 지금 판(v4)과 같은 시세로 `"rate"`면 결과가 지금과 같음을 테스트한다. (5) 테스트: 날짜 경계의 세율 바뀜, 시장 정보 없는 주식, ETF 매도세 0, ID 바뀜. (6) `projinit check`가 모두 통과한다. 진짜 `private/`는 건드리지 않는다(설정 v5 파일은 리드가 만든다).
- 참고: E828, E829, E830, Allocation.md 3.5.

### M3-T2 → engine
- 목표: 증권사·데이터·LLM·텔레그램 키를 사용자 컴퓨터에 암호화해 두고, 엔진과 서비스가 화면 없이 다시 켜져도 읽을 수 있게 한다. 클라우드·로그·저장소에 남기지 않는다(Architecture.md 4절).
- 범위: engine의 쓰는 곳 안에서 새 설계 문서 `knowledge/semantic/design/EngineSecrets.md`를 먼저 쓰고 `src/roboframework/secrets/`와 `tests/unit/roboframework/secrets/`를 만든다. 서비스·Docker에 붙이는 일(`deploy/`, `services/`)은 infra 범위라 하지 않고, 붙이는 방법(계약)만 문서에 적는다. 새 의존성이 필요하면 `pyproject.toml`·`uv.lock`(engine 범위)에 더한다.
- 완료 조건: (1) 암호화 열쇠를 둘 곳의 선택지를 조사해 문서에 견준다(예: OS 키링(GNOME Keyring·macOS 키체인), 저장소 밖 열쇠 파일(권한 600), 사람이 넣는 암호문에서 만든 열쇠, systemd credentials). 기준: Ubuntu 서버에서 화면 없이·재부팅 뒤 Docker 서비스가 읽을 수 있는지, Mac에서도 되는지, 열쇠와 암호문이 같은 곳에 있으면 얻는 것이 무엇인지. 추천 하나를 잠정안으로 만들고 보고에 올릴 결정으로 적는다. (2) 키 이름(지금 `.env`의 이름 그대로: `KIS_APP_KEY`, `KIS_PAPER_*`, `DATA_GO_KR_API_KEY`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN` 등)으로 값을 넣고·읽고·지우고·목록(이름만)을 보는 저장소와 명령(예: `python -m roboframework.secrets set|list|delete|import-env`)을 만든다. 값은 화면·로그·예외 메시지에 내지 않는다(`set`은 숨긴 입력이나 표준 입력). (3) `.env`의 키를 옮기는 `import-env`(옮긴 이름만 출력, `.env`는 지우지 않고 무엇을 지우면 되는지 안내). (4) 엔진 코드가 키를 읽는 한 곳(예: `get_secret(name)`): 암호화 저장소에 있으면 그것, 없으면 지금처럼 환경 변수(옮기는 동안 둘 다 됨). 열쇠가 없거나 틀리면 이름을 담은 오류이고 값은 내지 않는다. (5) 테스트: 넣고 읽기, 틀린 열쇠, 파일 권한, 값이 출력·로그·repr에 나오지 않음, 환경 변수 대체. 진짜 키나 외부 API를 쓰지 않는다. (6) `projinit check`가 모두 통과한다.
- 참고: S43, E825, Architecture.md 4·9절.

### M3-T4 → connectors
- 목표: 한국투자증권 모의투자 계좌의 `BrokerClient` 구현을 만든다(S43: 주문·잔고 API는 모의투자 키와 계좌로만).
- 범위: connectors의 쓰는 곳 안에서 `Connectors.md`(5절과 새 절)를 먼저 고치고 `src/roboframework/broker/`에 구현(예: `broker/kis.py`)과 `tests/unit/roboframework/broker/` 테스트를 만든다. 시세 쪽 `marketdata/kis.py`의 토큰·호출 간격 코드를 다시 쓸 수 있으면 쓴다.
- 완료 조건: (1) 모의 주소 `https://openapivts.koreainvestment.com:29443`와 모의 거래 코드(`reference/api/kis/API목록.csv`의 모의 TR_ID: 주식주문(현금) 매수·매도, 정정취소 `VTTC0013U`, 잔고조회 `VTTC8434R`, 미체결(정정취소가능) 또는 일별주문체결 조회, 매수가능조회 등 모의에서 되는 것)만 쓴다. 실전 주소나 `TTTC…` 코드로 주문·계좌 API를 부르는 길이 코드에 없게 하고, 테스트로 지킨다. `mode`는 `PAPER`. (2) 키는 생성자 인자로 받고(앱키·시크릿·계좌 8자리·상품코드 01), 환경 변수를 읽는 팩토리는 `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO`를 읽는다(가능하면 M3-T2의 `roboframework.secrets.get_secret`). 키 값과 토큰은 로그·예외·repr에 내지 않는다. (3) `_get_balances`, `_get_positions`, `_get_open_orders`, `_place_order`(시장가·지정가, `client_order_id`를 어떻게 남기는지 정함), `_cancel_order`를 채운다. 금액·수량은 `Decimal`/`int`. 모의 호출 한도(초당 1건, 호출유량안내.md)를 지키는 간격과 `EGW00201` 재시도. 접근 토큰은 하루 한 번 발급 제한을 생각해 파일에 저장해 다시 쓴다(시세 쪽과 같은 방식, 실전 토큰과 섞이지 않게). (4) 증권사 응답 필드와 코드표를 `Connectors.md`에 적고 응답 예를 테스트 고정 자료로 둔다. 확인하지 못한 필드는 그렇다고 적는다. (5) 테스트는 가짜 HTTP로만 한다. 외부 API를 부르지 않는다. (6) `projinit check`가 모두 통과한다. 실제 모의투자 호출 확인은 리드가 한다(작업자는 `.env`를 읽지 않는다). 리드가 돌릴 수 있는 작은 확인 명령(예: `python -m roboframework.broker.kis check`: 잔고와 미체결만 조회, 주문 없음)을 둔다.
- 참고: S43, E825, Connectors.md 5절, `reference/api/kis/`.

### M3-T4 → engine
- 목표: 주문 구성 요소를 만든다. 목표 비중 → 자금 배분(`allocate`) → 위험 관리(`RiskGate`) → 주문(`BrokerClient`) 순서로만 흐르고, 다시 켜질 때 `snapshot()`으로 증권사의 실제 잔고·보유·미체결을 자기 기록과 맞춘 뒤에만 새 주문을 낸다(Connectors.md 5.4).
- 범위: engine의 쓰는 곳 안에서 새 설계 문서 `knowledge/semantic/design/EngineTrading.md`를 먼저 쓰고 `src/roboframework/trading/`와 테스트를 만든다. 증권사 구현(connectors가 같은 때 만듦)에 기대지 말고 `BrokerClient` 추상과 가짜 증권사로만 시험한다.
- 완료 조건: (1) 하루 주문 한 회(예: `run_once(targets, ...)`)의 흐름: 맞춰 보기 → 계좌 상태(`AccountState`, 기준 평가액 포함) → `allocate`로 주식 수와 매매 수량 → 매도 먼저·매수 나중 → `RiskGate` 판정 → 통과한 주문만 `place_order` → 결과 기록. 비용 모델은 `KisCostModel`을 받을 수 있게. (2) 주문 기록(저장소 밖 폴더, 형식은 문서에): 낸 주문, `client_order_id`, 위험 관리 판정과 계좌 상태, 증권사 응답. 같은 날 같은 회차를 두 번 돌려도 주문이 두 번 나가지 않게(멱등). (3) 맞춰 보기 규칙: 증권사에만 있는 미체결·보유, 기록에만 있는 주문, 수량이 다른 보유를 어떻게 다루는지(새 주문 전에 멈추고 알릴지, 취소할지) 정하고, 안전한 쪽(모르면 주문하지 않음)으로. (4) 기준 평가액(누적 손실 한도용)과 하루 시작 평가액을 정하는 법, 입출금 반영(EngineRisk.md 8절 5번에서 넘어옴). (5) 위험 관리 설정 파일을 주문 컨테이너에 읽기 전용으로 붙이는 계약을 문서에 적는다(실제 붙이기는 infra). (6) 테스트: 정상 흐름, 위험 관리 거부, 긴급 정지, 재시작 맞춰 보기의 각 경우, 같은 회차 두 번, 증권사 오류. 외부 API 없음. (7) `projinit check`가 모두 통과한다.
- 참고: S43, S44, Connectors.md 5절, EngineRisk.md, Allocation.md.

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
