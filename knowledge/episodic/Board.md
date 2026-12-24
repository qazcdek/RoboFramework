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
- 범위: infra의 쓰는 곳 안에서 Deploy.md 13절을 먼저 고치고 `services/trading.py`(필요하면 새 모듈)를 고친다. 시험 회차를 `--preview-out`으로 부르고 그 파일로 한국어 글을 만든다. 모양은 `roboframework.order-preview` v1 JSON: `format`, `format_version`, `day`, `price_day`, `attempt`(목표 파일의 시도 번호), `equity`, `cash_before`, `cash_after`(기준가로 어림, 수수료·세금 포함), `target_cash`(목표 파일의 현금 비중), `orders`[`symbol`, `side`, `quantity`, `price`, `amount`, `held_before`, `target_weight`, `approved`(위험 관리 통과), `reasons`], `unfilled`[`symbol`, `target_weight`, `price`, `allotted`(배정 금액), `reason`(예: `below_one_share`)], `issues`. 금액·비중·수량은 문자열이고 계좌번호는 넣지 않는다. 메시지는 둘이다. 먼저 전체 주문 목록(종목 이름과 코드, 매수·매도, 수량, 금액)을 보통 글로 보내고, 이어서 요약과 승인·거절 버튼을 보낸다. 요약에는 날짜와 몇 번째 승인일인지, 답할 수 있는 마지막 시각, 매수·매도 종목 수와 금액, 주문 뒤 현금(모델이 정한 현금 비중과 못 사서 남은 돈을 나눠 적음), 못 사는 종목 수·비중과 이름 몇 개, 큰 주문 다섯, 위험 한도 결과, 기준가 날짜와 모델 시도 번호, 지금은 1층 예측과 고정 규칙으로 정한 목표라는 한 줄을 넣는다. 경고는 정해진 규칙으로만 만들고 LLM은 쓰지 않는다. 종목 이름은 데이터 폴더의 마스터 파일에서 읽고 없으면 코드만 적는다. 메시지를 만들다 실패하거나 미리 보기 파일이 없으면 승인 요청을 보내지 않고 알린다(내용을 모르는 채 승인받지 않게). 의견 기록과 주문 줄이기 명령은 만들지 않는다(E961).
- 완료 조건: (1) Deploy.md 13절에 메시지 모양과 실패 처리가 있다. (2) 테스트: 매수만 있는 첫날, 매도가 섞인 날, 못 사는 종목, 이름 없는 종목, 위험 관리가 막은 주문, 텔레그램 길이 한도를 넘는 긴 목록, 미리 보기 파일 없음. (3) `uv run pytest -q tests/unit/roboframework/services`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 보고에 12-24 목표로 만든 메시지 예를 그대로 붙인다. 컨테이너를 띄우거나 텔레그램으로 보내는 것은 리드가 한다.
- 참고: E960, E961, E963, S43, S50, Deploy.md 13절. engine이 `--preview-out`을 함께 만드는 중이므로 위 모양의 가짜 파일로 먼저 만든다.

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
