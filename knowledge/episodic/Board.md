# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T6 → engine
- 목표: 사용자 컴퓨터의 주문 기록을 Supabase 투자 이력 표에 올리는 명령을 만든다(Architecture.md: 사용자 컴퓨터에 먼저 적고 Supabase에 맞춘다). 표와 RLS는 이미 실제 Supabase에 적용되어 있고 시험 계정으로 확인했다(E956, E957, Connectors.md 10절).
- 범위: engine의 쓰는 곳 안에서 EngineTrading.md에 새 절을 먼저 쓰고 `trading/`에 만든다. `python -m roboframework.trading sync`(이름은 정해서 적는다): 계좌 폴더의 주문 기록(`journal.jsonl`), 회차 결과(`results/`), 승인 여부(서비스의 승인 기록, Deploy.md 13장의 계좌 폴더 `service/`에서 읽기만)를 읽어 `trading_accounts`(별칭과 모드만, 계좌번호 끝자리는 넣지 않음), `trading_runs`, `trading_orders`, `account_valuations`에 올린다. 로그인은 `roboframework.accounts.SupabaseAuth`의 `access_token()`을 쓰고 PostgREST(`/rest/v1/<표>`)를 표준 라이브러리로 부른다. 다시 돌려도 중복이 없게 한다(엔진 주문 ID·회차 ID의 unique에 맞춰 이미 있는 행은 건너뜀. update 권한이 없으므로 upsert의 update는 쓸 수 없다). 올리기 전에 회차 메시지에서 숫자 6자리 이상을 가린다(계좌번호 방어, E953). 체결가·수수료·세금은 지금 기록에 없으므로 `trading_fills`는 비워 두고, 그것을 기록하려면 무엇이 필요한지(증권사 연결의 체결 조회 등) 보고에 적는다. 실전 계좌의 기록은 올리지 않거나 모드만 다르게 올린다(정해서 적는다, S43). 매매 서비스에 붙이는 것은 이번 범위가 아니다.
- 완료 조건: (1) EngineTrading.md에 명령, 읽는 곳, 표와 열의 대응, 중복 없음, 가리기, 실패 처리가 있다. (2) 단위 테스트는 외부 API를 부르지 않는다(가짜 HTTP). 두 번 돌려도 중복 없음, 메시지 가리기, 로그인 안 됨·네트워크 오류 처리, 토큰이 로그·예외에 없음을 시험한다. (3) `uv run pytest -q tests/unit/roboframework/trading`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 Supabase 호출은 하지 않는다(리드가 확인한다).
- 참고: E956, E957, E953, R65, Connectors.md 9절·10절, EngineTrading.md 3절·8절·9.6, Deploy.md 13장, S43, S53.

### M3-T8 → engine
- 목표: 승인 요청 메시지가 쓸 주문 미리 보기를 시험 회차가 JSON 파일로 남기게 한다(E960, E963). 12월 28일 08:00 전에 쓴다. 지금 하는 M3-T6보다 먼저 한다.
- 범위: engine의 쓰는 곳 안에서 EngineTrading.md 9절을 먼저 고친다. `trading run --dry-run --preview-out <파일>`이 다음 모양을 쓴다: `roboframework.order-preview` v1 JSON: `format`, `format_version`, `day`, `price_day`, `attempt`(목표 파일의 시도 번호), `equity`, `cash_before`, `cash_after`(기준가로 어림, 수수료·세금 포함), `target_cash`(목표 파일의 현금 비중), `orders`[`symbol`, `side`, `quantity`, `price`, `amount`, `held_before`, `target_weight`, `approved`(위험 관리 통과), `reasons`], `unfilled`[`symbol`, `target_weight`, `price`, `allotted`(배정 금액), `reason`(예: `below_one_share`)], `issues`. 금액·비중·수량은 문자열이고 계좌번호는 넣지 않는다. `--dry-run` 없이 쓰면 오류로 끝난다. 임시 파일에 써서 바꾸고 권한은 600이다. 지금 표준 출력은 그대로 둔다. 주문 판단과 실제 주문 경로는 바꾸지 않는다.
- 완료 조건: (1) EngineTrading.md에 명령과 JSON 모양이 있다. (2) 테스트: 매수·매도가 섞인 날, 1주 값이 배정 금액보다 비싸 주문이 없는 종목이 `unfilled`에 남음, 현금 어림, 위험 관리가 막은 주문, 실제 회차에서 거부. (3) `uv run pytest -q tests/unit/roboframework/trading`과 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 증권사는 부르지 않는다.
- 참고: E960, E963, S43, S49, S50, EngineTrading.md 9절.

