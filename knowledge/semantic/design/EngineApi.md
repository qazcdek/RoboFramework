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
- `halted`: 참이면 엔진이 새 주문을 내지 않는다. `halt`: 정지 파일의 `halted_at`과 `reason`. 손으로 만든 파일처럼 내용이 JSON이 아니면 `{"halted_at": null, "reason": null, "note": "<파일 내용 앞 200자>"}`이고, 꺼져 있으면 `null`이다.
- `settings_ok`: 위험 관리 설정이 읽히는지. 거짓이면(설정 경로가 없거나 파일이 망가짐) `"status": "broken"`이고, 엔진이 모든 주문을 거부하는 상태라 `halted`가 참, `halt`·`limits`·`used`는 `null`, `problem`에 까닭이 있다.
- `used`: 오늘(한국 날짜) 낸 주문 금액과 수(결과를 모르는 주문 포함), 오늘의 하루 시작 평가액(오늘 회차가 없으면 `null`), 기준 평가액.

### 2.7 POST /v1/safety/stop

긴급 정지를 켠다. 본문은 JSON `{"reason": "<200자 이하>"}`이고 생략할 수 있다. 정지 파일의 `reason`은 `desktop: <reason>`(없으면 `desktop`)이다. [risk의 halt](EngineRisk.md#51-파일)를 그대로 부른다.

```json
{"status": "ok", "stopped": true, "already_halted": false, "halt": {"halted_at": "2026-12-28T00:09:30+00:00", "reason": "desktop: 화면에서 정지"}}
```

- 이미 켜져 있으면 파일을 건드리지 않고 `"already_halted": true`, `"stopped": true`다. 그래서 두 번 눌러도 된다.
- 설정이 망가져 정지 파일 경로를 알 수 없거나 파일을 쓰지 못하면 HTTP 500 `stop_failed`다(이때 엔진은 이미 모든 주문을 거부하는 상태다). 화면은 사람에게 `touch <정지 파일>`이나 증권사 앱을 쓰라고 알린다.

## 3. 공통 규칙

### 3.1 인증

- 모든 요청의 `Host` 헤더는 로컬 주소(`127.0.0.1`, `localhost`, `[::1]`, 포트는 붙어도 됨, 대소문자 무관)여야 한다. 아니면 토큰을 보기 전에 HTTP 400 `bad_host`다. 다른 사이트가 자기 이름을 127.0.0.1로 돌려 브라우저로 부르는 일(DNS rebinding)을 한 번 더 막는다.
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
| 400 | `bad_request` | `from`·`to`가 정확히 `YYYY-MM-DD`가 아니거나(`20261224`, `2026-W52-1`, 시각이 붙은 글도 거부) 2000-01-01~2100-12-31 밖임(`0001-01-01` 포함), `from`이 `to`보다 늦음, 기간이 400일을 넘음, `reason`이 글이 아니거나 200자를 넘음, 본문이 JSON이 아님 |
| 401 | `unauthorized` | 토큰이 없거나 틀림 |
| 404 | `not_found` | 없는 경로 |
| 405 | `method_not_allowed` | 경로는 있는데 방법이 다름 |
| 500 | `stop_failed` | 긴급 정지를 켜지 못함(2.7) |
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

[roboframework.api](../../../src/roboframework/api/__init__.py)에 있다. [create_app](../../../src/roboframework/api/app.py#create_app)`(settings: ApiSettings, *, token: str, clock=None) -> FastAPI`가 앱을 만들고, [main](../../../src/roboframework/api/cli.py#main)`(argv=None, *, environ=None) -> int`가 `python -m roboframework.api`([진입점](../../../src/roboframework/api/__main__.py))를 실행한다.

```sh
uv run --extra api --env-file .env python -m roboframework.api [--port 8731] [--host 127.0.0.1] [--token-file PATH]
```

[ApiSettings](../../../src/roboframework/api/settings.py#ApiSettings)`.from_env(environ)`가 읽는 환경 변수:

| 환경 변수 | 필요 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_TRADING_DIR` | 꼭 | 계좌 폴더([주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더)). 주문 기록을 읽는다. |
| `ROBOFRAMEWORK_RISK_SETTINGS` | 없으면 2.6이 `broken`, 2.7이 `stop_failed` | 위험 관리 설정 파일 |
| `ROBOFRAMEWORK_TARGETS_DIR` | 없으면 2.3이 `empty` | 목표 폴더 |
| `ROBOFRAMEWORK_DATA_DIR` | 없으면 현재가는 회차의 가격, 종목 이름은 `null` | 데이터 폴더(저장 일봉, 종목 마스터) |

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
├── cli.py         # python -m roboframework.api
└── __main__.py    # 진입점
```

- [reading](../../../src/roboframework/api/reading.py)이 응답의 값을 만든다: [read_journal](../../../src/roboframework/api/reading.py#read_journal)(잠그지 않고 읽고 끊긴 마지막 줄을 뺌), [account](../../../src/roboframework/api/reading.py#account)와 [empty_account](../../../src/roboframework/api/reading.py#empty_account)(2.2), [targets_latest](../../../src/roboframework/api/reading.py#targets_latest)와 [empty_targets](../../../src/roboframework/api/reading.py#empty_targets)(2.3), [orders](../../../src/roboframework/api/reading.py#orders)(2.4), [history](../../../src/roboframework/api/reading.py#history)(2.5), [safety](../../../src/roboframework/api/reading.py#safety)와 [halt_info](../../../src/roboframework/api/reading.py#halt_info)(2.6, 2.7). 깨진 자료는 [BrokenData](../../../src/roboframework/api/reading.py#BrokenData)로 알리고 앱이 `broken`으로 바꾼다. 금액은 [plain](../../../src/roboframework/api/reading.py#plain)이 꼬리 0 없는 글로 바꾼다.
- 토큰 파일은 [write_token](../../../src/roboframework/api/cli.py#write_token)이 쓴다(3.1).
- 의존성: `fastapi`, `uvicorn`(R67). 테스트는 FastAPI의 `TestClient`(`httpx`)를 쓴다.
- `roboframework.api`는 `roboframework.trading`의 기록 읽기, `roboframework.risk`의 설정·긴급 정지, 종목 이름을 읽는 `roboframework.services.order_preview.read_names`(승인 메시지와 같은 길)를 가져온다. 증권사 연결(`roboframework.broker.kis`)과 `roboframework.accounts`, `roboframework.llm`은 가져오지 않는다.

## 6. 테스트

`tests/unit/roboframework/api/`에 둔다. 외부 API를 부르지 않고 FastAPI의 `TestClient`로 앱을 부른다. 기록은 pytest의 임시 폴더에 가짜 증권사로 돌린 회차로 만든다. [conftest](../../../tests/unit/roboframework/api/conftest.py)의 [engine](../../../tests/unit/roboframework/api/conftest.py#engine) 픽스처가 계좌 폴더, 위험 관리 설정, 목표 폴더와 앱을 만들고, [FakeBroker](../../../tests/unit/roboframework/api/conftest.py#FakeBroker)는 주문을 받기만 하며 [fill_all](../../../tests/unit/roboframework/api/conftest.py#FakeBroker.fill_all)을 불러야 체결한다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [api/test_app](../../../tests/unit/roboframework/api/test_app.py) | [2. 응답 예시](#2-응답-예시)·[3. 공통 규칙](#3-공통-규칙): 경로마다 정상·빈 자료·깨진 자료의 응답, 토큰 없음과 틀림, 응답에 토큰·키·계좌번호가 없음, 기간 인자 오류, 정지가 실제로 정지 파일을 만들고 두 번 눌러도 됨, 설정이 없을 때의 정지 실패, 회차가 기록을 잠그고 쓰는 중에도 읽고 끊긴 마지막 줄을 뺌, 모양이 틀린 줄이면 account·orders·history가 broken, 한글 중간에서 끊긴 마지막 줄, 형식·범위 밖 날짜의 400, 로컬이 아닌 Host의 거부, 종목 마스터의 이름과 없을 때 null과 날이 바뀌면 다시 읽음 |
| [api/test_cli](../../../tests/unit/roboframework/api/test_cli.py) | [4. 켜기](#4-켜기): 토큰 파일의 권한 600과 끝낼 때 지움, 밖 주소 거부, 환경 변수 없음, 두 번째 API(같은 포트·다른 포트)가 먼저 켠 토큰을 건드리지 않음, 자기 토큰일 때만 지움, 포트 충돌의 4 |
