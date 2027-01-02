# 엔진 API 설계

데스크톱 화면이 엔진의 상태를 읽고 긴급 정지를 걸 때 부르는 로컬 HTTP API의 설계다(M4-T1, E1027). 화면을 만드는 쪽은 [2. 응답 예시](#2-응답-예시)와 [3. 공통 규칙](#3-공통-규칙)만 보고 만들 수 있어야 한다. 전체 문서 목록은 [문서 인덱스](../../index.md)에서 확인한다.

## 1. 원칙

- 값은 사용자 컴퓨터의 파일에서만 읽는다: 계좌 폴더의 [주문 기록](EngineTrading.md#3-주문-기록)(`journal.jsonl`), [그날의 목표 파일](EngineTrading.md#93-목표-파일), [위험 관리 설정과 긴급 정지 파일](EngineRisk.md#5-긴급-정지), 저장 일봉의 최근가. **증권사와 Supabase를 부르지 않는다.**
- 쓰기는 긴급 정지 켜기 하나뿐이다. 정지 해제, 주문, 승인은 없다. 해제는 사람이 `python -m roboframework.risk resume`으로 한다.
- 주문 기록을 잠그지 않고 읽는다. 매매 회차가 쓰는 중에 읽어도 회차를 막지 않는다. 쓰는 중이라 끊긴 마지막 줄은 읽지 않고 넘긴다.
- 자료가 없으면 오류가 아니라 비었다고(`"status": "empty"`) 답한다. 자료가 깨졌으면 `"status": "broken"`과 까닭을 답한다. 값마다 언제 것인지(`as_of`) 준다.
- 127.0.0.1에만 열고 모든 요청에서 토큰을 확인한다. 응답과 로그에 키, 토큰, 계좌번호를 싣지 않는다.
- 금액·수량·비중은 문자열로 준다(`"10000000"`, `"0.3"`). 꼬리 0은 뗀다. 시각은 UTC ISO 8601, 날짜는 `YYYY-MM-DD`(한국 날짜)다.

## 2. 응답 예시

모든 예시는 실제 모양이다. 화면은 여기 없는 키를 무시한다(판이 같으면 키를 빼거나 뜻을 바꾸지 않고, 더하기만 한다).

**종목 이름(`name`)**: 종목이 나오는 곳(2.2의 `positions`, 2.3의 `weights`, 2.4의 `orders`)마다 `symbol` 옆에 한국어 종목 이름 `name`이 있다. 승인 메시지와 같은 자료, 곧 데이터 폴더(`ROBOFRAMEWORK_DATA_DIR`)에 받아 둔 한국투자증권 종목 마스터(코스피·코스닥)에서 그날까지 받은 마지막 것을 [read_names](Deploy.md#1351-승인-요청-메시지)로 읽는다. 증권사를 부르지 않는다. 데이터 폴더가 없거나, 마스터가 없거나 읽지 못하거나, 마스터에 없는 종목이면 `null`이다. 한 번 읽은 이름은 서울 날짜가 바뀔 때까지 다시 읽지 않는다.

### 2.1 GET /v1/health

인증이 필요하다(엔진이 떠 있는지와 토큰이 맞는지를 함께 본다).

```json
{"status": "ok", "api_version": 1, "engine_version": "0.1.0", "time": "2026-12-28T00:10:00+00:00"}
```

### 2.2 GET /v1/account

마지막 계좌 조회(회차의 `snapshot`이나 계좌 받아들이기의 조회)와 최근가로 센 계좌 상태다. 현재가는 저장 일봉의 가장 늦은 종가이고, 없으면 그 조회를 한 회차의 가격이다.

```json
{
  "status": "ok",
  "as_of": "2026-12-28T00:05:12+00:00",
  "problem": null,
  "mode": "paper",
  "equity": "10012000",
  "cash": "6998950",
  "available_cash": "6998950",
  "holdings_value": "3013050",
  "prices_as_of": "2026-12-27",
  "positions": [
    {
      "symbol": "005930",
      "name": "삼성전자",
      "asset_class": "stock",
      "quantity": "10",
      "average_price": "70000",
      "price": "71000",
      "value": "710000",
      "profit": "10000",
      "profit_rate": "0.0142857"
    }
  ]
}
```

- `mode`: `"paper"`(모의투자) 또는 `"live"`(실전). 화면은 이것을 늘 크게 보인다.
- `as_of`: 계좌 조회 시각. `prices_as_of`: 현재가의 날짜(저장 일봉의 날, 회차 가격이면 그 회차의 날).
- `equity` = `cash` + `holdings_value`. `cash`는 원화 예수금, `available_cash`는 주문에 쓸 수 있는 원화다.
- 종목마다 `value` = 수량 × `price`, `profit` = (`price` − `average_price`) × 수량, `profit_rate` = `profit` ÷ (`average_price` × 수량)(평균가가 0이면 `null`). 가격을 모르는 종목은 `price`, `value`, `profit`, `profit_rate`가 `null`이고, 그때 `equity`와 `holdings_value`도 `null`이며 `problem`에 까닭이 있다.
- 비었을 때(계좌를 받아들인 적이 없음):

```json
{"status": "empty", "as_of": null, "problem": null, "mode": null, "equity": null, "cash": null, "available_cash": null, "holdings_value": null, "prices_as_of": null, "positions": []}
```

### 2.3 GET /v1/targets/latest

목표 폴더에서 날짜가 가장 늦은 목표 파일(`<YYYY-MM-DD>.json`, [실험 설계 5.6](Experiments.md#56-그날의-목표-비중))이다.
목표 파일의 판 1과 [모의 계좌 전용 판 2](EngineTrading.md#93-목표-파일)를 읽는다. 판 2의 보유 검토 정보는 파일을 읽을 때 검사한다. 응답은 아래와 같이 목표 비중과 현금을 보여 준다.

```json
{
  "status": "ok",
  "as_of": "2026-12-27T22:31:04+00:00",
  "problem": null,
  "day": "2026-12-28",
  "close_day": "2026-12-24",
  "attempt": 33,
  "weights": [
    {"symbol": "000660", "name": "SK하이닉스", "asset_class": "stock", "weight": "0.05"},
    {"symbol": "005930", "name": "삼성전자", "asset_class": "stock", "weight": "0.07"}
  ],
  "cash": "0.88",
  "portfolios": [
    {"name": "momentum", "weight": "0.07"},
    {"name": "value", "weight": "0.05"}
  ],
  "portfolio_cash": "0.88",
  "allocation_trial": 3
}
```

- `as_of`: 파일의 `created_at`. `day`: 주문할 날, `close_day`: 결정하는 날.
- `weights`는 종목 코드 순서, `cash`는 현금 비중이다.
- `portfolios`, `portfolio_cash`, `allocation_trial`은 3층 운용 정책으로 만든 목표([실험 설계 5.6.1](Experiments.md#561-3층-운용-정책으로-정하기)의 `allocation`)에만 있다. 없으면 `[]`, `null`, `null`이다.
- 비었을 때(목표 폴더가 없거나 파일이 없음): `"status": "empty"`, `day`·`close_day`·`attempt`·`cash`·`portfolio_cash`·`allocation_trial`은 `null`, `weights`·`portfolios`는 `[]`.

### 2.4 GET /v1/orders?from=2026-12-01&to=2026-12-28

그 기간(한국 날짜, 양끝 포함)의 주문과 위험 관리가 막은 주문이다. `from`과 `to`는 생략할 수 있고, 기본은 `to`가 오늘, `from`이 `to`의 30일 전이다. 최근 것이 먼저다.

```json
{
  "status": "ok",
  "as_of": "2026-12-28T06:40:00+00:00",
  "problem": null,
  "from": "2026-12-01",
  "to": "2026-12-28",
  "orders": [
    {
      "client_order_id": "20261228-daily-002",
      "run_id": "2026-12-28-daily",
      "day": "2026-12-28",
      "symbol": "005930",
      "name": "삼성전자",
      "side": "buy",
      "quantity": "10",
      "order_type": "market",
      "limit_price": null,
      "order_value": "710000",
      "result": "placed",
      "broker_status": "pending",
      "submitted_at": "2026-12-28T00:01:05+00:00",
      "reasons": [],
      "filled_quantity": "10",
      "average_price": "70950",
      "filled_as_of": "2026-12-28T06:40:00+00:00"
    },
    {
      "client_order_id": "20261228-daily-003",
      "run_id": "2026-12-28-daily",
      "day": "2026-12-28",
      "symbol": "000660",
      "name": "SK하이닉스",
      "side": "buy",
      "quantity": "30",
      "order_type": "market",
      "limit_price": null,
      "order_value": "5400000",
      "result": "rejected",
      "broker_status": null,
      "submitted_at": null,
      "reasons": ["order_value"],
      "filled_quantity": "0",
      "average_price": null,
      "filled_as_of": null
    }
  ]
}
```

- `result`: `"placed"`(증권사가 받음), `"place_failed"`(증권사가 거절하거나 실패), `"unknown"`(낸 직후 결과가 기록되지 않음. 증권사 앱에서 확인), `"rejected"`(위험 관리가 막아 내지 않음).
- `broker_status`: 증권사가 받았을 때의 상태(`pending`, `partially_filled`, `filled`, `cancelled`, `rejected`). 낼 때의 값이고 그 뒤의 진행은 체결 값으로 본다.
- 체결 값은 [체결 내역](EngineTrading.md#99-체결-내역)의 `fill` 줄에서 온다(정정 주문 포함 합). 증권사 주문 번호는 날마다 새로 매겨질 수 있으므로 주문 구성 요소와 같이 (날짜, 증권사 주문 번호)마다 마지막 줄을 골라 더한다. `filled_as_of`는 그 마지막 줄을 쓴 시각이다. 아직 체결 내역을 읽지 않았으면 `"0"`, `null`, `null`이다.
- `reasons`: 위험 관리의 거부 까닭([RejectReason](EngineRisk.md#42-판정-결과) 값).
- `as_of`: 주문 기록의 마지막 줄 시각. 비었을 때: `"status": "empty"`, `"orders": []`.

### 2.5 GET /v1/history?from=2026-12-01&to=2026-12-28

날마다의 평가액이다. 그날 마지막으로 끝난 회차의 회차 뒤 계좌 조회와 그 회차의 가격으로 센다([주문 구성 요소 설계 9.7.2](EngineTrading.md#972-표와-열의-대응)과 같은 셈). `from`·`to`는 2.4와 같고 기본은 90일이다. 날짜 순서다.

```json
{
  "status": "ok",
  "as_of": "2026-12-28T00:05:12+00:00",
  "problem": null,
  "from": "2026-09-29",
  "to": "2026-12-28",
  "baseline_equity": "10000000",
  "days": [
    {"day": "2026-12-24", "equity": "10000000", "cash": "9000000", "holdings_value": "1000000", "taken_at": "2026-12-24T00:02:00+00:00"},
    {"day": "2026-12-28", "equity": "10012000", "cash": "6998950", "holdings_value": "3013050", "taken_at": "2026-12-28T00:05:12+00:00"}
  ],
  "transfers": [
    {"day": "2026-12-26", "amount": "1000000", "note": "deposit"}
  ]
}
```

- `baseline_equity`: 누적 손실의 기준 평가액([5.1](EngineTrading.md#51-기준-평가액과-하루-시작-평가액)). `transfers`: 그 기간의 입출금(입금 양수). 손익을 볼 때 입출금을 빼야 한다.
- 회차 뒤 조회는 주문 직후라 시장가 주문이 아직 체결되지 않았을 수 있다. 장 마감의 평가가 아니다.
- 그날 평가를 셀 수 없으면(회차 뒤 조회가 없음, 보유 종목 가격 없음) 그날은 `days`에 없다.
- 비었을 때: `"status": "empty"`, `"baseline_equity": null`, `"days": []`, `"transfers": []`.

### 2.6 GET /v1/safety

긴급 정지와 오늘 한도 사용이다.

```json
{
  "status": "ok",
  "as_of": "2026-12-28T00:10:00+00:00",
  "problem": null,
  "halted": true,
  "halt": {"halted_at": "2026-12-28T00:09:30+00:00", "reason": "desktop: 화면에서 정지"},
  "settings_ok": true,
  "today": "2026-12-28",
  "limits": {
    "max_daily_loss": "0.03",
    "max_total_loss": "0.15",
    "max_order_value": "10000000",
    "max_daily_order_value": "100000000",
    "max_position_weight": "0.2",
    "max_daily_order_count": 100,
    "max_price_deviation": "0.05"
  },
  "used": {
    "ordered_value_today": "6110000",
    "order_count_today": 3,
    "day_start_equity": "10000000",
    "baseline_equity": "10000000"
  }
}
```

- `as_of`: 응답을 만든 시각(정지 파일은 그 순간에 읽는다).
- `halted`: 참이면 엔진이 새 주문을 내지 않는다. 거짓이면 정지가 걸려 있지 않다. `null`이면 모른다(아래 `settings_ok`와 다음 줄). `halt`: 정지 파일의 `halted_at`과 `reason`. 손으로 만든 파일처럼 내용이 JSON이 아니면 `{"halted_at": null, "reason": null, "note": "<파일 내용 앞 200자>"}`이고, 꺼져 있으면 `null`이다.
- **정지 파일을 볼 수 없으면**(폴더를 볼 권한이 없음 등) `halted`와 `halt`가 `null`이다([halt_state](EngineRisk.md#51-파일)). 이때 매매 회차는 안전한 쪽으로 주문을 막지만, 그것은 사람이 건 정지가 아니다. 참으로 답하면 정지 요청이 실패했는데도(2.7의 `stop_not_applied`) 화면이 "정지 중"이라 하고 정지 단추를 치운다. 설정과 기록은 읽히므로 `settings_ok`, `limits`, `used`, `status`, `problem`은 정지 파일이 보일 때와 같다.
- `settings_ok`: 위험 관리 설정이 읽히는지. 거짓이면 `"status": "broken"`이고 `halt`·`limits`·`used`는 `null`, `problem`에 까닭이 있다. `halted`는 경우에 따라 다르다.
  - 설정 파일이 있지만 망가짐: 매매 회차도 같은 파일을 읽어 모든 주문을 거부하므로 `halted`가 참이다(2.7의 `stop_failed_settings_broken`과 같은 사정).
  - API에 `ROBOFRAMEWORK_RISK_SETTINGS`가 없음: API는 매매 쪽의 설정을 모르므로 `halted`가 `null`(정지 여부 모름)이다. 화면은 `null`을 "정지 여부 모름"으로 보인다. 이때 2.7은 `stop_not_applied`다.
- `used`: 오늘(한국 날짜) 낸 주문 금액과 수(결과를 모르는 주문 포함), 오늘의 하루 시작 평가액(앞 거래일의 평가액에 그 뒤의 입출금을 더한 값, [주문 5.1](EngineTrading.md#51-기준-평가액과-하루-시작-평가액). 오늘 평가액을 남긴 회차가 없으면 `null`), 기준 평가액.

### 2.7 POST /v1/safety/stop

긴급 정지를 켠다. 본문은 JSON `{"reason": "<200자 이하>"}`이고 생략할 수 있다. 정지 파일의 `reason`은 `desktop: <reason>`(없으면 `desktop`)이다. [risk의 halt](EngineRisk.md#51-파일)를 그대로 부른다.

```json
{"status": "ok", "stopped": true, "already_halted": false, "halt": {"halted_at": "2026-12-28T00:09:30+00:00", "reason": "desktop: 화면에서 정지"}}
```

- 이미 켜져 있으면 파일을 건드리지 않고 `"already_halted": true`, `"stopped": true`다. 그래서 두 번 눌러도 된다.
- 정지를 켜지 못하면 HTTP 500이고, 주문이 나갈 수 있는지에 따라 `code`가 둘이다. 화면은 둘을 다르게 알린다.

| `code` | 때 | 주문 |
| --- | --- | --- |
| `stop_failed_settings_broken` | 위험 관리 설정 파일이 있지만 읽지 못해(형식이 틀림 등) 정지 파일 경로를 알 수 없음 | 매매 회차도 같은 설정 파일을 읽으므로([4절](#4-켜기)) 설정이 망가진 동안 모든 주문을 거부한다([위험 관리 설계 3절](EngineRisk.md)). 정지 파일은 쓰지 않았으니 설정을 고치는 순간 주문이 다시 나갈 수 있다. 화면은 "지금은 주문이 막혀 있지만 정지는 걸리지 않았다"고 알린다. |
| `stop_not_applied` | 정지 파일을 쓰지 못함(권한, 디스크, 읽기 전용 등), 또는 API에 `ROBOFRAMEWORK_RISK_SETTINGS`가 없어 정지 파일을 모름 | **정지가 걸리지 않았다. 주문이 계속 나갈 수 있다.** 화면은 이것을 가장 크게 알리고, 사람에게 매매 서비스 쪽에서 `python -m roboframework.risk halt`나 `touch <정지 파일>`, 또는 증권사 앱으로 멈추라고 안내한다. |

- 글(`message`)도 위 뜻을 그대로 담는다. 예전 `stop_failed`는 쓰지 않는다.

### 2.8 GET /v1/auth/session

회원 계정의 로그인 상태다(M4-T2). 매매 서비스와 같은 세션 파일([주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더)의 `supabase_session_file`)을 읽고 Supabase를 부르지 않는다.

```json
{"status": "signed_in", "problem": null, "email": "a***@example.com", "email_confirmed": true, "owner_bound": true, "owner_matches": true, "uploads": "on"}
```

로그인하지 않았을 때(늘 HTTP 200, 키는 언제나 모두 있다):

```json
{"status": "signed_out", "problem": null, "email": null, "email_confirmed": null, "owner_bound": true, "owner_matches": null, "uploads": "off"}
```

- `status`: `signed_in`, `signed_out`(세션 파일이 없음), `not_configured`(`SUPABASE_URL`이나 공개 키가 없음. `problem`에 빠진 이름), `broken`(세션 파일을 읽지 못함).
- `email`: 첫 글자와 `@` 뒤만 보이게 가린 이메일(`a***@example.com`). 로그인하지 않았으면 `null`. 사용자 ID와 토큰은 싣지 않는다.
- `owner_bound`: 이 계좌 폴더의 회원이 정해졌는지([주문 구성 요소 설계 9.7.7](EngineTrading.md#977-계좌-폴더의-회원)). `owner_matches`: 로그인한 회원이 그 회원인지(정해지지 않았거나 로그인하지 않았으면 `null`).
- 회원 파일을 읽지 못하면 `status`는 세션대로 두고 `problem`에 까닭을 담으며 `uploads`는 `off`다(매매 서비스의 `sync`도 그 파일 때문에 멈춘다).
- `uploads`: 매매 서비스의 투자 이력 올리기가 될지. `on`(로그인했고 회원이 맞거나 아직 정해지지 않음), `off`(로그인하지 않음, 설정 없음, 세션 파일 깨짐, 회원이 다름). 매매(주문)는 이것과 상관없이 돈다.

### 2.9 POST /v1/auth/sign-in

본문 `{"email": "<이메일>", "password": "<비밀번호>"}`. 로그인하고 세션 파일을 바꾼다.

```json
{"status": "ok", "email": "a***@example.com", "email_confirmed": true, "owner_bound": true, "owner_newly_bound": false}
```

- 확인과 임시 파일 방식은 명령줄 `sign-in`과 함께 쓰는 한 곳(`sign_in_member`, [주문 구성 요소 설계 9.7.7](EngineTrading.md#977-계좌-폴더의-회원))이다. 이메일 모양(`a@@b.c`, `@b.c`, `a@.c`, `a@b.`, `a@b@c.d` 같은 것)이 틀리면 Supabase를 부르지 않고 400 `bad_request`다.
- `owner_newly_bound`: 이번 로그인으로 계좌 폴더의 회원이 새로 정해졌으면 참이다. 주문 기록이나 올린 이력이 이미 있어도 회원 파일이 없고 세션이 없거나 깨졌으면(읽지 못함) 처음 로그인한 회원이 회원이 된다(엔진은 앞서 누가 올렸는지 모른다). 화면은 참일 때 "이 계좌 폴더의 이력은 이제 이 회원에게 올라갑니다"를 알린다.
- 로그인 도중 죽어 남은 임시 세션 파일(토큰이 들어 있다)은 로그인할 때마다와 엔진 API를 켤 때 지운다.

- 새 세션은 먼저 같은 폴더의 임시 파일에 받고, 계좌 폴더의 회원을 확인한 뒤에만 세션 파일로 바꿔 넣는다. 그래서 거부되거나 실패해도 지금 세션(매매 서비스가 쓰는 것)은 그대로다.
- 회원 확인: 계좌 폴더의 회원 파일이 있으면 그 회원, 없으면 지금 세션 파일의 회원을 기준으로 본다. 기준이 있고 새 로그인이 다른 회원이면 받은 세션을 서버에서 로그아웃하고 지운 뒤 HTTP 409 `other_user`다. 기준이 없으면 이 회원이 계좌 폴더의 회원이 된다.
- 같은 회원으로 다시 로그인하면 세션만 새것이 된다.

### 2.10 POST /v1/auth/sign-up

본문은 2.9와 같다. 회원가입한다.

```json
{"status": "ok", "signed_in": true, "needs_confirmation": false, "email": "a***@example.com", "owner_bound": true}
```

- 이메일 확인을 끈 프로젝트(지금 설정, S53)는 가입과 함께 로그인되어 2.9처럼 세션을 바꿔 넣고 계좌 폴더의 회원이 된다. 이메일 확인을 켠 프로젝트는 `signed_in: false`, `needs_confirmation: true`이고 세션은 그대로다. 메일의 링크를 누른 뒤 2.9로 로그인한다.
- 먼저 회원 파일이 없고 지금 세션에 회원이 있으면 그 회원을 계좌 폴더의 회원으로 정한다(2.11과 같은 확인). 회원이 있으면 새 회원은 반드시 다른 회원이므로 Supabase를 부르지 않고 HTTP 409 `other_user`다. 회원 파일을 쓰지 못하면 500 `session_storage`다.
- 이메일 확인을 켠 프로젝트는 이미 있는 이메일에도 성공처럼 답한다([외부 연결 설계 9.2](Connectors.md#92-메서드)). 그때는 `user_exists`가 오지 않는다.

### 2.11 POST /v1/auth/sign-out

본문이 없다. 서버에 로그아웃을 알리고 세션 파일을 지운다(서버에 닿지 않아도 파일은 지운다). 로그인하지 않았으면 아무것도 하지 않는다.

```json
{"status": "ok", "signed_in": false}
```

- **지우기 전에 회원을 정한다**: 회원 파일이 없고 세션 파일에 회원이 있으면 그 회원을 계좌 폴더의 회원으로 정한 뒤 지운다. 그러지 않으면 로그아웃한 뒤 다른 회원으로 로그인했을 때 그 회원이 회원으로 굳어 `sync`가 앞 회원의 이력을 통째로 올린다. 회원 파일을 쓰지 못하면 로그아웃하지 않고(세션 파일을 그대로 두고) 500 `session_storage`다. 세션 파일을 읽지 못하면(깨졌거나 권한이 없음) 정할 회원을 모르므로 로그아웃하지 않고 500 `session_storage`로 거부하며 파일을 그대로 둔다. 사람이 파일을 손으로 지우거나 다시 로그인(2.9, 새 세션으로 바꿔 넣음)한다.
- `SUPABASE_URL`이나 공개 키가 없으면 세션 파일을 읽을 수 없어 회원을 정하지 못한다. 그래서 회원 파일이 있거나 세션 파일이 없을 때만 지우고 성공으로 답하고(서버에 알리지는 못한다), 회원 파일이 없는데 세션 파일이 있으면 로그아웃하지 않고 503 `not_configured`다.
- 계좌 폴더의 회원 파일은 지우지 않는다. 그래서 로그아웃 뒤에도 다른 회원으로는 로그인할 수 없다.
- **매매에 주는 영향**: 매매 서비스는 같은 세션 파일로 투자 이력을 올리므로([주문 구성 요소 설계 9.7.6](EngineTrading.md#976-로그인과-실패)) 로그아웃하면 다음 올리기부터 `sign-in`을 하라는 까닭으로 멈춘다(매매 서비스가 하루 한 번 알린다). 주문, 결과 알림, 계좌 화면(2.2~2.7)은 그대로 돈다. 다시 로그인하면 다음 올리기가 밀린 이력을 모두 올린다.

### 2.12 로그인 오류

2.9~2.11의 실패는 3.2의 모양이다. 글은 아래 표의 고정된 글이고 서버의 글, 이메일, 비밀번호, 토큰을 담지 않는다.

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | 본문이 JSON 객체가 아님, `email`·`password`가 글이 아니거나 비었음, 이메일 모양이 틀림, 1,000자를 넘음 |
| 400 | `invalid_credentials` | 이메일이나 비밀번호가 틀림 |
| 400 | `weak_password` | 비밀번호가 서버의 기준보다 약함 |
| 400 | `invalid_input` | 서버가 이메일을 받지 않음 |
| 403 | `email_not_confirmed` | 확인 메일의 링크를 누르지 않음 |
| 403 | `signup_disabled` | 프로젝트가 가입을 막음 |
| 409 | `user_exists` | 이미 있는 이메일 |
| 409 | `other_user` | 계좌 폴더의 회원과 다른 회원 |
| 429 | `rate_limited` | 서버의 횟수 제한 |
| 500 | `session_storage` | 세션 파일이나 회원 파일을 읽거나 쓰지 못함 |
| 502 | `supabase_error` | 서버가 뜻을 알 수 없게 답함 |
| 503 | `supabase_unreachable` | Supabase에 닿지 않음(연결 실패, 시간 초과, 500대 응답) |
| 503 | `not_configured` | `SUPABASE_URL`이나 공개 키(`SUPABASE_PUBLISHABLE_KEY`)가 없음 |

### 2.13 GET /v1/keys

증권사·데이터·LLM·알림·회원 계정 키의 목록이다(M4-T3). **값은 어떤 응답에도 싣지 않는다**(일부도, 가린 모양도, 길이도 싣지 않는다). 지금의 암호화 보관소([키 보관 설계](EngineSecrets.md), `ROBOFRAMEWORK_SECRETS_FILE`과 열쇠 파일)를 읽기만 하고, 값을 풀지 않는다.

```json
{
  "status": "ok",
  "problem": null,
  "store_exists": true,
  "live_keys": "market_data_only",
  "keys": [
    {
      "name": "KIS_APP_KEY",
      "group": "broker",
      "purpose": "한국투자증권 실전 앱 키. 시세·호가를 받는 데만 쓴다. 주문에 쓰지 않는다.",
      "mode": "live",
      "use": "market_data_only",
      "stored": true,
      "updated_at": "2026-12-25T03:00:00+00:00",
      "services": ["collection", "realtime"]
    },
    {
      "name": "KIS_PAPER_ACCOUNT_NO",
      "group": "broker",
      "purpose": "한국투자증권 모의투자 계좌번호",
      "mode": "paper",
      "use": "paper_orders",
      "stored": true,
      "updated_at": null,
      "services": ["trading"]
    }
  ]
}
```

[KeyRoutes.listing](../../../src/roboframework/api/keys.py#KeyRoutes.listing)이 답한다. [KeyRoutes.attach](../../../src/roboframework/api/keys.py#KeyRoutes.attach)가 2.13~2.15의 경로를 단다. 정한 이름과 쓰임은 [KEYS](../../../src/roboframework/api/keys.py#KEYS)의 [KeySpec](../../../src/roboframework/api/keys.py#KeySpec)이다. 정한 이름은 아래뿐이다. 다른 이름은 받지 않는다(2.16의 `unknown_key`). 이름의 순서는 이 표의 순서다.

| 이름 | `group` | `mode` | `use` | `services` |
| --- | --- | --- | --- | --- |
| `KIS_APP_KEY`, `KIS_APP_SECRET` | `broker` | `live` | `market_data_only` | `collection`, `realtime` |
| `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET` | `broker` | `paper` | `paper_orders` | `trading`, `realtime` |
| `KIS_PAPER_ACCOUNT_NO` | `broker` | `paper` | `paper_orders` | `trading` |
| `DATA_GO_KR_API_KEY`, `DART_API_KEY` | `data` | `null` | `data` | `collection` |
| `GEMINI_API_KEY` | `llm` | `null` | `llm` | 없음(유료 키. M5의 에이전트가 LLM을 부를 때 쓰며, 아직 이 키를 쓰는 서비스는 없다) |
| `GEMINI_FREE_API_KEY` | `llm` | `null` | `llm` | 없음(무료 등급 키. 연결 시험처럼 허락한 `caller`만 쓴다. 보낸 내용이 구글의 제품 개선에 쓰일 수 있다. [외부 연결 설계 4절](Connectors.md#4-llm-연결)) |
| `TELEGRAM_BOT_TOKEN` | `notify` | `null` | `notify` | `telegram` |
| `SUPABASE_PUBLISHABLE_KEY` | `account` | `null` | `account` | `trading`(투자 이력 올리기), 엔진 API의 로그인(2.8~2.11) |
| `SUPABASE_EMAIL`, `SUPABASE_PASSWORD` | `account` | `null` | `account` | `trading`(회원 계정 묶음. 세션이 풀리면 저절로 다시 로그인하는 데 쓴다, [주문 구성 요소 설계 9.7.8](EngineTrading.md#978-저절로-다시-로그인하기)) |

- **모의 키와 실전 키**: `mode`가 `live`인 키는 실전 계좌의 키이고 `use`가 늘 `market_data_only`다. 응답의 `live_keys`도 늘 `"market_data_only"`다. 실전 주문을 켜는 길은 엔진 API에도 엔진에도 없다(S79). 화면은 두 묶음을 나눠 보이고 실전 키 옆에 "시세에만 씀"을 적는다.
- `stored`: 보관소에 그 이름이 있는지. 환경 변수(`.env`)로 넘기는 값은 보지 않는다(API가 매매 컨테이너의 환경 변수를 모르기 때문이다).
- `updated_at`: 엔진 API로 넣거나 바꾼 때. 보관소에 쓴 뒤 기록 파일을 쓰지 못하면 넣기·바꾸기·지우기는 그대로 성공으로 답하고 `updated_at`은 `null`(모름)이다(지우기에서 남은 기록은 논스가 맞지 않아 쓰이지 않는다). 보관소 옆의 기록 파일 `<저장 파일>.changes.json`(권한 600, 이름마다 시각과 그때의 논스, 값 없음)에서 읽는다. 명령줄(`python -m roboframework.secrets set`, `import-env`)로 바꾼 뒤에는 보관소의 논스가 기록과 달라지므로 `null`(모름)이다. 보관소 파일의 형식은 바꾸지 않는다. 나눈 키 파일도 같은 형식을 쓰고 돌고 있는 컨테이너가 그것을 읽기 때문이다.
- `services`: 그 키를 쓰는 서비스([컨테이너 배치 설계 4.1.2](Deploy.md#412-서비스마다-나눈-키-저장소)). 각 서비스는 자기 몫만 든 나눈 키 파일을 읽는다.
- 보관소 파일이 깨졌으면 `"status": "broken"`, `problem`에 까닭(파일 이름과 까닭만), `keys`의 `stored`·`updated_at`은 `null`이다. 보관소가 없으면 `store_exists: false`이고 모두 `stored: false`다.

### 2.14 PUT /v1/keys/{name}

본문 `{"value": "<값>"}`. 넣거나 바꾼다. [KeyRoutes.put](../../../src/roboframework/api/keys.py#KeyRoutes.put)이 한다. `SecretStore.set`을 그대로 부른다(보관소와 열쇠가 모두 없으면 열쇠를 만든다, 권한 600).

```json
{
  "status": "ok",
  "name": "KIS_PAPER_APP_KEY",
  "created": false,
  "stored": true,
  "updated_at": "2026-12-28T00:10:00+00:00",
  "reaches": [
    {"service": "trading", "key_file": "secrets-trading.json", "when": "after_split_and_restart",
     "command": "uv run python -m roboframework.services split-secrets --to /home/me/.local/share/roboframework/secrets-trading.json KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT_NO SUPABASE_PUBLISHABLE_KEY SUPABASE_EMAIL SUPABASE_PASSWORD"},
    {"service": "realtime", "key_file": "secrets-realtime.json", "when": "after_split_and_restart",
     "command": "uv run python -m roboframework.services split-secrets --to /home/me/.local/share/roboframework/secrets-realtime.json KIS_APP_KEY KIS_APP_SECRET KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET"}
  ]
}
```

- 본문: UTF-8 JSON 객체여야 한다. JSON이 아니거나, 너무 깊거나(파이썬이 다 읽지 못함), 아주 긴 숫자(파이썬의 정수 자릿수 한도를 넘음)가 들었거나, 짝 없는 서로게이트(`\ud800` 따위, UTF-8로 쓸 수 없음)가 든 본문은 모두 400 `bad_value`다(500이 아니다).
- 값: 비지 않은 글, 4,096자 이하, 앞뒤 공백과 줄바꿈이 없음, 제어 문자(유니코드 분류 `Cc`, 탭·NUL·DEL 포함)가 없음, 짝 없는 서로게이트가 없음. `KIS_PAPER_ACCOUNT_NO`는 증권사 연결이 받는 모양과 같이 숫자 8자리 뒤에 `-`와 숫자 2자리가 붙거나 붙지 않아야 한다(`50123456-01`, `5012345601`, `50123456`. 뒤 두 자리가 없으면 `01`). 틀리면 400 `bad_value`이고 글에 값을 넣지 않는다.
- `SUPABASE_EMAIL`은 이메일 모양이어야 한다(2.9와 같은 검사). 틀리면 400 `bad_value`다.
- **비밀번호를 바꾸면**: 저장된 비밀번호가 틀려 저절로 로그인이 멈춘 상태(`wrong_password`, 9.7.8)는 `SUPABASE_PASSWORD`를 넣거나 바꾸면 풀린다. 보관소 항목의 논스가 새로 뽑혀 멈출 때 남긴 표지와 달라지기 때문이다. 매매 서비스는 나눈 파일을 다시 만들고 다시 띄운 뒤의 다음 확인에서 한 번 다시 로그인한다.
- **언제 닿는가**: 엔진 API는 기존 보관소(`ROBOFRAMEWORK_SECRETS_FILE`)만 바꾼다. 서비스는 나눈 키 파일을 읽으므로 바꾼 키는 **그 서비스의 나눈 파일을 다시 만들고(`split-secrets`) 컨테이너를 다시 띄운 뒤**에 닿는다(`when: "after_split_and_restart"`). 나눈 파일은 컨테이너에 파일 하나로 붙어 있어 파일을 바꿔 넣어도 다시 띄우기 전에는 옛 파일을 본다. `reaches`의 `command`는 [컨테이너 배치 설계 4.1.2](Deploy.md#412-서비스마다-나눈-키-저장소)의 명령에 `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`를 더한 것이다(매매용 파일). 명령은 엔진 API가 쓰는 보관소에서 나눈다. 그 명령이 다른 보관소(기본 위치)를 읽으면 `split-secrets`가 그 보관소에 없는 이름을 나눈 파일에서 지워 서비스의 키를 잃기 때문이다. 그래서 (1) 엔진 API의 보관소나 열쇠 파일이 기본 위치(`ROBOFRAMEWORK_SECRETS_FILE`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`가 없을 때의 XDG 경로)가 아니면 명령 앞에 `ROBOFRAMEWORK_SECRETS_FILE=<경로> ROBOFRAMEWORK_SECRETS_KEY_FILE=<경로>`를 붙이고, (2) `--to`는 늘 절대 경로다. 서비스의 나눈 파일 위치는 엔진 API의 환경에 `ROBOFRAMEWORK_<서비스>_SECRETS_FILE`(예: `ROBOFRAMEWORK_TRADING_SECRETS_FILE`, 절대 경로)이 있으면 그것, 없으면 기본 보관소 폴더의 `secrets-<서비스>.json`이다. 경로는 모두 셸에 안전하게 따옴표를 친다(`shlex.quote`). 명령은 저장소 루트에서 돌린다. 엔진 API는 나눈 파일을 만들거나 컨테이너를 다시 띄우지 않는다(정한 길: 화면이 명령을 보여 주고 사람이 돌린다. 매매가 도는 중에 키가 바뀌는 일을 사람이 고르게 하기 위해서다). 쓰는 서비스가 없는 키(`GEMINI_API_KEY`)는 `reaches`가 비고, 엔진을 컨테이너 없이 돌릴 때는 바로 닿는다(`get_secret`은 부를 때마다 보관소를 읽는다). `SUPABASE_PUBLISHABLE_KEY`는 엔진 API의 로그인에 바로 닿는다.
- **매매 중의 거부**(2.16의 `trading_running`, `account_in_use`):
  - 아래 거부는 이미 든 모의 키를 다른 값으로 바꾸거나 지울 때만 본다. 처음 넣는 것과 같은 값으로 다시 넣는 것은 바꾸는 것이 아니므로 받는다(든 값을 풀어 견준다. 계좌번호는 `50123456`과 `50123456-01`을 같다고 본다).
  - 매매 회차가 끝나지 않았으면(주문 기록에 끝나지 않은 회차가 있음, 잠그지 않고 읽음) 모의 키 셋(`KIS_PAPER_*`)을 바꾸거나 지우는 요청은 409다. 나눈 파일을 바로 다시 만들지는 않더라도 회차가 끝난 뒤 바꾸게 한다. 코드는 둘이다.
    - 주문 기록의 잠금(`lock`)을 누가 잡고 있으면 회차가 도는 중이므로 `trading_running`이다. 끝나기를 기다리면 된다.
    - 아무도 잡고 있지 않으면 회차 도중 프로세스가 죽어 `run_finished`가 남지 않은 것이므로 `trading_interrupted`다. 기다려도 풀리지 않는다. 글에 회차 ID와 푸는 방법을 담는다: 증권사에서 계좌(미체결 주문 포함)를 확인한 뒤 `python -m roboframework.trading adopt`로 계좌를 다시 받아들이면 끝나지 않은 회차를 더는 문제 삼지 않는다([주문 구성 요소 설계 4.3](EngineTrading.md#43-계좌-받아들이기)). 옛 키가 만료되어 `adopt`가 증권사에 닿지 못하면, 먼저 명령줄에서 `python -m roboframework.secrets set KIS_PAPER_APP_KEY`(·`KIS_PAPER_APP_SECRET`)로 키를 바꾼 뒤(명령줄은 이 거부를 거치지 않는다) `adopt`를 한다. 글에 이 길도 담는다. 잠금 파일은 열기만 하고(없으면 아무도 잡지 않은 것) 만들지 않으며, 비차단 공유 잠금을 잠깐 잡아 본다. 끝나지 않은 회차가 있을 때만 보므로, 그 순간 새로 시작하는 회차는 어차피 `INTERRUPTED`로 멈춰 주문이 달라지지 않는다.
  - 계좌를 받아들인 계좌 폴더(주문 기록에 `adopted`가 있음)에서 `KIS_PAPER_ACCOUNT_NO`를 바꾸거나 지우는 요청은 409 `account_in_use`다. 다른 계좌번호로 바꾸면 다음 회차가 이 계좌 폴더의 기록과 다른 계좌를 맞춰 보게 되어 받아들인 상태가 깨진다. 다른 계좌를 쓰려면 새 계좌 폴더에서 받아들인다.
  - 같은 계좌 폴더에서 모의 앱 키·시크릿을 지우는 요청도 409 `account_in_use`다. 지우고 다시 띄우면 다음 회차가 증권사에 닿지 못해 멈춘다. 바꾸는 것(새 키로 갈아 끼움)은 받는다.

### 2.15 DELETE /v1/keys/{name}

본문이 없다. 지운다(열쇠를 읽지 않는다). [KeyRoutes.delete](../../../src/roboframework/api/keys.py#KeyRoutes.delete)가 한다. 2.14의 거부 규칙을 따른다.

```json
{"status": "ok", "name": "GEMINI_API_KEY", "existed": true, "stored": false, "reaches": []}
```

- 없던 이름을 지우면 `existed: false`이고 성공이다. `reaches`는 2.14와 같다(나눈 파일을 다시 만들어야 거기서도 지워진다. `split-secrets`는 기존 보관소에 없는 이름을 나눈 파일에서 지운다).

### 2.16 키 오류

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_value` | 본문이 `{"value": <글>}`이 아님(너무 깊은 JSON, 아주 긴 숫자, 짝 없는 서로게이트 포함), 값의 모양이 틀림, 제어 문자가 듦(2.14) |
| 404 | `unknown_key` | 2.13의 표에 없는 이름. 실전 주문용 키(`KIS_LIVE_ORDER_*`)도 여기에 든다. 명령으로만 넣고 바꾼다([EngineLive.md 4.5](EngineLive.md#45-키)) |
| 409 | `trading_running` | 매매 회차가 도는 중(기록 잠금이 잡혀 있음)인데 모의 키를 바꾸거나 지움 |
| 409 | `trading_interrupted` | 끝나지 않은 회차가 있지만 아무도 돌리지 않음(프로세스가 죽음). 글에 회차 ID와 `adopt`로 푸는 방법(2.14) |
| 409 | `account_in_use` | 받아들인 계좌 폴더의 계좌번호를 바꾸거나 지움, 모의 앱 키·시크릿을 지움 |
| 500 | `store_broken` | 보관소 파일을 읽지 못함(JSON이 아님, 모양이 틀림) |
| 500 | `key_file_problem` | 열쇠 파일이 없거나 권한이 넓거나 보관소와 맞지 않음 |
| 500 | `journal_broken` | 매매 중인지 보려고 읽은 주문 기록이 깨짐(바꾸지 않음) |

글에는 이름과 파일 이름, 까닭만 넣는다. 값, 열쇠, 계좌번호는 넣지 않는다.

### 2.17 모델 관리(읽기만)

> [!NOTE]
> S88(E3290, E3291)에 따라 2층(`portfolio`)을 1층(`prediction`)·3층(`allocation`)과 같은 1급 관리 단위로 올리는 공통 설계(번호·목록·상세·합격 상태·현재 사용 중·교체, 1단계 API·화면, 2단계 독립 분리와 3층 재사용·재학습 조건)는 [Portfolio.md 14절](Portfolio.md#14-세-층-공통-관리-단위와-독립-교체s88)에 있다. 아래 표는 1단계 읽기 전용 `portfolio` 확장까지 포함한다.

모델 관리 화면(M4-T4)이 부르는 경로다. 표의 셋은 아래의 자료이고, 넷째 `GET /v1/models/candidates`는 [2.17.1](#2171-실전-후보의-한눈-보기)이다. 넷이 같은 자식 프로세스와 같은 규칙을 쓴다. 표의 셋은 실험 쪽의 [roboframework.experiments.catalog](Experiments.md#57-모델-관리-화면이-읽을-자료)(`list_attempts`, `show_attempt`, `current_models`)가 낸 JSON을 **그대로** 돌려준다(감싸지 않는다). 모양과 숫자를 싣는 법은 그 절이 정한다. 모델이나 매매 설정을 바꾸는 길은 없다(S42, S79).

| 경로 | 부르는 것 | 응답 |
| --- | --- | --- |
| `GET /v1/models/attempts?kind=prediction\|portfolio\|allocation` | `list_attempts(sources, kind=kind)`. `kind`의 기본은 `prediction` | `{"kind", "attempt_count", "broken_count", "attempts": [...]}` (`portfolio`는 `unreadable` 목록도 포함) |
| `GET /v1/models/attempts/{kind}/{number}` | `show_attempt(sources, number, kind=kind)` (`portfolio`는 64자 소문자 16진수 `id`를 받는다) | 목록 항목에 `experiment`, `parent`, `seconds`, `whole`, `folds`, `references`, `multiple_testing`, `holdout`을 더한 것. `portfolio`는 전략 설정·규칙 판·확인/잠근 시험의 통과 여부와 실패 조건 이름만(수치 크기 비노출)·연결된 1층·3층(`links`). 깨진 시도는 HTTP 200에 `status: "broken"` |
| `GET /v1/models/current` | `current_models(sources)` | `{"targets_day", "close_day", "created_at", "prediction", "portfolio", "allocation", "configured_allocation", "allocation_mismatch", "reason"}` |

- **읽는 곳**(`CatalogSources`): 예측 시도 기록 `ROBOFRAMEWORK_JOURNAL_DIR`(꼭 필요), 운용 시도 기록 `ROBOFRAMEWORK_ALLOCATION_DIR`(없으면 `<기록 폴더>/../allocations`), 목표 폴더 `ROBOFRAMEWORK_TARGETS_DIR`(없으면 `<기록 폴더>/../targets`), 홀드아웃 장부 `ROBOFRAMEWORK_HOLDOUT_DIR`(없으면 `null`이고 `seen`이 `null`), 2층 확인 장부 `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR`(없으면 `null`이고 `portfolio` 목록의 `unreadable`에 `not_given`), 설정한 운용 시도 번호 `ROBOFRAMEWORK_ALLOCATION_TRIAL`(양의 정수, 없으면 `null`). 기본값은 `python -m roboframework.experiments catalog`와 같다.
- **따로 도는 일**: 기록을 읽는 일은 API 프로세스 밖의 자식 프로세스 [models_worker](../../../src/roboframework/api/models_worker.py)(`python -m roboframework.api.models_worker`)가 한다. API는 비동기로 기다리므로 기록이 많거나 느려도 계좌(2.2~2.6)와 긴급 정지(2.7)의 응답을 막지 않는다. 한 번에 둘까지 돌리고, 60초가 넘으면 자식을 끝내고 504 `models_timeout`이다.
  - **끊긴 요청**: 부른 쪽이 연결을 끊으면(0.2초마다 본다) 도는 자식을 바로 끝낸다. 자리를 기다리던 요청은 자식을 띄우지 않는다.
  - **꺼질 때**: API가 `SIGTERM`(또는 `SIGINT`)을 받으면 도는 자식을 모두 바로 끝내고 새 자식을 띄우지 않는다. 그 요청은 503 `shutting_down`으로 끝나고 엔진은 곧 꺼진다([ModelRoutes.stop](../../../src/roboframework/api/models.py#ModelRoutes.stop)을 `python -m roboframework.api`의 신호 처리가 부른다). 남은 요청을 기다리는 시간은 5초까지다. 5초가 넘는 요청은 연결이 끊겨 부른 쪽이 오류(500이나 끊김)를 받지만, 이미 시작한 처리(키 바꾸기, 정지 켜기 따위)는 끝까지 되었을 수 있다. 화면은 다시 켠 뒤 그 상태를 다시 읽어 확인한다.
  - **넘기는 환경 변수**: 자식에게는 `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `TMPDIR`, `PYTHONPATH`, `VIRTUAL_ENV`만 넘긴다. 읽는 곳은 요청에 담겨 가므로 키, 토큰, Supabase 설정 같은 다른 환경 변수는 자식에 없다. API 프로세스는 `roboframework.experiments`를 올리지 않는다. 그래서 그 패키지가 무거운 라이브러리(PyTorch 따위)를 올리게 되어도 API에는 닿지 않는다.
- 자식은 결과를 표준 출력에 JSON 한 줄(`{"ok": true, "result": ...}` 또는 `{"ok": false, "error": "<종류>", "message": "<까닭>"}`)로 낸다. [run_worker](../../../src/roboframework/api/models_worker.py#run_worker)`(request: dict) -> dict`가 이 일을 하고 [main](../../../src/roboframework/api/models_worker.py#main)`(argv=None) -> int`가 그 진입점이다. 요청은 `{"view": "list"|"show"|"current"|"candidates", "kind", "number", "sources": {...}}`이다.
- [ModelRoutes](../../../src/roboframework/api/models.py#ModelRoutes)`(settings, *, timeout=60.0, worker=None)`(`worker`는 자식 프로세스의 명령, 테스트가 바꾸는 자리)가 경로를 달고([ModelRoutes.attach](../../../src/roboframework/api/models.py#ModelRoutes.attach)), [catalog_sources](../../../src/roboframework/api/models.py#catalog_sources)`(settings) -> dict | None`이 위의 읽는 곳을 정한다(기록 폴더가 없으면 `None`).

#### 2.17.1 실전 후보의 한눈 보기

`GET /v1/models/candidates`는 지금의 묶음, 사람이 할 수 있는 일, 세 층의 후보, 남은 자리를 JSON 하나로 준다([EngineEvolution.md 7.6](EngineEvolution.md#76-한눈에-보는-자리)). 명령 `python -m roboframework.experiments catalog candidates`가 내는 것과 같고(부른 시각 `created_at`만 다름) 감싸지 않는다. **칸의 뜻과 값의 목록은 [Experiments.md 5.7.1](Experiments.md#571-후보를-한눈에-보는-자료)이 정한다.** 받는 인자는 없다. 읽기만 하고 아무것도 파일로 남기지 않는다.

**화면이 꼭 지킬 것**

- **`next`가 비었다고 "할 일 없음"으로 보이지 않는다. `unreadable`과 `blocked`를 먼저 본다.** 읽지 못한 쪽에 기대는 일은 `next`에서 빠지고, 읽었지만 지금 할 수 없는 일은 까닭과 함께 `blocked`에 있다. 그래서 `unreadable`이 비지 않았으면 "읽지 못한 자료가 있어 할 일을 모두 알 수 없음"과 그 이름을 함께 보인다. `blocked`가 비지 않았으면 그 일과 까닭을 보인다. "할 일 없음"은 `next`, `blocked`, `unreadable`이 **셋 다** `[]`일 때만이다. 그때도 이 자료가 아는 일이 없다는 뜻이다. 2층의 새 후보를 확인하는 일처럼 처음부터 싣지 않는 일이 있다(Experiments.md 5.7.1의 끝).
- **`slots`의 칸, 층, 관문의 `status`, `stage`의 `null`은 "모름"이다.** "없음"이나 0, "자리 남음"이 아니다. 다른 칸의 `null`은 칸마다 뜻이 다르다(Experiments.md 5.7.1). `now.live`는 지금 늘 `null`이다. 이 API가 실전 장부를 읽지 않기 때문이다. 읽게 되면([2.31.5](#2315-앞의-주소에서-달라지는-것)) `null`은 `unreadable`에 `live`가 있으면 모름이다. 없어도 `GET /v1/accounts`에서 실전의 `setup`이 `not_given`이거나 그 주소가 404(옛 엔진)면 역시 모름이다. 둘 다 아닐 때만 들어간 실전 묶음이 없는 것이다. 화면은 처음부터 이렇게 읽는다. `now.paper`의 `null`은 `unreadable`에 `targets`가 있으면 모름이고, 없으면 목표 파일이 아직 없는 것이다.
- **줄이 모두 후보는 아니다.** 지금 쓰는 것은 후보가 아니어도 `stage`가 `in_use`(시험 중이면 `trying`)인 줄로 나온다(예 4).
  - 1층에는 견줄 대상인 시도 33이, 2층에는 확인한 적 없는 처음의 세 전략이 나올 수 있다. 그런 줄은 `next_gate`가 `null`이고 `chosen_count`에 들지 않는다. 그래서 후보의 수는 줄을 세지 말고 `chosen_count`로 보인다. 두 수가 달라도 오류가 아니다.
  - 확인한 적 없는 2층의 줄은 `candidate_id`가 `null`이다. 화면은 줄의 열쇠로 `candidate_id`를 쓰지 않고 층과 `name`과 `candidate_id`를 함께 쓴다.
  - 고르기의 값이 없는 줄은 `choosing.value`가 `null`이고 `note`가 까닭이다.
  - 3층의 줄에만 `in_use_number`(그 후보의 시도 가운데 지금 쓰는 번호)가 있다. 같은 설정을 다시 돌렸으면 `number`와 다르므로, 지금 쓰는 번호로는 이것을 보인다. `null`은 `unreadable`에 `targets`가 있으면 모름이고 없으면 쓰지 않는 것이다.
- `unreadable`의 `broken_records`와 `unmatched_records`는 `count`개만 모르는 것이라 그 층의 줄은 보인다. 그래도 "할 일 없음"은 아니다. `unmatched_records`(어느 정책의 것인지 모르는 두 구간 시험)가 있으면 새 두 구간 시험을 권하지 않는다.
- `next`의 `uses`가 `null`이면 확인이나 잠근 시험의 자리를 쓰지 않는 일이다. `record_locked_test`는 이미 끝난 2층의 잠근 시험을 옮기기만 하므로 "잠근 시험을 한 번 더 씀"으로 보이지 않는다.
- **모르는 이름을 만나도 숨기지 않는다.** `unqualified`와 `blocked`의 까닭, `failed_conditions`, `unreadable`의 이름은 엔진이 판을 올리지 않고 더할 수 있다. 화면은 아는 이름은 우리말로 바꾸고, 모르는 이름은 받은 글 그대로 보인다. 줄을 빼거나 "까닭 없음", "자격 있음"으로 보이지 않는다. `unqualified`가 `[]`일 때만 자격이 있는 것이다.
- **`unqualified`에 새로 나오는 까닭 셋.** 모두 "지금의 묶음은 실제 돈의 자격이 없음"이다. 정확한 조건은 [Experiments.md 5.7.2](Experiments.md#572-묶음의-자격을-날마다-보기)에 있다.

  | `reason` | 층 | 뜻 |
  | --- | --- | --- |
  | `needs_review` | `portfolio` | 예측을 쓰는 합격 전략인데, 지금 1층의 예측으로는 확인도 다시 보기도 지나지 않음 |
  | `rules_changed` | `portfolio` | 합격한 뒤에 전략의 규칙이나 값이 바뀌어, 지금 돌리는 것이 합격한 그 전략이 아님 |
  | `other_predictions` | `policy` | 강화학습 정책이 지금 1층과 다른 예측으로 배웠거나 시험한 것임 |

  `needs_review`와 `rules_changed`는 `blocked`의 `why`에도 있는 이름이다. 그곳에서는 "그 일을 지금 할 수 없음"이므로 글을 따로 둔다. 처음의 세 전략도 값을 하나라도 바꾸면 2층의 `not_accepted`가 나온다.
- 읽지 못한 쪽이 있어도 **HTTP 200**이다. 오류 코드로는 알 수 없다.
- 응답에 경로가 없다. `next`의 `commands`에 있는 대문자 자리(`JOURNAL_DIR` 따위)는 사람이 바꿔 넣고, `fill_in`이 그 뜻이다.
- 확인과 잠근 시험의 크기는 어느 칸에도 없다. `choosing.value`는 고르기의 값이라 부풀어 있으므로 `note`와 함께 보인다. 층의 차례는 받은 대로 두고 화면이 다시 줄을 세우지 않는다. 3층은 강화학습(`candidates`)과 배우지 않는 규칙(`simple_rules`)의 줄이 따로이고 섞지 않는다.

**읽는 곳.** [candidate_sources](../../../src/roboframework/api/models.py#candidate_sources)`(settings) -> dict | None`이 정하고 자식에게 요청으로만 넘긴다. 자식이 [CandidateSources](Experiments.md#571-후보를-한눈에-보는-자료)로 받는다. 시도 기록, 운용 시도 기록, 목표, 홀드아웃 장부, 운용 시도 번호는 2.17과 같은 변수와 기본값이다. 더 읽는 것:

| 자리 | 변수 | 정하지 않으면 |
| --- | --- | --- |
| 연구 설정 파일 | `ROBOFRAMEWORK_RESEARCH_SETTINGS`(목표 서비스와 같은 변수) | `settings`가 `not_given` |
| 1층 확인 장부 | `ROBOFRAMEWORK_CONFIRMATION_DIR`(목표 서비스와 같은 변수) | `prediction_confirmations`가 `not_given` |
| 2층 확인 장부 | `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR` | `portfolio_confirmations`가 `not_given` |
| 두 구간 시험 | 없음. 늘 `<기록 폴더>/../policy_tests` | 폴더가 없으면 시험이 없는 것이다 |

- 정하지 않아도 API는 뜨고 응답은 200이다. 이 세 변수는 이 경로만 쓰므로, 절대 경로가 아니어도 API는 뜨고 이 경로만 503 `not_configured`다(글은 변수의 이름만). 긴급 정지를 거는 API가 이 때문에 꺼지면 안 된다.
- 2.17의 다른 경로와 달리 기록 폴더가 없는 자리여도 500이 아니라 200이고 `journal`이 `missing`이다. `ROBOFRAMEWORK_JOURNAL_DIR` 자체가 없으면 다른 기본 폴더도 정할 수 없어 503이다.
- **벽**: `roboframework.agents`는 이 자료를 부르지 않고, 에이전트의 자식에게 두 장부의 자리를 넘기지 않는다([EngineEvolution.md 7.5](EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽)).
- **판**: 경로를 더하기만 했고 있던 응답은 바뀌지 않았으므로 2.1의 `api_version`은 1 그대로다. 이 경로가 없는 옛 엔진은 404 `not_found`로 답한다. 화면은 이것을 "엔진이 낡음"으로 보이고 다른 모델 화면은 그대로 둔다.

**예 1: 아직 아무것도 없음.** 관문 1을 지난 후보도 확인도 없다. 운용 시도 번호를 정하지 않아 `unreadable`에 하나가 있으므로 `next`가 비었어도 "할 일 없음"이 아니다. `unmeasured_count`는 고르기의 값이 없는 성공한 시도의 수다.

```json
{"created_at": "2026-12-28T03:00:00+00:00",
 "quarter": "2026Q4",
 "now": {"paper": null, "live": null},
 "next": [],
 "layers": {
  "prediction": {"candidates": [], "chosen_count": 0, "unmeasured_count": 32, "broken_count": 0},
  "portfolio": {"candidates": [], "chosen_count": 0, "unmeasured_count": null, "broken_count": 0},
  "policy": {"candidates": [], "chosen_count": 0, "unmeasured_count": 0, "broken_count": 0, "simple_rules": []}},
 "slots": {
  "prediction_confirmations": {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3, "total_left": 10, "total_limit": 10, "chance_any_luck_passed": [0.0, 0.0], "chance_up_to_gate": 2},
  "portfolio_confirmations": {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3, "total_left": 10, "total_limit": 10, "chance_any_luck_passed": [0.0, 0.0], "chance_up_to_gate": 5},
  "locked_tests": {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3}},
 "blocked": [],
 "unreadable": [{"name": "allocation_trial", "why": "not_given", "count": null}]}
```

**예 2: 후보가 확인을 지남.** 시도 34가 확인을 지나 잠근 시험을 기다린다. `now`, `blocked`, `unreadable`, `layers`의 두 층은 예 1과 같고 `slots`는 확인 하나를 쓴 것만 다르다(줄임).

```json
{"created_at": "2026-12-28T03:00:00+00:00",
 "next": [{"layer": "prediction", "action": "locked_test", "name": "attempt 34", "commands": ["python -m roboframework.experiments holdout-prediction MODEL_34 --incumbent MODEL_33 --settings SETTINGS_FILE --data-dir DATA_DIR --journal-dir JOURNAL_DIR --confirmation-dir LAYER1_CONFIRMATION_DIR --portfolio-confirmation-dir LAYER2_CONFIRMATION_DIR --holdout-dir HOLDOUT_DIR --new-ledger"], "fill_in": {"SETTINGS_FILE": "the research settings file", "DATA_DIR": "the market data folder", "JOURNAL_DIR": "the attempt journal folder", "LAYER1_CONFIRMATION_DIR": "the layer 1 confirmation folder", "LAYER2_CONFIRMATION_DIR": "the layer 2 confirmation folder", "HOLDOUT_DIR": "the holdout ledger folder of all layers", "MODEL_33": "the saved model folder of attempt 33; skip its save-model when the folder is already made", "MODEL_34": "the saved model folder of attempt 34; skip its save-model when the folder is already made"}, "guide": null, "uses": "locked_tests"}],
 "layers": {
  "prediction": {"candidates": [{"name": "attempt 34", "candidate_id": "9e9a15d4ad3ecc9125f4c95649672e2815fdf24ee965073a424c82918d88c2a0", "number": 34, "proposed_by": "agent.model", "stage": "confirmed", "gates": [{"name": "choosing", "status": "passed", "failed_conditions": []}, {"name": "confirmation", "status": "passed", "failed_conditions": []}, {"name": "stress", "status": "passed", "failed_conditions": []}, {"name": "locked_test", "status": "not_yet", "failed_conditions": []}, {"name": "cost", "status": "not_yet", "failed_conditions": []}], "next_gate": "locked_test", "replacement": null, "choosing": {"value": {"m": 1.31, "sharpe": 0.8}, "period": {"what": "the last trading days of the open period", "first_day": "2022-06-01", "last_day": "2024-07-08", "day_count": 504}, "trial_count": 34, "note": "the value of selected candidates, so it is inflated"}}], "chosen_count": 1, "unmeasured_count": 32, "broken_count": 0}},
 "slots": {
  "prediction_confirmations": {"used": 1, "quarter_used": 1, "quarter_left": 2, "quarter_limit": 3, "total_left": 9, "total_limit": 10, "chance_any_luck_passed": [0.021, 0.029], "chance_up_to_gate": 2}}}
```

**예 3: 장부를 읽지 못함.** 예 2에서 1층 확인 장부의 파일 하나가 깨졌다. 1층과 그 확인의 자리가 `null`이 되고, 잠근 시험을 하라던 일이 `next`에서 사라졌다. 할 일이 없어진 것이 아니라 모르게 된 것이다.

```json
{"created_at": "2026-12-28T03:00:00+00:00",
 "quarter": "2026Q4",
 "now": {"paper": null, "live": null},
 "next": [],
 "layers": {
  "prediction": null,
  "portfolio": {"candidates": [], "chosen_count": 0, "unmeasured_count": null, "broken_count": 0},
  "policy": {"candidates": [], "chosen_count": 0, "unmeasured_count": 0, "broken_count": 0, "simple_rules": []}},
 "slots": {
  "prediction_confirmations": null,
  "portfolio_confirmations": {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3, "total_left": 10, "total_limit": 10, "chance_any_luck_passed": [0.0, 0.0], "chance_up_to_gate": 5},
  "locked_tests": {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3}},
 "blocked": [],
 "unreadable": [{"name": "prediction_confirmations", "why": "broken", "count": null}, {"name": "allocation_trial", "why": "not_given", "count": null}]}
```

**예 4: 지금 쓰는 묶음이 있음.** 시도 33과 처음의 세 전략, 같은 몫의 운용 시도 1로 매매하고 후보는 없다. `now`와 `layers`만 적었다. 줄이 있어도 1층과 2층의 `chosen_count`는 0이다.

```json
{"now": {"paper": {"targets_day": "2026-12-28", "since": "2026-12-28", "prediction": {"number": 33, "experiment_id": "26b49cc05115efe83cb4f34b9ba8221a84fb43697afd32b723cc42d82802e6a5", "is_full_history": false}, "portfolios": [{"name": "size", "strategy": "low_volatility", "status": "initial"}, {"name": "top", "strategy": "cost_aware_top_equal", "status": "initial"}, {"name": "wide", "strategy": "market_wide", "status": "initial"}], "policy": {"trial": 1, "rule": "equal_weight"}, "unqualified": [{"layer": "prediction", "name": "attempt 33", "reason": "not_accepted"}, {"layer": "prediction", "name": "attempt 33", "reason": "not_full_history"}]}, "live": null},
 "layers": {
  "prediction": {"candidates": [
   {"name": "attempt 33", "candidate_id": "26b49cc05115efe83cb4f34b9ba8221a84fb43697afd32b723cc42d82802e6a5", "number": 33, "proposed_by": "agent.model", "stage": "in_use", "gates": [{"name": "choosing", "status": "not_yet", "failed_conditions": ["not_measured"]}, {"name": "confirmation", "status": "not_yet", "failed_conditions": []}, {"name": "stress", "status": "not_yet", "failed_conditions": []}, {"name": "locked_test", "status": "not_yet", "failed_conditions": []}, {"name": "cost", "status": "not_yet", "failed_conditions": []}], "next_gate": null, "replacement": null, "choosing": {"value": null, "period": null, "trial_count": 33, "note": "not measured: the attempt has no saved values of the first gate"}}], "chosen_count": 0, "unmeasured_count": 32, "broken_count": 0},
  "portfolio": {"candidates": [
   {"name": "size", "candidate_id": null, "number": null, "proposed_by": null, "stage": "in_use", "gates": [{"name": "choosing", "status": "not_yet", "failed_conditions": ["not_measured"]}, {"name": "confirmation", "status": "not_yet", "failed_conditions": []}, {"name": "stress", "status": "not_yet", "failed_conditions": []}, {"name": "locked_test", "status": "not_yet", "failed_conditions": []}, {"name": "cost", "status": "not_yet", "failed_conditions": []}, {"name": "trial", "status": "not_yet", "failed_conditions": []}], "next_gate": null, "choosing": {"value": null, "period": null, "trial_count": null, "note": "not measured: this strategy has no confirmation record"}},
   {"name": "top", "candidate_id": null, "number": null, "proposed_by": null, "stage": "in_use", "gates": [{"name": "choosing", "status": "not_yet", "failed_conditions": ["not_measured"]}, {"name": "confirmation", "status": "not_yet", "failed_conditions": []}, {"name": "stress", "status": "not_yet", "failed_conditions": []}, {"name": "locked_test", "status": "not_yet", "failed_conditions": []}, {"name": "cost", "status": "not_yet", "failed_conditions": []}, {"name": "trial", "status": "not_yet", "failed_conditions": []}], "next_gate": null, "choosing": {"value": null, "period": null, "trial_count": null, "note": "not measured: this strategy has no confirmation record"}},
   {"name": "wide", "candidate_id": null, "number": null, "proposed_by": null, "stage": "in_use", "gates": [{"name": "choosing", "status": "not_yet", "failed_conditions": ["not_measured"]}, {"name": "confirmation", "status": "not_yet", "failed_conditions": []}, {"name": "stress", "status": "not_yet", "failed_conditions": []}, {"name": "locked_test", "status": "not_yet", "failed_conditions": []}, {"name": "cost", "status": "not_yet", "failed_conditions": []}, {"name": "trial", "status": "not_yet", "failed_conditions": []}], "next_gate": null, "choosing": {"value": null, "period": null, "trial_count": null, "note": "not measured: this strategy has no confirmation record"}}], "chosen_count": 0, "unmeasured_count": null, "broken_count": 0},
  "policy": {"candidates": [], "chosen_count": 0, "unmeasured_count": 0, "broken_count": 0, "simple_rules": [
   {"name": "allocation attempt 1", "candidate_id": "6a1bc6ef1c3b4cc919ee53183ff4467bf5f215922dfe1e4c00930ca6cf11a19a", "number": 1, "proposed_by": "user", "stage": "in_use", "gates": [{"name": "choosing", "status": "passed", "failed_conditions": []}, {"name": "two_period_test", "status": "not_needed", "failed_conditions": []}], "next_gate": null, "in_use_number": 1, "choosing": {"value": {"cash_t": 2.0, "index_t": null, "reward": {"mean": 0.0004, "error": 0.0002, "deflated": 0.0004, "unit": "utility", "per": "day", "start": "2023-01-02", "end": "2024-07-08"}, "net_return": {"mean": 0.0004, "error": 0.0002, "deflated": 0.0004, "unit": "return", "per": "day", "start": "2023-01-02", "end": "2024-07-08", "after_costs": true, "benchmark": {"name": "risk_free", "already_subtracted": true}}}, "period": {"what": "the test periods of the allocation attempt", "first_day": "2023-01-02", "last_day": "2024-07-08", "day_count": 300}, "trial_count": 1, "note": "the value of selected candidates, so it is inflated"}}]}}}
```

### 2.18 모델 관리 오류

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | `kind`가 `prediction`·`allocation`이 아님, 번호가 1 이상의 정수가 아님 |
| 404 | `attempt_not_found` | 그 기록에 없는 번호(번호 폴더가 없음). 있는 시도의 내용이 틀려 난 오류는 이것이 아니라 `models_unreadable`이다 |
| 500 | `models_unreadable` | 기록 폴더를 읽지 못함(없는 폴더, 폴더가 아님, 권한), 있는 시도를 읽다 난 오류. `kind=allocation`이면 `ROBOFRAMEWORK_ALLOCATION_DIR`로 정한 운용 폴더가 없을 때도 이것이다. 정하지 않았고 기본 운용 폴더(예측 기록 폴더 옆의 `allocations`)가 없으면 오류가 아니라 빈 목록이다(상세는 404 `attempt_not_found`). 글은 예외의 종류와 까닭만 |
| 500 | `models_failed` | 자식 프로세스가 결과를 내지 못하고 끝남(글은 종료 코드만) |
| 503 | `not_configured` | `ROBOFRAMEWORK_JOURNAL_DIR`이 없음, `ROBOFRAMEWORK_ALLOCATION_TRIAL`이 양의 정수가 아님. 2.17.1만: 그 절의 세 변수가 절대 경로가 아님 |
| 503 | `shutting_down` | API가 꺼지는 중이라 자식을 끝냄 |
| 504 | `models_timeout` | 60초 안에 끝나지 않음 |

2.17.1은 읽지 못한 자리를 오류로 답하지 않고 응답의 `unreadable`에 적는다. 깨진 시도 폴더는 오류가 아니다. 목록은 `broken` 항목과 `broken_count`로, 상세는 `broken` 항목으로 답한다(Experiments.md 5.7).

### 2.19 GET /v1/auto-trading

[자동 투자 스위치](EngineTrading.md#63-자동-투자-스위치)를 읽는다. 긴급 정지(2.6)와 다르다. 긴급 정지는 모든 주문을 바로 막는 비상 장치이고, 이 스위치는 "앞으로 매일의 새 매매를 하지 않는다"는 평소의 설정이다. [AutoTradingRoutes](../../../src/roboframework/api/auto_trading.py#AutoTradingRoutes)가 단다. 계좌 폴더의 `auto_trading.json`을 [read_auto_switch](EngineTrading.md#63-자동-투자-스위치)로 읽는다(매매 컨테이너와 같은 파일).

```json
{"enabled": false, "changed_at": "2026-12-28T00:10:00+00:00", "changed_by": "app", "reason": "연말 휴가", "problem": null}
```

- 파일이 없으면 `{"enabled": true, "changed_at": null, "changed_by": null, "reason": null, "problem": null}`이다(지금까지의 동작 그대로).
- 파일이 망가졌으면(읽지 못함, JSON이 아님, 모양이 틀림) `enabled: false`이고 `problem`에 까닭이 있다. 매매도 꺼짐으로 본다. 나머지는 `null`이다.
- `changed_by`는 `app`(엔진 API), `telegram`, `command`(`python -m roboframework.trading auto`) 가운데 하나다.
- 이 응답은 `status`·`as_of`를 갖지 않는다(리드가 정한 계약). 모양은 [AutoSwitch.as_json](../../../src/roboframework/trading/auto_switch.py#AutoSwitch.as_json)이 만든다.

### 2.20 PUT /v1/auto-trading

본문 `{"enabled": true|false, "reason": "<200자 이하>"}`이고 `reason`은 생략하거나 `null`일 수 있다. 바꾼 상태를 2.19와 같은 모양으로 준다. `changed_by`는 `app`이다. [set_auto_switch](EngineTrading.md#63-자동-투자-스위치)를 그대로 부른다.

- 이미 그 상태이면 파일을 쓰지 않고 200이며 `changed_at`(과 `reason`, `changed_by`)은 그대로다. 망가진 파일은 "그 상태"가 아니므로 끄는 요청도 새로 써서 고친다.
- 켜기는 긴급 정지를 풀지 않고, 승인과 한도 규칙도 바꾸지 않는다. 켜도 긴급 정지가 걸려 있으면 매매는 `HALTED`로 멈춘다.
- 실계좌에서 켜는 요청은 409 `live_account`다(S79). 실계좌인지는 주문 기록의 마지막 `adopted` 줄의 계좌 모드로 본다. 끄는 요청은 늘 받는다.
- 토큰이 없으면 401(3.1). 토큰 없이는 바꾸지 못한다.

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | 본문이 JSON 객체가 아님, `enabled`가 참·거짓이 아님, `reason`이 글이 아니거나 200자를 넘거나 제어 문자가 듦, 모르는 필드 |
| 401 | `unauthorized` | 토큰이 없거나 틀림 |
| 409 | `live_account` | 실계좌에서 켜기 |
| 500 | `auto_trading_unwritable` | 스위치 파일을 쓰지 못함(권한, 디스크), 또는 실계좌인지 보려고 읽은 주문 기록이 깨져 켜지 않음 |
| 503 | `not_configured` | 계좌 폴더(`ROBOFRAMEWORK_TRADING_DIR`)가 없음. GET도 같다 |

### 2.21 GET /v1/docker-cleanup

[Docker 정리 도구](Deploy.md#16-docker-정리)의 상태다(M4-T8). [DockerCleanupRoutes](../../../src/roboframework/api/docker_cleanup.py#DockerCleanupRoutes)가 단다. docker와 systemctl을 부르지 않고 파일만 읽으므로 docker가 없거나 멈춰 있어도 답한다. 설정 파일은 도구의 `load_settings`, 기록은 `CleanupLog.last`로 읽고, 예약은 도구의 두 단위 파일이 있는지로 본다([컨테이너 배치 설계 16.5](Deploy.md#165-상태와-설정-json)와 같은 값).

```json
{
  "settings": {"enabled": true, "schedule": "weekly", "weekday": "sun", "time": "04:30",
               "build_cache": {"enabled": false, "older_than_days": 14}},
  "settings_error": null,
  "schedule": {"kind": "systemd-user", "installed": true, "unit": "roboframework-docker-cleanup.timer"},
  "last": {"at": "2027-01-10T04:30:02+09:00", "status": "done", "images": [{"id": "sha256:…", "size": 6200000000}],
           "image_bytes": 6200000000, "build_cache": {"enabled": false, "older_than_days": 14, "reclaimed": null},
           "failures": []},
  "running": false,
  "run_started_at": null,
  "last_request": null,
  "settings_file": "/home/me/.config/roboframework/docker-cleanup.json",
  "log_file": "/home/me/.local/state/roboframework/docker-cleanup.jsonl"
}
```

- 설정 파일이 없으면 `settings`는 기본값이다. 깨졌으면(읽지 못함, JSON이 아님, 모르는 키, 틀린 값) `settings`가 `null`이고 `settings_error`에 도구의 까닭이 있다. 이것은 오류가 아니라 200이다.
- `last`: 기록 파일의 마지막 줄(정리 한 번, [16.4](Deploy.md#164-정리한-기록)의 모양)이거나 `null`. 예약(timer)이 돌린 정리와 2.24로 돌린 정리가 같은 파일에 쌓인다.
- `running`, `run_started_at`: 이 API가 2.24로 시작한 정리가 지금 도는지와 시작한 때. timer가 돌리는 정리는 여기 보이지 않는다.
- `last_request`: 이 API가 2.24로 시작한 정리가 기록을 남기지 못하고 끝났으면(도구가 설정 오류로 멈춤, 도구를 부를 수 없음, 시간 넘김) `{"action": "run", "at": "<시각>", "error": "<까닭>"}`, 아니면 `null`. 프로세스를 다시 켜면 비워진다.

### 2.22 GET /v1/docker-cleanup/preview

지금 정리하면 지울 것이다. `docker-cleanup preview --json`을 새 프로세스로 부른다(셸 없이, 120초 넘으면 끝냄). 도구의 출력을 그대로 준다([16.5](Deploy.md#165-상태와-설정-json)).

```json
{
  "enabled": true,
  "images": [{"id": "sha256:…", "size": 6200000000}],
  "image_bytes": 6200000000,
  "skipped_in_use": 2,
  "build_cache": {"enabled": false, "older_than_days": 14, "total": "15.2GB", "reclaimable": "12.3GB"}
}
```

- `images`·`image_bytes`: 지울 이미지(RoboFramework 라벨이 있고, 이름이 없고, 어느 컨테이너도 쓰지 않음)와 그 크기의 합(층을 함께 쓰면 실제보다 클 수 있는 어림). `skipped_in_use`: 쓰는 중이라 뺀 수. `build_cache.total`·`reclaimable`: 날수로 가리기 전의 전체 빌드 캐시와 되찾을 수 있는 크기(docker의 표기 그대로).
- docker가 없거나 멈춰 있으면 503 `docker_unavailable`이고 글에 도구의 까닭을 담는다. 설정이 깨졌으면 409 `cleanup_settings_broken`이다.

### 2.23 PUT /v1/docker-cleanup/settings

설정을 바꾼다. 본문은 [16.2](Deploy.md#162-설정-파일)의 키 가운데 바꿀 것만 담은 JSON 객체다(`build_cache`도 그 안의 바꿀 키만). 지금 설정에 덮어 검사하고, 답은 2.21과 같은 모양이다.

```json
{"enabled": true, "schedule": "daily", "time": "03:00", "build_cache": {"enabled": true, "older_than_days": 7}}
```

1. 모르는 키나 틀린 값은 400 `bad_request`이고 글에 그 키 이름을 담는다(검사는 도구의 `CleanupSettings.from_mapping` 그대로). 아무것도 바꾸지 않는다.
2. 새 설정을 `enabled: false`로 먼저 쓴다(도구의 `save_settings`, 주인만 읽고 씀, 임시 파일에 써서 바꿈).
3. 켜는 요청이면 `docker-cleanup enable --json`을 부른다. 예약을 걸고 그 뒤에 `enabled`를 켜는 것은 도구가 한다. 어떤 까닭으로든 실패하면(예약 실패 502 `schedule_failed`, 120초 넘김 504 `cleanup_timeout`, 답 없이 죽음 500 `cleanup_failed`, 설정을 쓰지 못함 500 `cleanup_settings_unwritable`) 같은 뒷정리를 하고 **켜졌다고 답하지 않는다**.
   - 바꾸기 전에 켜져 있었으면 앞 설정을 다시 쓰고 `enable`을 한 번 더 불러 앞 예약으로 되돌려 본다. 되면 `outcome: "restored"`(정리는 앞 설정대로 켜져 있다).
   - 되돌리지 못했거나 앞에 꺼져 있었으면 `docker-cleanup disable --json`으로 남은 단위 파일을 치운다. 앞에 켜져 있었으면 `outcome: "turned_off"`(켜져 있던 정리가 꺼졌다), 아니면 `outcome: "stayed_off"`.
   - `outcome`과 글은 뒷정리 뒤에 설정 파일을 다시 읽어 맞춘다. 도구가 예약을 걸고 설정까지 켠 뒤 답 없이 죽고 뒷정리 `disable`도 실패하면 정리는 실제로 켜져 있으므로 `outcome: "left_on"`(`enabled: true`)이고 "꺼짐"이라고 말하지 않는다. 되돌렸다고 여겼는데 다시 읽은 설정이 꺼져 있으면 `turned_off`, 설정을 읽지 못하면 `unknown`(`enabled: null`)이다.
   - 뒷정리까지 실패해 단위 파일이 남으면 글에 그렇게 적고 `schedule_installed`가 참이다. 설정이 꺼져 있으므로 남은 timer가 돌아도 도구의 `run`은 아무것도 지우지 않는다. 다시 끄는 요청이 파일을 치운다.
   - 이 실패들의 오류 본문에는 `code`·`message`에 더해 `state`가 붙는다(3.2의 모양에 필드 하나를 더한 것):

```json
{"error": {"code": "cleanup_timeout", "message": "cleanup that was on is now off: docker-cleanup enable took more than 120 seconds",
           "state": {"outcome": "turned_off", "enabled": false, "schedule_installed": false}}}
```
4. 끄는 요청이면(또는 `enabled`를 주지 않았고 지금 꺼져 있으면) `docker-cleanup disable --json`을 불러 예약을 지운다. 실패하면 설정은 꺼져 있고(2에서 씀) 오류에 `state`가 붙는다(단위 파일이 남았는지). 주지 않았고 지금 켜져 있으면 3을 한다(새 주기·시각으로 예약을 다시 건다).

- **바꾸는 도중 엔진이 꺼지면**: 2에서 설정을 꺼진 채로 먼저 쓰므로, 엔진이 3이나 4의 도중에 꺼져도 설정은 꺼져 있다. 앞에서 걸어 둔 timer가 남아 있을 수 있지만 도구의 `run`이 꺼진 설정을 보고 아무것도 지우지 않는다. 2.21에는 `settings.enabled: false`와 `schedule.installed`가 그대로 보이고, 다시 바꾸는 요청이 맞춘다. 3·4에서 띄운 도구 자식은 엔진과 함께 끝나지 않고 제 일을 마칠 수 있다(그때 `enable`이 끝까지 되면 정리가 켜진다).

- **설정이 깨져 있으면**: 본문이 `{"enabled": false}`뿐이면 `docker-cleanup disable --json`을 불러 예약만 지우고(깨진 파일은 고쳐 쓰지 않는다, 16.2) 200으로 2.21을 준다(`settings: null`, `settings_error`). 본문이 다섯 키(`enabled`, `schedule`, `weekday`, `time`, `build_cache`의 두 키)를 모두 담으면 그것으로 파일을 새로 쓰고 위 차례를 따른다. 그 밖은 409 `cleanup_settings_broken`이다.
- 설정을 쓰지 못하면 500 `cleanup_settings_unwritable`. 정리(2.24)나 다른 설정 바꾸기가 도는 중이면 409 `cleanup_busy`.

### 2.24 POST /v1/docker-cleanup/run

지금 정리한다. 본문이 없다. `docker-cleanup run --json`을 새 프로세스로 띄우고 **기다리지 않고** 202로 답한다. 정리는 30분까지 걸릴 수 있어서다. 도는 동안 다른 경로는 막히지 않는다(자식 프로세스는 asyncio로 기다린다). 끝난 결과는 2.21의 `last`(도구가 기록에 남김)나 `last_request`(기록을 남기지 못함)로 본다.

```json
{"started": true, "started_at": "2027-01-10T13:00:00+09:00"}
```

- 지우는 것은 도구가 고르는 것뿐이다: RoboFramework 라벨이 있고 이름이 없고 어느 컨테이너도(멈춘 것 포함) 쓰지 않는 이미지, 설정에서 켰을 때만 오래된 빌드 캐시([16.1](Deploy.md#161-지우는-것과-지우지-않는-것)). 매매 컨테이너가 도는 중이어도 그 이미지는 쓰는 중이라 지우지 않는다. 엔진 API는 docker를 직접 부르지 않는다.
- 이미 이 API가 시작한 정리가 돌면 409 `cleanup_busy`(글에 시작한 때). 한 번에 하나만 돈다.
- 정리가 꺼져 있으면 409 `cleanup_disabled`다. 도구의 `run`은 꺼져 있으면 아무것도 지우지 않기 때문이다(먼저 2.23으로 켠다). 설정이 깨졌으면 409 `cleanup_settings_broken`.
- 자식에게 넘기는 환경 변수는 `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `TMPDIR`, `PYTHONPATH`, `VIRTUAL_ENV`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`(systemctl `--user`), `DOCKER_HOST`, `DOCKER_CONFIG`, `DOCKER_CONTEXT`, `ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS`, `ROBOFRAMEWORK_DOCKER_CLEANUP_LOG`뿐이다. 키와 토큰은 넘기지 않는다. 명령의 작업 폴더는 API의 작업 폴더다. 저장소에서 띄웠으면 저장소 루트이고, 서비스로 떴으면 엔진 폴더다([컨테이너 배치 설계 19.2](Deploy.md#192-단위-파일)). `enable`은 그 폴더와 API의 파이썬을 단위 파일에 적는다(16.3).
- API가 꺼져도 도는 정리 자식은 끝까지 돌고 기록을 남긴다(지우다 멈추게 하지 않는다).

### 2.25 Docker 정리 오류

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | 본문이 JSON 객체가 아님, 모르는 키, 틀린 값(글에 키 이름) |
| 401 | `unauthorized` | 토큰이 없거나 틀림 |
| 409 | `cleanup_busy` | 정리나 설정 바꾸기가 이미 도는 중 |
| 409 | `cleanup_disabled` | 꺼진 채로 지금 정리하기 |
| 409 | `cleanup_settings_broken` | 설정이 깨졌는데 미리 보기, 정리, 일부만 바꾸기 |
| 500 | `cleanup_settings_unwritable` | 설정 파일을 쓰지 못함 |
| 500 | `cleanup_failed` | 도구가 JSON으로 답하지 않고 끝남(2.23에서는 `state`가 붙음) |
| 502 | `schedule_failed` | 예약을 걸거나 지우지 못함. 2.23에서는 `state`(`outcome`: `restored` 앞 설정으로 켜져 있음, `turned_off` 켜져 있던 정리가 꺼짐, `stayed_off` 꺼진 채, `left_on` 도구가 켜 놓고 실패해 켜져 있음, `unknown` 설정을 읽지 못함, `enabled`, `schedule_installed`)가 붙음 |
| 503 | `docker_unavailable` | 미리 보기에서 docker가 없거나 멈춤 |
| 504 | `cleanup_timeout` | 미리 보기나 설정 명령이 120초 안에 끝나지 않음(2.23에서는 `state`가 붙음) |

2.23의 실패에서 `500 cleanup_settings_unwritable`도 3의 뒷정리를 거친 뒤면 `state`가 붙는다. 2에서 쓰지 못한 때는 아무것도 바꾸지 않았으므로 붙지 않는다.

### 2.26 에이전트

데스크톱의 카드 목록·일지·거절 버튼·멈춤(EngineAgents.md 10절의 6단계)이 부르는 경로다. 응답은 [에이전트 설계 15.3](EngineAgents.md#153-카드의-일지와-보기)의 보기 함수(`list_cards`, `card_journal`, `agent_status`)가 낸 JSON을 **그대로** 돌려준다. 받은 원문(`card_raw`)은 지시 흉내가 섞일 수 있어 내보내지 않는다. 쓰는 것은 결정 파일과 `STOP`뿐이고([15.4](EngineAgents.md#154-손대기)) 카드의 상태는 바꾸지 않는다.

| 경로 | 부르는 것 | 응답 |
| --- | --- | --- |
| `GET /v1/agents/status` | `agent_status` | `{"stopped", "now", "last_runs": {<실행기>: {"run", "started_at", "reason", "finished_at", "counts", "seconds", "spent", "limit", "calls"} \| null}, "cards": {"count", "waiting", "waiting_code", "broken", "stop_at", "resume_at"}, "week": {"new_candidates", "runs", "allocations", "per_source", "caps"}, "arxiv": {"broken", "start_with", "categories": {<분류>: {"since", "resume_start", "stalls", "restarts", "repeats", "skipped"}}, "needs_person": [{"category", "next_start", "since", "at"}]}, "spent": {"today_krw", "month_krw", "free_shadow_today_krw"} \| {"error"}, "trade": {"enabled", "proposals": {"total", "waiting", "running", "paused", "left_for_person", "pauses", "done", "broken", "refused", "failed", "expired"}, "training": {"open", "reason", "layer1", "layer2"}}, "closed": {<까닭>: {"days", "last_at"}} \| {"broken"}}`. `trade`와 `closed`는 더한 칸이다(앞 칸은 그대로). `closed`의 까닭은 정한 셋과 `other`뿐이고, `trade.proposals.broken`은 처리 표시가 깨진 운용 시도 제안의 수다. 운용 에이전트가 한 일과 학습이 닫힌 까닭, 창을 열지 못한 날이고, 뜻과 값은 [EngineAgents.md 18.12](EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태)다. 이를 위해 API는 자기 환경의 `ROBOFRAMEWORK_TRADE_GATE_DIR`와 폴더 변수들(`ROBOFRAMEWORK_*_DIR`, `TMPDIR`)도 요청에 담는다. `spent`는 `agent.` 무리가 오늘과 이번 달(KST)에 쓴 원화다. API는 자기 환경의 `ROBOFRAMEWORK_LLM_DIR`(비용 기록의 자리)만 요청에 담아 자식에게 넘기고(자식의 환경에는 넘기지 않음), 자식이 비용 기록을 읽기만 한다. 없으면 `{"error": "LLMBudgetError"}`다. 실행마다 `limit`은 그 실행을 끝낸 한도의 종류(`minute`, `day`, `money`, 없으면 `null`)이고, `calls`는 답을 받은 호출의 무료·유료 수(`{"free", "paid"}`, 옛 실행은 `null`)다(EngineAgents.md 13.8) |
| `GET /v1/agents/scoreboard` | `scoreboard_view` | 모델 에이전트의 성적표([2.26.1](#2261-성적표)) |
| `GET /v1/agents/cards?status=<상태>&since=<시각>` | `list_cards`. `since`는 시간대가 있는 ISO 시각 | `{"count", "cards": [{"card_id", "status", "stored_status", "title", "category", "source": {"kind", "id", "url"}, "since", "created_at", "feasibility", "overlap"}], "broken", "broken_decisions"}` |
| `GET /v1/agents/cards/{card_id}` | `card_journal` | 카드의 일지: `card_id`, `status`, `stored_status`, `title`, `idea`, `category`, `data_needed`, `source`, `calculation`, `horizon_days`, `direction`, `direction_written`, `evidence`, `feasibility`, `overlap`, `created_by`, `history`(줄마다 `at`, `status`, `by`, `reason`), `decision`, `decision_broken`, `decision_log`, `proposals`, `runs`, `cost`(`cost_krw`, `shared`), `raw`(종류, ID, 글의 SHA-256, 파일 자리. 글은 없음) |
| `POST /v1/agents/cards/{card_id}/decision` | `decide(..., by="api")`. 본문 `{"choice": "approve"\|"hold"\|"reject", "note": "<글, 400자까지>"}`(4 KiB까지) | `{"card_id", "choice", "at", "note", "by": "api"}` |
| `POST /v1/agents/stop` | `stop` | `{"stopped": true}` |
| `POST /v1/agents/resume` | `resume` | `{"stopped": false}` |

```json
{"count": 1, "cards": [{"card_id": "c-0123456789abcdef", "status": "ready", "stored_status": "ready",
  "title": "하루 크게 뛴 종목", "category": "rank",
  "source": {"kind": "arxiv", "id": "2701.00001", "url": "https://arxiv.org/abs/2701.00001v1"},
  "since": "2027-01-06T19:00:00+09:00", "created_at": "2027-01-06T19:00:00+09:00",
  "feasibility": "ready", "overlap": "new"}], "broken": [], "broken_decisions": []}
```

- 금액은 원화의 글(`"1.5"`)이다. 쓴 원화는 실행 기록 `calls.jsonl`의 호출마다의 원화(llm의 `total_cost_krw`)를 더한 것이고, 무료는 llm이 적는 값을 따른다. `status`의 `spent`는 비용 기록을 열지 않으므로 `null`이다.
- **읽는 곳**: 에이전트 폴더 `ROBOFRAMEWORK_AGENTS_DIR`(없으면 503 `not_configured`). 자식은 그 폴더가 보호할 자리(저장소, 데이터·계좌 폴더, 키의 자리)와 겹치는지 다시 본다. 그래서 API는 겹침 검사에 드는 경로 변수(`HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_SUPABASE_SESSION`, `ROBOFRAMEWORK_SECRETS_FILE`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`의 값, 경로뿐)를 요청에 담아 넘긴다([ApiSettings](../../../src/roboframework/api/settings.py#ApiSettings)의 `agents_dir`, `agents_check`).
- **따로 도는 일**: 일은 자식 프로세스 [agents_worker](../../../src/roboframework/api/agents_worker.py)(`python -m roboframework.api.agents_worker`)가 한다. API 프로세스는 `roboframework.agents`(LLM 연결과 격리를 함께 올림)와 `roboframework.llm`을 올리지 않는다. 띄우기, 한 번에 둘, 끊긴 요청, 꺼질 때, 넘기는 환경 변수는 2.17과 같고([AgentRoutes](../../../src/roboframework/api/agents.py#AgentRoutes)가 [ModelRoutes](../../../src/roboframework/api/models.py#ModelRoutes)를 이어 씀), 시간 한도는 30초다. [run_worker](../../../src/roboframework/api/agents_worker.py#run_worker)`(request) -> dict`가 요청 `{"view": "cards"|"card"|"status"|"scoreboard"|"decide"|"stop"|"resume", "root", "check_env", …}`을 처리하고 [main](../../../src/roboframework/api/agents_worker.py#main)이 그 진입점이다.
- 데스크톱은 목록을 `status`로 거르고, 일지에서 거절·보류를 `decision`으로, 화면 위의 멈춤·다시 돎을 `stop`·`resume`으로 부른다. 결정은 다음 할 일과 다음 제안 앞에서 듣는다(EngineAgents.md 8.2).

#### 2.26.1 성적표

`GET /v1/agents/scoreboard`는 [scoreboard_view](../../../src/roboframework/agents/scoreboard_view.py#scoreboard_view)가 낸 JSON이다. 모델 에이전트(`model`)와 무작위 제안기(`random`)의 견줌을 사람이 보는 것이고, 규칙과 식은 [EngineEvolution.md 2절](EngineEvolution.md)에 있다. 인자는 없다. 읽기만 하고 아무 파일도 쓰지 않는다. 에이전트의 LLM에는 닿지 않는다.

**먼저 볼 것.** 200이면 칸은 늘 모두 있다. `enabled`와 `records`는 따로다. 꺼져 있어도 지난 기록이 있으면 보인다.

| 칸 | 값 | 화면 |
| --- | --- | --- |
| `enabled` | 모델 에이전트를 켰나(`agents.toml`의 `model_agent`) | `false`면 "꺼져 있음"을 알리고, 기록이 있으면 함께 보인다 |
| `records` | `none`: 성적표도 겨룸도 아직 없음. `ok`: 있음. `broken`: 성적표나 겨룸의 기록이 깨짐(셈할 수 없게 큰 수가 든 것도) | `none`은 "아직 없음", `broken`은 "기록을 읽지 못함". 0으로 보이지 않는다 |
| `unreadable` | 읽지 못한 쪽의 이름: `records`, `versions`, `week`, `left`. 없으면 `[]` | 그 쪽만 "읽지 못함". 나머지는 그대로 보인다 |

`records`가 `ok`가 아니면 `arms`는 `[]`, `weekly`는 `{}`, `contests`와 `contest`는 `null`이다. `versions`, `week`, `left`는 읽지 못했을 때만 `null`이다.

**나머지 칸.** 비율은 0~1의 수, 주는 한국 날짜로 센 `2027-W05`(ISO 주) 꼴이다. 시각은 시간대가 든 글이고, `now`는 **UTC**(`+00:00`)로 온다. `opened_at`, `ended_at`, `at`도 적은 때의 시간대(보통 UTC) 그대로다. 화면은 한국 시각으로 바꿔 보인다. `m`은 고르기 구간 504일의 값이다. 셀 수 없는 값은 `null`이다. 이 문서의 `spent_krw`는 다른 에이전트 경로와 달리 **수**다.

| 칸 | 뜻 |
| --- | --- |
| `now` | 읽은 시각 |
| `arms[]` | 팔마다의 모든 기간의 합. `arm`은 `<에이전트>:<판>`(`model:1`), `agent`는 `model`이나 `random`, `version`은 판의 번호 |
| `arms[].n`, `without_value` | 돈 실험의 수와, 그 가운데 값이 없는 수(실패했거나 잴 수 없었음) |
| `arms[].passed`, `pass_rate`, `pass_low`, `pass_high` | 관문 1을 지난 수, 비율, 95% 구간 |
| `arms[].mean_m`, `error_m` | `m`의 평균과 표준오차 |
| `arms[].new`, `new_share` | 새것(관문 1을 지났고 앞선 통과 실험과 닮지 않음)의 수와 돈 것 가운데 비율. 앞선 실험은 누가 돌렸든 모두다 |
| `arms[].bases`, `top_base_share` | 출발점으로 쓴 바탕 실험의 수, 가장 많이 쓴 바탕의 몫 |
| `arms[].unscored` | 돌았지만 성적표의 줄을 아직 만들지 못한 수. 0이 아니면 알린다 |
| `arms[].spent_krw`, `checked`, `dropped`, `drop_rate` | 그 판의 LLM에 쓴 원화, 코드가 검사한 제안, 버린 제안, 버린 비율. `random`은 LLM을 쓰지 않아 늘 `null`. `model`도 기록이 없거나 읽지 못하면 `null`. 둘을 가르고 성적표가 없어도 보이는 것은 `costs`다. 화면의 비용은 `costs`로 그린다 |
| `costs[]` | 모델 에이전트의 판마다의 비용. `records`와 따로 읽으므로 `records`가 `none`이나 `broken`이어도 있다. 줄은 지금 돌릴 수 있는 판과 비용 기록이 있는 판이고, `random`은 없다. `arm`과 `version`은 `arms[]`와 같다 |
| `costs[].state` | `none`: 그 판으로 돈 실행이 없음("아직 없음"). `ok`: 읽음(돌고도 부르지 않았으면 0). `broken`: 읽지 못했거나 빠진 기록이 있음("비용 기록을 읽지 못함") |
| `costs[].spent_krw`, `checked`, `dropped`, `drop_rate` | 뜻은 `arms[]`와 같다. `ok`가 아니면 모두 `null`이고 모자란 합을 보이지 않는다. `ok`여도 `checked`가 0이면 `drop_rate`는 `null` |
| `costs[].unknown_calls` | 부르고도 원화를 모르는 호출의 수. `spent_krw`에 들지 않았으므로 0이 아니면 "값을 모르는 호출 n번"을 함께 알린다. `ok`가 아니면 `null` |
| `weekly.<팔>[]` | `model`의 팔마다, 무작위 제안기와 견줄 수 있는 주의 차이(모든 기간). `week`는 낸 주, `n`과 `n_control`은 그 주의 두 팔의 잰 수, `difference`는 `m`의 차이(양수면 모델이 나음). 한쪽만 돈 주는 없고, 고르기 구간이 바뀐 주는 두 줄일 수 있다 |
| `contests` | 겨룸의 수: `judged_early`(마감 앞에 판정), `judged_at_end`(마감에 판정), `closed`(판정 없이 닫음), `open`(진행). `chance_at_most`는 나아진 것이 없는데도 하나라도 "지남"이 나올 확률의 위쪽 끝 |
| `contest` | 마지막 겨룸. 연 적이 없으면 `null` |
| `contest.state`, `closed_by` | `open`(진행), `judged`(판정함), `closed`(판정 없이 닫음). `closed_by`는 사람이 닫았으면 `person`, 아니면 `null` |
| `contest.number`, `start_week`, `opened_at`, `ended_at` | 번호, 세기 시작한 주, 연 때, 끝난 때(진행 중이면 `null`) |
| `contest.arms`, `control` | 겨루는 팔들과 견줄 무작위 제안기의 팔 |
| `contest.versions`, `recommended`, `chosen` | 돌리는 판들(앞이 지금 판). 두 판이면 끝난 뒤 `recommended`에 추천할 판이 있고, 사람이 고르면 `null`이 되고 `chosen`에 고른 판의 번호가 든다. 앱은 고르지 못한다. 명령은 `python -m roboframework.agents.scores choose <팔>`이다 |
| `contest.answers` | 판정했을 때만 `{<팔>: 답}`, 아니면 `null`. 답은 넷이다. `passed`: 무작위보다 나음. `not_passed`: 지나지 못함(나은지 알 수 없음. 가장 흔한 답). `worse`: 지나지 못했고 무작위보다도 못함. `undecided`: 마지막 분기 끝까지 자료가 모자라거나 실패 비율이 달라 그 판만 판정하지 못함(까닭은 `checks`의 마지막 `reasons`) |
| `contest.checks[]` | 분기 끝마다 본 기록. `check`는 몇 번째 분기 끝(1~5), `at`은 본 때, `decision`은 `wait`(더 기다림), `judged`, `closed`. `reasons`는 팔마다 판정하지 못한 까닭: `few`(자료가 모자람), `failures_differ`(두 팔의 실패 비율이 너무 다름), `null`(없음) |
| `contest.comparison.<팔>` | 그 겨룸의 견줌. 진행 중이거나 닫혔으면 지금까지의 셈, 판정했으면 **답을 낸 때 굳힌 셈**이라 뒤에 바뀌지 않는다. `weeks`는 견준 주의 수, `difference`는 `m`의 차이, `effective_bases`는 서로 다른 바탕의 수, `z`는 차이가 흔들림의 몇 배인지, `ran`·`ran_control`은 돈 수, `missing`·`missing_control`은 값이 없는 비율, `by_week`는 `weekly`와 같은 꼴이다. 진행 중의 `z`로 이겼다고 적지 않는다. 답은 `answers`만이다 |
| `contest.novelty` | 두 판의 겨룸에만: 판마다 `n`, `new`, `new_share`. 하나면 `{}` |
| `versions` | `current`(지금 판), `running`(번갈아 돌거나 돌 판들), `alternating_from`(번갈기를 시작하는 주, 없으면 `null`) |
| `week` | 이번 주(`week`)에 쓴 실험의 몫. `model`, `random`, `all_runs`(두 팔과 변환의 제안을 모두 더한 것)마다 `used`와 `cap` |
| `left` | 끊긴 채 남아 사람이 닫아야 하는 제안의 수(에이전트마다). 없으면 `{}`. 닫는 법은 [EngineAgents.md 13.5](EngineAgents.md#135-제안과-처리-표시) |

**`costs`를 볼 때.**

- **칸이 없으면 옛 엔진이다.** 오류로 보지 않고, 앞처럼 `arms[]`의 비용을 보인다. 그때의 `null`은 "기록이 없거나 읽지 못함"이다.
- 어느 판으로 돌았는지 읽지 못한 실행이 있으면 어느 합이 모자란지 모르므로 **모든 판이 `broken`**이다. 이때 `arms[]`의 `spent_krw`에는 그 실행을 뺀 합이 있을 수 있다(그 칸의 뜻은 바꾸지 않았다). `costs`를 따른다.
- 비용만 깨진 것은 `unreadable`에 적지 않는다. 줄의 `state`로 본다.
- 판으로 적힌 적이 없는 글로 돈 실행은 어느 줄에도 들지 않는다. 에이전트 전체의 쓴 돈은 `GET /v1/agents/status`의 `spent`다.

**싣지 않는 것.** 실험의 ID와 시도 번호, 확인과 홀드아웃의 값, 확인 장부에 무엇이 있는지, 프롬프트의 글과 바꾼 까닭이다. 확인 추천은 주간 요약에만 나온다.

켜기 앞(기록 없음, 꺼짐):

```json
{"now": "2027-01-04T00:00:00+00:00", "enabled": false, "records": "none", "arms": [], "weekly": {}, "contests": null,
  "contest": null, "costs": [{"arm": "model:1", "version": 1, "state": "none", "spent_krw": null, "unknown_calls": null, "checked": null, "dropped": null,
    "drop_rate": null}],
  "versions": {"current": 1, "running": [1], "alternating_from": null},
  "week": {"week": "2027-W01", "model": {"used": 0, "cap": 13}, "random": {"used": 0, "cap": 12},
    "all_runs": {"used": 0, "cap": 35}}, "left": {}, "unreadable": []}
```

두 주를 돈 겨룸:

```json
{"now": "2027-01-18T12:00:00+00:00", "enabled": true, "records": "ok",
  "arms": [
    {"arm": "model:1", "agent": "model", "version": 1, "n": 16, "passed": 6, "pass_rate": 0.375, "pass_low": 0.185,
      "pass_high": 0.614, "mean_m": 0.8, "error_m": 0.061, "new": 2, "new_share": 0.125, "bases": 8,
      "top_base_share": 0.125, "unscored": 0, "spent_krw": 1520.4, "checked": 41, "dropped": 9, "drop_rate": 0.2195,
      "without_value": 1},
    {"arm": "random:2", "agent": "random", "version": 2, "n": 16, "passed": 4, "pass_rate": 0.25, "pass_low": 0.102,
      "pass_high": 0.495, "mean_m": 0.4, "error_m": 0.061, "new": 1, "new_share": 0.0625, "bases": 8,
      "top_base_share": 0.125, "unscored": 0, "spent_krw": null, "checked": null, "dropped": null, "drop_rate": null,
      "without_value": 0}],
  "weekly": {"model:1": [{"week": "2027-W01", "n": 8, "n_control": 8, "difference": 0.4},
    {"week": "2027-W02", "n": 7, "n_control": 8, "difference": 0.4}]},
  "contests": {"closed": 0, "open": 1, "judged_early": 0, "judged_at_end": 0, "chance_at_most": 0.05},
  "contest": {"number": 1, "state": "open", "closed_by": null, "start_week": "2027-W01",
    "opened_at": "2026-12-30T03:00:00+00:00", "ended_at": null, "arms": ["model:1"], "control": "random:2",
    "versions": [1], "chosen": null, "recommended": null, "novelty": {}, "answers": null, "checks": [],
    "comparison": {"model:1": {"weeks": 2, "difference": 0.4, "effective_bases": 8, "z": 1.1, "ran": 16,
      "ran_control": 16, "missing": 0.0625, "missing_control": 0.0,
      "by_week": [{"week": "2027-W01", "n": 8, "n_control": 8, "difference": 0.4},
        {"week": "2027-W02", "n": 7, "n_control": 8, "difference": 0.4}]}}},
  "costs": [{"arm": "model:1", "version": 1, "state": "ok", "spent_krw": 1520.4, "unknown_calls": 0, "checked": 41, "dropped": 9,
    "drop_rate": 0.2195}],
  "versions": {"current": 1, "running": [1], "alternating_from": null},
  "week": {"week": "2027-W03", "model": {"used": 2, "cap": 13}, "random": {"used": 1, "cap": 12},
    "all_runs": {"used": 4, "cap": 35}}, "left": {"model": 1}, "unreadable": []}
```

판정한 겨룸은 `contest`의 이 칸들이 다르다(`costs`를 비롯한 바깥의 칸은 위와 같은 꼴):

```json
{"state": "judged", "ended_at": "2027-07-12T12:00:00+00:00", "answers": {"model:1": "passed"},
  "checks": [{"check": 1, "at": "2027-04-12T12:00:00+00:00", "decision": "wait", "reasons": {"model:1": "few"}},
    {"check": 2, "at": "2027-07-12T12:00:00+00:00", "decision": "judged", "reasons": {"model:1": null}}]}
```

깨진 기록(성적표만 깨지고 비용은 읽음):

```json
{"now": "2027-01-18T12:00:00+00:00", "enabled": true, "records": "broken", "arms": [], "weekly": {}, "contests": null,
  "contest": null, "costs": [{"arm": "model:1", "version": 1, "state": "ok", "spent_krw": 1520.4, "unknown_calls": 0, "checked": 41, "dropped": 9,
    "drop_rate": 0.2195}],
  "versions": {"current": 1, "running": [1], "alternating_from": null},
  "week": {"week": "2027-W03", "model": {"used": 2, "cap": 13}, "random": {"used": 1, "cap": 12},
    "all_runs": {"used": 4, "cap": 35}}, "left": {}, "unreadable": ["records"]}
```

비용 기록이 깨진 판은 `costs`의 줄이 이렇다(`records`가 무엇이든 같다):

```json
{"arm": "model:1", "version": 1, "state": "broken", "spent_krw": null, "unknown_calls": null, "checked": null, "dropped": null,
  "drop_rate": null}
```

### 2.27 에이전트 오류

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | 카드 ID가 `c-`와 16진수 16자가 아님, 모르는 `status`, 시간대가 없거나 틀린 `since`, 본문이 JSON 객체가 아님·모르는 키·틀린 `choice`·400자 넘는 메모 |
| 404 | `card_not_found` | 없는 카드 |
| 500 | `agents_refused` | 에이전트 폴더가 보호할 자리와 겹치거나 심볼릭 링크. `status`와 `scoreboard`에서는 `agents.toml`이 틀려도 |
| 500 | `agents_unreadable` | 카드나 결정·실행 기록을 읽지 못함(깨진 카드의 일지 따위) |
| 500 | `agents_failed` | 자식 프로세스가 결과를 내지 못하고 끝남 |
| 503 | `not_configured` | `ROBOFRAMEWORK_AGENTS_DIR`이 없음 |
| 503 | `shutting_down` | API가 꺼지는 중 |
| 504 | `agents_timeout` | 30초 안에 끝나지 않음 |

깨진 카드 파일과 깨진 결정은 목록에서 오류가 아니다(`broken`, `broken_decisions`). 깨진 성적표도 오류가 아니라 `records: "broken"`이다.

### 2.28 체결 견줌

데스크톱의 견줌 화면([데스크톱 설계 4.14](Desktop.md#414-체결-견줌))이 부르는 읽기 경로다. 응답은 `compare` 명령과 같은 문서([트레이딩 설계 9.11](EngineTrading.md#911-모의-체결과-백테스트의-견줌)의 [comparison_document](../../../src/roboframework/trading/compare.py#comparison_document))이고, 줄마다 종목 이름 `name`(종목 마스터로 알면 이름, 모르면 `null`)을 더한다.

| 경로 | 응답 |
| --- | --- |
| `GET /v1/fill-compare/day?date=YYYY-MM-DD` | 하루 문서 `{"format": "roboframework.fill-compare", "format_version", "day", "missing", "rows": [{…, "name"}]}`. `date`가 없으면 회차가 있는 가장 늦은 날이고, 회차가 하나도 없으면 오늘(서울)의 `no_run` 문서다 |
| `GET /v1/fill-compare/month?month=YYYY-MM` | `{"month", "days": [<하루 문서>], "summary": <roboframework.fill-calibration>}`. 그달에 회차가 없으면 `{"month", "days": [], "summary": null, "missing": "no_run"}`. `month`가 없으면 서울의 이번 달이다 |

- **자료가 모자란 것은 오류가 아니다.** 회차 없음(`no_run`), 낸 주문 없음(`no_orders`), 일봉 없음(`no_bars`), 체결 기록 없음(`no_fills`)은 200의 문서에서 `missing`으로 가린다. 기록이 깨진 것과 일봉을 읽지 못한 것은 오류다(2.29).
- **읽기만 한다.** 계좌 폴더의 주문 기록(`journal.jsonl`, 잠그지 않고 읽음, 끊긴 마지막 줄은 버림)과 데이터 폴더의 저장된 원주가 일봉, 종목 마스터만 읽는다. 아무것도 쓰지 않고 증권사와 계좌 API를 부르지 않는다. 데이터 폴더(`ROBOFRAMEWORK_DATA_DIR`)가 없으면 503 `not_configured`다.
- **따로 도는 일**: 견주는 일은 자식 프로세스 [fill_compare_worker](../../../src/roboframework/api/fill_compare_worker.py)(`python -m roboframework.api.fill_compare_worker`)가 한다. 큰 달을 견주어도 API의 다른 요청(긴급 정지, 자동 투자, 계좌)을 막지 않는다. 띄우기, 한 번에 둘, 끊긴 요청, 꺼질 때, 넘기는 환경 변수는 2.17과 같고([FillCompareRoutes](../../../src/roboframework/api/fill_compare.py#FillCompareRoutes)가 [ModelRoutes](../../../src/roboframework/api/models.py#ModelRoutes)를 이어 씀), 시간 한도는 30초다(데스크톱은 40초 기다림). [run_worker](../../../src/roboframework/api/fill_compare_worker.py#run_worker)`(request) -> dict`가 요청 `{"view": "day"|"month", "date"|"month", "today", "trading_dir", "data_dir"}`을 처리하고 [main](../../../src/roboframework/api/fill_compare_worker.py#main)이 그 진입점이다. 기본 날짜·달은 API의 시각(`clock`)으로 정해 넘긴다.
- 로그인과 권한은 다른 경로와 같다(3.1의 토큰과 Host 검사).

### 2.29 체결 견줌 오류

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_request` | `date`가 있는 날의 `YYYY-MM-DD`가 아님, `month`가 `YYYY-MM`이 아님(자식을 띄우지 않음), 날이 날짜 셈의 끝에 걸림(0001-01-14 앞이나 9999-12-31, 자식이 답함) |
| 500 | `fill_compare_unreadable` | 주문 기록이 깨짐(읽지 못하는 줄), 줄의 모양이 틀려 셈하지 못함(회차 날짜가 깨진 것은 다른 날을 불러도) |
| 500 | `daily_bars_unreadable` | 저장된 일봉을 읽지 못함(`DailyBarError`, `StorageError`) |
| 500 | `fill_compare_failed` | 자식 프로세스가 결과를 내지 못하고 끝남 |
| 503 | `not_configured` | `ROBOFRAMEWORK_DATA_DIR`이 없음 |
| 503 | `shutting_down` | API가 꺼지는 중 |
| 504 | `fill_compare_timeout` | 30초 안에 끝나지 않음 |

### 2.30 GET /v1/engine-check

화면의 긴급 정지(2.7)가 매매 컨테이너에 닿는지다([컨테이너 배치 설계 19.4](Deploy.md#194-폴더가-같은지-앱이-묻는-길)). [EngineCheckRoutes](../../../src/roboframework/api/engine_check.py#EngineCheckRoutes)가 단다. 확인하지 못한 것도 오류가 아니라 200의 `unknown`이다.

```json
{
  "status": "same",
  "reason": null,
  "checked_at": "2027-01-10T04:30:02+00:00",
  "container": "running",
  "settings": {"trading_dir": "/home/me/rf/trading", "risk_settings": "/home/me/rf/risk/risk.toml",
               "targets_dir": "/home/me/rf/targets", "data_dir": "/home/me/rf/data"},
  "findings": [],
  "problems": [],
  "warnings": []
}
```

견주는 일은 자식 `python -m roboframework.services engine-api check --json --env-file <환경 변수 파일>`([17.5](Deploy.md#175-정지가-매매에-닿는지-끝까지-보기))이 한다. 이 API는 docker를 부르지 않고, 자식의 답과 자기가 쓰는 경로로 `status`만 정한다. 위에서 먼저 맞는 줄이다.

| `status` | 때 | `reason` |
| --- | --- | --- |
| `different` | `check`의 `stop_reach`가 `no`이거나, 이 API가 쓰는 네 경로가 `check`가 지금의 환경 변수 파일에서 읽은 것과 다름 | `findings`에서 처음 나온 `no`의 `code`. 경로가 다른 것은 `stale_settings`이고 `findings`의 끝에 더한다 |
| `unknown` | 모르는 것이 있음 | `findings`에서 처음 나온 `unknown`의 `code`. 목표 폴더만 다르면 `targets_differs` |
| `same` | `check`의 종료 코드가 `0`, `state`가 `running`, `stop_reach`가 `yes`, `container`가 `running`이나 `stopped`, `problems`가 비어 있음, `risk_settings`가 `null`이 아님, 네 경로가 모두 같음 | `null` |
| `unknown` | 그 밖 모두 | `not_started_by_run`: `engine-api run`으로 뜨지 않아 환경 변수 파일을 모름. `timeout`: 60초를 넘김. `check_failed`: `2`로 끝남, 답이 없거나 모양이 다름(`stop_reach`가 없는 옛 `check`), 끄는 중, `check`가 이 API를 떠 있다고 보지 않음(다른 토큰 파일) |

- **경로는 실제 경로(링크를 푼 것)로 견준다.** 한쪽만 비어 있어도 다른 것이다. 위험 관리 폴더 없이 뜬 API는 뒤에 환경 변수 파일을 채워도 정지를 걸 수 없는데, `check`만 보면 맞다고 나온다.
- `stop_reach`와 `findings`가 서로 맞지 않는 답은 믿지 않고 `check_failed`다. `stop_reach`는 `yes`인데 위험 관리 설정이 없거나, 견준 컨테이너가 없거나, `problems`가 있는 답도 같다. `check`에 버그가 생겨도 같다고 하지 않는 마지막 막이다. 응답에서 뺀 `problems`(아래)도 있는 것으로 친다.
- `checked_at`은 확인을 **시작한** 때다. 도는 중에 또 물으면 자식을 새로 띄우지 않고 같은 답을 함께 기다리므로, 정지를 보낸 뒤에 물었는데 정지 앞에 시작한 확인의 답이 올 수 있다. `checked_at`이 정지보다 앞서면 화면이 한 번 더 묻는다. 끝난 답은 담아 두지 않는다. 묻던 쪽이 끊겨도 확인은 이어진다.
- `container`, `settings`, `findings`는 `check`의 것이다. `not_started_by_run`, `timeout`, `check_failed`에서 읽지 못했으면 `null`, `null`, `[]`다.
- **환경 변수 파일의 다른 값은 싣지 않는다.** `problems`와 `warnings`는 `check`의 글 가운데 정지와 상관있는 여섯 변수(계좌, 목표, 데이터 폴더, 위험 관리의 셋)만 말하는 것이다. 다른 변수의 이름이 든 글은 그 값이 섞여 있을 수 있어 뺀다(모델 관리 화면의 경고 등).
  - `check`가 `2`로 끝난 까닭이 뺀 글이면, 값 없이 고칠 변수의 이름만 우리 글로 `problems`에 싣는다. 글이 `<이름> must be an absolute path, got `으로 시작하고 그 이름이 `check`가 경로로 읽는 변수(위의 여섯과 `ROBOFRAMEWORK_SECRETS_FILE`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SUPABASE_SESSION`)일 때만이다. 그 밖의 글은 이름을 확실히 가려낼 수 없어 싣지 않는다.
- 자식에 넘기는 환경 변수는 `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_RUNTIME_DIR`, `DOCKER_HOST`, `DOCKER_CONFIG`, `DOCKER_CONTEXT`뿐이다. `ROBOFRAMEWORK_*`는 하나도 넘기지 않는다. 넘기면 이 API의 옛 값이 환경 변수 파일의 빈칸을 메워 같다고 나올 수 있다.
- 60초를 넘기거나 API가 꺼지면 자식을 그 아래 docker까지 묶음째 끝낸다.
- 정지(2.7)는 이 확인을 기다리지 않는다. 확인이 도는 동안에도 다른 경로는 막히지 않는다. 화면은 이 경로만 요청 제한을 60초보다 길게 잡는다.
- 새 경로가 는 것뿐이라 `api_version`은 1 그대로다. 옛 엔진 API는 404이고, 화면은 그것을 "확인하지 못함"으로 보인다.
- 모의투자의 매매 컨테이너만 본다. 실전의 정지가 닿는다는 뜻이 아니다.

### 2.31 계좌를 고르는 경로

실전 계좌가 생기면 화면이 두 계좌를 따로 보게 한다([실전 절차 설계 8.1](EngineLive.md#81-10단계-계좌를-나누는-자리)).

- [LiveAccountView](../../../src/roboframework/api/live_accounts.py#LiveAccountView)는 API 설정에서 실전의 자리를 읽고 계좌 표시, 장부, 안전과 오늘의 정보를 가른다. 같은 폴더 판정과 실전의 정보 가리기는 각 읽기·끄기·견줌 경로에서 공유한다. 잠금의 원본은 `LiveStop.read`로 읽고, 장부의 배타 잠금은 요구하지 않는다.
- [AccountStops](../../../src/roboframework/api/account_stops.py#AccountStops)는 정지 요청을 계좌별 작업으로 실행하고 세 초 안에 확인된 결과로 답한다.
- \`engine-api check\`는 실전 매매 컨테이너의 정지 파일과 계좌 폴더를 각각 견준다. 도는 컨테이너는 붙인 이름과 프로세스가 실제로 보는 파일을 확인한다. 설정값 대조에 쓰는 서명은 API의 응답에 싣지 않는다.

**정한 것**

- **앞의 주소(2.2~2.30)는 모의의 것으로 둔다.** 계좌를 주지 않은 것이 곧 모의다. 실전의 자리를 주지 않은 엔진에서는 모든 답이 앞과 바이트까지 같다. **예외는 둘이다**: 앞의 주소에 `account` 인자를 준 요청(아래, 400)과, 실전의 매매 컨테이너가 있는데 자리를 받지 않은 때의 `engine-check`(`live_not_given`, 2.31.5). 자리를 준 뒤에 달라지는 것은 2.31.5의 넷뿐이다.
- **계좌는 주소에 적는다**: `/v1/accounts/{account}/…`, `account`는 `paper`나 `live`다. `?account=live` 같은 인자로 하지 않는다. 옛 엔진은 모르는 인자를 무시하고 **모의의 답을 준다.** 화면이 그것을 실전으로 보일 수 있다. 주소로 하면 옛 엔진은 404라 섞이지 않는다. 앞의 주소에 `account` 인자를 주면 400 `bad_request`로 거절한다(지금 앱은 보내지 않는다).
- **아래 경로의 답에는 모두 `account` 칸이 있다.** 화면은 고른 계좌와 다르면 보이지 않는다.
- **모름은 모름이다.** 실전의 상태를 모르는데 꺼짐, 없음, 정상으로 답하지 않는다.
- 앱에서 실전은 **보기와 멈추기만** 된다.

#### 2.31.1 경로

| 경로 | 답 | 앞의 것과 다른 점 |
| --- | --- | --- |
| `GET /v1/accounts` | 두 계좌의 목록(2.31.2) | 새것 |
| `GET /v1/accounts/{account}/balance` | 2.2의 모양 | 모의 계좌에 국내·미국 보유 조회를 더할 수 있다(아래). |
| `GET /v1/accounts/{account}/targets/latest` | 2.3의 모양 | 실전은 목표 폴더가 아니라 실전 계좌 폴더의 사본(`service/targets`)이다. 주문에 쓰는 바로 그 파일이고, 매매 서비스가 목표를 받기 앞에는 앞 거래일의 것이다. `day`를 꼭 보인다 |
| `GET /v1/accounts/{account}/orders`, `…/history` | 2.4, 2.5의 모양과 인자 | |
| `GET /v1/accounts/{account}/safety` | 2.6의 모양 | 실전의 정지와 한도(2.31.3) |
| `GET /v1/accounts/{account}/auto-trading` | 2.19의 모양 | 실전은 파일이 없으면 **꺼짐**이다. `enabled`가 `null`(모름)일 수 있다(2.31.2) |
| `PUT /v1/accounts/{account}/auto-trading` | 2.20의 본문과 모양 | 실전을 켜는 요청은 늘 409 `live_account`다. 끄기는 받는다. 그 계좌만 바꾼다 |
| `GET /v1/accounts/{account}/fill-compare/day`, `…/month` | 2.28의 모양과 인자 | |
| `GET /v1/accounts/live/today` | 오늘의 물음, 스스로 잠근 것, 허가(2.31.4) | 새것. 모의에는 없다(404 `not_found`) |

- `paper`의 답은 앞 주소의 답에 `"account": "paper"`를 더한 것이다. 같은 함수가 만들고 계좌의 자리만 다르게 받는다. 모의 잔고의 선택 필드 `market_snapshot`은 이 경로에만 더한다.
- **계좌마다 나누지 않는 것**: 2.1 health, 2.8~2.12 로그인(투자 이력은 모의만 올린다), 2.13~2.16 키, 2.17의 시도 목록과 상세, 2.21~2.25 Docker 정리, 2.26 에이전트(실전을 보지 않는다). 2.17의 `current`는 모의의 목표에서 읽은 것이고, 실전의 묶음은 2.17.1의 `now.live`로 본다.

**모의 계좌의 국내·미국 보유(M7-T1).** 기존 `GET /v1/accounts/paper/balance`에 선택 필드 `market_snapshot`을 더한다. 이 절은 앱의 가짜 보유 화면 `97a4aae`에서 쓰는 응답 형식을 따른다. `market_snapshot`은 국내 계좌 기록을 정상적으로 읽었고 모의 계좌 폴더에 `us_paper_holdings.json`이 있을 때만 넣는다. 최상위 `as_of`, `positions`, 잔고와 손익은 기존 뜻을 유지한다. 앞 주소 `/v1/account`와 실전 잔고 경로는 기존 응답을 쓴다.

```json
{
  "market_snapshot": {
    "us_status": "ok",
    "us_as_of": "2026-12-30T04:00:02+00:00",
    "usd_krw_rate": null,
    "balances": [
      {"currency": "KRW", "cash": "9000000", "holdings_value": "710000"},
      {"currency": "USD", "cash": null, "holdings_value": "246.75"}
    ],
    "positions": [
      {"market": "KR", "name": "삼성전자", "symbol": "005930", "exchange": null, "quantity": "10", "currency": "KRW", "value": "710000"},
      {"market": "US", "name": "애플", "symbol": "AAPL", "exchange": "NASDAQ", "quantity": "1.25", "currency": "USD", "value": "246.75"}
    ]
  }
}
```

- `us_as_of`는 거래소 세 곳의 조회가 끝난 시각이다. 앱은 미국 보유 옆에 이 시각을 쓰고, 국내 보유는 최상위 `as_of`를 쓴다. 두 값 모두 조회 시각이다. 브로커가 제공한 평가 시각은 없다.
- USD 예수금은 `null`이다. `usd_krw_rate`는 모의 계좌 폴더에 `usd_krw_rate.json`이 없을 때 `null`이고, 유효한 저장본([publish_usd_krw_rate](../../../src/roboframework/trading/paper_holdings.py#publish_usd_krw_rate), [read_usd_krw_rate](../../../src/roboframework/trading/paper_holdings.py#read_usd_krw_rate))이 있으면 `usd_krw_rate`에 십진 문자열, `usd_krw_as_of`에 ISO 8601 기준 시각, `usd_krw_source`에 출처(`"fmp"` 등)를 함께 담는다. 저장본이 깨졌거나 심볼릭 링크면 국내·미국 보유 응답을 막지 않고 `usd_krw_rate: null`로 둔다. USD 보유 평가액은 모든 종목의 평가액이 있을 때만 더한다. 미국 보유가 비어 있는 정상 조회는 USD 보유 평가액 `"0"`으로 답한다. 값 미확인과 확인된 0을 구분한다.
- 저장본을 열거나 검증하지 못하면 `us_status: "broken"`, `us_as_of: null`, USD 평가액 `null`을 주고 국내 보유를 유지한다. 저장본이 없으면 `market_snapshot`을 생략한다. 계좌 조회는 저장 뒤에 놓인 파일만 읽는다.
- 저장본 v1은 `version: 1`, `account: "paper"`, UTC 조회 `started_at`·`finished_at`, `positions`를 담는다. 종목 행은 `symbol`, `name`, `exchange`(`NASD`·`NYSE`·`AMEX`), 양수 십진 문자열 `quantity`, 십진 문자열이거나 `null`인 `value_usd`다. 조회가 끝난 전체 목록만 한 파일로 전달한다. 파일을 1 MiB 이하로 제한하고 심볼릭 링크, 중복 키, 중복 거래소·티커, 틀린 값이나 실전 표시를 거절한다. 모의 폴더의 파일명은 고정이다.
- 갱신은 운영자가 `python -m roboframework.trading paper-us-holdings`로 요청한다. 거래소 세 곳과 모든 페이지가 검증된 뒤 [publish_us_paper_holdings](../../../src/roboframework/trading/paper_holdings.py#publish_us_paper_holdings)가 같은 모의 폴더의 저장본을 권한 600으로 원자적으로 교체한다. 실패하면 마지막 성공본과 그 조회 시각을 보존한다. 한 폴더에서는 갱신을 하나씩 수행하며, 더 오래된 조회 완료 시각으로 새 자료를 덮지 않는다. 자동 갱신은 별도 단계다.
- [read_us_paper_holdings](../../../src/roboframework/trading/paper_holdings.py#read_us_paper_holdings)가 저장본을 확인한다. [account](../../../src/roboframework/api/reading.py#account)는 국내 보유와 확인한 달러 자료를 통화별로 응답한다. 가격이나 잔고를 읽기 위해 증권사에 접근하지 않는다. [미국 모의 보유 응답 시험](../../../tests/unit/roboframework/api/test_us_market_holdings.py)은 기존 국내·실전 응답, 보유 0건, 평가액 누락, 저장본 오류, 가짜 증권사 조회부터 앱 응답까지의 갱신을 확인한다. [갱신 저장 시험](../../../tests/unit/roboframework/trading/test_us_paper_holdings.py)은 저장 실패와 오래된 조회, 동시 실행, 권한을 다룬다.

#### 2.31.2 계좌의 목록

```json
{"accounts": [
  {"account": "paper", "setup": "ready", "missing": []},
  {"account": "live", "setup": "partial", "missing": ["ROBOFRAMEWORK_LIVE_RISK_SETTINGS"]}
]}
```

| `setup` | 뜻 | 화면 |
| --- | --- | --- |
| `ready` | 아래 표의 자리를 모두 받았고, 있어야 할 폴더가 있다 | 계좌를 고를 수 있다 |
| `partial` | 하나 이상 받았지만 모자라거나, 틀렸거나(상대 경로, 없는 폴더), 정지 폴더가 모의의 정지 파일과 같은 곳이다. `missing`은 그 변수의 이름뿐이다 | 고를 수 있다. 모자란 칸은 모름이다 |
| `not_given` | 하나도 받지 않았다 | "이 엔진은 실전 계좌의 자리를 받지 않았다." **"실전이 꺼져 있다"고 하지 않는다.** 엔진 API는 다른 곳에서 실전이 도는지 모른다 |

실전의 자리는 이미 정한 이름([설정 확인](Deploy.md#1314-두-계좌의-설정-확인live-check))을 `engine-api run`이 환경 변수 파일에서 넘긴다.

| 변수 | 쓰는 곳 | 없으면 |
| --- | --- | --- |
| `ROBOFRAMEWORK_LIVE_TRADING_DIR` | 실전 계좌 폴더. 잔고, 주문, 이력, 목표, 스위치, 잠금, 오늘 | 그 경로가 503 `account_not_configured`(`safety`는 아니다, 아래)이고 자동 투자 끄기가 실전에 닿지 않는다. **꼭 있어야 한다** |
| `ROBOFRAMEWORK_LIVE_HALT_DIR` | 정지 파일 `HALT`의 폴더 | `halted`가 `null`이고 긴급 정지가 실전에 닿지 않는다(2.31.5). **꼭 있어야 한다** |
| `ROBOFRAMEWORK_LIVE_RISK_SETTINGS`(새 이름) | 실전의 한도 파일. 읽기만 | `limits`가 `null` |
| `ROBOFRAMEWORK_LIVE_TELEGRAM_DIR` | 승인의 답. 읽기만 | 물음의 `state`가 `null` |
| `ROBOFRAMEWORK_LIVE_PERMIT_DIR` | 허가. 읽기만 | 허가의 `state`가 `null` |
| `ROBOFRAMEWORK_LIVE_LEDGER_DIR` | 2.17.1의 `now.live` | `now.live`가 `null`이고 `unreadable`에 `live`(`not_given`)가 있다 |

- **계좌 폴더의 변수만 받지 않았을 때도 `safety`는 200으로 답한다.** 정지는 다른 폴더에서 보기 때문이다. 정지 폴더를 받았으면 `halted`와 `halt`는 본 값, 한도 파일을 받았으면 `limits`도 본 값이고, `used`는 `null`, `status`는 `broken`, `problem`은 `ROBOFRAMEWORK_LIVE_TRADING_DIR is not set`이다. 503은 실전의 변수를 하나도 받지 않은 때(`not_given`)뿐이다.
- 이 변수가 틀려도(상대 경로, 없는 폴더) API는 뜬다. 모의의 긴급 정지를 거는 API가 꺼지면 안 되기 때문이다. 폴더를 만들지 않는다.
- **모자란 채로 두지 않는다.** 하나라도 받았는데 정지 폴더나 계좌 폴더가 없거나 틀렸으면 앱의 정지나 끄기가 누를 때마다 실패한다. 늘 나오는 경고는 곧 읽지 않게 된다. 그래서 `engine-api check`가 종료 코드 5와 `findings`(`live_halt_missing`은 `no`, 계좌 폴더의 `live_trading_missing`은 `null`)로 실패를 알린다. 띄우는 명령(`run`)은 이 까닭으로는 멈추지 않는다. 떠 있는 앱에서는 `engine-check`가 `different`나 `unknown`이 되어 알린다. 고치는 길은 빠진 것을 채우거나 실전의 자리를 모두 빼는 것이다.
- **폴더가 정말 실전의 것인지 본다.** 실전 경로는 `account.json`이 있고 주문 기록의 마지막 받아들이기가 실전일 때만 값을 준다. 받아들인 기록이 아직 없으면(`account.json`만 있는 것도) `empty`다. 받아들인 기록이 모의의 것이거나 `account.json`이 없으면 `broken`이고 `problem`은 `the folder is not the live account's`다. 변수를 모의의 폴더로 잘못 적었을 때 모의의 잔고를 실전으로 보이지 않기 위해서다.

실전의 `status`가 뜻하는 것이다. `balance`, `targets/latest`, `orders`, `history`에 듣는다. `safety`는 2.31.3, `today`는 2.31.4에 있다.

| `status` | 뜻 | 화면 |
| --- | --- | --- |
| `ok` | 실전의 폴더이고 읽었다 | 값을 보인다 |
| `empty` | 실전의 폴더인데 계좌를 아직 받아들이지 않았거나, 그 자료가 아직 없다(목표를 받지 않음, 기간 안에 없음). `problem`은 `null`이고 금액 칸은 0이 아니라 `null`이다 | "아직 자료 없음". 잔고가 0원이라고 하지 않는다 |
| `broken` | 폴더가 없거나 볼 수 없음, 실전의 것이 아님, 기록이나 목표가 깨졌거나 목표의 `account`가 `live`가 아님. `problem`에 까닭이 있고 값의 칸은 비어 있다 | "읽을 수 없음"과 `problem` |

`status`가 없는 둘은 아래와 같다.

| 실전 계좌 폴더 | `GET …/auto-trading` | `PUT …/auto-trading`의 끄기 | `GET …/fill-compare/…` |
| --- | --- | --- | --- |
| 변수를 받지 않음 | 503 `account_not_configured` | 같음 | 같음 |
| 폴더가 없음, 볼 수 없음, 실전의 것이 아님 | 200, `enabled`가 **`null`**, `problem`에 까닭, 나머지는 `null`. 모의의 폴더에는 파일이 없는 것이 켜짐이라 그대로 읽으면 켜짐이나 꺼짐을 지어내게 된다 | 쓰지 않고 500 `auto_trading_unwritable`(2.31.5의 `accounts`에서는 `account_folder_wrong`으로 가른다) | 500 `account_folder_wrong`(새것) |
| 받아들이기 앞(폴더는 있고 기록이 없음) | 실전의 규칙으로 읽음. 파일이 없으면 `enabled: false` | 이미 꺼짐이면 쓰지 않고 200, 켜짐이면 씀 | 200의 빈 문서(`missing`이 `no_run`) |
| 실전의 것인데 기록이 깨짐 | 파일을 그대로 읽음 | 받는다 | 500 `fill_compare_unreadable`(지금과 같음) |
| 실전의 것 | 파일을 그대로 읽음. 스위치 파일이 망가졌으면 `enabled: false`와 `problem`(매매도 꺼짐으로 봄) | 받는다 | 2.28 |

#### 2.31.3 실전의 안전

2.6과 같은 칸이다. 아래만 다르다.

- **정지 파일은 `ROBOFRAMEWORK_LIVE_HALT_DIR`의 `HALT`다.** 한도 파일의 `halt_file`로 찾지 않는다. 실전의 그 값은 컨테이너 안의 자리(`halt/HALT`)라, 이 컴퓨터에서 풀면 아무도 보지 않는 다른 파일이 된다. 그래서 한도 파일이 망가져도 `halted`는 실제로 본 값이다. 2.6처럼 참으로 채우지 않는다.
- **정지 폴더를 먼저 본다.** 변수를 받지 않았거나, 폴더가 없거나, 폴더가 아니면 `halted`와 `halt`는 `null`이고 **`status`는 `broken`**, `problem`은 `ROBOFRAMEWORK_LIVE_HALT_DIR`의 문제라고 적는다. 정지를 모르는데 `ok`로 답하지 않는다. `settings_ok`, `limits`, `used`는 따로 읽은 그대로다. 까닭이 여럿이면 `problem`은 정지의 것이 먼저다. 지금의 [halt_state](EngineRisk.md#51-파일)는 폴더가 없어도 "정지 파일이 없음"으로 보아 `false`를 준다. 모의의 동작은 바꾸지 않고, 실전의 경로가 폴더를 먼저 확인한다. 정지 파일이 모의의 것과 같은 파일이면 본 값을 주되 `status`가 `broken`이고 `problem`에 그렇게 적는다.
- `limits`에 `max_account_value`(한도 파일의 것)가 하나 더 있다. 한도 파일의 이름이 실전이 아니거나 한도가 하나라도 빠졌으면 `settings_ok`가 거짓이고 `limits`가 `null`이다. 이 값은 엔진이 굴려도 되는 총자산의 위쪽 끝(원, 글자)이고, 넘으면 사지 않는다. 허가에도 같은 이름의 값이 있고(2.31.4) 둘 가운데 작은 것이 듣는다.
- `status`: 정지를 모르거나, 한도 파일을 읽지 못했거나, 실전의 폴더가 아니거나, 기록이 깨졌거나, 정지 파일이 모의와 같으면 `broken`이다. 그때도 `halted`는 정지 폴더에서 본 값이라 따로 보인다. 받아들이기 앞이면 2.6처럼 `ok`이고 `used`의 평가액이 `null`이다. `empty`는 없다.

```json
{"account": "live", "status": "ok", "as_of": "2027-03-05T00:10:00+00:00", "problem": null, "halted": false, "halt": null,
 "settings_ok": true, "today": "2027-03-05",
 "limits": {"max_daily_loss": "0.03", "max_total_loss": "0.10", "max_order_value": "600000", "max_daily_order_value": "3000000",
            "max_position_weight": "0.2", "max_daily_order_count": 20, "max_price_deviation": "0.05", "max_account_value": "3600000"},
 "used": {"ordered_value_today": "0", "order_count_today": 0, "day_start_equity": null, "baseline_equity": "3000000"}}
```

#### 2.31.4 오늘의 물음, 스스로 잠근 것, 허가

```json
{"account": "live", "status": "ok", "as_of": "2027-03-04T23:12:00+00:00", "problem": null, "day": "2027-03-05",
 "question": {"state": "waiting", "asked_at": "2027-03-04T23:05:10+00:00", "expires_at": "2027-03-05T00:00:00+00:00"},
 "order": {"state": "not_yet", "detail": null},
 "lock": {"state": "open", "since": null, "cause": null, "message": null},
 "permit": {"state": "valid", "level": "ask", "from": "2027-02-25", "until": "2027-04-10", "max_account_value": "3600000"}}
```

이상으로 잠긴 날의 `lock`이다. 둘째는 잠금 파일은 있는데 읽지 못한 것이고, **이것도 잠긴 것이다.**

```json
{"state": "locked", "since": "2027-03-05T00:01:12+00:00", "cause": "place_failed", "message": "order 20270305-daily-001 failed: KisBrokerError"}
```

```json
{"state": "locked", "since": null, "cause": "unreadable", "message": null}
```

| 칸 | 값 | 모를 때 |
| --- | --- | --- |
| `question.state` | `not_asked`(오늘 아직 묻지 않음), `not_needed`(묻지 않는 날), `waiting`, `approved`, `rejected`, `expired` | `null` |
| `order.state` | `not_yet`, `started`(시작했고 끝을 모름), `done`(회차가 끝남. 성공이라는 뜻이 아니다. 결과는 `lock`과 주문 목록으로 본다), `skipped`(주문하지 않음. `detail`이 까닭의 이름) | `null` |
| `lock.state` | `open`, `running`(회차나 체결 적기가 도는 중이거나 끝나지 않음), `locked` | `null` |
| `permit.state` | `valid`, `none`, `not_yet`, `expired` | `null`(읽지 못함, 주인이나 권한이 틀림, 허가의 번호가 이 API의 코드와 다름) |
| `permit.level` | `read`(조회와 시험 회차만), `ask`(날마다 승인한 날만 주문), `run`(목록을 보내고 주문), `sell`(팔기만) | `null`(`state`가 `none`이거나 모름) |

- `lock`은 실전 계좌 폴더의 `stopped.json`이다([실전 절차 설계 7.3](EngineLive.md#73-이상이-났을-때)). 파일은 있는데 읽을 수 없으면 `open`이 아니라 `locked`이고 `cause`가 `unreadable`이다. 매매도 그렇게 본다. 폴더를 볼 수 없으면 `null`이다. 도는 중인지 보려고 주문 기록의 잠금을 잡아 보지 않는다. 30초마다 읽는 화면이 회차의 잠금과 부딪칠 수 있다.
- **"지금 주문이 나간다"는 칸은 두지 않는다.** 코드의 스위치, 키, 장부, 거래일은 이 API가 다 볼 수 없다. 화면이 네 칸을 보고 "주문할 수 있음"이라고 지어내지 않는다.
- **계좌 폴더가 실전의 것이 아니거나, 없거나, 볼 수 없으면** `status`가 `broken`이고 `problem`은 `the folder is not the live account's` 같은 까닭이다. 그 폴더에서 읽는 셋, 곧 `question`, `order`, `lock`의 `state`는 모두 `null`이다. 모의의 폴더에는 잠금 파일이 없어 그대로 읽으면 `open`을 지어내게 된다. `permit`은 다른 폴더에서 읽으므로 그대로 준다.
- 그 밖에 `status`는 하루 상태 파일의 것이다. 파일이 아직 없으면 `empty`이고 `lock`과 `permit`은 그대로 준다. 깨졌으면 `broken`이고 `question`과 `order`의 `state`가 `null`이다.
- 모르는 이름의 `cause`와 `detail`은 받은 글 그대로 보인다. 판을 올리지 않고 늘 수 있다.

#### 2.31.5 앞의 주소에서 달라지는 것

실전의 자리를 하나라도 받은 엔진에서만 그렇다.

| 주소 | 달라지는 것 |
| --- | --- |
| `POST /v1/safety/stop`(2.7) | **두 계좌를 함께 멈춘다.** 계좌를 고르는 칸은 없다. 본문의 다른 칸은 지금처럼 무시한다. 답에 `accounts`가 는다(아래) |
| `PUT /v1/auto-trading`(2.20) | **끄기는 두 계좌를 함께 끈다**(텔레그램의 `/auto off`와 같다). 켜기는 모의만이다. 200의 앞 칸은 모의의 것이고 `accounts`가 는다(아래). `GET`의 답은 바뀌지 않는다 |
| `GET /v1/models/candidates`(2.17.1) | `now.live`에 묶음이 들어온다. `null`은 `unreadable`에 `live`가 있으면 모름, 없으면 들어간 묶음이 없음이다. **실전의 `setup`이 `not_given`인 엔진에서는 `unreadable`에 `live`가 없어도 모름이다**(그 답은 앞과 바이트까지 같아야 해서 까닭을 더하지 않는다). 다른 실전 자리를 받고 장부의 폴더만 받지 않았으면 API의 자식이 `unreadable`에 `{"name": "live", "why": "not_given", "count": null}`을 더한다. 명령 `catalog candidates`는 더하지 않으므로 이때만 둘이 다르다. 묶음이 있어도 `targets_day`, `unqualified`, `portfolios`의 `name`과 `status`는 늘 `null`이고, `prediction`의 `number`와 `is_full_history`는 모를 때 `null`이다. `unqualified`의 `null`은 "자격 있음"이 아니라 보지 않았다는 뜻이다. `prediction`과 `policy`가 `null`이고 `portfolios`가 `[]`이면 현금이다 |
| `GET /v1/engine-check`(2.30) | `same`은 **두 계좌의 정지가 모두 닿을 때만**이다. 실전의 까닭은 `live_`로 시작하는 `code`로 `findings`에 든다(`live_halt_missing`, 모의와 같은 정지 파일인 `live_halt_shared` 등). 실전의 폴더 경로는 `settings`에도 `problems`에도 싣지 않고 변수의 이름으로 말한다. 실전의 자리를 받지 않았는데 실전의 매매 컨테이너가 있으면 `live_not_given`(`no`)이다. 이것 하나는 자리를 받지 않은 엔진에서도 본다. 지금 앱은 모르는 `code`도 `status`로 알리므로 고칠 것이 없다 |

**긴급 정지의 답.** 위의 칸들은 모의의 것이고 `accounts`가 는다.

```json
{"status": "ok", "stopped": true, "already_halted": false, "halt": {"halted_at": "2027-03-05T00:20:00+00:00", "reason": "desktop: 화면에서 정지"},
 "accounts": {"paper": {"stopped": true, "already_halted": false, "code": null},
              "live": {"stopped": true, "already_halted": false, "code": null}}}
```

- 200은 **두 계좌가 모두 멈춘 것을 확인했을 때만**이다. 한쪽이 실패해도 다른 쪽은 멈춘다. 쓴 뒤 정지 파일이 정말 있는지 다시 본 것만 멈춘 것이다.
- 하나라도 아니면 500이고, `error` 옆에 `accounts`가 함께 있다. **모의가 멈추지 못한 것과 실전만 멈추지 못한 것은 코드가 다르다.** 지금 앱은 `stop_not_applied`에 모의를 멈추는 명령을 안내하므로, 실전만 실패한 때 그 코드를 주면 이미 멈춘 모의를 다시 멈추라고 하게 된다. 새 코드는 지금 앱이 "정지되지 않았을 수 있다"로 보인다. 개발용 앱은 엔진의 글을 덧붙이지만 **설치한 앱은 글 없이 코드만 보인다.**

| 모의 | 실전 | `error.code` | `accounts.live.stopped` |
| --- | --- | --- | --- |
| 멈춤 | 멈춤 | 없음(200) | `true` |
| 멈춤 | 정지 파일을 쓰지 못함, 모의와 같은 정지 파일 | `stop_live_not_applied`(새것) | `false` |
| 멈춤 | 정지의 자리를 모름(변수가 없거나 틀림, 폴더가 없음) | `stop_live_unknown`(새것) | **`null`** |
| 멈춤 | 3초 안에 끝나지 않음 | `stop_unconfirmed`(새것) | `null` |
| 정지 파일을 쓰지 못함, 자리를 모름 | 무엇이든 | `stop_not_applied`(지금 그대로) | 실전의 결과 |
| 설정이 망가짐 | 멈춤 | `stop_failed_settings_broken`(지금 그대로) | `true` |
| 설정이 망가짐 | 그 밖 | `stop_not_applied`. 앞의 코드는 "주문이 거부되고 있다"는 뜻인데 실전은 그렇지 않다 | 실전의 결과 |
| 3초 안에 끝나지 않음 | 무엇이든 | `stop_unconfirmed`. 모의의 `stopped`가 `null`이다 | 실전의 결과 |

```json
{"error": {"code": "stop_live_not_applied", "message": "모의는 멈췄지만 실전은 멈추지 못했다. 실전의 주문이 나갈 수 있다. 텔레그램에서 /halt를 보내거나 증권사 앱에서 막는다."},
 "accounts": {"paper": {"stopped": true, "already_halted": false, "code": null},
              "live": {"stopped": false, "already_halted": null, "code": "stop_live_not_applied"}}}
```

- **전부터 있던 `stop_not_applied`와 `stop_failed_settings_broken`에도 `accounts`가 붙는다.** 이 둘은 늘 **모의가** 멈추지 못했다는 뜻이고, 실전이 멈췄는지는 `accounts.live`로 본다. 아래는 모의만 실패한 답이다.

```json
{"error": {"code": "stop_not_applied", "message": "모의를 멈추지 못했다. 모의의 주문이 나갈 수 있다. 실전은 멈췄다."},
 "accounts": {"paper": {"stopped": false, "already_halted": null, "code": "stop_not_applied"},
              "live": {"stopped": true, "already_halted": false, "code": null}}}
```

- `accounts`의 `code`는 그 계좌만의 까닭이다. `error.message`는 그대로 보일 수 있는 쉬운 한국어다.

| `accounts.*.code` | 계좌 | `stopped` | 뜻 |
| --- | --- | --- | --- |
| `null` | 둘 다 | `true` | 멈춤을 확인함 |
| `stop_not_applied` | 모의 | `false` | 정지 파일을 쓰지 못했거나 그 자리를 모름 |
| `stop_failed_settings_broken` | 모의 | `false` | 한도 파일이 망가져 정지 파일의 자리를 모름 |
| `stop_live_not_applied` | 실전 | `false` | 정지 파일을 쓰지 못함 |
| `halt_file_shared` | 실전 | `false` | 두 계좌의 정지 파일이 같은 파일 |
| `stop_live_unknown` | 실전 | `null` | 정지 폴더의 변수를 받지 않았거나, 틀렸거나, 폴더가 없음 |
| `stop_unconfirmed` | 둘 다 | `null` | 3초 안에 끝나지 않음 |

- **두 정지 파일이 링크를 풀어 같은 파일이면** 한 번만 쓰고, 모의는 `true`, 실전은 `false`와 `halt_file_shared`, 전체는 `stop_live_not_applied`다. 지금은 함께 멈추지만 모의를 풀 때 실전도 함께 풀리기 때문이다. 텔레그램의 답([14.9](Deploy.md#149-실전의-창구켤-때만))과 같다.
- **정지는 다른 경로와 스레드를 나눠 쓰지 않는다.** 계좌마다 정지만 하는 스레드를 하나씩 둔다. 느린 읽기가 공용 스레드를 다 차지해도 정지는 바로 시작하고, 정지가 디스크에서 멈춰도 다른 경로와 다른 계좌의 정지는 돈다. 누른 때부터 3초까지 기다린다(앱의 요청 제한이 5초다).
- **늦은 정지는 쌓이지 않는다.** 앞의 정지가 아직 끝나지 않았는데 또 누르면 스레드를 더 만들지 않고, 앞의 것이 끝난 뒤 **새로 한 번** 할 것을 하나만 걸어 둔다. 기다리는 요청은 모두 그 하나의 결과를 받는다. 앞의 결과를 이번 답으로 쓰지 않는 까닭은 그 사이에 누가 풀었을 수 있어서다. 답한 뒤 늦게 끝난 결과는 로그에 남고 `safety`의 `halted`로 보인다.
- 실전의 정지는 `HALT` 하나만 쓴다. 한도 파일을 읽지 않으므로 그것이 망가져도 건다.
- **답에 `accounts`가 없으면**(옛 엔진이거나 실전의 자리를 받지 않음) 이 엔진은 실전을 건드리지 않았다. **200이면** 모의만 멈춘 것이다. **500이면 모의도 멈추지 못한 것이다**(`stop_not_applied`, `stop_failed_settings_broken`). 그 밖의 코드(`internal` 등)는 모의도 멈췄는지 모른다. 새 화면은 셋을 다르게 말한다.

**자동 투자를 끈 답.** 200은 끄려던 계좌가 모두 꺼진 것을 확인했을 때만이다. 켜기의 200에도 `accounts`가 있고 실전은 지금 상태다(켜지지 않는다). 첫째는 끄기, 둘째는 켜기의 200이다.

```json
{"enabled": false, "changed_at": "2027-03-05T00:20:00+00:00", "changed_by": "app", "reason": null, "problem": null,
 "accounts": {"paper": {"enabled": false, "code": null}, "live": {"enabled": false, "code": null}}}
```

```json
{"enabled": true, "changed_at": "2027-03-05T06:40:00+00:00", "changed_by": "app", "reason": null, "problem": null,
 "accounts": {"paper": {"enabled": true, "code": null}, "live": {"enabled": false, "code": null}}}
```

실전만 끄지 못한 답이다.

```json
{"error": {"code": "auto_trading_partial", "message": "모의는 껐지만 실전은 끄지 못했다. 텔레그램에서 /auto off 실전을 보낸다."},
 "accounts": {"paper": {"enabled": false, "code": null}, "live": {"enabled": true, "code": "auto_trading_unwritable"}}}
```

| 모의 | 실전 | 답 |
| --- | --- | --- |
| 꺼짐 | 꺼짐 | 200 |
| 꺼짐 | 쓰지 못함, 폴더를 모르거나 실전의 것이 아님 | 500 **`auto_trading_partial`**(새것)과 `accounts`. 실전의 `enabled`는 읽은 값이고 모르면 `null`이다 |
| 쓰지 못함 | 무엇이든 | 500 `auto_trading_unwritable`(지금 그대로)과 `accounts`. 이 코드는 늘 **모의의** 실패이고, 실전이 꺼졌는지는 `accounts.live`로 본다 |

| `accounts.*.code` | 계좌 | `enabled` | 뜻 |
| --- | --- | --- | --- |
| `null` | 둘 다 | 참, 거짓 | 탈 없음. 켜기의 답에서 실전은 읽은 값이다 |
| `auto_trading_unwritable` | 둘 다 | 읽은 값, 모르면 `null` | 스위치 파일을 쓰지 못함 |
| `account_not_configured` | 실전 | `null` | 실전 계좌 폴더의 변수를 받지 않음(다른 실전 변수만 받음) |
| `account_folder_wrong` | 실전 | `null` | 폴더가 없거나, 볼 수 없거나, 실전의 것이 아님 |

- 켜기는 실전을 바꾸지 않으므로 실전의 `code`가 있어도 200이다. 409와 400에는 `accounts`가 없다. 아무것도 바꾸지 않았다. 끄기의 답에 `accounts`가 없으면 실전은 건드리지 않은 것이다.

- 실전만 실패한 것을 `auto_trading_unwritable`로 답하지 않는다. 지금 앱은 그 코드를 "켜지 않았다. 상태는 그대로다"로 바꿔 보이는데, 모의는 이미 꺼졌다. 모르는 코드면 "자동 투자를 바꾸지 못했다(코드)"를 보이고 상태를 다시 읽는다.
- **지금 앱의 한계: 모의가 이미 꺼져 있으면 지금 앱으로는 실전을 끌 수 없다.** 모의의 상태만 보고 켜기 단추만 내기 때문이다. 그때는 텔레그램의 `/auto off 실전`이나 컴퓨터의 `auto off`로 끈다. 새 화면은 모의가 꺼져 있어도 `PUT /v1/auto-trading`의 끄기를 보내 두 계좌를 함께 끈다(2.31.9). 그래서 실전의 자리를 주기 앞에 앱을 먼저 고친다(2.31.8).

#### 2.31.6 거절하는 것

| 요청 | 답 |
| --- | --- |
| 실전의 자동 투자 켜기 | 409 `live_account`. 계좌 폴더의 자리가 없거나 기록이 깨져도 먼저 이 답이다 |
| 주문, 취소, 승인의 답, 정지 풀기, 스스로 잠근 것 풀기, 허가 만들기와 없애기, 한도 고치기, 묶음 바꾸기 | 경로가 없다(404 `not_found`, 읽는 주소에 다른 방법으로 부르면 405) |
| 실전 주문용 키(`KIS_LIVE_ORDER_*`)의 넣기, 바꾸기, 지우기 | 404 `unknown_key`(2.16, 지금 그대로) |
| 모르는 계좌의 이름 | 404 `unknown_account` |
| 실전 계좌 폴더의 변수를 받지 않음(`safety`는 변수를 하나도 받지 않은 때만) | 503 `account_not_configured`. 글은 변수의 이름만 |

- 시험이 앱의 경로를 모두 훑어, 바꾸는 방법(`POST`, `PUT`, `DELETE`)의 목록이 정한 것과 같은지 본다. 새 쓰기 경로가 슬쩍 늘면 실패한다.
- **키 화면은 바꾸지 않는다.** 실전 주문용 키가 들어 있는지도 보이지 않는다. 목록에 더하면 지금 앱이 `mode`가 `live`인 키를 "실전 키 · 시세에만 씀" 묶음에 보이고 넣기 단추까지 단다. [SPLIT_FILES](../../../src/roboframework/api/keys.py#SPLIT_FILES)에도 실전 매매의 파일을 더하지 않는다. 더하면 키를 바꾼 답의 명령이 기존 보관소에서 실전의 키를 옮기라고 말하게 된다. 그 키는 기존 보관소에 있으면 안 된다. 두 곳에 `KIS_LIVE_ORDER_`가 없음을 시험으로 둔다.
- **싣지 않는 것**: 계좌번호와 그 끝자리, 키, 토큰, 허가의 `account_check`·`image`·`confirmed`·`reason`. `lock.message`, 실전의 `halt.reason`과 스위치의 `reason`은 계좌번호와 키 꼴을 가린 뒤에([clean_line](Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음)) 준다. 로그에는 계좌의 이름과 코드만 적는다.
- **실전의 답에는 폴더와 파일의 전체 경로를 싣지 않는다.** 파일의 이름이나 변수의 이름만 쓴다. 한도 파일을 읽지 못한 오류([load_settings](EngineRisk.md#33-설정-읽기))의 글에는 경로가 들어 있으므로 그대로 옮기지 않고 까닭의 종류만 적는다. 모의의 답에는 지금 경로가 나오는 곳이 있고(2.6의 `problem`, 2.14의 `reaches`의 명령, 2.30의 `settings`와 `problems`) 이 설계에서는 바꾸지 않는다.

#### 2.31.7 화면

| 꼭 보일 것 | 두지 않을 것 | 앱 담당이 정할 것 |
| --- | --- | --- |
| 지금 보는 계좌. 답의 `account`가 고른 것과 다르면 보이지 않음 | 실전의 켜기, 주문, 승인 단추(엔진에 길이 없음) | 계좌를 고르는 칸의 모양과 자리, 처음에 보일 계좌, 둘을 나란히 볼지 |
| 스스로 잠긴 때와 까닭, "컴퓨터의 `live clear`로만 풀린다" | 정지 풀기, 잠금 풀기, 허가 만들기와 없애기 | 색과 크기, 잠기지 않은 날에 그 칸을 보일지 |
| 오늘의 물음과 만료되는 때, "답은 텔레그램에서만 한다" | 앱에서 답하는 칸 | 남은 때를 세는 법, 메뉴의 표시 |
| 모름은 모름으로. `null`을 꺼짐, 0, 정상으로 바꾸지 않음 | "지금 주문할 수 있음", "안전함" 같은 말 | 모름의 글과 색 |
| 정지와 자동 투자 끄기를 누르기 앞에 "두 계좌 모두", 결과는 계좌마다 | 정지할 계좌를 고르는 칸 | 확인 칸의 배치, 한 계좌만 끄는 단추를 둘지 |
| 엔진이 받지 않은 실전(`not_given`)은 "이 엔진은 실전을 모른다" | "실전이 꺼져 있다", 실전 주문용 키를 넣는 칸 | 실전의 설정이 없을 때 고르는 칸을 숨길지 |

#### 2.31.8 판과 차례

`api_version`은 **1 그대로다.** 새 화면은 `GET /v1/accounts`가 404이면 옛 엔진으로 보고 모의만 보인다.

| 판을 올리지 않는 것(이 설계의 모두) | 올려야 하는 것(하지 않는다) |
| --- | --- |
| 새 경로, 답에 칸을 더하기, 지금 앱이 "그 밖"으로 다루는 새 `code`(`stop_live_not_applied`, `stop_live_unknown`, `stop_unconfirmed`, `auto_trading_partial`), 전부터 적어 둔 모양으로 `now.live`를 채우기 | 계좌를 주지 않은 주소의 뜻을 바꾸기, 칸을 빼거나 이름을 바꾸기, 한쪽만 멈춘 정지를 200으로 답하기, 실전을 켜는 길을 여는 것 |

1. 엔진을 먼저 배포한다. 실전의 자리는 주지 않는다. 지금 앱에는 아무 일도 없다.
2. 앱이 새 주소를 쓰게 고친다.
3. 실전을 준비할 때 자리를 준다. 옛 앱이 붙어도 깨지지 않지만 실전을 보여 주지 않고, 모의가 꺼져 있으면 실전을 끌 수 없으므로 2를 먼저 한다. 자리는 여섯을 함께 준다.

**시험할 것**: 자리를 주지 않은 앱의 답이 경로마다 앞의 파일과 바이트까지 같음(정지와 스위치의 결과 파일도), 자리를 하나씩 빼고 틀리게 하고 모의의 폴더를 가리키게 함, 정지와 끄기의 표의 줄마다 하나, 느린 정지를 열 번 눌러도 스레드가 계좌마다 하나이고 다른 경로가 바로 답함, 두 정지 파일이 같은 파일일 때, 정지 폴더가 없을 때의 `halted`, 한도 파일이 망가진 실전의 정지, 잠금 파일의 네 상태, 답과 로그에 지어낸 계좌번호·키·확인값과 실전의 폴더 경로가 없음.

#### 2.31.9 앱 담당의 물음에 정한 것

앱 담당이 2.31을 읽고 물은 것이다(2026-12-27). 앞의 글과 다르면 이것이 맞다. 엔진을 만들 때 앞의 절에 합친다.

1. **끄기의 주소.** 두 계좌를 함께 끄는 것은 `PUT /v1/auto-trading`에 `{"enabled": false}`를 **한 번** 보내는 것이다. 모의가 이미 꺼져 있어도 보낼 수 있고 실전에 닿는다. `PUT /v1/accounts/{account}/auto-trading`은 그 계좌만 바꾼다. 켜기는 모의만 된다.
2. **닿았는지를 계좌와 동작마다 준다.** 실전의 자리를 하나라도 받은 엔진의 `engine-check`에 `accounts`를 더한다. `halt`는 긴급 정지의 파일을, `auto_trading`은 스위치의 파일을 그 계좌의 매매 서비스와 같이 보는지다. `status`는 `same`, `different`, `unknown`이고 까닭은 `code`다. 매매 컨테이너가 없거나 볼 수 없으면 `unknown`이다. 이것은 **자리가 같은지**이고, 누른 정지가 써졌는지는 정지의 답의 `accounts.*.stopped`다. 둘을 따로 보인다.

```json
{"accounts": {"paper": {"halt": {"status": "same", "code": null}, "auto_trading": {"status": "same", "code": null}},
              "live": {"halt": {"status": "same", "code": null}, "auto_trading": {"status": "unknown", "code": "live_trading_missing"}}}}
```

3. **`today`는 `not_given`일 때만 503이다.** 실전의 변수를 하나라도 받았으면 계좌 폴더가 없어도 200 `broken`이고, `question`·`order`·`lock`의 `state`는 `null`, `permit`은 읽은 그대로다. 잔고와 주문 같은 다른 경로는 앞대로 503이다.
   - `day`는 엔진이 답한 때의 **한국 날짜**다. 하루 상태 파일의 날짜가 `day`와 다르면(전날 파일) 아직 없는 것으로 본다: `status`는 `empty`, `question.state`는 `not_asked`, `order.state`는 `not_yet`이다. `lock`은 날짜와 상관없이 지금 잠겼는지다.
   - `as_of`는 엔진이 답을 만든 시각이다. 남은 때는 `expires_at - as_of`에서 답을 받은 뒤 흐른 때를 빼서 센다. 앱의 시계와 견주지 않는다.
4. **실전의 폴더라고 보는 기준.** 쓰기는 아래를 모두 지날 때만 한다. 하나라도 아니거나 확인할 수 없으면 쓰지 않고 거절한다(`auto_trading_unwritable`, `accounts`에서는 `account_folder_wrong`).
   - 링크를 모두 푼 자리가 모의의 계좌 폴더와 같지 않고, 그 안이나 바깥도 아니다.
   - `account.json`이 보통 파일이고 읽을 수 있으며 실전 계좌의 것이다. 모의의 폴더에는 이 파일이 없다.
   - 주문 기록을 읽을 수 있고 받아들이기가 있으면 마지막 것이 실전이다. **기록이 아직 없거나 깨진 것은 막지 않는다.** 앞의 둘로 확인했으면 끌 수 있다.
   - 스위치 파일이 링크면 읽거나 쓰지 않는다. API는 스위치 모듈에서 링크를 거절하는 읽기와 쓰기를 쓴다. 읽기는 모름, 끄기는 실패로 답한다.
5. **`account` 칸.** `/v1/accounts/{account}/…`의 200에는 `ok`, `empty`, `broken` 모두 늘 있다. 그 주소의 오류(503, 500, 409)에도 `error` 옆에 `account`를 준다. 다만 계좌를 알기 앞의 오류(401, 404 `not_found`와 `unknown_account`, 405, `internal`)에는 없을 수 있다. 앱은 **보낸 요청의 계좌를 기억해** 견주고, 답에 `account`가 있는데 다르면 버린다. 없으면 보낸 요청의 계좌의 오류로 본다.

### 2.32 POST /v1/accounts/{account}/transfers

입출금을 주문 기록(`transfer` 줄)에 남긴다(I126). [TransferRoutes](../../../src/roboframework/api/transfers.py#TransferRoutes)의 [attach](../../../src/roboframework/api/transfers.py#TransferRoutes.attach)가 경로를 단다. 증권사는 호출하지 않고 `OrderJournal.lock()` 아래 `record_transfer`만 부른다.

- **경로**: `account`는 `paper` 또는 `live`다. 그 밖은 `404 not_found`다.
- **요청 본문** (JSON 객체, 허용 키는 `amount`, `note`만):
  - `amount` (필수): 0이 아닌 유한한 십진 문자열(`"1000000"` 또는 `"-500000"`). 입금은 양수, 출금은 음수다. 숫자·불리언·쉼표·공백은 거절한다(`400 invalid_request`).
  - `note` (선택, 기본 `""`): 최대 200자 문자열, 제어 문자(`\n`, `\r`, `\x00` 등) 및 `[자동보정]` 접두사 거절.
- **응답 (`201`)**:

```json
{
  "status": "ok",
  "account": "paper",
  "amount": "1000000",
  "note": "입금",
  "recorded_at": "2027-01-01T09:00:00+00:00"
}
```

- **중복 방지 헤더** (선택): `Idempotency-Key` (`[A-Za-z0-9._-]{1,64}`). 같은 키로 같은 `amount`·`note`를 다시 보내면 장부에 중복 줄을 쓰지 않고 `200`(`duplicate: true`, 원래 `recorded_at`)으로 답한다. 같은 키로 다른 `amount`나 `note`를 보내면 `409 idempotency_conflict`다.
- **오류**: `400 invalid_request`, `404 not_found`, `409 not_adopted`(아직 받아들이지 않은 계좌), `409 idempotency_conflict`, `409 wrong_account`(다른 계좌의 폴더 또는 다른 계좌의 기록), `409 journal_locked`, `500 journal_error`, `500 transfer_unwritable`, `503 not_configured`(모의 폴더 없음), `503 account_not_configured`(실전 폴더 미설정).

## 3. 공통 규칙

### 3.1 인증

- 모든 요청의 `Host` 헤더는 로컬 주소(`127.0.0.1`, `localhost`, `[::1]`, 포트는 붙어도 됨, 대소문자 무관)여야 한다. 아니면 토큰을 보기 전에 HTTP 400 `bad_host`다. 다른 사이트가 자기 이름을 127.0.0.1로 돌려 브라우저로 부르는 일(DNS rebinding)을 한 번 더 막는다.
- Host와 토큰의 확인은 순수 ASGI 미들웨어로 한다. Starlette의 `BaseHTTPMiddleware`(`@app.middleware("http")`)는 경로가 연결이 끊긴 것을 알 수 없게 만들어 2.17의 자식 끝내기를 막는다. 경로에서 새어 나온 예외는 응답을 시작하기 전이면 500 `internal`(예외의 종류만)이다.
- 모든 경로가 `Authorization: Bearer <토큰>` 헤더를 요구한다. 토큰은 엔진 API가 켤 때 새로 만들어 토큰 파일에 쓴다(권한 600, 같은 폴더의 임시 파일에 써서 이름을 바꿈). 데스크톱의 주 프로세스가 이 파일을 읽는다. 다시 켜면 토큰이 바뀐다.
- 토큰 파일은 기본 `<계좌 폴더>/api/token`이고 `--token-file`로 바꾼다. 토큰은 32바이트 난수의 URL 안전 글(`secrets.token_urlsafe(32)`)이다.
- 헤더가 없거나 틀리면 HTTP 401 `unauthorized`다. 견줄 때 `hmac.compare_digest`로 견준다.
- 토큰은 응답, 로그, 오류 글에 넣지 않는다. 접근 로그(uvicorn)는 끈다.

### 3.2 오류 모양

자료의 없음·깨짐은 오류가 아니다(1절). HTTP 오류는 아래뿐이고 본문은 늘 같은 모양이다.

```json
{"error": {"code": "bad_request", "message": "from must be YYYY-MM-DD"}}
```

| HTTP | `code` | 때 |
| --- | --- | --- |
| 400 | `bad_host` | `Host`가 로컬 주소가 아님(3.1) |
| 400~503 | 2.12의 코드 | 로그인 경로의 실패(2.12) |
| 400~500 | 2.16의 코드 | 키 경로의 실패(2.16) |
| 400~504 | 2.18의 코드 | 모델 관리 경로의 실패(2.18) |
| 400~503 | 2.20의 코드 | 자동 투자 스위치 경로의 실패(2.20) |
| 400~504 | 2.25의 코드 | Docker 정리 경로의 실패(2.25) |
| 400~504 | 2.27의 코드 | 에이전트 경로의 실패(2.27) |
| 400 | `bad_request` | `from`·`to`가 정확히 `YYYY-MM-DD`가 아니거나(`20261224`, `2026-W52-1`, 시각이 붙은 글도 거부) 2000-01-01~2100-12-31 밖임(`0001-01-01` 포함), `from`이 `to`보다 늦음, 기간이 400일을 넘음, `reason`이 글이 아니거나 200자를 넘음, 본문이 JSON이 아님 |
| 401 | `unauthorized` | 토큰이 없거나 틀림 |
| 404 | `not_found` | 없는 경로 |
| 405 | `method_not_allowed` | 경로는 있는데 방법이 다름 |
| 500 | `stop_failed_settings_broken` | 설정이 망가져 정지를 켜지 못함. 주문은 설정이 망가진 동안 거부됨(2.7) |
| 500 | `stop_not_applied` | 정지를 켜지 못함. 주문이 계속 나갈 수 있음(2.7) |
| 500 | `internal` | 그 밖의 프로그램 오류. 글은 예외의 종류만 담는다. |

### 3.3 자료의 상태

읽기 응답(2.2~2.6)은 모두 `status`, `as_of`, `problem`을 갖는다.

| `status` | 뜻 |
| --- | --- |
| `ok` | 읽었다 |
| `empty` | 자료가 아직 없다(파일이 없음, 기간 안에 없음). `problem`은 `null` |
| `broken` | 자료를 읽을 수 없다(JSON이 아님, 모양이 틀림, 설정이 없음). `problem`에 까닭이 있고 값은 빈 응답과 같다 |

- 주문 기록 줄 하나가 깨졌으면 그 기록을 쓰는 응답(2.2, 2.4, 2.5, 2.6의 `used`) 모두가 `broken`이다. 깨진 기록에서 일부만 보여 주면 틀린 값을 믿게 되기 때문이다. 깨짐은 JSON이 아닌 줄과, JSON이지만 모양이 틀린 줄(모르는 종류, 빠지거나 틀린 값)이다. 모양은 매매 회차가 기록을 읽는 것과 같은 규칙([view_records](EngineTrading.md#34-기록-읽기))으로 본다. 그래서 회차가 멈출 기록이면 API도 `broken`이다.
- 쓰는 중에 끊긴 마지막 줄 하나(줄바꿈으로 끝나지 않은 꼬리)는 깨짐으로 보지 않고 뺀다. 줄마다 따로 UTF-8로 풀므로 한글 글자 중간에서 끊긴 꼬리도 뺀다.
- `problem`의 글에는 파일 이름과 까닭만 넣고 파일 내용, 키, 계좌번호를 넣지 않는다.

## 4. 켜기

[roboframework.api](../../../src/roboframework/api/__init__.py)에 있다. [create_app](../../../src/roboframework/api/app.py#create_app)`(settings: ApiSettings, *, token: str, clock=None, accounts_http=None, lookup=None, models=None, docker_cleanup=None, agents=None, fill_compare=None, engine_check=None) -> FastAPI`가 앱을 만들고(`engine_check`는 테스트가 가짜 `check`를 넣는 자리, 2.30)(`docker_cleanup`은 테스트가 가짜 도구 명령을 넣는 자리, 2.21, `agents`는 미리 만든 `AgentRoutes`, 2.26)(`accounts_http`·`lookup`은 회원 계정 연결의 HTTP 함수와 키 읽기, `models`는 미리 만든 `ModelRoutes`. 테스트가 가짜를 넣는 자리), [main](../../../src/roboframework/api/cli.py#main)`(argv=None, *, environ=None) -> int`가 `python -m roboframework.api`([진입점](../../../src/roboframework/api/__main__.py))를 실행한다.

```sh
uv run --extra api --env-file .env python -m roboframework.api [--port 8731] [--host 127.0.0.1] [--token-file PATH]
```

[ApiSettings](../../../src/roboframework/api/settings.py#ApiSettings)`.from_env(environ)`가 읽는 환경 변수:

| 환경 변수 | 필요 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_TRADING_DIR` | 꼭 | 계좌 폴더([주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더)). 주문 기록을 읽는다. |
| `ROBOFRAMEWORK_RISK_SETTINGS` | 없으면 2.6이 `broken`, 2.7이 `stop_not_applied` | 위험 관리 설정 파일 |
| `ROBOFRAMEWORK_TARGETS_DIR` | 없으면 2.3이 `empty` | 목표 폴더 |
| `ROBOFRAMEWORK_DATA_DIR` | 없으면 현재가는 회차의 가격, 종목 이름은 `null` | 데이터 폴더(저장 일봉, 종목 마스터) |
| `SUPABASE_URL` | 없으면 2.8이 `not_configured`, 2.9~2.11이 `not_configured` | Supabase 프로젝트 주소. 공개 키는 키 보관소의 `SUPABASE_PUBLISHABLE_KEY`([키 보관 설계](EngineSecrets.md))다. |
| `ROBOFRAMEWORK_SECRETS_FILE`, `ROBOFRAMEWORK_SECRETS_KEY_FILE` | 없으면 XDG 기본 경로 | 키 보관소와 열쇠 파일([키 보관 설계 3.1](EngineSecrets.md#31-경로)). 2.13~2.15가 쓴다. |
| `ROBOFRAMEWORK_JOURNAL_DIR` | 없으면 2.17이 `not_configured` | 예측 시도 기록 폴더([실험 설계 5.7](Experiments.md#57-모델-관리-화면이-읽을-자료)) |
| `ROBOFRAMEWORK_ALLOCATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR`, `ROBOFRAMEWORK_ALLOCATION_TRIAL` | 없으면 2.17의 기본값 | 운용 시도 기록 폴더, 홀드아웃 장부 폴더, 매매 서비스에 설정한 운용 시도 번호 |
| `ROBOFRAMEWORK_RESEARCH_SETTINGS`, `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR` | 없으면 2.17.1의 그 칸이 모름(`null`) | 연구 설정 파일, 1층과 2층의 확인 장부 폴더. 2.17.1만 읽는다 |
| `ROBOFRAMEWORK_AGENTS_DIR` | 없으면 2.26이 `not_configured` | 에이전트 폴더(EngineAgents.md 2.3) |
| `ROBOFRAMEWORK_ENGINE_ENV_FILE` | 없으면 2.30이 `unknown`(`not_started_by_run`) | 띄울 때 쓴 환경 변수 파일의 절대 경로. `engine-api run`이 넘긴다([컨테이너 배치 설계 19.4](Deploy.md#194-폴더가-같은지-앱이-묻는-길)). 사람이 정하지 않는다 |
| `ROBOFRAMEWORK_SUPABASE_SESSION` | 없으면 계좌 폴더의 `supabase_session.json` | 세션 파일(매매 서비스와 같은 규칙, [AccountPaths.session_file](EngineTrading.md#8-계좌-폴더)) |

- **매매 컨테이너와 같은 것을 가리킨다.** 계좌 폴더, 위험 관리 설정, 목표 폴더는 매매 서비스([컨테이너 배치 설계](Deploy.md))가 쓰는 바로 그 폴더와 파일이어야 한다(컨테이너 안의 경로가 아니라 같은 곳을 가리키는 이 컴퓨터의 경로). 다르면 화면이 엉뚱한 계좌와 목표를 보여 주고, 무엇보다 긴급 정지(2.7)가 매매 서비스가 보지 않는 정지 파일을 만들어 **정지가 걸리지 않는다**. 정지 파일은 설정 파일의 `halt_file`(없으면 설정 파일 옆 `HALT`, [위험 관리 설계 5절](EngineRisk.md#5-긴급-정지))이므로 같은 설정 파일을 써야 같은 정지 파일이 된다.

- `--host`는 `127.0.0.1`, `::1`, `localhost`만 받는다. 다른 주소는 2로 끝난다(밖에서 부를 수 없게, S51).
- 켤 때 토큰 파일 옆의 잠금 파일(`<토큰 파일>.lock`)을 잡는다(`flock`, 기다리지 않음). 같은 토큰 파일을 쓰는 API가 이미 떠 있으면(포트가 달라도) 토큰 파일을 덮지도 지우지도 않고 3으로 끝난다. 잠금은 프로세스가 끝나면 운영체제가 풀므로 죽은 API가 남긴 잠금 파일은 막지 않는다.
- 그다음 주소와 포트에 묶을 수 있는지 보고, 남이 쓰고 있으면 토큰 파일을 쓰지 않고 4로 끝난다. 검사 뒤 uvicorn이 묶지 못해도 4다.
- 그다음 토큰 파일을 쓰고 주소와 토큰 파일 경로를 한 줄 출력한다(토큰은 출력하지 않는다). 끝낼 때(Ctrl+C, SIGTERM, 서버 오류) 토큰 파일이 아직 자기 토큰일 때만 지운다.

| 종료 코드 | 뜻 |
| --- | --- |
| 0 | 정상 종료 |
| 2 | 설정·인자 오류(계좌 폴더 없음, 상대 경로, 밖 주소) |
| 3 | 같은 토큰 파일을 쓰는 API가 이미 떠 있음 |
| 4 | 포트를 이미 누가 씀 |

## 5. 패키지 구조

```text
src/roboframework/api/
├── __init__.py    # create_app, ApiSettings를 다시 내보냄
├── settings.py    # 환경 변수와 경로
├── reading.py     # 주문 기록·목표·위험 관리 파일을 읽어 응답의 값을 만듦(잠그지 않음)
├── app.py         # FastAPI 앱, 인증, 오류 모양
├── auth.py        # 회원 로그인 경로(2.8~2.12)
├── keys.py        # 키 관리 경로(2.13~2.16)
├── models.py      # 모델 관리 경로(2.17~2.18)
├── models_worker.py # 모델 관리 자료를 읽는 자식 프로세스(2.17)
├── auto_trading.py # 자동 투자 스위치 경로(2.19~2.20)
├── docker_cleanup.py # Docker 정리 경로(2.21~2.25)
├── agents.py      # 에이전트 경로(2.26~2.27)
├── agents_worker.py # 에이전트 폴더를 읽고 결정·STOP을 쓰는 자식 프로세스(2.26)
├── fill_compare.py # 체결 견줌 경로(2.28~2.29)
├── fill_compare_worker.py # 주문 기록과 일봉을 읽어 견주는 자식 프로세스(2.28)
├── engine_check.py # 정지가 매매에 닿는지 묻는 경로(2.30)
├── transfers.py   # 입출금 기록 경로(2.32)
├── cli.py         # python -m roboframework.api
└── __main__.py    # 진입점
```

- [reading](../../../src/roboframework/api/reading.py)이 응답의 값을 만든다: [read_journal](../../../src/roboframework/api/reading.py#read_journal)(잠그지 않고 읽고 끊긴 마지막 줄을 뺌), [account](../../../src/roboframework/api/reading.py#account)와 [empty_account](../../../src/roboframework/api/reading.py#empty_account)(2.2), [targets_latest](../../../src/roboframework/api/reading.py#targets_latest)와 [empty_targets](../../../src/roboframework/api/reading.py#empty_targets)(2.3), [orders](../../../src/roboframework/api/reading.py#orders)(2.4), [history](../../../src/roboframework/api/reading.py#history)(2.5), [safety](../../../src/roboframework/api/reading.py#safety)와 [halt_info](../../../src/roboframework/api/reading.py#halt_info)(2.6, 2.7). 깨진 자료는 [BrokenData](../../../src/roboframework/api/reading.py#BrokenData)로 알리고 앱이 `broken`으로 바꾼다. 금액은 [plain](../../../src/roboframework/api/reading.py#plain)이 꼬리 0 없는 글로 바꾼다.
- 토큰 파일은 [write_token](../../../src/roboframework/api/cli.py#write_token)이 쓴다(3.1).
- 의존성: `fastapi`, `uvicorn`(R67). 테스트는 FastAPI의 `TestClient`(`httpx`)를 쓴다.
- 모델 관리 경로는 [models](../../../src/roboframework/api/models.py)와 자식 프로세스 [models_worker](../../../src/roboframework/api/models_worker.py)에 있다(2.17).
- Docker 정리 경로는 [docker_cleanup](../../../src/roboframework/api/docker_cleanup.py)에 있다. [DockerCleanupRoutes](../../../src/roboframework/api/docker_cleanup.py#DockerCleanupRoutes)가 2.21~2.24를 단다. 설정·기록 파일은 `roboframework.services.docker_cleanup`의 `CleanupPaths`, `CleanupSettings`, `load_settings`, `save_settings`, `CleanupLog`로 읽고 쓰고, docker와 systemctl이 드는 일(미리 보기, 정리, 예약)은 `python -m roboframework.services docker-cleanup <action> --json`을 새 프로세스로 부른다. 그 도구는 고치지 않는다.
- 자동 투자 스위치 경로는 [auto_trading](../../../src/roboframework/api/auto_trading.py)에 있다. [AutoTradingRoutes](../../../src/roboframework/api/auto_trading.py#AutoTradingRoutes)가 2.19~2.20을 달고, 저장과 읽기는 `roboframework.trading.auto_switch`를 그대로 쓴다.
- 키 경로는 [keys](../../../src/roboframework/api/keys.py)에 있다. [KeyRoutes](../../../src/roboframework/api/keys.py#KeyRoutes)가 2.13~2.15를 달고, [KEYS](../../../src/roboframework/api/keys.py#KEYS)가 정한 이름과 쓰임, [SPLIT_FILES](../../../src/roboframework/api/keys.py#SPLIT_FILES)가 서비스마다 나눈 파일과 이름이다. 보관소는 `roboframework.secrets`의 `SecretStore`를 그대로 쓴다.
- 로그인 경로는 [auth](../../../src/roboframework/api/auth.py)에 있다. [AuthRoutes](../../../src/roboframework/api/auth.py#AuthRoutes)가 2.8~2.11을 앱에 달고, [mask_email](../../../src/roboframework/api/auth.py#mask_email)이 이메일을 가린다. 회원 계정 연결은 [SupabaseAuth](Connectors.md#91-만들기)를 그대로 쓰고 계좌 폴더의 회원은 [주문 구성 요소의 owner](EngineTrading.md#977-계좌-폴더의-회원)를 쓴다.
- `roboframework.api`는 `roboframework.accounts`(회원 계정), `roboframework.trading`의 기록 읽기, `roboframework.risk`의 설정·긴급 정지, 종목 이름을 읽는 `roboframework.services.order_preview.read_names`(승인 메시지와 같은 길)를 가져온다. 증권사 연결(`roboframework.broker.kis`)과 `roboframework.llm`은 가져오지 않는다.

## 6. 테스트

`tests/unit/roboframework/api/`에 둔다. 외부 API를 부르지 않고 FastAPI의 `TestClient`로 앱을 부른다. 기록은 pytest의 임시 폴더에 가짜 증권사로 돌린 회차로 만든다. [conftest](../../../tests/unit/roboframework/api/conftest.py)의 [engine](../../../tests/unit/roboframework/api/conftest.py#engine) 픽스처가 계좌 폴더, 위험 관리 설정, 목표 폴더와 앱을 만들고, [FakeBroker](../../../tests/unit/roboframework/api/conftest.py#FakeBroker)는 주문을 받기만 하며 [fill_all](../../../tests/unit/roboframework/api/conftest.py#FakeBroker.fill_all)을 불러야 체결한다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [api/test_app](../../../tests/unit/roboframework/api/test_app.py) | [2. 응답 예시](#2-응답-예시)·[3. 공통 규칙](#3-공통-규칙): 경로마다 정상·빈 자료·깨진 자료의 응답, 토큰 없음과 틀림, 응답에 토큰·키·계좌번호가 없음, 기간 인자 오류, 정지가 실제로 정지 파일을 만들고 두 번 눌러도 됨, 설정이 없을 때의 정지 실패, 회차가 기록을 잠그고 쓰는 중에도 읽고 끊긴 마지막 줄을 뺌, 모양이 틀린 줄이면 account·orders·history가 broken, 한글 중간에서 끊긴 마지막 줄, 형식·범위 밖 날짜의 400, 로컬이 아닌 Host의 거부, 종목 마스터의 이름과 없을 때 null과 날이 바뀌면 다시 읽음 |
| [api/test_auth](../../../tests/unit/roboframework/api/test_auth.py) | [2.8~2.12 로그인](#28-get-v1authsession): 가짜 Supabase Auth로 로그인 상태, 가입(바로 로그인, 확인 메일), 로그인 성공, 틀린 비밀번호, 이미 있는 이메일, 연결 안 됨, 설정 없음, 다른 회원으로 로그인과 가입(세션 그대로), 로그아웃(회원 파일 그대로), 로그와 응답과 오류에 비밀번호·토큰·이메일 원문이 없음 |
| [api/test_models](../../../tests/unit/roboframework/api/test_models.py) | [2.17 모델 관리](#217-모델-관리읽기만): 목록(예측, 운용), 상세, 지금 쓰는 모델, 없는 번호, 깨진 기록, 설정 없음과 틀린 운용 시도 번호, 틀린 `kind`·번호, 시간 넘김, 느린 자식이 도는 동안 긴급 정지가 바로 답함, API 프로세스가 `roboframework.experiments`와 PyTorch를 올리지 않음. [2.17.1](#2171-실전-후보의-한눈-보기): 명령의 함수와 같은 JSON, 확인과 잠근 시험의 크기와 경로가 응답·오류·로그에 없음(세 층, `blocked`, `simple_rules`, `record_locked_test`, `unmatched_records`를 채워서), 지금 쓰는 것의 줄과 `in_use_number`, 문서의 예 넷이 진짜 응답과 같음, 정하지 않은 자리·없는 자리·깨진 장부, 틀린 변수에도 API가 뜸 |
| [api/test_keys](../../../tests/unit/roboframework/api/test_keys.py) | [2.13~2.16 키](#213-get-v1keys): 목록과 쓰임·모의·실전, 넣기·바꾸기·지우기, 보관소와 열쇠 파일 권한 600, 바꾼 때와 명령줄로 바꾼 뒤의 모름, 모르는 이름 거부, 틀린 값(제어 문자, 짝 없는 서로게이트, 너무 깊은 JSON, 아주 긴 숫자), 도는 회차와 죽은 회차의 구분, 깨진 보관소와 맞지 않는 열쇠, 매매 중과 받아들인 계좌의 거부, 값이 응답·오류·로그에 없음 |
| [api/test_auto_trading](../../../tests/unit/roboframework/api/test_auto_trading.py) | [2.19~2.20 자동 투자 스위치](#219-get-v1auto-trading): 파일 없음의 켜짐, 망가진 파일의 꺼짐과 까닭, 끄고 켜기와 바꾼 곳 `app`, 같은 상태의 200과 그대로인 `changed_at`, 켜도 긴급 정지가 남음, 실계좌에서 켜기의 409, 토큰 없음의 401(파일 그대로), 틀린 본문의 400, 쓰지 못함의 500, 계좌 폴더 없음의 503 |
| [api/test_docker_cleanup](../../../tests/unit/roboframework/api/test_docker_cleanup.py) | [2.21~2.25 Docker 정리](#221-get-v1docker-cleanup): 상태(기본값, 깨진 설정, 기록), docker가 없을 때의 상태와 미리 보기 503, 설정 바꾸기(모르는 키·틀린 값 400과 그대로인 파일, 켜기, 예약 실패면 꺼진 채 502, 깨진 설정의 끄기, 일부만 바꾸기 409), 지금 정리하기(202, 겹치면 409, 꺼져 있으면 409, 도는 동안 다른 경로가 바로 답함, 넘기는 환경 변수), 토큰. 도구는 가짜 명령이고 진짜 docker·systemctl과 진짜 설정 폴더를 쓰지 않는다 |
| [api/test_agents](../../../tests/unit/roboframework/api/test_agents.py) | [2.26 에이전트](#226-에이전트): 목록·일지·상태가 자식에서 읽혀 오고 읽기가 아무것도 만들지 않음, 상태의 `spent`(비용 기록의 자리가 있으면 쓴 원화, 없으면 오류의 종류), 성적표가 기록 없음·꺼짐·켜짐·깨짐을 가르고 아무것도 쓰지 않음(칸마다와 비용의 상태는 [agents/test_scoreboard_view](../../../tests/unit/roboframework/agents/test_scoreboard_view.py)), 없는 카드 404와 틀린 ID·`status`·`since`의 400, 결정은 결정 파일만 쓰고 카드 파일은 그대로, 틀린 본문 400, 멈춤과 다시 돎, 폴더를 정하지 않음 503, 보호할 자리와 겹침 500 `agents_refused`(쓰지 않음), 토큰 없음 401, 시간 넘김 504, API 프로세스가 `roboframework.agents`와 `roboframework.llm`을 올리지 않음 |
| [api/test_fill_compare](../../../tests/unit/roboframework/api/test_fill_compare.py) | [2.28 체결 견줌](#228-체결-견줌): 하루 문서와 줄의 `name`, 기본 날짜(회차가 있는 가장 늦은 날, 회차가 없으면 오늘의 `no_run`)와 기본 달, 한 달의 요약과 회차 없는 달, `no_run`·`no_bars`·`no_fills`가 서로 다른 200의 문서, 깨진 기록 500 `fill_compare_unreadable`, 일봉을 읽지 못함 500 `daily_bars_unreadable`, 종목 이름, 틀린 날짜·달 400, 데이터 폴더 없음 503, 토큰 없음 401, 오래 걸리는 견줌이 긴급 정지와 계좌 경로를 막지 않음, 시간 넘김 504, 답 없는 자식 500, 주문 기록이 바이트까지 그대로 |
| [api/test_engine_check](../../../tests/unit/roboframework/api/test_engine_check.py) | [2.30 정지가 닿는지](#230-get-v1engine-check): 가짜 `check`로 `same`의 조건을 하나씩 어긋나게 함, 네 경로의 `stale_settings`(한쪽만 빔, 링크는 같음), 모름의 까닭마다, 옛 `check`와 깨진 답, 시간 넘김과 끄기가 손자까지 끝냄, 함께 기다림과 담아 두지 않음, 도는 동안 정지가 바로 답함, 넘기는 환경 변수와 인자, 다른 변수의 글이 빠짐, 토큰 없음 401 |
| [api/test_cli](../../../tests/unit/roboframework/api/test_cli.py) | [4. 켜기](#4-켜기): 토큰 파일의 권한 600과 끝낼 때 지움, 밖 주소 거부, 환경 변수 없음, 두 번째 API(같은 포트·다른 포트)가 먼저 켠 토큰을 건드리지 않음, 자기 토큰일 때만 지움, 포트 충돌의 4 |
| [api/test_live_accounts](../../../tests/unit/roboframework/api/test_live_accounts.py) | [2.31 계좌 조회와 정지](#231-계좌를-고르는-경로): 모의 응답 호환, 변수 누락, 계좌 폴더 격리, 전날과 깨진 오늘 상태, 같은 정지 파일과 한쪽 실패, 모의가 이미 꺼진 날의 전체 끄기 |
| [api/test_transfers](../../../tests/unit/roboframework/api/test_transfers.py) | [2.32 입출금 기록](#232-post-v1accountsaccounttransfers): 모의·실전 입금·출금 기록, 숫자·불리언·0·제어 문자·모르는 키 400 거부, 다른 계좌 폴더 409 거부, 잠김 409 거부, 폴더 미설정 503, 토큰 없음 401 |