### M3-T8 → infra
- 목표: 승인 요청 메시지를 사용자가 매매에 문제가 있는지 판단할 수 있게 고친다(E960, E963). 12월 28일 08:00 전에 쓴다.
- 범위: infra의 쓰는 곳 안에서 Deploy.md 13절을 먼저 고치고 `services/trading.py`(필요하면 새 모듈)를 고친다. 시험 회차를 `--preview-out`으로 부르고 그 파일로 한국어 글을 만든다. 모양은 `roboframework.order-preview` v1 JSON: `format`, `format_version`, `day`, `price_day`, `attempt`(목표 파일의 시도 번호), `equity`, `cash_before`, `cash_after`(기준가로 어림, 수수료·세금 포함), `target_cash`(목표 파일의 현금 비중), `orders`[`symbol`, `side`, `quantity`, `price`, `amount`, `held_before`, `target_weight`, `approved`(위험 관리 통과), `reasons`], `unfilled`[`symbol`, `target_weight`, `price`, `allotted`(배정 금액), `reason`(예: `below_one_share`)], `issues`. 금액·비중·수량은 문자열이고 계좌번호는 넣지 않는다. 메시지는 둘이다. 먼저 전체 주문 목록(종목 이름과 코드, 매수·매도, 수량, 금액)을 보통 글로 보내고, 이어서 요약과 승인·거절 버튼을 보낸다. 요약에는 날짜와 몇 번째 승인일인지, 답할 수 있는 마지막 시각, 매수·매도 종목 수와 금액, 주문 뒤 현금(모델이 정한 현금 비중과 못 사서 남은 돈을 나눠 적음), 못 사는 종목 수·비중과 이름 몇 개, 큰 주문 다섯, 위험 한도 결과, 기준가 날짜와 모델 시도 번호, 목표를 정한 방법 한 줄(목표 파일에 `allocation` 키가 있으면 강화학습 운용 시도 번호와 포트폴리오별 비중, 없으면 1층 예측과 고정 규칙)을 넣는다. 경고는 정해진 규칙으로만 만들고 LLM은 쓰지 않는다. 종목 이름은 데이터 폴더의 마스터 파일에서 읽고 없으면 코드만 적는다. 메시지를 만들다 실패하거나 미리 보기 파일이 없으면 승인 요청을 보내지 않고 알린다(내용을 모르는 채 승인받지 않게). 의견 기록과 주문 줄이기 명령은 만들지 않는다(E961).
- 완료 조건: (1) Deploy.md 13절에 메시지 모양과 실패 처리가 있다. (2) 테스트: 매수만 있는 첫날, 매도가 섞인 날, 못 사는 종목, 이름 없는 종목, 위험 관리가 막은 주문, 텔레그램 길이 한도를 넘는 긴 목록, 미리 보기 파일 없음. (3) `uv run pytest -q tests/unit/roboframework/services`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 보고에 12-24 목표로 만든 메시지 예를 그대로 붙인다. 컨테이너를 띄우거나 텔레그램으로 보내는 것은 리드가 한다.
- 참고: E960, E961, E963, S43, S50, Deploy.md 13절. engine이 `--preview-out`을 함께 만드는 중이므로 위 모양의 가짜 파일로 먼저 만든다.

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
