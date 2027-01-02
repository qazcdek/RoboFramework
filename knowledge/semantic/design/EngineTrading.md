# 주문 구성 요소 설계

이 문서는 목표 비중을 실제 주문으로 바꾸는 주문 구성 요소 `roboframework.trading`의 상세 설계다. 하루 주문 한 회의 흐름, 주문 기록의 형식과 멱등, 다시 켜질 때 증권사 계좌와 맞춰 보는 규칙, 위험 관리에 넘기는 평가액 기준, 위험 관리 설정을 붙이는 계약, 테스트를 정한다. 증권사 타입은 [외부 연결 설계의 증권사 연결](Connectors.md#5-증권사-연결)에, 자금 배분은 [자금 배분 설계](Allocation.md)에, 위험 관리는 [위험 관리 설계](EngineRisk.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 주문은 `목표 비중 → 자금 배분(allocate) → 위험 관리(RiskGate) → 주문(BrokerClient)` 순서로만 흐른다([외부 연결 설계 5절](Connectors.md#5-증권사-연결)). 이 순서를 지키는 곳이 이 모듈 하나다. 위험 관리를 건너뛰고 주문을 내는 길은 두지 않는다.
- 모르면 주문하지 않는다. 기록이 망가졌거나, 증권사 계좌가 기록과 맞지 않거나, 지난 회차가 끝나지 않았거나, 증권사 조회가 실패하면 새 주문을 내지 않고 멈춘 이유를 결과와 기록에 남긴다. 사람이 확인한 뒤 [계좌 받아들이기](#43-계좌-받아들이기)로 다시 시작한다.
- 실전 계좌에는 주문하지 않는다(S79). 연결된 계좌가 실전이면 `BrokerClient`의 실전 보호와 별개로 이 모듈도 멈춘다. 계좌의 이름을 정하는 자리와 견주는 검사는 [8.1](#81-정한-계좌)에 있다. 뒤에 켜는 절차는 [실전 투자를 켜는 절차 설계](EngineLive.md)에 있고, 실전에 주문하거나 조회하는 구현은 아직 없다.
- 이 모듈은 `roboframework.broker`의 추상 타입만 안다. 증권사 구현은 부르는 쪽이 넘긴다. `roboframework.llm`을 가져오지 않는다.
- 금액·가격·수량은 `Decimal`이다. 자금 배분과 주고받는 주식 수만 `int`다([자금 배분 설계 1절](Allocation.md#1-원칙)).
- 다루는 자산은 원화 주식과 ETF, 원화 현금이다. 원화가 아닌 보유는 자금 배분처럼 그대로 두고 평가액에 넣지 않는다(M7에서 정한다).

## 2. 패키지 구조

```text
src/roboframework/trading/
├── __init__.py    # 공개 심볼을 다시 내보냄
├── records.py     # 기록 줄과 타입 사이의 바꾸기
├── journal.py     # 주문 기록 파일, 잠금, 기록 읽기
├── reconcile.py   # 증권사 계좌와 기록 맞춰 보기
├── runner.py      # 하루 주문 한 회(OrderRunner)
├── accounts.py    # 계좌 폴더 하나의 파일 경로와 남의 폴더 가리기(8.1)
├── cash_check.py  # 증권사의 현금과 기록의 견줌(5.3)
├── prices.py      # 저장 일봉에서 최근가와 종목 읽기
├── targets.py     # 목표 비중 파일 읽기
├── split.py       # 한도를 넘는 매도 나누기(6.4)
├── results.py     # 회차 결과 파일과 종료 코드
├── preview.py     # 시험 회차의 주문 미리 보기 파일
├── adjust.py      # 매수를 줄이기만 하는 주문 조정 파일(9.10)
├── history.py     # Supabase 투자 이력 표에 올리기
├── fills.py       # 증권사의 그날 체결을 기록에 더하기
├── live_guard.py  # 실전에서만 보는 검사: 허가, 거래일, 시간대, 승인(8.2)
├── live_release.py # 주문을 푸는 상수와 주문 코드의 번호([실전 절차 3.4](EngineLive.md#34-허가와-실전-연결의-코드))
├── live_permit.py # 허가 파일과 account.json(같은 절)
├── live_access.py # 허가, 계좌의 짝, 장부를 파일에서 읽어 live_guard에 답하기(같은 절)
├── live_commands.py # live의 명령들(같은 절)
├── live_days.py   # 허가의 조건 가운데 기록에서 세는 것(같은 절)
├── rehearsal_rows.py # 연습의 표([실전 절차 8.2.9](EngineLive.md#829-연습의-판정과-도구의-코드))
├── rehearsal.py   # 연습의 판정과 기록(같은 절)
├── practice.py    # 연습의 도구. 따로 부르는 명령이고 다른 모듈은 가져오지 않음(같은 절)
├── live_change.py # 실전의 묶음을 바꾸기([실전 절차 7.5](EngineLive.md#75-묶음을-바꾸는-명령))
├── live_stop.py   # 실전이 스스로 잠그기([실전 절차 7.3](EngineLive.md#73-이상이-났을-때))
├── open_broker.py # 증권사 연결을 만드는 하나(같은 절)
├── terminal.py    # 터미널에서만 사람에게 묻기
├── auto_switch.py # 자동 투자 스위치(6.3)
├── bundle_month.py # 묶음의 한 달을 다시 세기(9.12)
├── bundle_sources.py # 묶음의 한 달에 실험 쪽의 답(자격, 순수익의 견줌)을 잇기(bundle 명령만 올림, 9.12)
├── live_ledger.py # 실전 장부를 쓰고 읽기([실전 절차 6.1](EngineLive.md#61-장부의-코드))
├── cli.py         # adopt, transfer, run, status, sync, sign-in, sign-out, auto, bundle, live 명령
├── member.py      # 로그인·가입·로그아웃의 회원 확인(9.7.7)
├── session_keeper.py # 저절로 다시 로그인하기와 check-session(9.7.8)
└── __main__.py    # python -m roboframework.trading 진입점
```

[roboframework.trading](../../../src/roboframework/trading/__init__.py)는 아래 절의 공개 심볼을 다시 내보낸다.

## 3. 주문 기록

### 3.1 위치와 잠금

- [OrderJournal](../../../src/roboframework/trading/journal.py#OrderJournal)`(folder: Path)`는 기록 폴더 하나다. 명령은 [계좌 폴더](#8-계좌-폴더)를 이 폴더로 쓴다. 폴더는 절대 경로여야 한다(`ValueError`). 저장소 밖, 사용자 데이터 폴더에 둔다. 주문 컨테이너에서는 환경 변수 `ROBOFRAMEWORK_TRADING_DIR`([TRADING_DIR_ENV](../../../src/roboframework/trading/journal.py#TRADING_DIR_ENV))로 주고, [OrderJournal.from_env](../../../src/roboframework/trading/journal.py#OrderJournal.from_env)`(environ)`가 읽는다(없거나 상대 경로면 `ValueError`).
- 폴더에는 기록 파일 `journal.jsonl`과 잠금 파일 `lock`이 있다. 폴더가 없으면 권한 700으로 만든다.
- 기록은 덧붙이기만 한다. 고치거나 지우지 않는다. 한 줄을 쓸 때마다 `fsync`해, 주문을 낸 뒤 프로세스가 죽어도 "내려고 했다"는 줄이 남게 한다.
- [OrderJournal.lock](../../../src/roboframework/trading/journal.py#OrderJournal.lock)`()`은 잠금 파일에 배타 잠금(`fcntl.flock`, 기다리지 않음)을 거는 문맥 관리자다. 이미 다른 프로세스가 잡고 있으면 [JournalLockedError](../../../src/roboframework/trading/journal.py#JournalLockedError)다. 두 프로세스가 같은 계좌에 함께 주문을 내지 않게 하기 위해서다. 한 회차와 계좌 받아들이기, 입출금 기록은 모두 이 잠금 안에서 한다.

### 3.2 줄 형식

한 줄이 JSON 객체 하나다(UTF-8). 모든 줄에 `type`(기록 종류)과 `at`(쓴 시각, UTC ISO 8601)이 있다. 회차 안의 줄에는 `run`(회차 ID)이 있다. 바꾸기는 [roboframework.trading.records](../../../src/roboframework/trading/records.py)가 한다.

- `Decimal`은 문자열(`"70000"`), 날짜는 ISO 문자열, 열거형은 값 문자열이다.
- 종목은 `{"market", "symbol", "asset_class"}`이고 파생상품 필드는 값이 있을 때만 적는다.
- 주문 요청은 `{"client_order_id", "instrument", "side", "quantity", "order_type", "limit_price"}`, 증권사 주문은 `{"order_id", "request", "status", "filled_quantity", "submitted_at"}`이다.
- 계좌 조회는 `{"mode", "taken_at", "balances", "positions", "open_orders"}`이다.

### 3.3 기록 종류

| `type` | 쓰는 때 | 담는 것 |
| --- | --- | --- |
| `adopted` | [계좌 받아들이기](#43-계좌-받아들이기) | `snapshot`, `baseline_equity`, `note` |
| `transfer` | [입출금 기록](#52-입출금) | `amount`(입금은 양수, 출금은 음수), `note` |
| `run_started` | 회차 시작 | `run`, `day`. 실전의 회차만 `release`(주문 코드의 번호, [실전 절차 3.4](EngineLive.md#34-허가와-실전-연결의-코드))를 더한다. 모의의 주문 명령은 실제로 읽은 목표 파일의 `target_sha256`을 기록한다 |
| `snapshot` | 회차의 계좌 조회 | `run`, `phase`(`before`·`after`), `snapshot` |
| `reconciled` | 맞춰 보기 | `run`, `issues`(문제마다 `kind`, `symbol`, `detail`) |
| `account_state` | 위험 관리에 넘긴 계좌 상태 | `run`, `state`(`AccountState`의 모든 필드) |
| `allocation` | 자금 배분 결과 | `run`, `trades`(종목과 매매 수량의 목록, 양수는 매수), `total_cost`, `unpaid` |
| `adjusted` | [주문 조정 파일](#910-주문-조정-파일)로 돈 회차에서 자금 배분 뒤 | `run`, `file_sha256`(조정 파일의 SHA-256), `changes`(바뀐 매수마다 `symbol`, `before`, `after`, 정수) |
| `decision` | 위험 관리 판정, 주문마다 | `run`, `request`, `approved`, `rejections`(`reason`, `detail`), `value`(주문 금액) |
| `submitting` | `place_order`를 부르기 직전 | `run`, `request`, `value` |
| `placed` | 증권사가 주문을 받음 | `run`, `client_order_id`, `order` |
| `place_failed` | `place_order`가 `BrokerError`를 냄 | `run`, `client_order_id`, `error`(예외 종류와 메시지) |
| `error` | 회차를 멈춘 오류 | `run`, `error` |
| `run_finished` | 회차 끝 | `run`, `status`, `placed`(낸 주문 수) |
| `fill` | [체결 내역 읽기](#99-체결-내역)에서 증권사 주문 하나의 합친 체결 수량이 늘었을 때 | `day`, `client_order_id`, `order_id`, `original_order_id`, `instrument`, `side`, `filled_quantity`, `added_quantity`, `average_price`, `filled_amount`, `ordered_at`, `notified_at`, `fee`, `tax`, `estimated_cost`. 회차 밖의 줄이라 `run`이 없다. |

- 키 값은 기록에 넣지 않는다. 증권사 예외 메시지에 키가 섞이지 않게 하는 것은 증권사 구현의 일이다([외부 연결 설계 1절](Connectors.md#1-원칙)).

### 3.4 기록 읽기

[OrderJournal.append](../../../src/roboframework/trading/journal.py#OrderJournal.append)`(kind, *, at, **values)`가 줄 하나를 쓰고, [OrderJournal.records](../../../src/roboframework/trading/journal.py#OrderJournal.records)`()`가 모든 줄을 읽는다. [OrderJournal.view](../../../src/roboframework/trading/journal.py#OrderJournal.view)`() -> `[JournalView](../../../src/roboframework/trading/journal.py#JournalView)는 기록 전체를 처음부터 읽어 다음을 낸다. 줄이 JSON이 아니거나, 읽을 수 없을 만큼 깊거나, 모양이 틀리거나, 마지막 줄이 줄바꿈 없이 끊겼으면 [JournalError](../../../src/roboframework/trading/journal.py#JournalError)다. 회차는 이때 멈춘다.

- `adopted`: 계좌를 받아들인 적이 있는지. `adopted_mode`: 마지막으로 받아들인 계좌의 종류(`paper`·`live`, 없으면 `None`).
- `runs`: 회차 ID마다 끝난 상태(`run_finished`의 `status`, 끝나지 않았으면 `None`).
- `unfinished`: 끝나지 않은 회차 가운데 마지막 `adopted`보다 앞서 시작하지 않은 것.
- `known`: 맞춰 보기의 기준인 [KnownAccount](#41-아는-계좌).
- `baseline_equity`: [5.1](#51-기준-평가액과-하루-시작-평가액)의 기준 평가액.
- `day_start_equity(day)`: 그날 처음 쓴 `account_state`의 `day_start_equity`에 그 줄 뒤의 `transfer`를 더한 값. 그날의 `account_state`가 없으면 `None`.
- [loss_base](../../../src/roboframework/trading/journal.py#JournalView.loss_base)`(day)`: 그날의 회차가 하루 손실을 견줄 기준([5.1](#51-기준-평가액과-하루-시작-평가액)). 받아들인 적이 없으면 `None`.
- `ordered_today(day) -> (금액, 수)`: 그날 `submitting` 줄의 `value` 합과 줄 수. 결과를 모르는 주문도 낸 것으로 센다(안전한 쪽).
- [view_records](../../../src/roboframework/trading/journal.py#view_records)`(records) -> JournalView`는 이미 읽은 줄로 같은 상태를 낸다. 잠그지 않고 읽는 [엔진 API](EngineApi.md#1-원칙)가 쓴다.
- `fill` 줄은 읽기만 하고 위의 어느 값도 바꾸지 않는다. 맞춰 보기는 지금처럼 계좌 조회와 `submitting` 줄로 한다. `fill` 줄이 없는 옛 기록도 그대로 읽는다.
- `last_run`: 마지막으로 시작한 회차 ID(없으면 `None`). `last_error`: 그 회차의 마지막 `error` 줄의 글(없으면 `None`). 상태 명령이 쓴다.

## 4. 맞춰 보기

### 4.1 아는 계좌

[KnownAccount](../../../src/roboframework/trading/reconcile.py#KnownAccount)는 기록이 아는 계좌다.

- `positions: Mapping[Instrument, Decimal]`: 마지막으로 기록한 계좌 조회(`adopted`나 `snapshot`)의 보유.
- `pending: tuple[`[PendingOrder](../../../src/roboframework/trading/reconcile.py#PendingOrder)`, ...]`: 그 조회 뒤에 체결될 수 있는 주문. 그 조회의 미체결 주문(남은 수량)과, 그 조회 뒤에 `submitting`을 쓴 주문(주문 수량)이다. `place_failed`도 넣는다. 증권사에 들어갔는지 모르기 때문이다. `PendingOrder`는 `client_order_id`, `instrument`, `side`, `quantity`(체결될 수 있는 최대 수량)다.
- `client_order_ids: frozenset[str]`: 기록에 있는 모든 `client_order_id`.

### 4.2 규칙

[reconcile](../../../src/roboframework/trading/reconcile.py#reconcile)`(known: KnownAccount, snapshot: AccountSnapshot) -> tuple[`[ReconcileIssue](../../../src/roboframework/trading/reconcile.py#ReconcileIssue)`, ...]`는 증권사 계좌를 기록과 견줘 문제를 모두 낸다. 문제가 하나라도 있으면 회차는 새 주문을 내지 않고 멈춘다. 취소나 정리 매매는 하지 않는다. 증권사에 있는 것이 사람의 주문일 수 있고, 자동으로 고치다 더 큰 사고를 낼 수 있기 때문이다.

| 경우 | 문제 종류([IssueKind](../../../src/roboframework/trading/reconcile.py#IssueKind)) | 다루기 |
| --- | --- | --- |
| 증권사에만 있는 미체결 주문(`client_order_id`가 기록에 없음) | `UNKNOWN_OPEN_ORDER` | 멈춘다. 사람이 낸 주문일 수 있어 취소하지 않는다. |
| 기록에 있는 주문이 아직 미체결 | `OWN_OPEN_ORDER` | 멈춘다. 얼마나 체결될지 모르는 채 배분하면 두 번 사게 된다. 국내 주식의 당일 주문은 장이 끝나면 사라지므로 보통 다음 회차에는 없다. |
| 수량이 다른 보유: 지금 보유가 `기록 보유 − 체결될 수 있는 매도` 이상, `기록 보유 + 체결될 수 있는 매수` 이하가 아님. 증권사에만 있는 보유(기록 보유 0)와 기록에만 있는 보유(지금 보유 0)도 여기에 든다. | `POSITION_MISMATCH` | 멈춘다. 사람이 거래했거나, 액면분할·합병 같은 기업 행위이거나, 기록이 빠졌다. |
| 정수가 아니거나 음수인 보유(원화 종목) | `BAD_POSITION` | 멈춘다. 자금 배분은 0 이상의 정수 주식만 다룬다. |
| 실전 계좌에서 증권사 원화 현금이 기록의 현금과 크게 다름(`|차이| > max(allowance, |기록 현금| × 5%)`, [5.3](#53-현금의-견줌)) | `CASH_MISMATCH` | 멈추고 스스로 잠근다. 다른 계좌 응답이나 적지 않은 큰 입출금일 수 있다. KIS 잔고 응답에는 계좌번호가 없어 작은 차이(예: 배당·끝수·`look_other_near`)는 가리지 못한다. |
| 기록에만 있는 주문(미체결 목록에 없음) | 문제 아님 | 체결됐거나 취소·만료된 것이다. 그 결과는 보유 범위 검사가 본다. |

- 모의 계좌는 현금으로 멈추지 않는다. 체결가와 비용, 입출금으로 늘 달라지기 때문이다. 실전 계좌만 기록의 현금([5.3](#53-현금의-견줌))과 크게 어긋날 때 `CASH_MISMATCH`로 멈춘다. 입출금은 [5.2](#52-입출금)로 기록한다.
- 문제는 종목 코드 순서로 낸다. `ReconcileIssue`는 `kind`, `instrument`(주문·보유 종목, 없으면 `None`), `detail`(설명)이다.

### 4.3 계좌 받아들이기

[OrderRunner.adopt](../../../src/roboframework/trading/runner.py#OrderRunner.adopt)`(*, prices, baseline_equity=None, note="") -> AccountSnapshot`는 지금 증권사 계좌를 기록이 아는 계좌로 받아들인다. 처음 쓸 때와, 회차가 멈춘 뒤 사람이 계좌를 확인했을 때 부른다.

- `snapshot()`으로 조회해 `adopted` 줄에 남긴다. 미체결 주문이 있으면 받아들이지 않는다(`ValueError`). 그 주문이 체결될지 모르는 채 기준을 잡지 않기 위해서다. [정한 계좌](#81-정한-계좌)의 종류가 아니거나 기록이 다른 종류의 계좌를 받아들인 것이면 `ValueError`다. 정하지 않으면 모의다.
- 기준 평가액: `baseline_equity`를 주면 그 값이다. 주지 않으면 처음 받아들일 때는 지금 평가액([5.1](#51-기준-평가액과-하루-시작-평가액))이고, 전에 받아들인 적이 있으면 그때의 기준 평가액을 그대로 잇는다. 다시 받아들이는 것으로 누적 손실이 지워지지 않게 하기 위해서다.
- 끝나지 않은 회차가 있어도 받아들일 수 있다. 사람이 확인했다는 뜻이기 때문이다. 받아들인 뒤에는 끝나지 않은 회차를 문제 삼지 않는다.
- **실전에서만 더 보는 것**([실전 절차 설계 5.1의 7](EngineLive.md#51-켜기-앞의-조건)). 모의에는 듣지 않는다.
  - 기록에 받아들인 적이 없으면 첫 받아들이기다. 보유 종목이 하나라도 있으면 거절한다. 비었으면 첫 줄을 쓰기 앞에 `account.json`을 만든다. 명령은 증권사를 부르기 앞에 이 폴더에 남은 자동 투자 스위치를 끈다([실전 절차 3.5](EngineLive.md#35-실전의-자동-투자-켜기)).
  - 그 뒤에는 기록에 없던 종목과, 기록보다 많은 수량마다([extra_positions](../../../src/roboframework/trading/reconcile.py#extra_positions)) `confirm(instrument, held, recorded)`에 묻는다. 하나라도 참이 아니거나 `confirm`이 없으면 `ValueError`이고 아무 줄도 쓰지 않는다. 명령([_confirm_sale](../../../src/roboframework/trading/cli.py#_confirm_sale))은 종목마다 "다음 회차에 팔 수 있다"고 말하고 사람이 `팔아도 됨`이라고 치기를 기다린다. 터미널이 아니면 거절이다.

## 5. 평가액

### 5.1 기준 평가액과 하루 시작 평가액

- 평가액은 원화 예수금(`CashBalance.cash`)과 원화 보유 평가액(수량 × `prices`의 가격 × 승수)의 합이다. 원화 보유의 가격이 `prices`에 없으면 셀 수 없어 회차를 멈춘다.
- **기준 평가액**(누적 손실 한도의 기준): 마지막 `adopted`의 `baseline_equity`에 그 뒤의 `transfer` 금액을 모두 더한 값이다.
- **하루 시작 평가액**(하루 손실 한도의 기준): 그날의 평가액이 아니라 **앞 거래일의 평가액에 그 뒤의 입출금을 더한 값**이다. 회차의 평가액은 앞 거래일의 종가로 센다. 그래서 오늘의 평가액과 앞 회차의 평가액의 차이가 앞 거래일 하루의 손익(그날의 체결과 비용 포함)이다. 예전에는 그날 첫 회차의 평가액을 기준으로 삼아, 하루 한 번 도는 회차에서는 손실이 늘 0이었다(I95).

  | 때 | 기준(앞의 것이 있으면 그것) | 까닭 |
  | --- | --- | --- |
  | 1. 같은 날 다음 회차 | 그날 첫 회차가 기록한 기준 + 그 뒤의 입출금 | 하루의 손실은 한 기준으로 센다. 회차를 다시 돌려 손실을 지울 수 없다 |
  | 2. 그날 첫 회차 | `account_state`가 있는 가장 가까운 앞 날의 **첫** 회차가 센 평가액 + 그 뒤의 입출금 | 앞 날의 시작부터 오늘의 시작까지를 빈틈없이 한 번씩 센다 |
  | 3. 앞 날의 평가액이 없거나, 위의 값이 0 이하 | 기준 평가액 | 계좌를 처음 받아들인 뒤의 첫 회차다. 보통 받아들인 때의 평가액이라 그때부터의 손실이 된다 |

  - **며칠 쉰 뒤**(휴장, 꺼진 자동 투자, 승인하지 않은 날, 평가액을 세기 앞에 멈춘 날): 쉰 날에는 `account_state`가 없으므로 2가 쉬기 앞의 평가액을 준다. 쉰 사이의 손실을 모두 센다. 여러 날의 손실이 하루의 한도에 걸릴 수 있지만 안전한 쪽(사지 않음)이다.
  - **막힌 것이 풀리는 때**: 막힌 날의 회차도 평가액을 기록하므로 다음 거래일은 그 평가액이 기준이다. 더 잃지 않았으면 다음 거래일에 풀린다. 시험 회차는 기록하지 않으므로, **막힌 날에 승인하지 않으면 진짜 회차가 돌지 않아 다음 날에도 같은 기준으로 막힌다.**
  - **다시 받아들이기**: 기준을 새로 잡지 않고 2를 그대로 쓴다. 다시 받아들이는 것으로 하루 손실을 지우지 못하게 하기 위해서다(기준 평가액과 같은 까닭). 계좌의 돈이 크게 달라져 받아들였는데 입출금을 적지 않았으면, 줄어든 쪽은 하루 매수가 막히고 다음 거래일에 풀린다.
  - **깨진 기록**: `account_state` 줄의 평가액이 없거나 유한한 0 이상의 수가 아니면 망가진 줄이다. 회차는 다른 망가진 줄처럼 `JOURNAL_ERROR`로 멈추고 아무 주문도 내지 않는다. 기준을 짐작해 이어 가지 않는다.
  - **모를 때**: 1과 2가 없으면 3을 쓰고, 기준 평가액까지 0 이하면 `ACCOUNT_ERROR`로 멈춘다. 지금 평가액을 기준으로 삼아 손실을 0으로 보는 길은 없다.
  - 이 한도는 **장중에 떨어지는 것을 그 자리에서 끊지 못한다.** 다음 회차에 새로 사지 않게 할 뿐이고, 매도는 막지 않는다.

### 5.2 입출금

[OrderRunner.record_transfer](../../../src/roboframework/trading/runner.py#OrderRunner.record_transfer)`(amount: Decimal, *, note: str = "") -> None`는 입출금을 `transfer` 줄로 남긴다. 입금은 양수, 출금은 음수다. 0이면 `ValueError`다. 실제 일은 [record_transfer](../../../src/roboframework/trading/runner.py#record_transfer)`(journal, amount, *, at, note="")`가 잠금 안에서 한다. 증권사를 부르지 않으므로 명령은 키 없이 이것을 부른다. 증권사 조회로는 입출금과 손익을 가를 수 없어 사람이 적는다.

- 적지 않은 입금은 이익처럼 보여 누적 손실 한도가 느슨해지고, 적지 않은 출금은 손실처럼 보여 매수가 막힌다(안전한 쪽). 하루 손실 한도도 같다. 적은 입출금은 하루 시작 평가액에 더해져 손익으로 세지지 않는다.
- 입출금은 **일어난 뒤 다음 회차 앞에** 적는다. 앞 회차보다 먼저 일어난 일을 그 회차 뒤에 적으면 하루 시작 평가액에 두 번 든다. 늦게 적은 입금은 하루의 손실처럼(매수가 막힘), 늦게 적은 출금은 이익처럼(그날의 하루 손실 한도가 느슨함) 보인다. 다음 거래일에는 바로잡히고, 누적 손실의 기준은 늦게 적어도 맞다.
- 적은 출금의 합이 기준 평가액을 넘어 기준 평가액이 0 이하가 되면 회차가 `ACCOUNT_ERROR`로 멈춘다. **매도까지 나가지 않는다.** 새 기준 평가액을 주고 계좌를 다시 받아들여야(`adopt --baseline N`) 풀린다.

### 5.3 현금의 견줌

시험 회차는 증권사의 현금을 주문 기록에서 셈한 것과 견줘 다르면 미리 보기에 보인다(모의는 알리기만 하고 멈추거나 잠그지 않는다). **실전 계좌(`AccountMode.LIVE`)는** 차이가 [LIVE_CASH_STOP_RATE](../../../src/roboframework/trading/cash_check.py#LIVE_CASH_STOP_RATE)(기록 현금의 5%)와 `allowance` 가운데 큰 값을 넘으면(`exceeds_live_stop`) [4.2](#42-규칙)의 `CASH_MISMATCH`로 멈추고 진짜 회차면 스스로 잠근다(`m7-us-market` `120eb58f`의 현금 불일치 미감지 보완). [check_cash](../../../src/roboframework/trading/cash_check.py#check_cash)`(records, snapshot) -> `[CashCheck](../../../src/roboframework/trading/cash_check.py#CashCheck)이고 예외를 내지 않는다.

- 기록의 현금([recorded](../../../src/roboframework/trading/cash_check.py#CashCheck)) = 마지막 `adopted` 줄의 현금 + 그 뒤의 `transfer` 합 + 그 뒤에 낸 주문의 체결(매도 금액 − 비용, −(매수 금액 + 비용)). 주문마다 마지막 `fill` 줄만 센다. 비용은 증권사가 준 수수료와 세금이고, 주지 않았으면 `estimated_cost`다. 증권사의 현금은 오늘까지의 체결이 든 D+2 예수금이다.
- **받아들인 때부터 쌓아 견준다.** 그래서 차이는 `transfer`로 적거나 `adopt`로 다시 받아들일 때까지 날마다 보인다.
- 기록의 체결로 셈한 보유가 지금의 보유와 다르면(저녁의 `fills`가 빠진 날 등) 현금도 그만큼 다르므로 견주지 않고 까닭(`problem`)만 준다. 기록을 읽지 못한 때도 같다.
- 글([text](../../../src/roboframework/trading/cash_check.py#CashCheck.text))은 `현금이 기록보다 2,000,000원 많음`(또는 `적음`)뿐이다. 입금, 출금, 배당, 다른 계좌의 답을 가를 수 없으므로 까닭을 짐작해 적지 않는다. 차이([difference](../../../src/roboframework/trading/cash_check.py#CashCheck.difference))가 아래보다 클 때만 보인다.
- **저녁 조회 소액 자동 보정([reconcile_small_cash_diff](../../../src/roboframework/trading/cash_check.py#reconcile_small_cash_diff))**: 장 마감 뒤 매매 서비스가 `fills --adjust-small-cash`로 호출한다. 미체결 주문이 없고 차이가 `allowance < |차이| <= max(allowance, |기록 현금| × 5%)`일 때만 장부에 `[자동보정]` 표시([AUTO_ADJUST_PREFIX](../../../src/roboframework/trading/cash_check.py#AUTO_ADJUST_PREFIX))를 붙인 `transfer` 줄을 덧붙여 다음 날 장부 현금을 맞추고 텔레그램으로 차액 보고를 남긴다. 5%를 넘는 큰 차이는 자동 보정하지 않고 `[현금 경고]`만 보낸다.

보이는 기준은 **1,000원 + 주문마다 50원 + 거래 금액의 0.02%**다([ALLOWANCE](../../../src/roboframework/trading/cash_check.py#ALLOWANCE), [ALLOWANCE_PER_ORDER](../../../src/roboframework/trading/cash_check.py#ALLOWANCE_PER_ORDER), [ALLOWANCE_RATE](../../../src/roboframework/trading/cash_check.py#ALLOWANCE_RATE)). 우리 어림은 주문 하나로 원 미만을 버리고 증권사는 체결마다 버릴 수 있어서, 한 주문을 여러 체결로 나눠 그 차이를 쟀다(지어낸 매도 4,000개씩, 수수료 0.0140527%, 세금 0.05% + 0.15%).

| 주문 금액 | 체결 1건 | 5건 | 30건 | 200건 |
| --- | --- | --- | --- | --- |
| 20만 원 | 1원 | 9원 | 48원 | 161원 |
| 100만 원 | 1원 | 9원 | 44원 | 340원 |
| 1,000만 원 | 1원 | 9원 | 46원 | 269원 |

값은 가장 큰 차이다. 보통의 주문(체결 30건까지)은 50원 안이고, 드물게 잘게 나뉜 주문은 1,000원의 여유가 받는다. 0.02%는 수수료율이 어림과 다른 때(수수료 전체가 0.015%쯤)를 받는다. 증권사의 진짜 계좌로 잰 것은 아니다. 이보다 작은 입금이나 출금은 보이지 않는다.

## 6. 하루 주문 한 회

[OrderRunner](../../../src/roboframework/trading/runner.py#OrderRunner)`(*, broker: BrokerClient, gate: RiskGate, journal: OrderJournal, cost_model: CostModel, clock: Callable[[], datetime] = 지금 UTC, skip_threshold: Decimal = Decimal("0.005"), auto_switch: Callable[[], AutoSwitch] | None = None, account: AccountMode = AccountMode.PAPER, live: LiveGuard | None = None)`는 계좌 하나의 주문 구성 요소다. `auto_switch`는 [자동 투자 스위치](#63-자동-투자-스위치)를 읽는 함수이고, 없으면 늘 켜짐으로 본다(명령은 계좌 폴더의 스위치를 읽는 함수를 넘긴다). 비용 모델은 `KisCostModel`을 넘기면 된다. 회차마다 그날로 `cost_model.on(day)`를 불러 쓴다.

[OrderRunner.run_once](../../../src/roboframework/trading/runner.py#OrderRunner.run_once)`(*, target: TargetWeights, prices: Mapping[Instrument, Decimal], run_name: str = "daily", dry_run: bool = False, adjust: OrderAdjust | None = None, targets_sha256: str | None = None, recover_paper_snapshot: bool = False) -> `[RunResult](../../../src/roboframework/trading/runner.py#RunResult)는 한 회차를 돈다. 순서는 이렇다. 어느 단계에서 멈추든 `run_finished`를 쓴다(1, 2에서 멈추면 회차 줄을 쓰지 않는다).

1. 잠금을 건다. 이미 잠겨 있으면 `LOCKED`.
2. 기록을 읽는다. 망가졌으면 `JOURNAL_ERROR`. 증권사 연결이나 기록의 받아들이기가 [정한 계좌](#81-정한-계좌)의 종류가 아니면 `WRONG_ACCOUNT`. 회차 ID는 `<서울 날짜>-<run_name>`이다(`run_name`은 `[a-z0-9-]+`, 아니면 `ValueError`). 같은 회차가 이미 시작됐으면 **주문을 내지 않고** `ALREADY_RAN`이다. 실전으로 정했으면 이어서 [실전에서만 보는 것](#82-실전에서만-보는-것)을 보고, 하나라도 어긋나면 `LIVE_REFUSED`다. 끝나지 않은 다른 회차가 있으면(받아들이기 뒤의 것) `INTERRUPTED`. 계좌를 받아들인 적이 없으면 `NOT_ADOPTED`.
3. `run_started`를 쓴다. 이 줄이 멱등의 기준이다. 같은 날 같은 회차를 다시 돌리면 2에서 멈춘다.
   - 이어서 [자동 투자 스위치](#63-자동-투자-스위치)를 본다. 꺼져 있으면(읽지 못해 꺼짐으로 본 것 포함) 계좌 조회도 주문도 하지 않고 `AUTO_OFF`로 그날을 끝낸다(`run_finished`, 메시지 `auto trading is off; no orders today`). 그날의 회차가 남으므로 그날 다시 켜도 같은 회차는 `ALREADY_RAN`이다. 긴급 정지보다 먼저 본다.
4. `snapshot()`으로 조회해 `snapshot`(`before`)을 쓴다. `BrokerError`면 `BROKER_ERROR`. 모의로 정했는데 실전 계좌면 `LIVE_ACCOUNT`, 실전으로 정했는데 모의 계좌면 `WRONG_ACCOUNT`. 모의 계좌의 원화 D+2 예수금(`cash`)이 음수면 그 절댓값을 미수금으로 결과에 남긴다(S12). 이전 조회·목표 파일·현금 견줌으로 미수금을 추정하지 않는다.
5. [맞춰 보기](#42-규칙)를 하고 `reconciled`를 쓴다. 문제가 있으면 `RECONCILE_STOPPED`.
6. 평가액을 세고 [AccountState](EngineRisk.md#41-accountstate)를 만들어 `account_state`를 쓴다. 현금은 원화 `available`, 하루 시작·기준 평가액은 [5.1](#51-기준-평가액과-하루-시작-평가액), 오늘 낸 금액과 수는 기록의 `ordered_today`, 최근가는 `prices`다. 가격이 없거나 값이 맞지 않으면 `ACCOUNT_ERROR`.
7. `allocate`로 매매 수량을 정하고 `allocation`을 쓴다. 보유는 원화 종목의 정수 수량, 현금은 통화별 `available`이다. 모의 원화 미수금이 확인되면 원화에만 실제 음수 `cash`를 주어, 매수 가능 금액이 0 이상이어도 배분의 미수 처리로 매수·매도를 모두 멈춘다. `ValueError`·`TypeError`면 `ALLOCATION_ERROR`.
   - `adjust`가 있으면 [주문 조정 파일](#910-주문-조정-파일)대로 매수 수량만 줄이고 `adjusted`를 쓴다. 0이 된 매수는 주문을 만들지 않는다. 그 뒤의 8~12는 그대로다. `adjust.day`가 그날이 아니면 회차를 시작하기 전에 `ValueError`다.
8. 매매 수량을 시장가 주문으로 바꾼다. **매도 먼저, 매수 나중**이고 같은 방향 안에서는 종목 코드 순서다. `client_order_id`는 `<YYYYMMDD>-<run_name>-<순번 3자리>`다. 주문 하나의 금액 한도를 넘는 매도는 [나눠 판다](#64-한도를-넘는-매도-나누기).
9. `RiskGate.review`로 판정하고 주문마다 `decision`을 쓴다. 판정 뒤 `RiskGate.is_halted()`가 참이면(긴급 정지, 망가진 설정) 아무 주문도 내지 않고 `HALTED`다.
10. 통과한 주문을 차례로 낸다. 주문마다 `RiskGate.is_halted()`와 자동 투자 스위치를 다시 본다. 긴급 정지가 켜졌으면 남은 주문을 내지 않는다(`HALTED`). 스위치가 꺼졌으면 남은 주문을 내지 않는다(`AUTO_OFF`, 메시지 `auto trading turned off while placing`). 이미 낸 주문은 그대로 두고 11의 조회를 한다. `submitting`을 쓴 뒤 `place_order`를 부르고 `placed`를 쓴다. `BrokerError`면 `place_failed`를 쓰고 남은 주문을 내지 않는다(`PLACE_FAILED`). 매도가 실패했는데 매수만 나가는 일을 막기 위해서다.
11. `snapshot()`으로 다시 조회해 `snapshot`(`after`)을 쓴다. 실패해도 회차의 상태는 바꾸지 않는다. 다음 회차는 앞선 조회와 `submitting` 줄로 맞춰 본다.
12. `run_finished`를 쓴다. 다 냈으면(낼 주문이 없었거나 모두 거부돼도) `DONE`이다.

- **모의 회차의 주문 전 복구**: 운영자가 당일 승인과 승인 사본을 다시 확인한 뒤 `recover_paper_snapshot=True`를 넘길 수 있다. 모의 계좌의 `daily` 회차에서 원장 호출 제한 `EGW00215`가 첫 잔고 조회를 막고 제출 없이 끝났음을 주문 장부의 시작·오류·종료 순서로 확인한다. 같은 날 다른 회차 기록이 있어도 거부한다. 같은 잠금 아래 원래 기록을 보존하고 `recovered: true`가 붙은 `run_started`를 한 번 덧붙인다. 맞춰 보기 뒤에는 증권사의 당일 주문을 읽어 기록과 다르면 멈춘다. 운영 호출자는 원래 승인한 주문과 복구 때의 주문 판정도 대조한다. 일반 회차와 실전은 이 복구 경로를 쓰지 않는다.
- **실전의 진짜 회차는 3의 앞에 스스로 잠그고, 이상 없이 끝났을 때만 푼다**([실전 절차 7.3](EngineLive.md#73-이상이-났을-때)). 11 뒤에 낸 주문을 판정과, 증권사의 오늘 주문을 기록과 한 번 더 견준다. 이상이 있으면 상태는 그대로 두고 `stopped`에 까닭을 담는다.
- 증권사 오류가 아닌 예외(프로그램 오류)는 `error`와 `run_finished`(`CRASHED`)를 쓰고 다시 올린다.
- `dry_run`이 참이면 [6.2 시험 회차](#62-시험-회차)다.
- 시장가 주문으로 내는 것과, 위험 관리가 주문 금액을 최근가로 세는 것은 [위험 관리 설계 8절](EngineRisk.md#8-잠정-결정)과 같다.

### 6.1 결과

[RunResult](../../../src/roboframework/trading/runner.py#RunResult)는 `status: `[RunStatus](../../../src/roboframework/trading/runner.py#RunStatus), `run_id: str | None`, `issues: tuple[ReconcileIssue, ...]`, `decisions: tuple[RiskDecision, ...]`, `orders: tuple[Order, ...]`(증권사가 받은 주문), `message: str`, `dry_run: bool`, `account: AccountState | None`(6에서 만든 계좌 상태), `allocation: Allocation | None`(7의 자금 배분 결과, 조정 전), `adjusted: `[AdjustedTrades](../../../src/roboframework/trading/adjust.py#AdjustedTrades)` | None`(조정 파일로 돈 회차의 조정 결과), `unsplittable: frozenset[str]`([나눌 수 없는 매도](#64-한도를-넘는-매도-나누기)의 `client_order_id`), `stopped: str | None`(실전이 스스로 잠근 까닭. 모의는 늘 `None`)이다. `account`와 `allocation`은 그 단계까지 갔을 때만 있고 [주문 미리 보기 파일](#98-주문-미리-보기-파일)이 쓴다. 판정과 주문에는 쓰지 않는다. 알림(텔레그램 등)은 부르는 쪽이 이 결과로 보낸다. `DONE`이 아닌 상태는 모두 사람이 볼 일이다. 다만 `ALREADY_RAN`은 정상인 다시 부르기다.

- `unpaid: Decimal`은 이번 계좌 조회에서 확인한 모의 원화 미수금이다. 없거나 확인하지 못했으면 0이다. 이 값은 현금 견줌과 별개이며 맞춰 보기나 계좌 상태에서 멈췄을 때도 남는다.

| 상태 | 뜻 |
| --- | --- |
| `DONE` | 끝까지 돌았다 |
| `ALREADY_RAN` | 같은 날 같은 회차가 이미 있다. 아무것도 하지 않았다 |
| `LOCKED` | 다른 프로세스가 기록을 잡고 있다 |
| `JOURNAL_ERROR` | 기록이 망가졌다 |
| `NOT_ADOPTED` | 계좌를 받아들인 적이 없다 |
| `INTERRUPTED` | 끝나지 않은 회차가 있다 |
| `BROKER_ERROR` | 첫 계좌 조회가 실패했다. 실전에서는 증권사의 오늘 주문을 읽다 난 오류도 종류와 상관없이 이것이다(8.2) |
| `LIVE_ACCOUNT` | 모의로 정했는데 연결된 계좌가 실전이다 |
| `WRONG_ACCOUNT` | 목표 파일, 증권사 연결, 주문 기록 가운데 하나가 [정한 계좌](#81-정한-계좌)의 것이 아니다. 증권사를 부르기 전에 멈추고 회차 줄도 쓰지 않는다 |
| `RECONCILE_STOPPED` | 맞춰 보기에서 문제가 나왔다 |
| `ACCOUNT_ERROR` | 평가액이나 계좌 상태를 셀 수 없다 |
| `ALLOCATION_ERROR` | 자금 배분이 실패했다 |
| `HALTED` | 긴급 정지가 켜져 있거나(망가진 위험 관리 설정 포함) 주문을 내는 중에 켜졌다 |
| `AUTO_OFF` | 자동 투자 스위치가 꺼져 있어 그날 주문하지 않았거나, 주문을 내는 중에 꺼져 남은 주문을 내지 않았다. 사람이 고른 설정이므로 고장이 아니다 |
| `PLACE_FAILED` | 주문 하나가 실패해 남은 주문을 내지 않았다 |
| `CRASHED` | 프로그램 오류 |
| `LIVE_REFUSED` | [실전에서만 보는 것](#82-실전에서만-보는-것) 가운데 하나가 어긋나거나 모른다. 시작 앞이면 증권사를 부르지 않았고 회차 줄도 없다. 주문을 내는 중이면 남은 주문을 내지 않았다 |

### 6.2 시험 회차

`dry_run=True`는 위험 관리 판정까지만 하고 주문하지 않는다. 사람이 목표 파일과 한도를 미리 볼 때 쓴다.

- 1~9를 그대로 한다(잠금, 기록 읽기와 멈춤 검사, 자동 투자 스위치, 계좌 조회, 맞춰 보기, 계좌 상태, 자금 배분, 판정). 10과 11은 하지 않는다. 스위치가 꺼져 있으면 `AUTO_OFF`이고 계좌를 조회하지 않는다. 매매 서비스는 승인을 묻기 전에 시험 회차를 도므로, 꺼져 있으면 승인도 묻지 않게 된다.
- 기록에 아무 줄도 쓰지 않는다. 그래서 같은 날 진짜 회차를 막지 않고, 하루 주문 금액·수와 하루 시작 평가액에도 들지 않는다. 하루 손실의 기준은 진짜 회차와 같은 값을 읽으므로, 승인 앞의 미리 보기와 진짜 회차가 같은 까닭으로 매수를 막는다.
- 결과의 `dry_run`이 참이고 `orders`는 비었다. 스위치가 꺼져 있으면 `AUTO_OFF`, 판정 뒤 긴급 정지가 켜져 있으면 `HALTED`, 아니면 `DONE`이다.

### 6.3 자동 투자 스위치

사용자가 자동 투자를 끄고 켜는 평소의 설정이다(M4-T6). 긴급 정지([위험 관리 설계 5](EngineRisk.md#5-긴급-정지))와 다르다. 긴급 정지는 모든 주문을 바로 막는 비상 장치이고, 이 스위치는 "앞으로 매일의 새 매매를 하지 않는다"는 뜻이다. 둘은 서로를 바꾸지 않는다. 스위치를 켜도 긴급 정지는 그대로이고, 승인과 한도 규칙도 바뀌지 않는다.

- **파일**: 계좌 폴더의 `auto_trading.json`(권한 600, 같은 폴더의 임시 파일에 써서 이름을 바꿈). 매매 컨테이너와 엔진 API가 같은 계좌 폴더를 본다.

```json
{"enabled": false, "changed_at": "2026-12-28T00:00:00+00:00", "changed_by": "app", "reason": "연말 휴가"}
```

- [AutoSwitch](../../../src/roboframework/trading/auto_switch.py#AutoSwitch)는 `enabled: bool`, `changed_at: datetime | None`, `changed_by: str | None`([CHANGED_BY](../../../src/roboframework/trading/auto_switch.py#CHANGED_BY): `app`, `telegram`, `command`), `reason: str | None`, `problem: str | None`이다. [AutoSwitch.as_json](../../../src/roboframework/trading/auto_switch.py#AutoSwitch.as_json)`() -> dict`가 엔진 API의 응답 모양([엔진 API 설계 2.19](EngineApi.md#219-get-v1auto-trading))을 만든다.
- [read_auto_switch](../../../src/roboframework/trading/auto_switch.py#read_auto_switch)`(paths: AccountPaths, account=AccountMode.PAPER) -> AutoSwitch`: 파일이 없으면 모의는 **켜짐**(지금까지의 동작 그대로, 나머지는 `None`), 실전은 **꺼짐**이다. 읽지 못하거나 JSON이 아니거나 모양이 틀리면(`enabled`가 참·거짓이 아님, `changed_at`이 시간대 있는 ISO 시각이 아님, `changed_by`가 세 값 밖, `reason`이 글이나 `null`이 아님) **꺼짐**으로 보고 `problem`에 파일 이름과 까닭을 담는다(나머지는 `None`). 모르면 주문하지 않는다는 원칙이다.
- [set_auto_switch](../../../src/roboframework/trading/auto_switch.py#set_auto_switch)`(paths, *, enabled: bool, by: str, reason: str | None, at: datetime, account=AccountMode.PAPER) -> AutoSwitch`: 파일을 원자적으로 쓰고 쓴 상태를 돌려준다. 이미 그 상태(망가지지 않은 파일, 또는 없는 파일에서 켜기)이면 쓰지 않고 지금 상태를 그대로 돌려준다(`changed_at` 그대로). `by`가 세 값 밖이거나, `reason`이 [REASON_LIMIT](../../../src/roboframework/trading/auto_switch.py#REASON_LIMIT)(200)자를 넘거나 제어 문자가 들었으면 `ValueError`(까닭의 검사는 [require_reason](../../../src/roboframework/trading/auto_switch.py#require_reason)`(reason) -> str | None`이고 엔진 API도 쓴다), `enabled`가 참·거짓이 아니면 `TypeError`다. 쓰지 못하면 [AutoSwitchError](../../../src/roboframework/trading/auto_switch.py#AutoSwitchError)(`code="unwritable"`)다.
  - 켜는 요청은 계좌가 실전이면 **늘** 거부한다(`AutoSwitchError`, `code="live_account"`, S79). 실전인지는 `account`, 폴더에 `account.json`이 있는지(실전의 폴더에만 있다), 주문 기록의 마지막 `adopted` 줄의 계좌 모드로 보고 하나라도 실전이면 거부한다(실전은 사람이 터미널에서 치는 `auto on`만 켠다. 다른 함수를 쓴다, [실전 절차 설계 3.5](EngineLive.md#35-실전의-자동-투자-켜기))([account_mode](../../../src/roboframework/trading/auto_switch.py#account_mode)`(paths) -> str | None`, 받아들이지 않았으면 `None`이고 켤 수 있다. 받아들이기가 실전 계좌를 거부하므로 보통은 `paper`다). 주문 기록이 망가져 모드를 모르면 켜지 않는다(`code="unwritable"`). 끄는 것은 언제나 받는다.
- **매매 단계의 확인**: 회차를 시작할 때(6의 3, 시험 회차 포함)와 주문마다 내기 바로 앞(6의 10)에서 본다. 꺼져 있으면 새 주문을 내지 않고 `AUTO_OFF`로 남긴다. 파일이 망가져 꺼짐으로 본 것이면 회차의 메시지에 `problem`을 붙인다(`auto trading is off; no orders today: auto_trading.json is not JSON`)(진짜 회차는 주문 기록의 `run_finished`와 [회차 결과 파일](#96-회차-결과-파일)의 `"status": "auto_off"`). 이미 낸 주문의 체결 확인(`fills`), 기록, 올리기(`sync`)는 스위치와 상관없이 그대로 한다.
- **명령**: `auto on|off|status [--reason TEXT]`([9.4](#94-명령)). `changed_by`는 `command`다.
- **엔진 API**: `GET`·`PUT /v1/auto-trading`([엔진 API 설계 2.19](EngineApi.md#219-get-v1auto-trading)). `changed_by`는 `app`이다.
- **텔레그램과 매매 서비스(infra의 몫)**: 텔레그램은 `set_auto_switch(paths, enabled=…, by="telegram", reason=…, at=…)`와 `read_auto_switch(paths)`로 잇는다. 매매 서비스는 시험 회차의 종료 코드 4(`AUTO_OFF`, [9.5](#95-종료-코드))를 보면 승인을 묻지 않고 그날을 "자동 투자가 꺼져 있어 주문하지 않았다"로 남긴다. 시험 회차는 결과 파일을 쓰지 않으므로 그날의 기록은 서비스의 하루 상태 파일에 남긴다. 시험 회차 뒤에 다시 켜졌더라도 승인 없이 진짜 회차를 부르지 않는다.

### 6.4 한도를 넘는 매도 나누기

매도 하나의 금액이 [주문 하나의 금액 한도](EngineRisk.md#32-한도)(`max_order_value`)를 넘으면 여러 주문(조각)으로 나눠 판다(I89). 나누지 않으면 그 매도는 날마다 거부되고 보유가 끝내 남는다. 코드는 [split_sells](../../../src/roboframework/trading/split.py#split_sells)`(orders, state, limits) -> list[OrderRequest]`이고, 회차의 8과 9 사이에서 부른다. 한도는 [RiskGate.limits](EngineRisk.md#6-riskgate)로 읽는다. 설정이 망가졌으면 나누지 않는다(9에서 모두 거부된다).

- **가격을 모르는 매도는 나누지 않는다.** 받은 그대로 나누지 않는 매도의 자리에 두고, 하루 한도의 셈에 넣지 않는다. 위험 관리가 가격을 몰라 거부하므로 한도를 쓰지 않는다.
- **매도만 나눈다.** 매수는 나누지 않고 지금처럼 거부된다. 한도는 한 번에 너무 많이 사는 사고를 막으려는 것이고, 매도는 위험을 줄이는 쪽이다. 막힌 매수는 다음 날 다시 셈하면 되지만 막힌 매도는 보유가 그대로라 풀리지 않는다.
- **나누는 때.** 최근가로 센 금액이 한도를 **넘을 때만**이다(위험 관리와 같은 셈). 하루 금액 한도(`max_daily_order_value`)가 주문 하나의 한도보다 작으면 그 작은 쪽을 넘을 때 나눈다. 나누지 않으면 두 한도 사이의 매도가 날마다 하루 한도에 거부된다. 한도 안의 매도만 있는 날은 주문, 이름, 차례, 기록이 이 절이 없던 때와 같다.
- **한 조각의 크기.** `floor(한도 ÷ (최근가 × 승수 × (1 + 여유)))`주다. 여유는 하루에 오를 수 있는 가장 큰 폭([PRICE_LIMITS](../../../src/roboframework/trading/split.py#PRICE_LIMITS))으로, 주식은 30%, ETF는 60%(2배 상품의 가격 제한 폭)다. 그래서 최근가가 전 거래일 종가면 어떤 가격에 체결돼도 한 조각의 실제 금액이 한도를 넘지 않는다. 처음 한도 1,000만 원이면 주식 한 조각은 약 769만 원까지다. 하루 금액 한도가 주문 하나의 한도보다 작으면 작은 쪽으로 센다. 여유를 두면 1주도 안 되지만 1주 값이 한도 안이면 1주씩 판다. 1주 값이 한도를 넘으면 나눌 수 없으므로 그대로 두고 거부된다.
- **나눌 수 없는 매도의 표시.** 1주 값이 한도(둘 가운데 작은 쪽)를 넘는 매도는 다음 날에도 똑같이 거부된다. 사람이 한도를 올리거나 증권사 앱에서 팔아야 한다. 하루 한도에 걸려 내일 이어 파는 나머지와 가르게, [is_unsplittable](../../../src/roboframework/trading/split.py#is_unsplittable)`(order, state, limits) -> bool`이 참인 주문의 이름을 `RunResult.unsplittable`에 담고 [회차 결과 파일](#96-회차-결과-파일)과 [미리 보기](#98-주문-미리-보기-파일)의 그 항목에 `"unsplittable": true`를 붙인다. 가격을 모르는 매도와 매수에는 붙이지 않는다. 설정이 망가져 한도를 모르는 회차에도 붙이지 않는다. 표시일 뿐이라 판정과 주문을 바꾸지 않고, 주문 기록(`journal.jsonl`)에는 적지 않는다.
- **한도는 그대로다.** 조각마다 [위험 관리](EngineRisk.md#43-review_orders)의 판정을 받고, 하루 금액 한도(`max_daily_order_value`)와 하루 주문 수 한도(`max_daily_order_count`)에 조각마다 하나씩 든다. 그래서 하루에 팔 수 있는 금액은 하루 한도까지다. 긴급 정지와 자동 투자 스위치도 조각마다 내기 바로 앞에서 다시 본다.
- **차례.** 나누지 않는 매도(종목 코드 순서), 조각, 매수 순서다. 조각은 종목을 돌아가며 하나씩 낸다(모든 종목의 첫 조각, 그다음 모든 종목의 둘째 조각). 큰 종목 하나가 하루 한도를 다 써서 작은 매도나 다른 종목이 며칠씩 밀리는 일을 막기 위해서다. 매도가 하루 한도를 먼저 쓰므로, 나눠 판 날에는 전에 통과하던 매수가 하루 한도에 걸릴 수 있다.
- **하루 한도에 걸린 나머지.** 오늘 한도에 들지 않는 몫은 조각으로 쪼개지 않고 **종목마다 나머지 주문 하나**로 묶는다. 이 주문은 위험 관리가 `daily_order_value`나 `daily_order_count`(크면 `order_value`도)로 거부하므로, 못 판 수량이 기록, 승인 글, 결과에 한 줄로 드러난다. 나눔의 셈이 틀려도 판정은 위험 관리가 하므로 한도를 넘겨 나가지 않는다. 한 조각도 들지 않으면 나누기 앞의 주문 그대로다.
- **다음 날.** 남은 수량을 따로 적어 두지 않는다. 다음 회차가 그날의 실제 보유와 목표로 다시 셈해 남은 만큼 다시 판다. 그 사이 목표가 바뀌었으면 바뀐 목표를 따른다.
- **주문의 이름.** 조각의 `client_order_id`는 `<나누기 앞의 이름>.<조각 번호 3자리>`다(`20261228-daily-003.001`). 나머지 주문은 그다음 번호다. 회차 이름에는 점이 들 수 없어 다른 주문과 겹치지 않는다. 이름은 날짜, 회차, 종목의 순번, 조각 번호로만 정해져 같은 입력이면 늘 같다. [parent_order_id](../../../src/roboframework/trading/split.py#parent_order_id)`(client_order_id) -> str`가 나누기 앞의 이름을 돌려준다.
- **끊겼을 때.** 하루의 멱등은 회차 단위 그대로다(6의 2). 조각을 내다 프로세스가 죽으면 같은 회차는 `ALREADY_RAN`, 다른 회차는 `INTERRUPTED`라 남은 조각을 이어 내지 않는다. 사람이 계좌를 확인해 받아들인 뒤의 회차는 그때의 실제 보유로 셈하므로 보유보다 더 팔지 않는다.
- **일부만 체결, 실패, 답을 모름.** 조각 하나가 실패하거나 답을 모르면(`place_failed`) 남은 조각과 매수를 내지 않는다(6의 10). 이미 나간 조각은 그대로 둔다. 다음 회차의 [맞춰 보기](#42-규칙)는 같은 종목의 조각을 모두 더한 범위로 보유를 견준다. 일부만 체결된 조각의 남은 수량은 다음 날 보유로 남아 다시 셈한다.
- **급락한 날.** 급락 때문에 따로 파는 길은 없다. 장중 감시는 [알리기만 한다](Data.md#15-장중-감시). 보유를 비우는 매도(현금 목표)도 이 회차로만 나가므로 같은 규칙을 따른다.

## 7. 위험 관리 설정을 붙이는 계약

실제로 붙이는 일(Docker, 서비스)은 infra 범위다. 주문 컨테이너는 다음을 지킨다.

- 위험 관리 설정 파일([위험 관리 설계 3.1](EngineRisk.md#31-위치와-형식))이 있는 폴더를 컨테이너에 **읽기 전용**으로 붙이고, `ROBOFRAMEWORK_RISK_SETTINGS`에 컨테이너 안 경로를 준다. 긴급 정지 파일(`halt_file`)도 그 폴더 안에 둔다. 호스트에서 사람이 `python -m roboframework.risk halt`로 만들면 컨테이너가 다음 확인에서 본다. 컨테이너는 이 폴더에 쓰지 못한다.
- 그 폴더는 저장소, 실험 폴더, 모델이 쓰는 폴더와 겹치지 않는다. 모델·에이전트가 도는 컨테이너에는 붙이지 않는다.
- 주문 기록 폴더(`ROBOFRAMEWORK_TRADING_DIR`)는 읽고 쓰게 붙인다. 위험 관리 설정 폴더와 다른 곳이다.
- 주문 컨테이너는 `RiskGate.from_env`로 만든다. 경로가 없으면 시작하지 않는다.
- 예외: 텔레그램 봇 컨테이너는 긴급 정지 명령(`/halt`, `/resume`)을 위해 이 폴더를 쓰기로 붙이되, 설정 파일 자체는 읽기 전용으로 덮어 붙여 한도를 바꾸지 못하게 한다. 봇은 모델·에이전트 코드를 돌리지 않는다(E901).

## 8. 계좌 폴더

증권사 계좌 하나에 폴더 하나를 둔다. 그 계좌의 주문 기록과 증권사 연결의 파일을 모두 이 폴더에 둔다. 두 기록(엔진의 주문 기록과 [증권사 쪽 주문 기록](Connectors.md#555-주문-기록과-client_order_id))이 계좌마다 하나씩 짝을 이루게 하기 위해서다. 두 계좌가 한 폴더를 함께 쓰지 않는다.

[AccountPaths](../../../src/roboframework/trading/accounts.py#AccountPaths)`(folder: Path)`가 경로를 정한다. 폴더는 절대 경로여야 한다(`ValueError`). [AccountPaths.from_env](../../../src/roboframework/trading/accounts.py#AccountPaths.from_env)`(environ)`는 `ROBOFRAMEWORK_TRADING_DIR`에서 읽는다(없거나 상대 경로면 `ValueError`).

| 속성 | 파일 | 쓰는 곳 |
| --- | --- | --- |
| `folder` | 계좌 폴더(권한 700) | |
| `journal_file` | `journal.jsonl` | [주문 기록](#3-주문-기록) |
| `lock_file` | `lock` | [잠금](#31-위치와-잠금) |
| `token_file` | `kis_token.json` | `KisPaperBroker`의 `token_path`(모의투자 접근 토큰). 시세 쪽 실전 토큰과 다른 파일이다. |
| `broker_orders_file` | `kis_orders.json` | `KisPaperBroker`의 `order_journal_path` |
| `live_orders_file` | `live_orders.json` | `KisLiveBroker`의 `order_journal_path`. 실전 계좌의 폴더에만 생긴다([실전 절차 설계 3.4](EngineLive.md#34-허가와-실전-연결의-코드)) |
| `live_stop_file`, `live_clears_file` | `stopped.json`, `live_clears.jsonl` | 실전이 스스로 잠근 것과 사람이 푼 기록([실전 절차 설계 7.3](EngineLive.md#73-이상이-났을-때)). 실전 계좌의 폴더에만 생긴다 |
| `results_dir` | `results/` | 회차마다 결과 파일 `<회차 ID>.json`([9.6](#96-회차-결과-파일)) |
| `last_result_file` | `last_result.json` | 마지막 회차의 결과 |
| `service_days_dir` | `service/days/` | 매매 서비스의 하루 상태 파일([컨테이너 배치 설계 13.4](Deploy.md#134-상태-파일)). 이 구성 요소는 읽기만 한다([9.7](#97-투자-이력-올리기)). |
| `service_targets_dir` | `service/targets/` | 매매 서비스가 주문에 쓴 목표 파일의 사본(같은 문서의 13.3). 이 구성 요소는 읽기만 한다([9.12](#912-묶음의-한-달)). |
| `bundle_month_file` | `bundle_month.jsonl` | 닫힌 묶음, 체결의 견줌을 본 달, 굳힌 달([9.12](#912-묶음의-한-달)) |
| `supabase_session_file` | `supabase_session.json` | 회원 계정의 세션 파일([외부 연결 설계 9.4](Connectors.md#94-세션-파일)). `ROBOFRAMEWORK_SUPABASE_SESSION`(절대 경로)이 있으면 그 파일을 쓴다([AccountPaths.session_file](../../../src/roboframework/trading/accounts.py#AccountPaths.session_file)). |
| `owner_file` | `supabase_owner.json` | 이 계좌 폴더의 투자 이력을 올리는 회원([9.7.7](#977-계좌-폴더의-회원)) |
| `auto_trading_file` | `auto_trading.json` | 자동 투자 스위치([6.3](#63-자동-투자-스위치)). 엔진 API도 쓴다. |
| `auto_sign_in_file` | `supabase_auto_sign_in.json` | 저절로 다시 로그인하기를 멈춘 까닭(사람의 로그아웃, 틀린 비밀번호)([9.7.8](#978-저절로-다시-로그인하기)) |

- 계좌 폴더 밖에서 읽는 것은 둘이다. 위험 관리 설정 `ROBOFRAMEWORK_RISK_SETTINGS`(읽기 전용, [7절](#7-위험-관리-설정을-붙이는-계약))와 시세 데이터 폴더 `ROBOFRAMEWORK_DATA_DIR`(읽기만, [9.2](#92-최근가와-종목))다. 키는 [키 보관](EngineSecrets.md)에서 `get_secret`으로 읽는다.
- 컨테이너에 붙일 때 계좌 폴더는 읽고 쓰게, 나머지 둘은 읽기 전용으로 붙인다.

### 8.1 정한 계좌

계좌의 이름은 `paper`(모의)와 `live`(실전) 둘이고, 프로세스마다 환경 변수 `ROBOFRAMEWORK_ACCOUNT`([ACCOUNT_ENV](../../../src/roboframework/trading/accounts.py#ACCOUNT_ENV)) 하나로 정한다([실전 절차 설계 4절](EngineLive.md#4-계좌마다-가르기)). [named_account](../../../src/roboframework/trading/accounts.py#named_account)`(environ) -> AccountMode | None`이 읽는다. 비었으면 `None`이고 모의로 본다. 다른 값이면 `ValueError`이고 어느 명령도 시작하지 않는다(종료 코드 2). 주문 명령에는 이 이름의 인자를 두지 않는다. 부르는 매매 서비스는 자기 환경을 그대로 물려주면 된다. 목표 명령과 같은 변수다.

| 견주는 것 | 틀릴 때 |
| --- | --- |
| 목표 파일의 `account`([9.3](#93-목표-파일), [TargetFile.is_for](../../../src/roboframework/trading/targets.py#TargetFile.is_for)). 칸이 없으면 모의의 것이다. 그래서 **`live`인 목표는 모의가, 칸이 없는 목표는 실전이** 거절한다 | `WRONG_ACCOUNT` |
| **계좌 폴더**([foreign_folder](../../../src/roboframework/trading/accounts.py#foreign_folder)). 아래 | `WRONG_ACCOUNT`. 폴더에 아무것도 쓰지 않음 |
| 증권사 연결의 `mode` | 실전으로 정했는데 모의면 부르기 전에 `WRONG_ACCOUNT`. 모의로 정했는데 실전이면 지금처럼 `LIVE_ACCOUNT` |
| 주문 기록의 마지막 받아들이기의 종류 | `WRONG_ACCOUNT` |

- **남의 폴더에는 한 바이트도 쓰지 않는다.** `adopt`, `run`, `fills`, `transfer`는 시작할 때 [foreign_folder](../../../src/roboframework/trading/accounts.py#foreign_folder)`(paths, account) -> str | None`로 폴더를 읽기만 해서 본다. 다른 계좌의 것이면 결과 파일, `stopped.json`, 기록의 잠금 파일도 만들지 않고 1로 끝난다. 전에는 거절하면서 모의의 `last_result.json`을 실전의 것으로 덮었다.
  - `account.json`이 있으면 모의 명령은 거절한다. 실전 명령은 이 파일이 있어도 마지막 `adopted` 줄이나 모의 전용 파일이 모의 계좌를 가리키면 그 폴더에 쓰지 않는다.
  - 장부가 깨지면 온전한 줄에서 마지막으로 확인할 수 있는 계좌 종류를 찾는다. 그 종류가 명령과 다르면 쓰지 않는다. 빈 `adopted` 줄은 앞에서 확인한 계좌 종류를 덮지 않는다. 모의는 `stopped.json`을 보지 않는다([실전 절차 설계 7.3](EngineLive.md#73-이상이-났을-때)).
  - 실전은 `account.json`이 없는데 기록을 읽을 수 없거나, 모의의 `kis_orders.json`이 있거나, `last_result.json`이나 `service/days/`의 파일이 `live`의 것이 아니어도 거절한다. 빈 폴더와 스위치만 있는 폴더는 새 폴더다.
  - 실전은 허가를 먼저 본다. 허가가 없으면 폴더를 보기 앞에 멈추고, 그때도 폴더에 쓰지 않는다.
  - `run`은 표준 출력에 `run None: wrong_account, exit code 1`과 `message:` 줄을, 표준 오류에 `stopped: <까닭>`을 낸다. 모의의 명령이 `account.json`을 만난 때는 표준 오류만이다. 잠그지 않았으므로 잠겼다고 하지 않는다. `--preview-out`에 남은 파일은 지우되, 파일이나 심볼릭 링크가 남의 폴더 안에 있으면 그대로 둔다.
- 제 폴더에서 난 `WRONG_ACCOUNT`(목표, 연결의 종류)이면 회차는 증권사를 부르지 않고 주문 기록에 아무 줄도 쓰지 않는다. 회차 ID가 없으므로 결과는 `last_result.json`에만 남는다. 그날의 한 번을 쓴 것이 아니라서 바른 목표로 다시 돌릴 수 있다. 종료 코드는 1이다. 시험 회차도 같고 파일을 쓰지 않는다.
- 계좌 받아들이기(4.3)와 체결 적기(9.9)도 증권사와 기록의 종류를 같은 규칙으로 보고 `ValueError`(체결은 그 하위의 [WrongAccountError](../../../src/roboframework/trading/fills.py#WrongAccountError))로 거절한다. 종료 코드는 1이다.
- 체결 적기, `transfer`, `auto off`, 모의의 `auto on`([_require_own_journal](../../../src/roboframework/trading/cli.py#_require_own_journal))는 기록의 마지막 `adopted` 줄의 종류만 본다([other_account](../../../src/roboframework/trading/journal.py#other_account)). 다른 계좌의 폴더면 아무것도 쓰지 않고 1로 끝난다. 다른 줄이 망가졌어도 모의는 앞처럼 적고, 종류를 읽을 수 없으면 모의는 앞처럼 지나가고 실전은 거절한다. **`auto off`는 기록이 깨졌거나 종류를 읽을 수 없어도 실전에서도 듣는다.** 다른 계좌의 폴더임이 뚜렷할 때만 거절한다. 실전의 `auto on`은 더 많이 본다([실전 절차 설계 3.5](EngineLive.md#35-실전의-자동-투자-켜기)).
- **실전 연결은 조회만 하고, 주문하는 구현은 없다**(S79). 연결은 [open_broker](../../../src/roboframework/trading/open_broker.py#open_broker) 하나가 만든다([실전 절차 설계 3.4](EngineLive.md#34-허가와-실전-연결의-코드)). 실전으로 정하면 쓸 수 있는 허가가 있을 때만 만들고, 모의 연결로 대신하지 않는다. 지금은 허가를 만들 수 없으므로 이름을 `live`로 바꿔도 주문과 조회는 0건이다.
- 이름을 정한 때에만 [회차 결과 파일](#96-회차-결과-파일)에 `account`가, `status`의 출력에 `account:` 줄이 는다. 정하지 않으면 파일, 기록, 출력이 앞과 바이트까지 같다.
- 모의의 주문 기록에는 `wrong_account`와 `live_refused`가 적히지 않는다. 그래서 투자 이력 표의 상태 목록([9.7.2](#972-표와-열의-대응))에 더하지 않는다.
- 한도 파일의 이름은 [위험 관리 3.4](EngineRisk.md#34-계좌의-이름과-실전의-한도), 허가, 계좌의 확인값, 장부, 승인은 [8.2](#82-실전에서만-보는-것)에 있다.

### 8.2 실전에서만 보는 것

[정한 계좌](#81-정한-계좌)가 실전이면 `run`이 아래를 스스로 본다([실전 절차 설계 4.4](EngineLive.md#44-주문-명령이-스스로-보는-것)). 매매 서비스를 거치지 않고 명령을 바로 불러도 같다. 끄는 인자는 없다. 하나라도 어긋나거나 모르면 `LIVE_REFUSED`(종료 코드 1)이고 증권사를 부르지 않는다. 모의에는 하나도 듣지 않는다.

[LiveGuard](../../../src/roboframework/trading/live_guard.py#LiveGuard)가 본다. 만들기는 [LiveGuard.from_env](../../../src/roboframework/trading/live_guard.py#LiveGuard.from_env)`(paths, inputs, environ)`이고, 회차는 시작할 때와 **주문마다 내기 바로 앞에** [LiveGuard.refusal](../../../src/roboframework/trading/live_guard.py#LiveGuard.refusal)`(*, now, targets_sha256, cash_only, dry_run, placing=None) -> str | None`을 부른다. 글이면 까닭이고 `None`이면 된다. 허가, 휴장일, 요청, 답을 그때마다 새로 읽는다. `OrderRunner`는 실전인데 `live`나 `auto_switch`가 없거나, `RiskGate`의 계좌가 다르면 만들어지지 않는다(`ValueError`).

| 보는 것 | 규칙 | 시험 회차 |
| --- | --- | --- |
| 허가 | [LivePermit](../../../src/roboframework/trading/live_guard.py#LivePermit)이 있고 그날이 `first`부터 `until`까지에 든다. `read`([PermitLevel](../../../src/roboframework/trading/live_guard.py#PermitLevel))면 시험 회차만 된다. `sell`이면 목표가 모두 현금이어야 하고 매수는 내지 않는다 | 같음 |
| 거래일 | `ROBOFRAMEWORK_MARKET_HOLIDAYS`의 휴장일 파일로 본다. 변수, 파일, 그해가 없으면 모름이라 거절한다 | 같음 |
| 시간대 | 개장부터 30분([START_WITHIN](../../../src/roboframework/trading/live_guard.py#START_WITHIN)) 뒤까지만 시작한다. 개장 45분([ORDER_WITHIN](../../../src/roboframework/trading/live_guard.py#ORDER_WITHIN)) 뒤가 지나면 남은 주문을 내지 않는다. 늦게 여는 날은 그날의 개장부터 센다 | 보지 않음 |
| 승인 | `ask`는 날마다, `run`은 묶음이나 정책의 첫 거래일부터 세 거래일([ASK_DAYS_AFTER_CHANGE](../../../src/roboframework/trading/live_guard.py#ASK_DAYS_AFTER_CHANGE)) 동안 있어야 한다. `sell`은 묻지 않는다. `run`인데 첫 거래일을 모르면 거절한다 | 보지 않음 |
| 끝나지 않은 물러나기 | 물러나기의 요청이 남았거나 있는지 모르면 시작하지 않고, 도는 중에 생기면 남은 매수를 내지 않는다([실전 절차 설계 7.2](EngineLive.md#72-되돌리기와-물러나기)). `sell` 허가와, 현금 목표로 파는 것은 막지 않는다 | 보지 않음 |
| 하루 한 회차 | 주문 기록에 그날 시작한 회차가 이름과 상관없이 있으면 `ALREADY_RAN`이다. 실패한 회차도 그날의 한 번이다. 시작 앞의 거절은 회차 줄이 없으므로 들지 않는다 | 그 한 번에 들지 않음 |
| 회차의 이름과 조정 | `--name`과 `--adjust`를 주면 아무것도 하지 않고 2로 끝난다. `run_once`도 `daily`가 아닌 이름과 `adjust`를 `ValueError`로 거절한다 | 같음 |
| 자동 투자 스위치 | 파일이 없거나 깨졌으면 꺼짐이다([6.3](#63-자동-투자-스위치)) | 같음 |
| 한도 | **증권사를 부르기 앞에** 파일을 읽는다. 읽을 수 없거나, 계좌의 이름이 다르거나, 이름이나 한도가 하나라도 빠졌으면 `LIVE_REFUSED`이고 그날의 한 번을 쓰지 않는다([실전 절차 설계 4.2](EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사)의 1). 회차 가운데 틀려지면 모든 주문이 거부된다. 허가의 `max_account_value`와 한도 파일의 것 가운데 작은 쪽을 쓴다([위험 관리 3.4](EngineRisk.md#34-계좌의-이름과-실전의-한도)). 허가의 값은 [LiveGuard.account_cap](../../../src/roboframework/trading/live_guard.py#LiveGuard.account_cap)`()`이 준다 | 같음 |

**승인의 요청과 답.** 요청의 이름은 `live-trade-<날짜>-<목표 파일의 SHA-256 앞 8자>`([live_request_id](../../../src/roboframework/trading/live_guard.py#live_request_id))다. 매매 서비스가 물을 때 계좌 폴더의 `service/requests/<이름>.json`([AccountPaths.live_request_file](../../../src/roboframework/trading/accounts.py#AccountPaths.live_request_file))에 요청을 적고, 봇이 실전 답 폴더(`ROBOFRAMEWORK_TELEGRAM_DIR`)의 `answers/<이름>.json`에 답을 적는다([컨테이너 배치 설계 14.3](Deploy.md#143-텔레그램-폴더)의 모양 그대로). 요청은 봇이 쓰지 못하는 계좌 폴더에 둔다.

```json
{"format": "roboframework.live-request", "format_version": 1, "request_id": "live-trade-2026-12-28-1a2b3c4d",
 "account": "live", "day": "2026-12-28", "targets_sha256": "<64자>",
 "asked_at": "2026-12-28T08:00:00+09:00", "expires_at": "2026-12-28T09:00:00+09:00"}
```

- 요청의 이름, 계좌, 날, 해시 전체가 지금 것과 모두 같아야 한다. 해시는 목표로 읽은 바로 그 바이트의 것(`TargetFile.sha256`)이라, 읽은 뒤 파일이 바뀌어도 어긋나지 않는다.
- **꺼진 스위치와 긴급 정지는 그날의 한 번을 쓴다.** 둘은 회차를 시작한 뒤에 보므로(6의 3과 9) `AUTO_OFF`나 `HALTED`로 끝난 날에 다시 켜거나 정지를 풀어도 그날은 `ALREADY_RAN`이고 다음 거래일부터다. 위의 표의 거절(허가, 거래일, 시간대, 승인, 한도)은 쓰지 않으므로 고친 뒤 시간대 안에서 다시 돌릴 수 있다.
- **휴장일 파일에서 지난해를 지우지 않는다**([9.12](#912-묶음의-한-달)와 같음). `run` 허가는 묶음의 첫 거래일부터 센 거래일의 수를 보므로, 새해의 첫 며칠에는 지난해의 날까지 거슬러 센다. 지난해가 없으면 거래일을 몰라 그 며칠의 회차가 거절된다. 너무 깊어 읽을 수 없는 휴장일 파일과 답도 까닭을 남기고 거절한다.
- 답은 `approved`이고 `expired`가 아니며, 답한 때가 `asked_at`과 같거나 뒤이고 `expires_at` 앞이고 지금보다 뒤가 아니어야 한다. 요청이나 답이 없거나 읽을 수 없으면 승인이 없는 것이다.

**주지 않은 입력은 모름이고 거절이다.** [LiveInputs](../../../src/roboframework/trading/live_guard.py#LiveInputs)의 기본은 모두 모름이다. 명령은 [LiveAccess.inputs](../../../src/roboframework/trading/live_access.py#LiveAccess.inputs)`()`를 준다. 명령줄에는 이것을 바꾸는 인자가 없다.

| 입력 | 답 | 어긋나거나 모를 때 |
| --- | --- | --- |
| `permit` | 쓸 수 있는 허가([실전 절차 설계 3.4](EngineLive.md#34-허가와-실전-연결의-코드)) | `None`이거나 까닭을 담은 [LivePermitError](../../../src/roboframework/trading/live_guard.py#LivePermitError). 거절 |
| `wrong_account` | 허가, `account.json`, 연결을 만든 키의 확인값이 서로 다르면 까닭 | 회차를 시작할 때는 `WRONG_ACCOUNT`, 주문마다는 `LIVE_REFUSED` |
| `wrong_targets` | 목표의 묶음이 실전 장부의 지금 것이 아니면 까닭 | `WRONG_ACCOUNT` |
| `bundle_since` | 지금 묶음이나 정책의 첫 거래일(장부의 `from`) | `run` 허가의 거절 |
| `leaving` | 끝나지 않은 물러나기의 요청이 있으면 까닭, 없으면 `None` | 매수의 거절 |
| `record_account` | 첫 받아들이기가 부르는 `account.json` 만들기 | 예외 |

- `adopt`, `run`, `fills`는 맨 먼저 [LiveGuard.permit_refusal](../../../src/roboframework/trading/live_guard.py#LiveGuard.permit_refusal)`(day)`을 본다. 허가가 없으면 증권사 연결을 만들지 않고, 결과 파일도 쓰지 않고 1로 끝난다. **지금은 허가를 만들 수 없어 셋이 늘 여기서 멈춘다.**
- 허가 때문에 멈춘 글은 텔레그램에 그대로 간다. 그래서 까닭과 할 일(컴퓨터의 터미널에서 `live permit`)을 쉬운 한국어 한 줄로 적는다([NO_PERMIT](../../../src/roboframework/trading/live_guard.py#NO_PERMIT)). 없거나 읽을 수 없음, 기간이 끝났거나 앞섬, 보기만 하거나 팔기만 하는 허가를 가려 말한다. 실전의 거절은 앞에 예외의 이름을 붙이지 않고 `stopped: <글>`로 찍는다. 서비스와 봇은 이 글자를 견주지 않는다.
- 그다음 연결을 만들 때 확인값이 다르면 `run`은 `WRONG_ACCOUNT`의 결과 파일을 남기고, 나머지 둘은 까닭을 말하고 1로 끝난다. 목표의 묶음은 목표 파일을 읽은 바로 뒤에 본다. 읽은 뒤 파일이 바뀌었으면(해시가 다르면) 모름이다. 여기까지는 증권사를 부르지 않고 그날의 한 번도 쓰지 않는다.
- **증권사의 오늘 주문.** 회차가 계좌를 조회하고 맞춰 본 바로 뒤에 `BrokerClient.get_day_orders`([외부 연결 설계 5.2](Connectors.md#52-brokerclient))로 그날의 주문을 모두 읽는다. 주문 기록의 그날 `placed` 줄과 주문 번호, 종목, 방향, 수량이 모두 같은 것만 아는 주문이다([unknown_day_orders](../../../src/roboframework/trading/fills.py#unknown_day_orders)). 모르는 주문이 한 건이라도 있으면 `RECONCILE_STOPPED`이고, 다 읽지 못하거나 읽다가 어떤 오류든 나면 `BROKER_ERROR`다. 앱에서 낸 정정과 취소도 새 번호의 주문이라 모르는 주문이다. 시험 회차도 같다. 둘 다 회차를 시작한 뒤이므로 그날의 한 번을 쓴다. 모의는 이 조회를 하지 않는다.
- **스스로 잠근 것.** `stopped.json`이 있거나 읽을 수 없으면 진짜 회차는 위의 표보다 먼저 `LIVE_REFUSED`다. 시험 회차는 그대로 돌고, 메시지에 잠긴 까닭과 주문이 나가지 않는다는 말을 더한다. 주문마다 내기 앞에도 다시 본다. 언제 잠그고 어떻게 푸는지는 [실전 절차 설계 7.3](EngineLive.md#73-이상이-났을-때)에 있다.

## 9. 명령

[main](../../../src/roboframework/trading/cli.py#main)`(argv=None, *, environ=None, clock=None, broker_factory=None) -> int`는 `python -m roboframework.trading`([진입점](../../../src/roboframework/trading/__main__.py))의 명령을 실행하고 종료 코드를 돌려준다. `clock`과 `broker_factory`는 테스트가 가짜를 넣는 자리다.

### 9.1 만들기

- 증권사: [정한 계좌](#81-정한-계좌)가 모의일 때만 만든다. `KisPaperBroker.from_env(token_path=paths.token_file, order_journal_path=paths.broker_orders_file, instrument_for=…)`. 키는 `get_secret`으로 읽는다([외부 연결 설계 5.5.1](Connectors.md#551-만들기)). `instrument_for`는 [9.2](#92-최근가와-종목)의 종목표다.
- 비용 모델: `KisCostModel.bankis()`. 시장 표는 비운다(코스피·코스닥은 세금 합계가 같고, 코넥스는 다루지 않는다. [자금 배분 설계 3.5](Allocation.md#35-kiscostmodel)).
- 위험 관리: `RiskGate.from_env`. 주문 기록: 계좌 폴더의 `OrderJournal`.

### 9.2 최근가와 종목

[read_market](../../../src/roboframework/trading/prices.py#read_market)`(data_dir: Path, today: date) -> `[MarketView](../../../src/roboframework/trading/prices.py#MarketView)는 저장된 원주가 일봉(`RawDailyBarStore`, 국내)에서 `today` 앞 14일부터 `today`까지를 읽는다.

- `prices`: 종목마다 마지막 봉의 종가. 종가가 0 이하인 봉은 건너뛴다. 주문은 원주가로 나가므로 수정주가가 아니라 원주가를 쓴다.
- `instruments`: 종목 코드에서 `Instrument`로. 주식과 ETF는 저장 일봉의 `asset_class`로 가른다. [MarketView.instrument_for](../../../src/roboframework/trading/prices.py#MarketView.instrument_for)`(symbol)`는 표에 없는 코드를 국내 주식으로 본다(증권사 응답의 종목을 바꿀 때 쓴다).
- `last_day`: 가장 늦은 봉의 날. 봉이 하나도 없거나 `last_day`가 `today`보다 7일([MAX_PRICE_AGE_DAYS](../../../src/roboframework/trading/prices.py#MAX_PRICE_AGE_DAYS)) 넘게 이르면 [StalePricesError](../../../src/roboframework/trading/prices.py#StalePricesError)다. 수집이 멈춘 채 오래된 가격으로 주문하지 않기 위해서다.

### 9.3 목표 파일

[load_target_file](../../../src/roboframework/trading/targets.py#load_target_file)`(path: Path, market: MarketView, *, day: date) -> `[TargetFile](../../../src/roboframework/trading/targets.py#TargetFile)는 연구 쪽이 낸 그날의 목표 파일, 곧 [실험 설계 5.6](Experiments.md#56-그날의-목표-비중)의 `roboframework.daily-targets` 판 1과 모의 보유 판단용 판 2를 읽는다. `day`는 주문할 날(명령에서는 지금의 서울 날짜)이다. 파일은 실험 쪽의 `TargetsBook`이 `<목표 폴더>/<YYYY-MM-DD>.json`으로 둔다.

```json
{
  "format": "roboframework.daily-targets", "format_version": 1,
  "day": "2026-12-24", "close_day": "2026-12-23", "attempt": 7, "...": "...",
  "target": {
    "weights": [
      {"market": "KR", "asset_class": "stock", "symbol": "005930", "weight": "0.1"},
      {"market": "KR", "asset_class": "etf", "symbol": "069500", "weight": "0.2"}
    ],
    "cash": "0.7"
  },
  "tranches": ["..."], "predictions": {"...": "..."}
}
```

읽는 것은 아래뿐이다. 나머지 키(`attempt`, `tranches`, `predictions` 등)는 보지 않는다.

- `format`은 `"roboframework.daily-targets"`, `format_version`은 `1` 또는 `2`다. 모양을 모르는 파일은 [TargetsError](../../../src/roboframework/trading/targets.py#TargetsError)(`ValueError`의 하위 예외)다.
- `day`가 주문할 날과 같아야 한다. 다르면 다른 날의 목표이므로 `TargetsError`다.
- `account`는 이 목표를 받을 계좌다([실험 설계 5.6](Experiments.md#56-그날의-목표-비중)). 칸이 없거나 `paper`, `live`여야 하고 아니면 `TargetsError`다. 정한 계좌와 견주는 것은 [8.1](#81-정한-계좌)이다.
- `target.weights[]`의 항목마다 `market`, `asset_class`, `symbol`, `weight`를 읽는다. 시장은 `KR`만 받는다. 종목은 저장 일봉에 있어야 하고(최근가가 있어야 하므로) 그 종류가 파일의 `asset_class`와 같아야 한다. 같은 종목이 두 번 나오면 틀린 것이다.
- `target.cash`는 원화(`KRW`) 현금 비중이다.
- 비중은 문자열로 쓴 수다. JSON 실수는 받지 않는다(이진 부동소수라). 음수도 받지 않는다.
- 현금은 파일에 한 종목처럼 이미 들어 있으므로 종목 비중과 현금의 합은 1이어야 한다. 1에서 [SUM_TOLERANCE](../../../src/roboframework/trading/targets.py#SUM_TOLERANCE)(`0.0001`, 백분율로 0.01%, E873·E879)보다 더 벗어나면 `TargetsError`다. 그 안의 차이(글로 쓴 수의 반올림)만 원화 현금에 더하거나 빼서 합을 정확히 1로 맞춘다. 그래서 현금이 0보다 작아지면 `TargetsError`다. 그 밖의 검사(0 이상 1 이하 등)는 `TargetWeights`가 한다.
- `TargetWeights.as_of`는 `close_day`(결정하는 날)의 장 마감 15:30(서울)이다.
- `TargetFile`은 `target: TargetWeights`, `attempt: int | None`(파일의 `attempt`, 정수가 아니면 `None`), `cash: Decimal`(파일에 적힌 현금 비중, 맞추기 전), `account: AccountMode | None`(파일의 `account`, 칸이 없으면 `None`), `sha256: str | None`(읽은 파일 전체의 SHA-256)이다. [load_targets](../../../src/roboframework/trading/targets.py#load_targets)`(path, market, *, day) -> TargetWeights`는 그 `target`만 돌려준다.
- 파일을 읽을 수 없거나, JSON이 아니거나, 읽을 수 없을 만큼 깊거나, 모양·값이 틀리면 `TargetsError`다. 명령은 2로 끝난다([9.5](#95-종료-코드)).

판 2는 명시적으로 `account: "paper"`와 `holdings_review`를 갖는다. [목표 파일 머리 검사](../../../src/roboframework/trading/targets.py#validate_target_header)가 종가일의 온전한 모의 보유 코드 목록 `known`과 그중 재검토할 코드 목록 `review`를 [보유 검토 자료](../../../src/roboframework/trading/targets.py#HoldingsReview)로 읽는다. 각 목록은 중복 없는 숫자·영문 대문자 6자리 코드다. 검토할 주식은 주문 비중에 들어갈 수 없으며 주문 엔진은 [검토 종목 비중 검사](../../../src/roboframework/trading/targets.py#HoldingsReview.check_weights)로 그 조건을 다시 확인한다. 판 1은 이 필드를 받을 수 없으며, 판 2는 비중만 돌려주는 `load_targets`에서 거절한다. 기존 엔진은 판 2의 버전에서 멈춘다.

같은 목표 사본의 해시로 미리 보기와 주문을 연결한다. 모의 주문 엔진은 실행 시점 장부와 대조한 국내 주식에서 `review`에 들거나 `known`에 없던 보유를 찾아 배분의 `kept`로 전달한다. 이런 보유는 현재 수량을 유지한다. `known`에 있던 주식을 실행 시점 계좌가 이미 모두 팔았다면 그 종목의 목표 비중을 현금으로 돌리고 재매수를 건너뛴다. 자료가 충분한 보유의 명시적 비중 0은 전량 매도로 계산한다. 보유의 가격까지 없으면 기존 계좌 평가 검사에서 주문 전에 중단한다. 검토로 거래하지 않은 종목 코드는 배분 장부와 미리 보기의 `review_holdings`에 기록한다. [보유 판단에 쓰는 예측](Experiments.md#567-모의-보유-종목의-추가-예측)

- 완화 후보의 모의 확인에는 운영자가 [paper-pilot admit](../../../src/roboframework/trading/paper_import.py#admit)으로 발행한 SHA-256을 함께 받아 격리된 연구 목표를 해당 사전 등록의 날짜에 한 번 적용한다. 적용 때 기록한 사본의 파일 지문을 주문 파일을 고르기 전에 다시 확인한다. 연구 정책과 심사 기록의 지문, 예측과 연구 설정을 확인한 목표만 모의 계좌에 둔다. 해당 날짜에는 매매 서비스가 [받은 목표를 읽으며](../../../src/roboframework/trading/paper_import.py#scheduled_target) 다른 목표로 대체하지 않는다. 실전 서비스는 이 입구를 쓰지 않고, 모의 서비스의 주문·위험 검사와 중지 동작은 그대로 적용된다. [등록 후 사본 지문 검증](../../../src/roboframework/trading/paper_import.py#admitted_target)과 [입력 시험](../../../tests/unit/roboframework/trading/test_paper_import.py)으로 날짜와 계좌의 경계를 확인한다.


### 9.4 명령

| 명령 | 하는 일 |
| --- | --- |
| `adopt [--baseline N] [--note TEXT]` | [계좌 받아들이기](#43-계좌-받아들이기). 보유 종목 수, 원화 현금, 기준 평가액을 출력한다. |
| `transfer --amount N [--note TEXT]` | [입출금 기록](#52-입출금). `N`은 부호가 있는 원 금액이다. |
| `run --targets FILE [--name NAME] [--dry-run] [--preview-out PATH] [--adjust ADJUST [--adjust-sha256 HEX]]` | 하루 회차([6](#6-하루-주문-한-회)). `FILE`은 그날의 [목표 파일](#93-목표-파일)이다. `ADJUST`는 [주문 조정 파일](#910-주문-조정-파일)이고 시험 회차와 진짜 회차 모두에 쓸 수 있다. 진짜 회차는 `--adjust-sha256`(승인받은 조정 파일의 SHA-256)이 꼭 있어야 하고, 없거나 `--adjust` 없이 주면 아무것도 하지 않고 2로 끝난다. `--preview-out`은 시험 회차가 [주문 미리 보기 파일](#98-주문-미리-보기-파일)을 `PATH`에 쓰게 한다. `--dry-run` 없이 주면 아무것도 하지 않고 2로 끝난다. `--name`의 기본은 `daily`. 실전으로 정했으면 `--name`과 `--adjust`는 2로 거절한다([8.2](#82-실전에서만-보는-것)). `--dry-run`은 [시험 회차](#62-시험-회차)다. 상태, 맞춰 보기 문제, 판정(주문마다 통과·거부와 이유), 증권사가 받은 주문을 출력한다. |
| `paper-us-holdings` | 정해진 모의 계좌에서 미국 보유를 한 번 읽어 계좌 폴더의 `us_paper_holdings.json`을 갱신한다. 성공하면 보유 건수와 완료 시각만 출력한다. 아래의 모의 계좌 조건을 확인한다. |
| `sync --alias NAME` | 주문 기록을 Supabase 투자 이력 표에 올린다([9.7](#97-투자-이력-올리기)). 올린 행과 이미 있던 행의 수, 건너뛴 회차를 출력한다. |
| `fills [--date YYYY-MM-DD]` | 그날 체결을 주문 기록에 `fill` 줄로 더한다([9.9](#99-체결-내역)). 적은 줄, 바뀌지 않은 주문 수, 문제를 출력한다. |
| `compare --date YYYY-MM-DD \| --month YYYY-MM` | 주문 기록과 저장된 일봉만 읽어 모의 체결을 백테스트의 체결 모델과 견준다([9.11](#911-모의-체결과-백테스트의-견줌)). 하루의 줄이나 한 달의 요약을 JSON으로 출력한다. 증권사를 부르지 않는다. |
| `bundle status\|reviewed\|settle\|close [--month YYYY-MM] [--unknown\|--never-qualified] [--reason TEXT]` | [묶음의 한 달](#912-묶음의-한-달). `status`는 그달(기본은 이번 달)을 다시 세어 JSON 한 줄로 낸다. 순수익의 견줌은 남은 답만 읽고, 없으면 돌릴 명령을 말한다. `reviewed`는 끝난 달의 체결 견줌을 보았다고, `close`는 그달의 묶음을 닫는다고(진 묶음이면 `lost`, 아니면 실전에 넣지 않기로 한 `declined`) 적고, `settle`은 끝난 달의 결과를 굳힌다(`--unknown`은 끝내 모르는 달, `--never-qualified`는 그때도 자격이 없었음을 확인한 달. 둘은 까닭이 꼭 있어야 함). 셋은 `--month`가 꼭 있어야 한다. 이미 적은 것이면 그대로 두고 0이다. 끝나지 않은 달의 `reviewed`, 모의 매매 기록이 없는 달의 `reviewed`, 모르는 묶음의 `close`, 결과를 아직 모르거나 사람이 정해야 하는 달의 `settle`, 깨진 표시 파일은 1이고, `ROBOFRAMEWORK_MARKET_HOLIDAYS`가 없거나 틀린 달은 2다. 증권사를 부르지 않는다. |
| `sign-in --email EMAIL` | 회원 계정에 로그인해 세션 파일을 쓴다. 비밀번호는 터미널에서 묻는다(인자와 환경 변수로 받지 않는다). 계좌 폴더의 회원 확인과 임시 파일 방식은 엔진 API와 같다([9.7.7](#977-계좌-폴더의-회원)). 다른 회원이면 1, 틀린 이메일 모양이면 2다. |
| `check-session [--json]` | 회원 계정의 로그인 상태를 확인하고 필요하면 갱신하거나 저절로 다시 로그인한다([9.7.8](#978-저절로-다시-로그인하기)). 상태 이름 하나를 출력한다. `--json`이면 `{"status": "<상태>", "detail": "<고정된 글>"}` 한 줄이다. 종료 코드는 `ok`·`renewed`·`signed_in_again`이 0, 다른 상태(`not_configured` 포함)가 1이다. 이 명령이 없는 옛 판은 argparse의 `invalid choice`로 2다. |
| `sign-out` | 회원 계정에서 로그아웃하고 세션 파일을 지운다. 사람이 로그아웃했다는 사실을 남겨 저절로 다시 로그인하지 않게 한다([9.7.8](#978-저절로-다시-로그인하기)). 주인 파일이 없으면 먼저 지금 세션의 회원을 주인으로 정하고, 정하지 못하면 로그아웃하지 않고 1이다([9.7.7](#977-계좌-폴더의-회원)). |
| `auto on\|off\|status [--reason TEXT]` | [자동 투자 스위치](#63-자동-투자-스위치)를 켜고 끄고 본다. 상태(`on`·`off`), 바꾼 시각과 곳, 까닭, 문제(망가진 파일)를 출력한다. `on`은 모의로 부른 명령이 실전 계좌를 만나면 거부하고 1, 실전으로 정한 명령이면 [조건을 보고 사람에게 묻는다](EngineLive.md#35-실전의-자동-투자-켜기)(하지 못하면 1), 쓰지 못하면 1, 틀린 까닭(200자 넘음, 제어 문자)은 2다. 긴급 정지는 바꾸지 않는다. `status`는 망가진 파일이면 꺼짐과 문제를 출력하고 0이다. |
| `status` | 계좌를 받아들였는지, 기준 평가액, 오늘의 하루 시작 평가액([5.1](#51-기준-평가액과-하루-시작-평가액), 오늘 회차가 없으면 `None`)과 주문 금액·수, 마지막 회차와 그 상태·멈춘 이유, 긴급 정지 여부(위험 관리 설정이 없거나 정지 파일을 볼 수 없으면 `unknown`. 실전은 까닭도, [위험 관리 설계 5.4](EngineRisk.md#54-실전의-정지를-보는-자리)), 자동 투자 스위치(`on`·`off`, 망가진 파일이면 까닭)를 출력한다. 실전으로 정했으면 스스로 잠근 까닭(`live stop:`, 없으면 `no`)도 보인다. 증권사를 부르지 않는다. |
| `live clear --reason TEXT` | 실전이 스스로 잠근 것을 푼다([실전 절차 설계 7.3](EngineLive.md#73-이상이-났을-때)). 터미널에서만 된다. `live permit`과 `live revoke`는 [같은 문서의 3.4](EngineLive.md#34-허가와-실전-연결의-코드)에, `live open`, `enter`, `rollback`, `leave`, `repair`는 [7.5](EngineLive.md#75-묶음을-바꾸는-명령)에 있다. |

**미국 모의 보유 갱신.** `ROBOFRAMEWORK_TRADING_DIR`의 기존 모의 폴더를 사용한다. 실전 표시, 다른 계좌의 폴더 또는 링크인 폴더·토큰·저장본은 조회 전에 거절한다. [계좌·경로 차단 시험](../../../tests/unit/roboframework/api/test_us_market_holdings.py#test_us_paper_refresh_rejects_an_unsafe_destination_before_broker_access)이 이 동작을 확인한다. 토큰은 모의 폴더의 `kis_us_holdings_token.json`을 사용한다. [publish_us_paper_holdings](../../../src/roboframework/trading/paper_holdings.py#publish_us_paper_holdings)가 검증된 보유 자료를 저장한다. 국내 시세나 주문 장부를 갱신할 필요가 없다. 갱신 실패는 상태 1이고 마지막 성공본을 보존한다. 모의 세션의 인증과 미국 보유 조회만 사용한다. [미국 모의 보유 응답과 저장본](EngineApi.md#2311-경로)

### 9.5 종료 코드

| 코드 | 뜻 |
| --- | --- |
| 0 | 성공. 회차가 `DONE`이고 거부된 주문이 없음, `ALREADY_RAN`(다시 부른 것), `adopt`·`transfer`·`status`·`sign-in`·`sign-out` 성공, `check-session`의 `ok`·`renewed`·`signed_in_again`, `sync`가 건너뛴 회차 없이 끝남 |
| 1 | 멈춤. `DONE`·`ALREADY_RAN`·`AUTO_OFF`가 아닌 회차 상태, 받아들이기 거부(미체결 주문, 정한 계좌가 아님, 가격 없음), 실전으로 정함(허가 없음, 구현 없음), 오래된 가격, 증권사 오류, 망가진 기록, `sync`의 로그인 안 됨·네트워크·서버 오류·실전 계좌·건너뛴 회차, 로그인 실패, `check-session`의 다른 상태(`not_configured` 포함), `fills`의 문제·조회 실패, 실전이 스스로 잠근 회차(`DONE`이어도) |
| 2 | 설정·입력 오류. 환경 변수가 없거나 틀림(`ROBOFRAMEWORK_ACCOUNT`의 모르는 이름 포함), 목표 파일 오류, 주문 조정 파일 오류(없음, 모양, 다른 날, 다른 목표 파일), 잘못된 인자(`fills`의 날짜 포함) |
| 3 | 거부. 회차는 `DONE`이지만 위험 관리가 거부한 주문이 하나 이상 있음 |
| 4 | 자동 투자 꺼짐. 회차가 `AUTO_OFF`(시험 회차 포함). 고장이 아니므로 1과 나눈다 |

[exit_code_for](../../../src/roboframework/trading/results.py#exit_code_for)`(result: RunResult) -> int`가 회차 결과의 코드를 정한다.

### 9.6 회차 결과 파일

텔레그램 알림 같은 다른 구성 요소가 읽는 모양이다. `run`은 시험 회차가 아니면 끝날 때 [result_record](../../../src/roboframework/trading/results.py#result_record)`(result, *, at, exit_code, account=None) -> dict`로 만든 JSON을 [write_result](../../../src/roboframework/trading/results.py#write_result)`(paths, record)`로 `results/<회차 ID>.json`과 `last_result.json`에 쓴다(권한 600 임시 파일을 이름 바꿔). 회차 ID가 없는 결과(`LOCKED`, `JOURNAL_ERROR`, `INTERRUPTED`, `NOT_ADOPTED`, `WRONG_ACCOUNT`, 시작 앞의 `LIVE_REFUSED`)는 `last_result.json`에만 쓴다. 시험 회차는 파일을 쓰지 않는다.

```json
{
  "version": 1,
  "at": "2026-12-24T00:00:00+00:00",
  "run_id": "2026-12-24-daily",
  "status": "done",
  "exit_code": 3,
  "dry_run": false,
  "message": "",
  "issues": [{"kind": "position_mismatch", "symbol": "005930", "detail": "..."}],
  "decisions": [{"client_order_id": "20261224-daily-001", "symbol": "005930", "side": "buy", "quantity": "10", "approved": false, "reasons": ["order_value"], "details": ["..."]}],
  "orders": [{"order_id": "0000117057", "client_order_id": "20261224-daily-001", "symbol": "005930", "side": "buy", "quantity": "10", "status": "pending"}]
}
```

- 키 값과 계좌 번호는 넣지 않는다. 금액·수량은 문자열이다.
- 모의 계좌에서 원화 미수금을 확인한 회차에만 `unpaid`(양수 금액 문자열)를 더한다. 회차의 상태와 기존 오류는 그대로 기록한다. 주문 명령은 이때만 회차 상태 바로 다음의 표준 출력에 `unpaid: <금액>`을 한 줄 더 낸다. 시험 회차는 결과 파일이 없어 이 줄로 받는다.
- [계좌의 이름](#81-정한-계좌)을 정한 회차에만 맨 바깥에 `"account": "paper"`나 `"live"`가 붙는다.
- [주문 조정 파일](#910-주문-조정-파일)로 돈 회차에만 `adjust`(`{"file_sha256", "changes": [{"symbol", "before", "after"}]}`, 수량은 문자열)가 붙는다. 조정 없이 돈 회차의 모양은 그대로다.
- 실전의 `INTERRUPTED`와 `JOURNAL_ERROR`에만 `"explain": "<글>"`이 붙는다([failure_note](../../../src/roboframework/trading/results.py#failure_note)). 앞의 회차가 도중에 멈춤과 주문 기록이 깨짐(몇째 줄인지)을 쉬운 한국어로 말하고, 사람이 다음에 칠 명령을 넣는다. 텔레그램으로 가는 글이라 경로와 계좌번호가 없다. 시험 회차는 파일이 없으므로 같은 글을 표준 출력의 `explain: ` 줄로 낸다. 모의에는 둘 다 없다.
- 실전이 [스스로 잠근](EngineLive.md#73-이상이-났을-때) 회차에만 맨 바깥에 `"stopped": "<까닭>"`이 붙는다. `status`가 `done`이어도 붙을 수 있다.
- [나눌 수 없는 매도](#64-한도를-넘는-매도-나누기)의 `decisions[]` 항목에만 `"unsplittable": true`가 붙는다. 그 밖의 항목에는 칸이 없다(거짓으로 적지 않는다).

### 9.7 투자 이력 올리기

`sync`는 사용자 컴퓨터의 주문 기록을 Supabase의 투자 이력 표([외부 연결 설계 10.2](Connectors.md#102-표와-열))에 올린다. 사용자 컴퓨터에 먼저 적고 Supabase를 거기에 맞추므로, 언제 다시 돌려도 빠진 행만 더한다. [sync_history](../../../src/roboframework/trading/history.py#sync_history)`(paths, *, alias, client) -> SyncSummary`가 하고, 명령은 그 결과를 출력한다. [매매 서비스](Deploy.md#138-투자-이력-올리기)는 모의 계좌의 업로드 별칭을 설정한 경우에 장 마감 뒤 이 명령을 호출한다.

#### 9.7.1 읽는 곳

- 계좌 폴더의 `journal.jsonl`([3절](#3-주문-기록)), `results/<회차 ID>.json`([9.6](#96-회차-결과-파일)), 매매 서비스의 `service/days/<날짜>.json`([컨테이너 배치 설계 13.4](Deploy.md#134-상태-파일))만 읽는다. 어느 것도 고치지 않는다.
- 기록은 [잠금](#31-위치와-잠금)을 잡은 채 읽고, 다 읽으면 잠금을 풀고 나서 네트워크를 부른다. 회차가 도는 중이면 잠금을 못 잡아 멈춘다(종료 코드 1). 그래서 쓰는 중인 줄을 읽지 않는다.
- 끝난 회차(`run_finished`가 있는 회차)만 올린다. 표의 행은 고칠 수 없으므로([외부 연결 설계 10.4](Connectors.md#104-바꿀-수-없는-기록)) 끝나지 않은 회차를 올리면 그 상태로 굳기 때문이다.

#### 9.7.2 표와 열의 대응

| 표 | 열 | 오는 곳 |
| --- | --- | --- |
| `trading_accounts` | `broker`, `mode`, `alias` | `kis`, 마지막 `adopted`의 계좌 조회 `mode`, `--alias`. `account_suffix`는 보내지 않는다(계좌번호를 올리지 않는다, S79). |
| `trading_runs` | `run_id`, `day`, `started_at` | `run_started`의 `run`, `day`, `at` |
| | `status`, `placed_count`, `finished_at` | `run_finished`의 `status`, `placed`, `at` |
| | `dry_run`, `message` | 회차 결과 파일의 `dry_run`, `message`(가린 뒤). 결과 파일이 없으면 `false`, 빈 글 |
| | `approval` | 그날 상태 파일이 없거나 `approval_needed`가 거짓이면 `not_required`, 참이면 `approval`(`approved`·`rejected`·`expired`) |
| `trading_orders` | `run_id`, `client_order_id`, `market`·`symbol`·`asset_class`, `side`, `quantity`, `order_type`, `limit_price`, `order_value`, `submitted_at` | `submitting`의 `run`(회차 행의 `id`), `request`, `value`, `at` |
| | `broker_order_id`, `submitted_status` | 같은 `client_order_id`의 `placed`의 `order.order_id`, `order.status`. `placed`가 없으면(`place_failed`, 결과 모름) 둘 다 보내지 않는다. |
| `account_valuations` | `day`, `cash`, `holdings_value`, `taken_at` | 그날 끝난 회차 가운데 마지막 회차의 `snapshot`(`phase: after`)과 그 회차의 `account_state`의 `last_prices`. `cash`는 원화 예수금, `holdings_value`는 원화 보유의 수량 × 가격 × 승수([5.1](#51-기준-평가액과-하루-시작-평가액)과 같은 셈) |
| `trading_fills` | `order_id` | `fill` 줄의 `client_order_id`로 찾은 주문 행의 `id` |
| | `day`, `broker_order_id`, `original_order_id` | `fill` 줄의 `day`, `order_id`, `original_order_id` |
| | `filled_quantity`, `added_quantity`, `average_price`, `filled_amount` | 같은 이름의 값(누적 수량, 이번에 늘어난 수량, 누적 평균가, 누적 금액. 금액을 모르면 `null`) |
| | `fee`, `tax`, `estimated_cost` | 같은 이름의 값. 증권사가 주지 않은 수수료·세금은 `null`로 보내고 0으로 바꾸지 않는다. 비용 모델의 어림은 `estimated_cost`에만 있다. |
| | `ordered_at`, `notified_at` | 같은 이름의 값(`notified_at`은 비면 `null`) |

- 금액·수량은 `Decimal`의 글로 보낸다. `user_id`는 보내지 않고 표의 기본값(로그인한 사람)에 맡긴다.
- 회차 뒤 계좌 조회는 주문을 낸 직후라 시장가 주문이 아직 체결되지 않았을 수 있다. 그래서 평가는 "회차를 마친 때의 계좌"이고 그날 종가의 평가가 아니다. `after` 조회가 없거나(조회 실패, 주문 전에 멈춘 회차) 보유 종목의 가격이 `last_prices`에 없으면 그날 평가를 올리지 않는다. 그날 뒤에 끝난 회차가 생기면 다음 `sync`에서 그 회차로 올린다. 이미 올린 날의 평가는 바꾸지 않는다.
- **체결(`trading_fills`)** 은 `fill` 줄 하나가 한 행이다([9.9](#99-체결-내역)). 주문마다 누적이 늘 때마다, 정정 주문이면 정정 주문 번호로 줄이 생기므로 일부 체결 뒤 더 체결된 주문은 행이 여럿이다. 체결 행은 주문 행을 가리키므로, 주문 행이 아직 없는 체결(주문의 회차가 끝나지 않았거나 건너뛴 회차)은 이번에 보내지 않고 [SyncSummary](#976-로그인과-실패)의 `fills_waiting`에 그 `client_order_id`를 적는다. 주문이 올라간 다음 `sync`에서 함께 올라간다.
- **새 표가 없을 때**: 체결 표가 아직 옛 모양이면(사용자가 [두 번째 마이그레이션](Connectors.md#101-파일과-실행-순서)을 적용하지 않음) PostgREST가 없는 열이나 표로 답한다(PostgreSQL `42703`·`42P01`, PostgREST `PGRST204`·`PGRST205`, [PostgREST 오류 표](https://docs.postgrest.org/en/stable/references/errors.html)). 그때는 체결만 건너뛰고 경고(`trading_fills is not migrated yet …`)를 남기며, 계좌·회차·주문·평가의 올리기는 성공으로 끝난다(종료 코드 0). 체결은 기록에 남아 있고 매번 처음부터 다시 견주므로, 새 표를 적용한 뒤 설정을 바꾸지 않아도 다음 `sync`가 밀린 체결을 모두 올린다. 다른 표에서 같은 오류가 나면 지금처럼 멈춘다.
- **표가 아직 받지 않는 회차 상태**: `trading_runs.status`의 SQL 제약은 처음에 `auto_off`([6.3](#63-자동-투자-스위치))를 몰랐다. 그래서 `auto_off` 회차는 다른 회차와 따로, 다른 회차·주문을 올린 뒤에 올린다. 그 묶음이 제약 위반(PostgreSQL `23514`)으로 거절되면 `auto_off` 회차와 그 회차의 주문만 미루고(체결은 주문 행을 기다리는 것으로 남는다) 경고(`trading_runs does not accept auto_off yet …`)를 남기며 올리기는 성공으로 끝난다(종료 코드 0, 매매 서비스가 고장으로 되풀이해 알리지 않음). 다른 상태로 바꿔 올리지 않는다. 상태를 더하는 마이그레이션(connectors가 만든다)을 적용하면 설정을 바꾸지 않아도 다음 `sync`가 미룬 회차, 주문, 체결을 채운다. `auto_off`가 아닌 회차에서 같은 오류가 나면 지금처럼 멈춘다. 평가는 회차와 따로 올린다.

#### 9.7.3 중복 없음

- 표마다 먼저 이 계좌의 이미 있는 열쇠를 읽고([select_all](../../../src/roboframework/trading/history.py#PostgrestClient.select_all), `GET /rest/v1/<표>?select=…&account_id=eq.<id>&order=id.asc`, 1,000행씩 `limit`·`offset`, 서버의 최대 행 수가 더 작을 수 있으므로 빈 쪽이 올 때까지), 없는 행만 `POST`로 더한다([insert](../../../src/roboframework/trading/history.py#PostgrestClient.insert), 500행씩, `Prefer: return=representation`로 새 행의 `id`를 받음). 표마다 유일한 기본 키 `id`로 모든 쪽을 정렬해, 질의 결과의 행 순서가 달라져 기존 행을 놓치는 일을 막는다. 열쇠는 계좌는 `alias`, 회차는 `run_id`, 주문은 `client_order_id`, 평가는 `day`, 체결은 `(day, broker_order_id, filled_quantity)`다(표의 유일 제약 `(account_id, day, broker_order_id, filled_quantity)`와 같음. 증권사 주문 번호는 날마다 새로 매겨질 수 있다). 체결의 수량은 `numeric`이라 PostgREST가 JSON 숫자로 줄 수 있으므로 `Decimal`로 읽어 값으로 견준다(`300`과 `"300.0"`은 같다). 그래서 같은 체결을 다시 올려도 두 번 들어가지 않는다.
- `on conflict`로 넘기는 upsert(`Prefer: resolution=ignore-duplicates`)는 쓰지 않는다. 넘긴 행은 응답에 오지 않아 주문이 가리킬 회차의 `id`를 다시 읽어야 하고, 겹침의 기준 열을 표의 제약과 맞춰 적어야 하기 때문이다. update를 쓰는 upsert는 권한이 없다.
- 여러 쪽을 읽는 동안 다른 프로세스가 행을 더하면 이미 읽은 쪽의 앞에도 새 행이 들어갈 수 있다. 그사이 추가된 같은 행 때문에 `POST`가 HTTP 409(PostgreSQL `23505`, 겹침)이면 그 표를 다시 읽고 남은 행만 한 번 더 넣는다. 그래도 409면 멈춘다.
- 계좌 행은 `alias`로 찾는다. 찾은 계좌의 `mode`가 기록의 `mode`와 다르면 다른 계좌의 별칭이므로 멈춘다.
- 별칭은 1~40자이고 숫자가 여섯 자리 이상 이어지면 보내기 전에 거부한다(계좌번호를 별칭으로 넣지 않게, S79).

#### 9.7.4 가리기

- 회차의 `message`는 보내기 전에 숫자가 여섯 자리 이상 이어진 곳을 모두 `***`로 바꾼다([mask_long_numbers](../../../src/roboframework/trading/history.py#mask_long_numbers)). 계좌번호(8자리 이상)를 한 번 더 막기 위해서다(E953). 증권사 주문 번호와 날짜도 함께 가려지지만 주문 번호는 주문 행에 따로 있다.
- 접근 토큰과 공개 키는 로그, 예외 메시지, 출력에 넣지 않는다. 서버나 HTTP 함수의 오류 글에 있으면 `***`로 가린다.

#### 9.7.5 실전 계좌

실전 계좌의 기록은 올리지 않는다. 마지막 `adopted`의 계좌 조회가 `live`이면 아무것도 보내지 않고 멈춘다(종료 코드 1). 실전 주문 경로가 없고(S79) 실전 계좌의 회차는 `LIVE_ACCOUNT`로 멈춘 것뿐이라 올릴 것이 없으며, 실전 계좌의 기록이 생기는 일 자체가 잘못이기 때문이다. 받아들이지 않은 계좌도 올리지 않는다.

#### 9.7.6 로그인과 실패

- 주소는 환경 변수 `SUPABASE_URL`, 공개 키는 `get_secret("SUPABASE_PUBLISHABLE_KEY")`로 읽어 [SupabaseAuth](Connectors.md#91-만들기)를 만들고, 부를 때마다 `access_token()`으로 토큰을 받는다. PostgREST는 [PostgrestClient](../../../src/roboframework/trading/history.py#PostgrestClient)가 `<SUPABASE_URL>/rest/v1/<표>`를 표준 라이브러리 HTTP로 부르며 헤더는 `apikey`, `Authorization: Bearer <접근 토큰>`이다.
- 올리기 전에 [9.7.8](#978-저절로-다시-로그인하기)의 길로 세션을 갖춘다(서버에 회원을 묻지는 않는다). 세션이 없거나 갱신이 거부되면(`NOT_SIGNED_IN`, `SESSION_EXPIRED`) 저장된 이메일·비밀번호로 한 번 다시 로그인하고 이어서 올린다. 그래도 세션이 없으면 상태 이름과 `sign-in`을 하라는 글과 함께 멈춘다(1). 주소·키가 없으면(`CONFIG`) 2다.
- 네트워크 오류, HTTP 오류(PostgREST의 `code`, `message`를 담음), 모양이 틀린 응답은 [SyncError](../../../src/roboframework/trading/history.py#SyncError)로 멈춘다(종료 코드 1). 다시 부르지 않는다. 그때까지 올린 행은 남고, 다시 돌리면 빠진 것만 올린다. 표를 계좌 → 회차 → 주문 → 평가 → 체결 순서로 올리므로 주문이 가리킬 회차와 체결이 가리킬 주문은 늘 먼저 있다.
- 그날 상태 파일이 깨졌거나 승인이 필요했는데 답이 없는 회차는 건너뛰고(그 회차의 주문과 평가도), 까닭을 출력하고 1로 끝난다. 다른 회차는 올린다. 결과 파일이 깨졌으면 메시지를 빈 글로 두고 경고한다.
- 계좌 폴더의 회원과 세션의 회원이 다르면 멈춘다([9.7.7](#977-계좌-폴더의-회원)).
- [SyncSummary](../../../src/roboframework/trading/history.py#SyncSummary): 표마다 더한 행 수(`added`)와 이미 있던 행 수(`existing`), 건너뛴 회차와 까닭(`skipped`), 올리지 않은 평가의 날(`unvalued`), 주문 행이 없어 기다리는 체결의 주문(`fills_waiting`), 경고(`warnings`, 새 표가 없어 건너뛴 체결 포함)다. 명령은 경고와 기다리는 체결을 출력하되 종료 코드는 바꾸지 않는다.

#### 9.7.7 계좌 폴더의 회원

한 계좌 폴더의 기록은 한 회원의 표에만 올린다. 다른 사람으로 로그인한 채 `sync`하면 같은 계좌의 이력이 그 사람의 표에 통째로 들어가 섞이기 때문이다(S79). 표의 행 수준 보안은 회원끼리 행을 막을 뿐 이 일을 막지 못한다.

- 계좌 폴더의 `supabase_owner.json`(권한 600, `{"user_id", "bound_at"}`)이 그 회원이다. 사용자 ID(Supabase의 `sub`)만 두고 이메일과 토큰은 두지 않는다.
- [owner_of](../../../src/roboframework/trading/owner.py#owner_of)`(paths) -> str | None`가 읽는다. 없으면 `None`, 읽지 못하거나 모양이 틀리면 [OwnerError](../../../src/roboframework/trading/owner.py#OwnerError)다.
- [check_owner](../../../src/roboframework/trading/owner.py#check_owner)`(paths, user_id, *, at) -> bool`: 파일이 없으면 그 회원으로 정하고(파일을 씀) 참, 같은 회원이면 참, 다르면 `OwnerError`다.
- `sync`는 올리기 전에 세션 파일의 사용자(서버를 부르지 않는 `session_user`)로 `check_owner`를 부른다. 처음 올리는 회원이 그 계좌 폴더의 회원이 된다. 다른 회원이면 아무것도 보내지 않고 멈춘다(종료 코드 1, 글에 이메일과 ID를 넣지 않음). 세션이 없으면 지금처럼 `sign-in`을 하라는 글로 멈춘다.
- 엔진 API의 로그인도 같은 파일로 다른 회원의 로그인을 거부한다([엔진 API 설계 2.9](EngineApi.md#29-post-v1authsign-in)).
- **로그인·가입·로그아웃의 확인**은 [member](../../../src/roboframework/trading/member.py) 한 곳에 있고 명령줄(`sign-in`, `sign-out`)과 엔진 API(2.9~2.11)가 함께 쓴다. 주인 파일이 없는 채 세션만 바뀌면 다음 회원이 주인으로 굳어 앞 회원의 이력을 통째로 올리기 때문이다.
  - [bind_signed_in](../../../src/roboframework/trading/member.py#bind_signed_in)`(paths, auth, *, at) -> bool`: 주인 파일이 없고 세션 파일에 회원이 있으면 그 회원을 주인으로 정한다(`check_owner`). 새로 정했으면 참이다. 주인 파일을 쓰지 못하면 `OwnerError`다. 세션 파일을 읽지 못하면(`AccountError`) 정할 회원을 모르므로 아무것도 하지 않고 거짓이다.
  - **로그아웃**은 세션을 지우기 전에 `bind_signed_in`을 부른다. 주인 파일을 쓰지 못하면 로그아웃하지 않고(세션 파일을 그대로 두고) 까닭을 답한다(명령줄 종료 코드 1). 그래서 로그아웃한 뒤 다른 회원으로 로그인해도 앞 회원이 주인으로 남아 거부된다.
  - **가입**도 서버를 부르기 전에 `bind_signed_in`을 거치고, 주인이 있으면 서버를 부르지 않고 거부한다.
  - **로그인**은 [sign_in_member](../../../src/roboframework/trading/member.py#sign_in_member)`(paths, make_auth, target, email, password, *, at) -> SignedIn`이 한다. 기준 회원(주인, 없으면 지금 세션의 회원)을 정하고, 같은 폴더의 임시 세션 파일 `.<세션 파일 이름>.signin-<16진수>`로 로그인한 뒤 기준과 다른 회원이면 받은 세션을 서버에서 끝내고 지운다(`OwnerError(other_user=True)`). 같으면 `check_owner`로 주인을 정하거나 확인하고 임시 파일을 세션 파일로 바꿔 넣는다. 그 사이 다른 프로세스가 다른 회원을 주인으로 정했거나(진 쪽) 세션 파일을 바꿔 넣지 못하면 받은 세션을 서버에서 끝내고([end_session](../../../src/roboframework/trading/member.py#end_session)`(pending)`, 서버 실패는 넘어간다) 실패를 낸다. 엔진 API의 가입도 같다. [SignedIn](../../../src/roboframework/trading/member.py#SignedIn)은 `user`와 `owner_newly_bound`(이번 로그인으로 주인이 새로 정해졌는지)다.
  - [remove_stale_sign_ins](../../../src/roboframework/trading/member.py#remove_stale_sign_ins)`(target) -> int`: 로그인 도중 죽어 남은 임시 세션 파일(토큰이 들어 있다)을 지우고 지운 수를 돌려준다. 로그인을 시작할 때마다, 엔진 API를 켤 때 부른다. 그때 다른 프로세스가 로그인하던 중이면 그 로그인이 세션 파일 오류로 실패할 수 있다(다시 하면 된다). 토큰을 디스크에 남기지 않는 쪽을 고른다.
  - [session_lock](../../../src/roboframework/trading/member.py#session_lock)`(target, *, timeout=120.0)`: 세션 파일 옆 `.<이름>.lock`의 `flock` 잠금(문맥 관리자). 끝없이 기다리지 않는다. `timeout`초 안에 잡지 못하면 포기하고 `AccountError(STORAGE)`를 낸다(저절로 다시 로그인하기에서는 `unreachable`, 다음 확인에서 다시 한다). 로그인, 로그아웃, 저절로 다시 로그인하기가 함께 잡는다([9.7.8](#978-저절로-다시-로그인하기)). `sign_in_member`는 이 잠금을 잡고 하고, 잠금을 이미 잡은 쪽은 `sign_in_member(..., locked=True)`로 부른다.
  - [sign_out_member](../../../src/roboframework/trading/member.py#sign_out_member)`(paths, auth, target, *, at) -> None`: 잠금을 잡고(`target`은 `auth`의 세션 파일) `bind_signed_in`, 사람이 로그아웃했다는 기록([9.7.8](#978-저절로-다시-로그인하기)), 서버 로그아웃과 세션 파일 지우기를 이 차례로 한다. 명령줄 `sign-out`과 엔진 API의 로그아웃이 쓴다. 사람의 로그인이 성공하면 `sign_in_member`가 이 기록과 틀린 비밀번호 기록을 지운다.
  - [require_email](../../../src/roboframework/trading/member.py#require_email)`(email) -> str`: 이메일 모양(앞부분 하나, `@` 하나, 빈 칸 없는 점으로 나뉜 도메인)이 아니면 `ValueError`다(`a@@b.c`, `@b.c`, `a@.c`, `a@b.`, `a@b@c.d`). 서버를 부르기 전에 본다. 명령줄은 종료 코드 2, 엔진 API는 400이다.
- **주인도 세션도 없을 때**: 주문 기록이나 올린 이력이 이미 있어도 주인 파일이 없고 세션이 없거나 깨졌으면(읽지 못함. 깨진 세션은 기준으로 삼지 않는다) **처음 로그인한 회원이 그 계좌 폴더의 주인이 된다**. 엔진은 앞서 누가 올렸는지 알 길이 없기 때문이다(표는 회원끼리 막혀 있어 다른 회원의 행을 볼 수 없다). 그래서 로그인 답에 `owner_newly_bound`(엔진 API 2.9)를 싣고, 명령줄은 `this member now owns the account folder`를 출력해 사람이 알아채게 한다. 예전에 다른 회원으로 올렸던 폴더라면 사람이 로그아웃하고 그 회원으로 다시 들어가야 하는데, 주인 파일이 생겼으므로 `supabase_owner.json`을 손으로 지워야 한다.
- 회원을 바꾸는 길은 만들지 않는다. 정말 바꿔야 하면 사람이 매매를 멈춘 뒤 `supabase_owner.json`을 지우고 새 회원으로 로그인한다. 앞 회원의 표에 올린 행은 그대로 남는다.

#### 9.7.8 저절로 다시 로그인하기

투자 이력을 올리는 회원 계정의 로그인이 풀려도 사람 손 없이 다시 로그인한다(S61). 매매 서비스가 하루 한 번 `sync`를 돌리므로, 갱신 토큰이 거부되었다는 까닭만으로 이력이 밀리지 않게 하기 위해서다. 주문 길(`adopt`, `run`, `fills`)에는 닿지 않는다.

- **저장된 이메일·비밀번호**: 키 보관소의 `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`를 `get_secret`으로 읽는다([stored_credentials](../../../src/roboframework/trading/session_keeper.py#stored_credentials)`(lookup) -> (email, password)`. 없거나 읽지 못하면 `None`이고 보관소 오류의 글은 버린다)([키 보관 설계 5](EngineSecrets.md#5-키를-읽는-한-곳)). 둘 다 없어도 된다(그때는 `needs_password`). 매매 서비스의 나눈 키 파일에 두 이름을 더해야 컨테이너 안에서 쓴다(infra의 몫).
- **한 곳**: [keep_session](../../../src/roboframework/trading/session_keeper.py#keep_session)`(paths, make_auth, target, *, credentials, password_stamp, at, ask_server) -> SessionCheck`가 `check-session`과 `sync`가 함께 쓰는 길이다. [SessionCheck](../../../src/roboframework/trading/session_keeper.py#SessionCheck)는 `status`([SessionStatus](../../../src/roboframework/trading/session_keeper.py#SessionStatus). [SessionStatus.usable](../../../src/roboframework/trading/session_keeper.py#SessionStatus.usable)이 `ok`·`renewed`·`signed_in_again`이면 참)와 고정된 글 `detail`이다. 글에 이메일, 비밀번호, 토큰, 사용자 ID를 넣지 않는다.
- **잠금**: 세션 파일 옆의 `.<세션 파일 이름>.lock`을 `flock`으로 잡고 아래 차례를 한다. `sign-in`·`sign-out` 명령과 엔진 API의 로그인·로그아웃도 같은 잠금을 잡는다([session_lock](../../../src/roboframework/trading/member.py#session_lock)). 갱신 토큰은 한 번만 쓸 수 있어서, 두 프로세스가 함께 갱신하면 늦은 쪽이 거부되고(`refresh_token_already_used`) 먼저 쪽이 저장한 세션까지 지우기 때문이다. 잠금을 기다린 쪽은 세션 파일을 새로 읽어 앞 프로세스가 갱신한 세션을 쓴다.

차례:

1. 주소나 공개 키가 없으면 `not_configured`다.
2. 회원 파일이 없고 세션 파일에 회원이 있으면 그 회원을 주인으로 정한다([9.7.7](#977-계좌-폴더의-회원)의 로그아웃과 같은 규칙). 그래서 다시 로그인할 때 비교할 회원이 늘 있다.
3. 세션이 있으면 쓸 수 있게 한다. `ask_server`(`check-session`)이면 서버에 회원을 묻고(`current_user`, 접근 토큰이 거부되면 한 번 갱신), 아니면(`sync`) 만료가 가까울 때만 갱신한다(`access_token`). 세션 파일이 바뀌었으면 `renewed`, 아니면 `ok`다. 서버가 답한 회원이 주인과 다르면 `other_user`다. 연결 실패·요청 제한·알 수 없는 응답은 `unreachable`이고 다음 확인에서 다시 한다.
4. 세션이 없거나 갱신이 거부되었으면(`NOT_SIGNED_IN`, `SESSION_EXPIRED`. 거부되면 세션 파일은 지워진다) 다시 로그인을 본다.
   - 사람이 일부러 로그아웃했으면 `signed_out_by_user`. 사람이 다시 로그인할 때까지 하지 않는다.
   - 주인이 없으면(주인도 세션도 없음) `needs_password`. 누구로 들어갈지 사람이 정해야 하기 때문이다.
   - 이메일이나 비밀번호가 없으면 `needs_password`.
   - 앞서 비밀번호가 틀렸고 저장된 비밀번호가 그 뒤 바뀌지 않았으면 서버를 부르지 않고 `wrong_password`.
   - 아니면 [sign_in_member](../../../src/roboframework/trading/member.py#sign_in_member)로 한 번 로그인한다. 비밀번호가 틀렸는데 그 기록을 쓰지 못하면(계좌 폴더에 쓸 수 없음) 상태는 그대로 `wrong_password`이고 `detail`이 기록하지 못해 다음 확인에서 한 번 더 보낸다고 알린다. 주인과 같은 회원일 때만 세션을 바꿔 넣는다. 성공하면 `signed_in_again`, 다른 회원이면 받은 세션을 끝내고 `other_user`(지금 세션은 그대로), 비밀번호가 틀리면(`INVALID_CREDENTIALS`) 틀린 사실을 남기고 `wrong_password`, 연결 실패·요청 제한이면 `unreachable`(남기지 않으므로 다음에 다시 한다), 이메일 확인이 안 된 계정이면 `needs_password`다.
5. 세션 파일을 쓰지 못하는 따위의 저장 오류는 `unreachable`이고 `detail`이 까닭(파일 이름만)을 말한다.

| 상태 | 뜻 | `check-session` 종료 코드 | `sync` |
| --- | --- | --- | --- |
| `ok` | 세션이 쓸 수 있다 | 0 | 올린다 |
| `renewed` | 갱신해 새 세션을 저장했다 | 0 | 올린다 |
| `signed_in_again` | 저장된 이메일·비밀번호로 다시 로그인했다 | 0 | 올린다 |
| `signed_out_by_user` | 사람이 로그아웃해서 하지 않았다 | 1 | 멈춤(1) |
| `needs_password` | 이메일·비밀번호가 없거나, 주인이 없어 누구로 들어갈지 모르거나, 이메일 확인이 안 됨 | 1 | 멈춤(1) |
| `wrong_password` | 저장된 비밀번호가 틀림. 바뀔 때까지 다시 보내지 않는다 | 1 | 멈춤(1) |
| `other_user` | 저장된 계정이나 세션이 계좌 폴더의 회원과 다르다 | 1 | 멈춤(1) |
| `unreachable` | Supabase에 닿지 않음, 요청 제한, 알 수 없는 응답, 세션 파일 저장 오류 | 1 | 멈춤(1) |
| `not_configured` | `SUPABASE_URL`이나 공개 키가 없다 | 1 | 2(지금처럼) |

**남기는 파일** `supabase_auto_sign_in.json`(계좌 폴더, 권한 600, 같은 폴더의 임시 파일에 써서 이름을 바꿈). 비밀번호, 그 해시, 이메일, 토큰을 두지 않는다.

```json
{"signed_out_by_user": {"at": "2026-12-28T06:00:00+00:00"}, "wrong_password": {"at": "2026-12-28T06:00:00+00:00", "password_stamp": "store:<논스>"}}
```

- `signed_out_by_user`는 `sign-out` 명령과 엔진 API의 로그아웃이 쓰고([sign_out_member](../../../src/roboframework/trading/member.py#sign_out_member)), 사람의 로그인(명령, 엔진 API)이 지운다. 저절로 로그인한 성공도 이 파일을 지운다.
- **비밀번호가 바뀐 것을 아는 법**: [password_stamp](../../../src/roboframework/trading/session_keeper.py#password_stamp)`(environ) -> str | None`가 키 보관소(`ROBOFRAMEWORK_SECRETS_FILE`) 저장 파일의 `SUPABASE_PASSWORD` 항목의 논스를 `store:<논스>`로 돌려준다. 논스는 값을 넣을 때마다 새로 뽑는 무작위 값이라(키 보관 설계 3.3) 비밀번호에서 나오지 않고, 바꾸면 반드시 달라진다. 같은 값을 다시 넣거나 나눈 키 파일을 다시 만들어도 달라지므로 그때는 한 번 더 시도한다. 저장 파일에 없으면(환경 변수로 넘김) `None`이고, 그때는 사람이 로그인하기 전까지 다시 하지 않는다.
- [auto_sign_in_marks](../../../src/roboframework/trading/member.py#auto_sign_in_marks)`(paths) -> dict`가 읽고 [mark_auto_sign_in](../../../src/roboframework/trading/member.py#mark_auto_sign_in)`(paths, name, record | None)`가 하나를 남기거나 지운다(남은 것이 없으면 파일을 지운다).
- 읽지 못하는 파일은 아무것도 남지 않은 것으로 본다(저절로 로그인이 한 번 더 시도될 뿐이다).
- 파일이 남은 채 사람이 `supabase_owner.json`을 지워 회원을 바꾸면, 새 회원으로 사람이 로그인할 때 지워진다.

### 9.8 주문 미리 보기 파일

텔레그램 승인 요청([컨테이너 배치 설계 13.5](Deploy.md#135-승인과-알림))이 쓰는 주문 미리 보기다(E960, E963). 매매 서비스와 나눠 쓰는 약속이므로 필수 칸이나 기존 값의 뜻을 바꿀 때는 판을 올린다. 선택 칸 `cash_check`는 그 칸 없이 읽는 서비스와도 호환돼 판 1에 더한다. `run --dry-run --preview-out PATH`가 시험 회차를 돈 뒤 [preview_record](../../../src/roboframework/trading/preview.py#preview_record)`(result, *, target, day, price_day, prices, cost_model, skip_threshold=Decimal("0.005")) -> dict | None`로 만들고 [write_preview](../../../src/roboframework/trading/preview.py#write_preview)`(path, record)`로 쓴다(같은 폴더의 임시 파일에 권한 600으로 써서 이름을 바꿈). 표준 출력은 `--preview-out`이 없을 때와 같고, [현금이 기록과 다르면](#53-현금의-견줌) `cash: ` 줄이 하나 는다. 판정과 주문 경로는 바꾸지 않는다.

```json
{
  "format": "roboframework.order-preview",
  "format_version": 1,
  "day": "2026-12-28",
  "price_day": "2026-12-24",
  "attempt": 7,
  "equity": "10000000",
  "cash_before": "9000000",
  "cash_after": "6998950",
  "target_cash": "0.7",
  "orders": [
    {"symbol": "000002", "side": "sell", "quantity": "100", "price": "10000", "amount": "1000000", "held_before": "100", "target_weight": "0", "approved": true, "reasons": []},
    {"symbol": "000001", "side": "buy", "quantity": "300", "price": "10000", "amount": "3000000", "held_before": "0", "target_weight": "0.3", "approved": true, "reasons": []}
  ],
  "unfilled": [
    {"symbol": "000003", "target_weight": "0.01", "price": "150000", "allotted": "100000", "reason": "below_one_share"}
  ],
  "issues": [],
  "cash_check": {"actual": "9000000", "recorded": "7000000", "allowance": "1000", "text": "현금이 기록보다 2,000,000원 많음", "problem": null}
}
```

| 키 | 뜻 |
| --- | --- |
| `day` | 주문할 날(지금의 서울 날짜) |
| `price_day` | 기준가(원주가 종가)의 날, [9.2](#92-최근가와-종목)의 가장 늦은 봉의 날 |
| `attempt` | 목표 파일의 `attempt`(없으면 `null`) |
| `equity` | 계좌 상태의 평가액([5.1](#51-기준-평가액과-하루-시작-평가액)) |
| `cash_before` | 지금 쓸 수 있는 원화 현금(`available`) |
| `cash_after` | 위험 관리를 통과한 주문이 모두 기준가로 체결된다고 어림한 주문 뒤 현금. 매도는 금액에서 비용을 빼고 더하고, 매수는 금액에 비용을 더해 뺀다. 비용은 회차와 같은 비용 모델(`KisCostModel`)의 그날 값이다. |
| `target_cash` | 목표 파일에 적힌 현금 비중(맞추기 전) |
| `orders` | 판정한 주문마다(매도 먼저, 종목 코드 순서): 종목 코드, 매수·매도, 수량, 기준가, 금액(수량 × 기준가), 주문 전 보유 수량, 목표 비중(목표에 없으면 `"0"`), 위험 관리 통과 여부, 거부 까닭([위험 관리의 RejectReason](EngineRisk.md#42-판정-결과) 값) |
| `unfilled` | 목표 비중이 0보다 큰데 주문 뒤 주식 수가 0인 종목: 종목 코드, 목표 비중, 기준가, 배정 금액(목표 비중 × 배분 평가 금액 `V`, [자금 배분 4.3](Allocation.md#43-계산-순서)), 까닭 |
| `issues` | 맞춰 보기 문제(`kind`, `symbol`, `detail`). 파일을 쓰는 회차에서는 늘 비었다(아래). |
| `cash_check` | [현금의 견줌](#53-현금의-견줌): 증권사의 현금(`actual`), 기록에서 셈한 현금(`recorded`), 보이는 기준(`allowance`), 사람에게 보일 글(`text`, 다르지 않으면 `null`). 셈할 수 없었으면 `recorded`와 `allowance`가 없고 `problem`에 까닭이 있다. 승인을 묻는 글은 `text`가 있을 때만 그대로 한 줄을 붙인다 |

- [주문 조정 파일](#910-주문-조정-파일)을 준 시험 회차는 `orders[]`마다 선택 필드 `original_quantity`(조정 전 자금 배분의 수량)를 더한다. 판은 1 그대로이고, 조정으로 0이 된 매수는 `orders`에 없다. 조정 없이 돈 시험 회차의 모양은 그대로다.
- [나눠 파는 매도](#64-한도를-넘는-매도-나누기)는 종목마다 한 항목으로 합친다. 통과한 조각들이 한 항목(수량과 금액은 합)이고, 하루 한도에 걸려 막힌 나머지가 있으면 `approved`가 거짓인 항목이 하나 더 있다. 두 항목에는 합친 주문 수 `pieces`(정수)를 더한다. 나눈 매도가 없으면 `pieces`가 없고 모양은 그대로다. 그래서 승인 글의 종목 수, 모두 파는 종목, 보유의 바뀜이 그대로 맞는다. 현금 어림의 비용은 조각마다 세어 더한다.
- [나눌 수 없는 매도](#64-한도를-넘는-매도-나누기)의 항목에만 `"unsplittable": true`를 더한다. 1주 값이 한도를 넘어 내일도 팔리지 않는다는 뜻이다. 그런 매도가 없으면 칸이 없고 모양은 그대로다. 판은 1 그대로다.
- `unfilled`의 까닭: 목표 비중이 건너뛰기 기준보다 작으면 `below_skip_threshold`, 1주 값이 배정 금액보다 크면 `below_one_share`, 그 밖(매수 예산이 모자라 줄어 0주)은 `budget_short`다.
- 금액·비중·수량은 `Decimal`의 글이고 꼬리 0을 뗀다(`10000.0000`은 `"10000"`). 계좌번호와 키는 넣지 않는다.
- 시험 회차가 판정까지 가지 못하면(맞춰 보기 문제, 증권사 오류, 계좌를 받아들이지 않음 등, `account`나 `allocation`이 없음) 파일을 쓰지 않는다. 회차를 돌기 전에 `PATH`에 있던 파일은 지운다. 그래서 파일이 있으면 이번 시험 회차의 것이다. 매매 서비스는 파일이 없으면 승인을 요청하지 않는다.
- 판정 뒤 긴급 정지가 켜져 있으면(`HALTED`) 파일은 쓰고 종료 코드는 1이다.
- 파일을 쓰지 못하면(폴더 권한 등) `error: cannot write preview …`를 내고 1로 끝난다.

### 9.9 체결 내역

`fills [--date YYYY-MM-DD]`는 증권사에서 그날(거래소 날짜, 기본은 지금의 서울 날짜) 체결을 읽어 [주문 기록](#3-주문-기록)에 `fill` 줄로 더한다(E973, E986). [record_fills](../../../src/roboframework/trading/fills.py#record_fills)`(journal, broker, *, day, cost_model, at, account=AccountMode.PAPER, stop=None) -> `[FillReport](../../../src/roboframework/trading/fills.py#FillReport)가 하고, 명령은 그 결과를 출력한다. 읽기만 하고 주문하지 않는다. 회차와 맞춰 보기, 위험 관리는 `fill` 줄을 쓰지 않는다.

- 체결은 [BrokerClient.get_fill_summaries](Connectors.md#52-brokerclient)`(day)`로 읽는다. 증권사 주문 하나마다 그날까지 합친 수량과 평균가다. 체결 한 건마다가 아니다.
- 기록의 잠금을 잡고 읽고 쓴다. 회차가 도는 중이면 잠금을 못 잡아 멈춘다(종료 코드 1).
- **열쇠는 (날짜, 주문 번호)**: 증권사 주문 번호는 날마다 새로 매겨질 수 있으므로([외부 연결 설계 5.5](Connectors.md#55-한국투자증권-모의투자-계좌)) 주문 번호만으로 찾지 않는다. `placed` 줄은 그 회차의 `day`와, `fill` 줄은 그 줄의 `day`와, 읽은 체결은 조회한 날과 묶는다.
- **우리 주문과 잇기**: 그날 `placed` 줄의 증권사 주문 번호(`order.order_id`)와 같으면 그 주문이다. 아니고 `original_order_id`(정정 주문의 원주문 번호)가 그날 우리 주문 번호와 같으면 그 주문의 정정이다(E989). 둘 다 아니면 `unknown_order` 문제로 알리고 적지 않는다. 사람이 낸 주문이거나, 결과를 모르는 주문(`place_failed`)이 실제로 나간 것일 수 있다. 버리지 않고 출력한다.
- **두 번 적지 않기**: (날짜, 증권사 주문 번호)마다 마지막 `fill` 줄의 `filled_quantity`보다 커졌을 때만 새 줄을 쓴다. 다른 날 같은 번호의 줄은 견주지 않는다. 같으면 건너뛴다. 옛 줄은 고치지 않는다. 그래서 여러 번 돌려도 되고, 일부 체결 뒤 더 체결되면 새 줄이 하나 더 생긴다. 줄었으면 `decreased` 문제로 알리고 적지 않는다.
- **맞지 않음**: 이은 주문과 종목 코드나 매수·매도가 다르면 `mismatch` 문제로 알리고 적지 않는다. 한 주문(정정 포함)의 합친 체결 수량이 주문 수량을 넘으면 적고 `overfilled` 문제로 알린다.
- `filled_quantity`는 그 증권사 주문의 합친 수량, `added_quantity`는 앞 줄보다 늘어난 수량, `average_price`·`filled_amount`·`ordered_at`·`notified_at`은 증권사가 준 값이다. 종목(`instrument`)과 `client_order_id`는 우리 주문의 것이다.
- **비용**: `fee`, `tax`는 증권사가 준 값이고 주지 않으면 `null`이다. 0으로 적지 않는다. 한국투자증권 모의 계좌는 주지 않는다(5.5.8). `estimated_cost`는 [KisCostModel](Allocation.md#35-kiscostmodel)의 그날 값으로 `filled_quantity`를 `average_price`에 사고판다고 어림한 수수료와 세금의 합이다. 이름대로 어림이며 실제 값과 섞지 않는다.
- **실전에서만**: `stop`([LiveStop](../../../src/roboframework/trading/live_stop.py#LiveStop))을 받아 [스스로 잠근다](EngineLive.md#73-이상이-났을-때). 또 `get_day_orders`로 그날의 주문을 모두 읽어, 기록에 없는 것(체결되지 않은 것도)을 `unknown_order`로, 우리가 냈는데 증권사가 모르는 것을 `missing_order`로 알린다. `overfilled`는 새로 적은 줄만이 아니라 기록에 있는 그날의 합 모두로 본다. 다 읽지 못하면 `BrokerError`다. 모의는 이 조회를 하지 않는다.
- 금액·수량은 `Decimal`의 글, 시각은 ISO 8601이다. 계좌번호와 키는 넣지 않는다.

| 종료 코드 | 뜻 |
| --- | --- |
| 0 | 읽고 적음(적을 것이 없었던 것 포함), 문제 없음 |
| 1 | 문제(`unknown_order`, `mismatch`, `decreased`, `overfilled`)가 있음, 증권사 조회 실패(`BrokerError`, 아무것도 적지 않음), 잠금, 망가진 기록, [정한 계좌](#81-정한-계좌)의 증권사나 기록이 아님 |
| 2 | 날짜가 틀림, 환경 변수가 없음 |

[FillReport](../../../src/roboframework/trading/fills.py#FillReport): 새로 적은 줄(`written`), 바뀌지 않은 주문 수(`unchanged`), 문제(`issues`, 문제마다 [FillIssue](../../../src/roboframework/trading/fills.py#FillIssue)의 `kind`, `order_id`, `symbol`, `detail`)다.

### 9.10 주문 조정 파일

피드백으로 바꾼 안([텔레그램 피드백 설계 5절](EngineFeedback.md#5-주문-명령의-조정))을 주문하는 데 쓰는, **매수를 줄이기만 하는** 조정이다. 피드백과 LLM을 모르는 모양이고, 주문 구성 요소는 `roboframework.llm`을 가져오지 않는다. 매매 서비스가 원래 미리 보기로 만들어 계좌 폴더에 둔다.

```json
{
  "format": "roboframework.order-adjust", "format_version": 1,
  "day": "2026-12-28",
  "targets_sha256": "<원래 미리 보기를 만든 목표 파일의 SHA-256>",
  "buys": [
    {"symbol": "005930", "max_quantity": 5, "max_amount": "359000"}
  ]
}
```

- [load_adjust_file](../../../src/roboframework/trading/adjust.py#load_adjust_file)`(path, *, day, targets_sha256, expected_sha256=None) -> `[OrderAdjust](../../../src/roboframework/trading/adjust.py#OrderAdjust)가 읽는다. `OrderAdjust`는 `day`, `targets_sha256`, `buys: Mapping[str, `[BuyCap](../../../src/roboframework/trading/adjust.py#BuyCap)`]`(`max_quantity: int`, `max_amount: Decimal`), `file_sha256`(읽은 바이트의 SHA-256)이다. `BuyCap`과 `OrderAdjust`는 만들 때 값을 검사해(수량 0~[ADJUST_MAX_QUANTITY](../../../src/roboframework/trading/adjust.py#ADJUST_MAX_QUANTITY) 10¹²의 `int`, 금액 0~[ADJUST_MAX_AMOUNT](../../../src/roboframework/trading/adjust.py#ADJUST_MAX_AMOUNT) 10¹⁵원의 유한한 `Decimal`, 종목 코드, SHA-256) 틀리면 `AdjustError`다.
- **어느 파일인가.** `targets_sha256`은 **다른 목표 파일**(다른 날, 바뀐 목표)에서 만든 파일만 가린다. 같은 목표에서 나온 다른 안(바뀐 안 `-r1`과 `-r2`)은 `targets_sha256`이 같으므로 이것으로 가리지 못한다. 그래서 진짜 회차는 사용자가 승인한 그 파일의 SHA-256을 `--adjust-sha256`으로 받고, 읽은 바이트의 SHA-256과 다르면 2로 끝낸다(`expected_sha256`). 매매 서비스는 바뀐 안을 보낼 때 그 파일의 SHA-256을 상태 파일에 남기고(피드백 설계 2.4의 `adjust_sha256`) 주문 때 그 값을 넘긴다. 시험 회차는 승인 전이므로 없어도 된다(주면 검사한다).
- 아래면 [AdjustError](../../../src/roboframework/trading/adjust.py#AdjustError)(`ValueError`의 하위 예외)이고 명령은 주문하지 않고 2로 끝난다: 파일이 없거나 읽지 못함, [ADJUST_MAX_BYTES](../../../src/roboframework/trading/adjust.py#ADJUST_MAX_BYTES)(1,000,000바이트)를 넘음, UTF-8 JSON이 아님, JSON 실수·`NaN`, 키가 정확히 위의 다섯이 아님, [ADJUST_FORMAT](../../../src/roboframework/trading/adjust.py#ADJUST_FORMAT)·[ADJUST_FORMAT_VERSION](../../../src/roboframework/trading/adjust.py#ADJUST_FORMAT_VERSION)이 다름, `day`가 회차의 서울 날짜가 아님, `targets_sha256`이 소문자 16진수 64자가 아니거나 `--targets` 파일 내용의 SHA-256([file_sha256](../../../src/roboframework/trading/adjust.py#file_sha256))과 다름(다른 목표 파일), `buys`의 항목이 정확히 세 키가 아님, 종목 코드가 영숫자 대문자 1~12자가 아님, 같은 종목이 두 번, `max_quantity`가 0~10¹²의 정수가 아님(`bool` 포함), `max_amount`가 0~10¹⁵의 수를 쓴 글(정수 16자리, 소수 4자리까지)이 아님, `--adjust-sha256`과 다름. 정수가 아주 길어 JSON을 읽지 못하는 것도 같다.
- **회차를 시작하기 전에 모든 검사를 끝낸다.** 위의 검사는 모두 `run_started`를 쓰기 전(명령이 파일을 읽을 때, `OrderAdjust`를 만들 때)에 한다. 그래서 틀린 파일로 불러 2로 끝나도 그날의 회차가 남지 않아, 바른 파일로 다시 부르면 그대로 돈다(`ALREADY_RAN`이 되지 않는다). 회차 안의 적용은 예외를 내지 않는다: 크기를 묶었고, 수량 상한 안의 금액이면 나누지 않으며, 그래도 셈이 실패하거나 가격이 없으면 그 매수는 0이다.
- **적용**([adjust_trades](../../../src/roboframework/trading/adjust.py#adjust_trades)`(adjust, trades, prices) -> AdjustedTrades`): 자금 배분의 매수 수량 `q`마다 `min(q, max_quantity, floor(max_amount ÷ (최근가 × 승수)))`. **`buys`에 없는 종목의 매수는 0이다**(원래 막혔던 매수, 원래 목록에 없던 매수, 이번에 새로 생긴 매수). 매도는 그대로다. 결과는 조정한 매매 수량, 바뀐 매수([AdjustChange](../../../src/roboframework/trading/adjust.py#AdjustChange): `symbol`, `before`, `after`), 파일의 SHA-256을 담은 [AdjustedTrades](../../../src/roboframework/trading/adjust.py#AdjustedTrades)다.
- **만들기**([adjust_record](../../../src/roboframework/trading/adjust.py#adjust_record)`(preview, *, max_quantities, targets_sha256) -> dict`): 원래 미리 보기([9.8](#98-주문-미리-보기-파일))에서 위험 관리를 통과한 매수만 `buys`에 넣는다. 종목마다 `max_quantity`는 `max_quantities`의 값(없으면 통과한 수량 그대로)이고, `max_amount`는 `floor(통과한 금액 × max_quantity ÷ 통과한 수량)`(원 단위)다. `max_quantities`에 통과한 매수가 아닌 종목(막힌 매수, 매도, 없는 종목)이 있거나 값이 음수·통과한 수량보다 크면 `AdjustError`다. 매매 서비스(피드백 설계의 F6)가 쓴다.
- 그래서 조정 뒤 통과한 매수는 종목마다 수량이 `max_quantity` 이하, 금액이 `max_amount` 이하이고, 둘 다 원래 통과한 매수 이하다. 합도 원래 통과한 매수 금액의 합 이하다. 최근가가 아침보다 올라도 금액은 늘지 않는다.
- 조정은 회차의 7과 8 사이에서만 한다([6](#6-하루-주문-한-회)). 위험 관리 판정, 긴급 정지, 자동 투자 스위치, 멱등은 조정한 주문에 그대로 걸린다.
- **매수가 모두 0이 된 날**: 매도만 내고(매도도 없으면 아무 주문도 내지 않고) 회차는 `DONE`, 종료 코드 0이다(막힌 주문이 없으면). `adjusted` 줄과 결과 파일의 `adjust`에 0이 된 매수가 남고, `run_finished`의 `placed`는 낸 매도의 수다. 그날의 회차가 남으므로 같은 날 다시 불러도 `ALREADY_RAN`이다.
- 주문 기록의 `adjusted` 줄은 진짜 회차에만 쓴다. 이 줄을 모르는 옛 판의 기록 읽기는 기록이 망가졌다고 보므로, 조정을 쓰는 매매 서비스와 같은 판의 엔진(기록을 읽는 엔진 API 포함)을 함께 배포한다.
- **되돌릴 수 없다.** 조정으로 진짜 회차를 한 번이라도 돌아 주문 기록에 `adjusted` 줄이 생기면, 그 줄을 모르는 앞 이미지(이 절 전의 판)로 되돌릴 수 없다. 앞 판은 회차와 상태 보기처럼 기록 전체를 읽는 곳에서 기록을 망가진 것으로 보고 멈춘다(모르면 주문하지 않음). 되돌려야 하면 이 판 이후의 이미지 가운데서 고른다. 조정 파일을 한 번도 쓰지 않았으면 기록이 앞 판과 같으므로 되돌릴 수 있다.

### 9.11 모의 체결과 백테스트의 견줌

`compare --date YYYY-MM-DD | --month YYYY-MM`은 [주문 기록](#3-주문-기록)과 저장된 원주가 일봉(9.2의 `RawDailyBarStore`)만 읽는다. 그날 주문마다 [백테스트의 체결 모델](Backtest.md#521-체결-모델)이 낼 값과 모의 계좌의 실제 체결을 견준 줄을 만들고, 한 달 치를 묶어 체결 모델을 바꾸기를 사람에게 권할지 정한다(M6-T5). 주문하지 않고, 증권사와 계좌 API를 부르지 않으며, 기록을 잠그지 않는다. 아무것도 바꾸지 않으므로, 이 명령을 부르지 않으면 지금의 매매와 백테스트는 바이트까지 같다. 코드는 [roboframework.trading.compare](../../../src/roboframework/trading/compare.py)다.

**주문 하나의 견줌**([compare_day](../../../src/roboframework/trading/compare.py#compare_day)`(records, bars, day, cost_model) -> DayComparison`, 줄은 [CompareRow](../../../src/roboframework/trading/compare.py#CompareRow)). 그날 회차의 `decision` 줄마다 한 줄이다.

| 칸 | 뜻 |
| --- | --- |
| `day`, `client_order_id`, `symbol`, `side`, `ordered_quantity` | 우리 주문(시장가, 시가 + 1분에 냄) |
| `status`, `reason` | `filled`, `partial`(`partial_fill`), `unfilled`(낸 주문인데 그날 `fill` 줄이 없음, 까닭은 `locked_up`·`locked_down` 또는 `no_fill_record`), `rejected`(위험 관리, 까닭은 거부 이유들), `not_placed`(`not_submitted:<회차의 끝 상태>`: 내지 않음. 앞 주문의 실패(`place_failed`)뿐 아니라 긴급 정지(`halted`), 자동 투자 끔(`auto_off`), 멈춤도 든다. `unknown_result`: 냈는데 결과 줄이 없음), `place_failed`(까닭은 오류의 종류) |
| `open`, `high`, `low` | 그날 봉. 백테스트가 낼 체결 가격의 범위는 `low`~`high`이고 `open` 모델은 `open`이다 |
| `backtest_fills` | 백테스트라면 이 주문이 그날 체결되는가. 상한가로 잠긴 날의 매수와 하한가로 잠긴 날의 매도는 거짓이다(고가=저가이고 시가가 전날 종가에서 ±29% 이상, [LOCK_MOVE](../../../src/roboframework/trading/compare.py#LOCK_MOVE)). 백테스트의 `find_locked`와 다를 수 있는 때: 여기는 원주가를 그대로 쓰고 권리 변동의 `share_factor`를 곱하지 않으며, 전날은 14일 안의 종가가 있는 마지막 봉이다. 그래서 액면 분할·병합이나 권리락의 날, 전 거래일 봉이 빠진 날은 판단이 갈릴 수 있다. |
| `backtest_cost` | 백테스트가 매길 비용: 그날의 [KisCostModel](Allocation.md#35-kiscostmodel)로 주문 수량을 시가에 |
| `filled_quantity`, `average_price` | 그날의 합친 체결(9.9). 증권사 주문 번호마다 마지막 `fill` 줄을 고른다. 정정으로 번호가 여럿이면 수량은 더하고 가격은 수량으로 가중 평균한다(4주@10,100 + 6주@10,200 = 10주@10,160). 체결된 몫은 `filled_quantity ÷ ordered_quantity`다 |
| `slippage` | 시가와의 차이 `(average_price − open) ÷ open`. 매도는 부호를 바꾼다. 그래서 **양수면 시가보다 나쁘게** 체결됐다 |
| `model_slippage` | 같은 봉에서 `triangular` 모델이 기대하는 값 `((low + open + high) ÷ 3 − open) ÷ open`. 매도는 부호를 바꾼다 |
| `range_position` | 저가~고가 안의 자리 `(average_price − low) ÷ (high − low)`. 고가가 저가보다 크지 않으면 `null` |
| `quantile` | 삼각 분포(저가, 시가, 고가)의 누적분포로 잰 자리([triangular_cdf](../../../src/roboframework/trading/compare.py#triangular_cdf)). 매도는 `1 − 값`이라 나쁜 쪽이 1이다. 백테스트가 맞으면 0~1에 고르게 퍼진다 |
| `estimated_cost`, `fee`, `tax` | `fill` 줄의 어림 비용과 증권사가 준 비용(모의는 `null`). 번호가 여럿이면 더하고, 하나라도 `null`이면 `null`이다 |
| `seconds_to_fill` | `submitting` 줄의 시각에서 `notified_at`까지의 초. 번호가 여럿이면 가장 늦은 통보로 잰다. 하나라도 모르면 `null` |
| `missing` | 그 종목의 그날 봉이 없으면 `no_bar`. 그 줄의 가격 칸은 `null`이다 |

**자료가 모자란 날**([DayComparison](../../../src/roboframework/trading/compare.py#DayComparison)). 줄을 비우고 `missing`에 까닭을 적는다: 그날 회차가 없음(`no_run`), 회차는 있는데 `decision` 줄이 하나도 없음(`no_orders`, 낸 주문 없음: 휴장, 자동 투자 끔, 오류로 판단 전에 멈춘 회차와, 끝났지만 바꿀 것이 없던 회차. 일봉을 보지 않으므로 기록 전체에 `decision`이 없으면 일봉을 읽지도 않음), 그날 봉이 하나도 없음(`no_bars`, 저녁 일봉 수집 전), 낸 주문이 있는데 그날 `fill` 줄이 하나도 없음(`no_fills`). `no_fills`는 `fills`를 아직 돌리지 않은 날과 낸 주문이 모두 체결되지 않은 날을 가리지 못한다. 그래서 체결 실패 몫(`shortfall`)에 넣지 않고 한 달 요약에 그 날 수를 따로 드러낸다. `fills`를 돌린 뒤 다시 잰다. 문서의 모양은 `{"format": "roboframework.fill-compare", "format_version": 1, "day", "missing", "rows"}`([COMPARE_FORMAT_VERSION](../../../src/roboframework/trading/compare.py#COMPARE_FORMAT_VERSION))이고, 수는 `Decimal`의 글, 비율은 소수 여덟 자리다.

**한 달의 보정**([summarize](../../../src/roboframework/trading/compare.py#summarize)`(days) -> MonthSummary`, [MonthSummary](../../../src/roboframework/trading/compare.py#MonthSummary), 값마다 [Estimate](../../../src/roboframework/trading/compare.py#Estimate)의 `mean`, `error`, `orders`, `days`).

- 잰 것은 넷이다.
  - `slippage`: 체결된 주문의 미끄러짐. `open` 모델의 가정은 0이다.
  - `excess_over_triangular`: `slippage − model_slippage`. `triangular` 모델이 맞으면 0이다.
  - `quantile`: 맞으면 0.5다.
  - `shortfall`: 백테스트라면 다 체결됐을(`backtest_fills`) 낸 주문의 `1 − 체결된 몫`. 백테스트는 0이다(체결 실패를 모델하지 않음).
- 함께 드러내는 것: `quantile_spread`(체결된 주문들의 `quantile`의 표준편차, 백테스트가 맞아 고르게 퍼지면 1/√12 ≈ 0.289), `statuses`(주문 상태마다의 수, `rejected`·`not_placed`·`place_failed` 포함), `no_fills_days`(`no_fills`로 비운 날의 수).
- **날로 묶는다.** 같은 날의 주문은 장 시작의 흐름을 함께 타서 서로 닮는다. 주문을 따로 세면 오차를 작게 잡아 우연을 보정으로 읽는다. 그래서 값마다 먼저 날의 평균을 내고, 날 평균들의 평균과 표준오차(날 평균의 표준편차 ÷ √날 수)로 잰다. 날이 하나면 오차는 `null`이다.
- **나눠 판 조각은 주문 하나로 센다.** 줄(`rows`)과 `statuses`는 조각마다 한 줄이지만, 위의 네 값과 `quantile_spread`, 체결된 주문 수에서는 [같은 매도의 조각](#64-한도를-넘는-매도-나누기)을 수량으로 가중 평균해 하나로 묶는다. 한 종목을 여러 번 나눠 판 것이 그날의 평균을 끌거나 주문 수를 부풀리지 않게 하기 위해서다. 가중은 미끄러짐과 `quantile`은 체결 수량, `shortfall`은 주문 수량이다.
- **권하는 조건.** 아래를 모두 지킬 때만 `recommend`에 적는다.
  - 체결된 주문이 [MIN_FILLED_ORDERS](../../../src/roboframework/trading/compare.py#MIN_FILLED_ORDERS)(200) 이상, 날이 [MIN_DAYS](../../../src/roboframework/trading/compare.py#MIN_DAYS)(15) 이상이다. 한 달은 약 20거래일 × 몇십 주문이다. 모자라면 `reasons`에 까닭을 적고 권하지 않는다.
  - 평균이 오차의 [Z_TO_RECOMMEND](../../../src/roboframework/trading/compare.py#Z_TO_RECOMMEND)(2)배를 넘는다.
  - 미끄러짐이면 [MATERIAL_BP](../../../src/roboframework/trading/compare.py#MATERIAL_BP)(5bp)도 넘는다. 날 평균의 흩어짐이 20bp쯤이면 20일의 오차는 약 4.5bp라, 이 두 조건으로 한 달에 약 9bp보다 큰 차이만 잡는다.
- **자동으로 바꾸지 않는다.** 권함은 사람이 읽고, 바꿀지는 사람이 정해 backtest 작업으로 맡긴다. 한 달의 판단은 다음 달에 다시 잰다. 사람은 같은 쪽의 권함이 두 달 이어진 뒤에 바꾼다(잠정, 한 달의 2배 오차는 스무 번에 한 번쯤 우연으로도 넘는다).
- **한 줄의 말**(`verdict`). 예: `backtest fills look generous: actual minus triangular +12.3bp ± 4.1bp over 20 days, 410 orders; unfilled 0.40% where backtest fills all`. `generous`는 실제가 `triangular`의 기대보다 나쁘다는 뜻이다(백테스트가 후함). `harsh`는 그 반대다. 차이가 오차의 2배 안이면 `match within error`이다. 거부·내지 않음·주문 실패가 있으면 `; not traded: rejected N, not_placed N, place_failed N`을, `no_fills` 날이 있으면 `; days without fills N`을 붙인다. 권할 만큼 모이지 않았으면 끝에 `(too few to recommend)`를 붙인다. 한 줄 말은 **평균만** 본다. 평균이 맞아도 퍼짐이 다를 수 있으니(예: 늘 시가 근처에서만 체결) `quantile_spread`를 함께 본다. 권함의 글은 크기를 부호 없이 적고 쪽을 낱말(`generous`·`harsh`, `worse`·`better`)로 적는다.

**모의 서버의 체결.** 한국투자증권 모의투자는 실제 시세를 받아 체결을 흉내 낸다. 우리 주문은 실제 호가 잔량을 먹지 않는다. 그래서 시장 충격과 대기열이 없고, 체결 가능 수량과 체결 실패도 실제와 다를 수 있다(공식 문서에서 체결 방식을 확인하지 못함, 10절의 남은 것).

- 이 값으로 바꿔도 되는 것: 시가 + 1분에 낸 시장가 주문이 시가에서 얼마나 어느 쪽으로 벗어나는가(`slippage`, `excess_over_triangular`, `quantile`). 이것은 주로 시가 뒤 1분의 가격 흐름이다. 모의 계좌는 1,000만 원이고 주문 하나가 작아 실제에서도 충격이 작으므로, 작은 주문의 가격 자리는 옮겨 써도 된다.
- 바꾸면 안 되는 것:
  - 체결 실패의 확률(`shortfall`). 모의 서버의 체결 규칙에서 온 것일 수 있다. 권함에도 "까닭을 먼저 찾을 것"으로 적고, 상한가·하한가처럼 실제에도 있는 까닭이 확인된 것만 옮긴다.
  - 큰 주문의 충격과 거래량을 넘는 주문. 모의에는 없다.
  - 비용. 모의는 수수료와 세금을 주지 않으므로 `backtest_cost`와 `estimated_cost`는 같은 모델의 두 어림일 뿐이고 견줌이 아니다.

**백테스트 쪽 이름과 모양.** 바꾸는 일은 backtest가 한다. 권함이 받아들여지면 [FillModel](Backtest.md#521-체결-모델)에 아래를 더하는 모양을 제안한다. 지금은 없다.

- `kind="calibrated"`: 삼각 분포에서 뽑은 가격에 미끄러짐 `offset_bp`(방향에 맞춘 부호)를 더한다.
- `fail_rate`: 체결 실패의 확률. 기본 0.
- 연구 설정의 이름은 `fill_offset_bp`, `fill_fail_rate`이고 기본값이면 지금과 같다.

**명령**([_compare](../../../src/roboframework/trading/cli.py#_compare), [_compare_records](../../../src/roboframework/trading/cli.py#_compare_records)). 명령과 엔진 API([EngineApi.md 2.28](EngineApi.md#228-체결-견줌))는 같은 함수 [comparison_document](../../../src/roboframework/trading/compare.py#comparison_document)`(records, data_dir, *, day | month, names=None)`로 문서를 만든다. 회차가 있는 날은 [run_days](../../../src/roboframework/trading/compare.py#run_days)다. API는 `names`(종목 마스터의 이름)를 넘겨 줄마다 `name`을 더하고, 명령은 넘기지 않아 출력이 앞과 같다. `compare --date D`는 그날의 `DayComparison`을, `compare --month M`은 그달 회차가 있는 날마다의 것과 요약을 `{"month", "days", "summary"}`로 출력한다(JSON 한 줄). 그달에 회차가 없으면 `"summary": null, "missing": "no_run"`이다. 일봉은 그날 앞 14일부터 읽어 전날 종가로 잠긴 날을 가린다. 종료 코드는 0이다. 틀린 날짜·달, 날짜 셈의 끝에 걸린 날(0001-01-14 앞이나 9999-12-31, [CompareDateError](../../../src/roboframework/trading/compare.py#CompareDateError))과 환경 변수가 없는 것은 2, 망가진 기록(읽지 못함, 끊긴 줄, 줄의 모양이 틀려 셈하다 `KeyError`·`ValueError` 따위가 남)은 1이다. 회차(`run_started`)의 날짜가 깨진 기록은 `--date`로 다른 날을 불러도 1이다(먼저 `run_days`를 읽음). 저장된 일봉을 읽지 못한 것(`DailyBarError`, `StorageError`)도 1이지만 일지의 탓으로 적지 않고 `stopped: <오류 이름>: stored daily bars cannot be read`로 따로 알린다. 실제 일지는 리드가 12-28 뒤에 이 명령으로 돌린다.

### 9.12 묶음의 한 달

실제 돈에 넣기 앞에 모의 계좌가 한 묶음으로 온전한 한 달을 돌았는지([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례))를 센다. 코드는 [roboframework.trading.bundle_month](../../../src/roboframework/trading/bundle_month.py)다. **아직 켜지 않았다.** 매매 서비스는 사람이 켤 때만(처음 값 꺼짐) 지난달을 굳히고 알리려고 `bundle settle`과 `bundle status`를 부른다([배포 설계 13.13](Deploy.md#1313-지난달의-묶음-굳히기켤-때만)). API는 부르지 않는다. 주문하거나 실전 계좌를 켜는 길은 없고, 증권사를 부르지 않는다.

**다시 셀 수 있는 것은 저장하지 않는다.** [count_month](../../../src/roboframework/trading/bundle_month.py#count_month)`(sources, month, today=) -> `[MonthReport](../../../src/roboframework/trading/bundle_month.py#MonthReport)는 계좌 폴더의 상태 파일(`service/days/`), 주문에 쓴 목표의 사본(`service/targets/`), [주문 기록](#3-주문-기록), 휴장일 파일로 물을 때마다 다시 센다. 저장하는 것은 사람의 표시 둘과 끝난 달의 굳힌 결과뿐이다(아래의 파일). 굳힌 달은 굳힌 것을 쓴다.

**묶음의 이름**([Bundle](../../../src/roboframework/trading/bundle_month.py#Bundle)). 1층의 `experiment_id`, 포트폴리오마다의 전략과 값(`choices`), 3층의 `rule`과 설정(`setting`)이다. 지문, 배운 길이, 포트폴리오의 이름표는 묶음을 가르지 않는다. 목표 파일에서 이름을 얻는 곳은 [read_bundle](../../../src/roboframework/trading/bundle_month.py#read_bundle) 하나다. [same_bundle](../../../src/roboframework/trading/bundle_month.py#same_bundle)`(one, other)`은 참·거짓·모름을 낸다. 포트폴리오를 모르면 모름이고, 3층의 설정은 둘 다 알면 설정으로 견준다(번호는 보지 않음). 하나라도 모르면 운용 시도의 번호가 같을 때만 같은 것이고 아니면 모름이다. 실험 쪽의 `Bundle.is_same`과 뜻이 다른 것은 하나, 배운 길이다. 시험한 길이로 돌아간 것은 묶음의 이름이 아니라 `one_bundle`이 가른다(닫힌 묶음이 길이만 바꿔 돌아오지 않게. 달은 똑같이 새로 센다). 새 칸이 없는 옛 파일에서는 모름과 뚜렷한 답이 갈리는 곳이 둘 있다. `rule_setting`만 없고 운용 시도의 번호가 같으면 여기서는 같은 묶음이고(그쪽은 모름), `choices`가 없는데 포트폴리오의 수가 다르면 여기서는 모름이다(그쪽은 다름). 두 칸은 함께 생겨 첫째는 실제 파일에 없고, 둘째는 어느 쪽이든 지켰음이 되지 않는다.

**밖에서 받는 자리**([MonthSources](../../../src/roboframework/trading/bundle_month.py#MonthSources)). 주지 않으면 "모름"이고 부르다 실패해도 모름이라, 그런 달은 지켰음이 되지 않는다. 명령은 [month_sources](../../../src/roboframework/trading/bundle_sources.py#month_sources)로 앞의 셋을 실험 쪽([Experiments.md 5.7.2](Experiments.md#572-묶음의-자격을-날마다-보기)의 `read_bundle`, `judge_bundles`)에, `compare`를 두 묶음의 순수익 견줌([5.7.3](Experiments.md#573-두-묶음의-같은-날-순수익-견줌))에 잇는다(아래 "순수익의 견줌"). `live`는 `ROBOFRAMEWORK_LIVE_LEDGER_DIR`을 정했을 때만 [실전 장부](EngineLive.md#61-장부의-코드)에 잇는다. 정하지 않은 지금은 늘 "없음"이라 `compare`를 묻지 않는다.

| 자리 | 답 | 만드는 쪽 |
| --- | --- | --- |
| `choices` | 목표 파일에서 실제 돈의 후보 쪽 포트폴리오의 선택. 탐색 자리가 시험 중이면 뺀 쪽의 것 | 목표 파일의 `allocation.choices`. 후보 ID는 뺀다 |
| `setting` | 목표 파일에서 3층의 규칙이나 정책의 설정 | 목표 파일의 `allocation.rule_setting` |
| `qualify` | 날마다의 목표 파일을 한꺼번에 받아 날마다의 [Qualification](../../../src/roboframework/trading/bundle_month.py#Qualification)(참·거짓·모름과 까닭). 1층이 바뀐 뒤 2층의 다시 보기가 끝났는지도 든다. 까닭은 `<층>:<이름>`이고, 모름이면 읽지 못한 쪽 `<층>:<source>`다 | 실험 쪽의 판정. 내용이 틀린 파일의 날만 모름이다 |
| `compare` | [MonthQuestion](../../../src/roboframework/trading/bundle_month.py#MonthQuestion)(달, 실전 묶음, 새 묶음의 마지막으로 아는 날, 판정을 시작한 날)을 받아 [MonthComparison](../../../src/roboframework/trading/bundle_month.py#MonthComparison)(순수익이 실전 묶음보다 컸는가, 모르는 까닭, 두 순수익, 돌릴 명령) | 남은 답을 읽음. 굴리지 않는다 |
| `live` | 달을 받아 **그달의** 실전 묶음. 없었으면 `None`이고 처음 들어가는 것이다. 모르면 예외를 낸다. 지난달을 지금의 실전 묶음으로 다시 세면 진 달이 달라질 수 있어 달마다 묻는다 | [실전 장부](EngineLive.md#6-실전-장부). 물을 때마다 다시 읽는다 |

**순수익의 견줌.** 두 계좌를 굴리는 데 실제 자료로 한 번에 129초, 메모리 3.5GB가 든다. 그래서 `bundle` 명령은 **굴리지 않고 남은 답만 읽는다.** 답이 없으면 모름(`no_answer`)이고, 사람이 돌릴 명령을 `comparison.command`에 말한다. 그 명령(`compare-returns`)이 답을 남기면 다음 `bundle status`가 읽는다.

- **언제.** 판정을 시작하는 날(다음 달 첫 거래일)이 지난 뒤다. 그 앞에는 묻지 않는다(`not_over`). 지난달 마지막 날의 원주가가 그날에야 확정되기 때문이다.
- **누구를.** 실전 묶음이 `first`, 새 묶음이 `second`다. 비기면 실전 묶음이다. 3층만 바뀐 달에는 조건 `net_return`의 답이고, 1층이나 2층이 바뀐 달에는 수치를 보이기만 한다. 실전 묶음이 없거나 그대로인 달에는 묻지 않는다.
- **물음에 드는 값은 그달의 목표 파일에서 가져온다.** 1층의 시도 번호, 배운 길이, 포트폴리오, 3층의 설정, `roll_start`, `retrain_days`가 모두 새 묶음의 마지막으로 아는 날의 사본에 적힌 것이다. 아침의 목표와 다른 값을 설정으로 줄 수 없게 하기 위해서다. 연구 설정은 변수로 받고 두 목표 파일에 적힌 `settings_id`와 같아야 한다. 실전 묶음의 목표 파일은 [month_sources](../../../src/roboframework/trading/bundle_sources.py#month_sources)의 `live_targets`가 달을 받아 그 경로를 준다. 정하지 않으면 [_live_targets](../../../src/roboframework/trading/bundle_sources.py#_live_targets)가 `ROBOFRAMEWORK_LIVE_TARGETS_DIR`의 그달 사본(`<날짜>.json`)을 늦은 날부터 보아 `live`의 답과 같은 묶음의 첫 파일을 낸다. 현금의 날과 다른 묶음의 날은 지나친다. 읽을 수 없거나, 묶음이 같은지 모르거나, `account`가 `live`가 아니거나, 이름과 적힌 날이 다른 사본을 만나면 앞날의 것으로 대신하지 않고 모름(`unknown`)이다. 읽은 파일의 묶음이 `live`의 답과 같지 않으면 모름이다.
- **시도 수(`trial_count`)는 판정을 시작할 때의 값 하나다**([EngineRetrain.md 5.3](EngineRetrain.md#53-판정)). 다음 달 첫 거래일 18:10까지 시작한 시도의 수를 시도 기록에서 센다(제안을 적다가 멈춘 것은 뺌). 기록은 지우지 않으므로 언제 다시 세어도 같은 수라 따로 저장하지 않는다. 말해 주는 명령에 이 수를 넣고, 다른 수로 셈한 답은 받지 않는다(`trial_count_differs`). 그때는 사람이 그 답 파일을 다른 곳으로 옮기고 말해 준 명령을 돌린다. 수가 정해져 있으므로 다시 셈해도 고를 여지가 없다.
- **거절은 모름이고 까닭은 `net_return`의 까닭에 든다.** 명령이 굴리다 거절한 것(`learned_days`, `not_final` 등)은 남지 않으므로 `bundle status`에는 `no_answer`로 보이고, 까닭은 그 명령의 출력(종료 4)에 있다.

| 까닭 | 때 |
| --- | --- |
| `no_answer` | 아직 셈하지 않음. `command`를 돌린다 |
| `unknown_bundle`, `missing_data`, `failed` 등 | 실험 쪽의 거절([5.7.3](Experiments.md#573-두-묶음의-같은-날-순수익-견줌)의 표). 읽을 수 없는 답 파일은 `failed`다. 글은 `comparison.message`에 있다 |
| `trial_count_differs` | 판정을 시작할 때와 다른 시도 수로 셈한 답 |
| `not_set` | 답의 폴더, 연구 설정, 시도 기록 가운데 주지 않은 변수가 있음(이름은 `message`에). 다시 배운 정책의 묶음인데 새 묶음은 `ROBOFRAMEWORK_POLICY_POINTER`가, 실전 묶음은 `ROBOFRAMEWORK_LIVE_POLICY_POINTER`가 없음. 실전 장부는 있는데 `ROBOFRAMEWORK_LIVE_TARGETS_DIR`이 없음 |
| `policy_gone` | 다시 배운 정책의 폴더가 이미 지워졌음 |
| `no_live_targets`, `live_targets_differ` | 실전 묶음의 목표 파일을 모르거나, 그 묶음이 `live`의 답과 같지 않음 |
| `settings_differ`, `roll_differs` | 연구 설정이 목표 파일의 것과 다르거나, 두 목표 파일의 `roll_start`나 `retrain_days`가 다르거나 적혀 있지 않음 |
| `unknown` | 그 밖의 실패(깨진 시도 기록 등). `message`에 하던 일, 파일, 예외의 종류가 있다 |

- **수익 수치는 `bundle status`의 `comparison`에만 보인다**: `is_larger`, `first_return`(실전), `second_return`(새 묶음), `difference`, `luck_width`(우연의 폭), `days`(견준 날 수), `trial_count`, 그리고 `reason`, `message`, `command`. 묻지 않은 달은 `null`이다. 조건의 까닭, 굳힌 줄, 표시 파일에는 수치를 적지 않는다. 답의 폴더는 에이전트에게 넘기지 않는다. 그 변수가 있으면 에이전트의 실행기가 시작하지 않는다([EngineAgents.md 13.2](EngineAgents.md#132-폴더와-환경)).
- **다시 배운 정책은 그 정책의 폴더로 견준다.** 목표 파일의 `allocation.source`가 `deployed`면([EngineRetrain.md 3.5](EngineRetrain.md#35-자리와-가리키는-파일)) 새 묶음은 `ROBOFRAMEWORK_POLICY_POINTER`(모의의 `live/` 폴더), 실전 묶음은 `ROBOFRAMEWORK_LIVE_POLICY_POINTER`(실전의 `live-account/` 폴더) 아래 `policies/<deployed.policy>`를 견줌(`first_policy`, `second_policy`)과 돌릴 명령(`--first-policy`, `--second-policy`)에 넘긴다. 운용 시도의 정책으로 대신 굴리지 않는다. 폴더 이름이 밖을 가리키면 `unknown`이다. 그 폴더에는 지금 것과 앞 것만 남으므로 오래된 달은 `policy_gone`일 수 있다. 읽기만 한다.

**사용자에게 묻는 셋(R79)은 상수 셋이다.** 7.4의 표의 지금 값이고, 답이 다르면 그 표와 이 셋만 바꾼다.

| 상수 | 지금 값 | 뜻 |
| --- | --- | --- |
| [FIRST_NEEDS_REPLACEMENT](../../../src/roboframework/trading/bundle_month.py#FIRST_NEEDS_REPLACEMENT) | 참 | 처음 들어갈 때 시도 33을 바꾸는 조건도 본다. 거짓이면 자격의 까닭에서 `may_not_replace_33`만 뺀다([without_replacement](../../../src/roboframework/trading/bundle_month.py#without_replacement). 실전의 허가도 같은 함수로 본다) |
| [COMPARED_CHANGES](../../../src/roboframework/trading/bundle_month.py#COMPARED_CHANGES) | `policy` | 순수익의 견줌으로 정하는 바뀜([BundleChange](../../../src/roboframework/trading/bundle_month.py#BundleChange)). 나머지는 탈 없이 도는지만 본다 |
| [PAPER_POLICY_MAY_CHANGE](../../../src/roboframework/trading/bundle_month.py#PAPER_POLICY_MAY_CHANGE) | 거짓 | 거짓이면 3층이 `equal_weight`인 묶음의 달은 시작되지 않는다(`waiting_for_answer`) |

**하루**([BundleDay](../../../src/roboframework/trading/bundle_month.py#BundleDay)). 회차는 `<날짜>-daily`만 본다. 오늘은 회차가 끝난 뒤에만 센다.

- **기록의 빈틈.** 상태 파일은 주문 회차가 끝까지 돌았다는데(`order`가 `done`이고 [종료 코드](#95-종료-코드)가 0이나 일부 거부의 3) 주문 기록에 그 회차가 아예 없거나, 끝난 줄이 없는 그 회차가 기록의 끝이면 기록이 잘렸거나 지워진 것으로 본다. 그날은 빠진 날이 아니라 모름이고, 그달의 `problems`도 모름(`no_record:<날>`)이다. 매매한 날이 모자란 것(`days`)도 다른 날의 회차까지 잘린 것일 수 있어 거짓이 아니라 모름이다. 다음 달의 첫 거래일도 본다(문제를 푼 회차가 사라졌을 수 있다). **그 뒤의 날에 빈틈이 있어도 그달은 모름이다.** 기록이 그달부터 잘렸을 수 있어서다. 다만 다음 달 첫 거래일이나 그 뒤의 회차나 받아들이기가 그 빈틈 앞에 적혀 있으면, 줄은 차례로 더해지므로 그달의 기록은 온전하고 뒤의 빈틈은 그 뒤의 달에만 걸린다. 잘린 기록 때문에 진 달이 "채우지 못한 달"로 굳지 않게 한다. 기록을 되돌리면 풀린다. **주문 가운데 죽었다가 다시 켜진 날**도 `already_ran`(종료 0)이라 `order`가 `done`이고 끝난 줄이 없다. 끝난 줄이 없는 회차 뒤에 다른 줄(계좌 받아들이기, 다른 회차)이 있으면 잘린 것이 아니라 이 날이고, `unfinished`인 빠진 날이자 문제다. 죽은 직후에는 그 회차가 기록의 끝이라 모름이지만, 받아들이기 앞에는 다음 회차가 돌지 않으므로 사람이 받아들이면 정해진다. 종료 1인 날은 회차가 시작하지 못했을 수 있어 빠진 날이다.
- **매매한 날**: 회차가 `done`이고, 낸 주문이 있거나 바꿀 것이 없던 날이다.
- **빠진 날**과 까닭(`missed`): 승인의 `rejected`·`expired`·`skipped`, `no_targets`(목표를 만들지 못함), `no_run`(회차가 없음, 꺼진 컴퓨터도 듦), `all_rejected`(위험 관리가 주문을 모두 거부), `unfinished`, 회차의 다른 끝 상태(`auto_off`, `halted`, `place_failed` 등). 일부만 거부된 날은 매매한 날이고 그 수를 `rejected_orders`로 보인다. [주문 조정 파일](#910-주문-조정-파일)로 매수를 줄인 날도 매매한 날이고 그 수를 `adjusted_days`로 보인다.
- **목표**(`targets`): `known`, `none`(목표가 없던 날), `cash`(1층이 없음), `no_policy`(3층 없이 낸 목표), `unknown`. 상태 파일이 깨졌거나, 회차나 사본이 있는데 상태 파일이 없거나, 사본이 상태 파일의 해시와 다르거나 읽히지 않거나, 목표를 만들지 못했다는데(`failed`) 회차가 있으면 `unknown`이다. 회차도 사본도 상태 파일도 없는 날은 빠진 날이다.
- 주문 기록이 없거나, 깨졌거나, 모르는 종류의 줄([RECORD_KINDS](../../../src/roboframework/trading/journal.py#RECORD_KINDS)에 없음)이 있거나, 계좌를 처음 받아들인 해가 2020년보다 앞이거나(잘못 적힌 연도), 모의 계좌의 것이 아니면 매매한 날도 모름이다(`is_traded`가 `null`).

**조건**([Condition](../../../src/roboframework/trading/bundle_month.py#Condition)). 저마다 참·거짓·모름이다. 까닭은 다섯까지 보이고 나머지는 `more:<수>`로 줄인다.

| 이름 | 참 | 거짓 |
| --- | --- | --- |
| `one_bundle` | 첫 거래일부터 한 묶음. 첫날에 목표가 없었으면 그 앞의 마지막 목표가 이미 이 묶음 | 묶음이 바뀜(`changed`), 정책의 지문이나 배운 길이가 바뀜(`model_changed`), 현금이나 3층 없는 목표. 되돌려도 같다. (모름: 모르는 날, `-daily`가 아닌 회차 `other_run`, 거래일이 아닌 날의 회차 `not_trading_day`, 이름의 날과 적힌 `day`가 다른 아침의 회차 `wrong_day`(두 날의 달 모두), 강화학습인데 지문이 없는 날 `no_fingerprint`) |
| `full_history` | 날마다 [모든 날로 다시 배우는 길](Experiments.md#562-모든-날로-다시-배운-모델)의 목표. 시험한 길이로 돌아간 뒤 처음부터 그 길이로 돈 달도 듦 | 그 칸이 없는 날 |
| `qualified` | 목표가 있던 날마다 자격이 있음 | 하루라도 없음 |
| `policy_allowed` | 위의 셋째 상수에 걸리지 않음 | 답을 기다림 |
| `days` | [MIN_MONTH_DAYS](../../../src/roboframework/trading/bundle_month.py#MIN_MONTH_DAYS)(10)거래일 이상이고 [MIN_TRADED_SHARE](../../../src/roboframework/trading/bundle_month.py#MIN_TRADED_SHARE)(5분의 4) 이상 매매함 | 남은 날을 모두 매매해도 모자람 |
| `problems` | 달이 끝났고 문제가 모두 풀림 | 다음 달 첫 거래일이 지나도 안 풀린 것이 있음. (모름: 다음 해의 휴장일을 모르는 12월) |
| `fills_reviewed` | 사람이 [체결의 견줌](#911-모의-체결과-백테스트의-견줌)을 봄 | (없음. 보기 앞에는 `not_reviewed`) |
| `net_return` | 견주지 않는 바뀜이거나, 실전 묶음보다 컸음 | 비기거나 짐. (모름: 위의 까닭) |
| `not_closed` | 닫히지 않음 | 사람이 닫은 묶음(`closed`)이나 앞의 달에 견줌에서 진 묶음(`lost:<달>`). (모름: 앞의 달에 견줌에서 졌으나 지금 보면 자격이 없거나 모름 `lost_unqualified:<달>`, 그 밖에 졌는지 모르는 달 `unknown:<달>`, 표시 파일을 읽지 못함 `unknown`) |

- **문제**([RecordProblem](../../../src/roboframework/trading/bundle_month.py#RecordProblem))는 `done`, `auto_off`, `halted`가 아닌 회차와, `done`이지만 주문 뒤의 계좌 조회가 실패한 회차(`error`)다. 뒤에 온 탈 없는 회차나 [계좌 받아들이기](#43-계좌-받아들이기)가 풀어 준다. 달의 마지막 날에 난 것도 풀 틈이 있도록 다음 달 첫 거래일까지 본다.
- 날의 문턱 [enough_days](../../../src/roboframework/trading/bundle_month.py#enough_days)`(traded, days)`는 [다시 배우기의 판정](EngineRetrain.md#53-판정)도 함께 쓴다.

**달의 결과**([MonthStatus](../../../src/roboframework/trading/bundle_month.py#MonthStatus)). `closed`(닫힌 묶음), `lost`(견줌에서만 짐), `not_met`(거짓인 조건이 있음. `recount_from`이 새로 셀 수 있는 가장 이른 달), `running`(도는 중), `to_review`(체결의 견줌만 남음), `unknown`(모름인 조건이 있음), `met`(모두 참). **`met`만 지켰음이다.** 다른 조건이 모자라거나 모르는 달은 견줌에서 졌어도 `lost`가 아니다. 탈이 나 채우지 못한 달은 진 것이 아니기 때문이다. 체결의 견줌을 보지 않은 것은 진 것을 바꾸지 않는다.

**진 묶음은 사람이 닫기를 잊어도 닫힌 것이다.** 달을 셀 때 계좌를 처음 [받아들인](#43-계좌-받아들이기) 달부터 앞의 달들을 다시 세어, 같은 묶음이 견줌에서 진(비긴 것도) 달이 있으면 `closed`다. 앞의 달에 졌는지 알 수 없으면(그달의 실전 묶음, 견줌, 기록을 모르거나, 받아들이기 앞의 회차가 있음) `not_closed`가 모름이다. 실전 묶음이 없던 달과, 자격이 아닌 조건이 거짓이라 채우지 못한 달에는 질 수 없다.

**앞달의 자격 없음은 "진 것이 아님"이 아니라 모름이다.** 자격은 늘 지금의 판으로 다시 본다. 전략의 규칙의 판이나 1층·2층의 기준의 판이 오르면, 옛 판으로 합격해 그달에 졌던 묶음도 앞달의 자격이 거짓으로 바뀐다. 그것을 "채우지 못한 달"로 보면 새 판으로 다시 합격한 진 묶음이 열린다. 기준의 판이 올라 없어진 자격과 처음부터 없던 자격은 까닭이 모두 `not_accepted`라 여기서 가르지 못한다. 그래서 다른 조건을 채우고 견줌에서 진(또는 견줌을 모르는) 앞달은 자격이 거짓이어도 모름으로 두고, 뒤의 달은 지켰음이 되지 않는다. 이겼거나 다른 조건이 모자란 앞달은 그대로 막지 않는다. 그달 자신의 결과는 바뀌지 않는다(자격이 거짓이면 `not_met`).

**끝난 달은 결과를 한 줄로 굳힌다**([settle_month](../../../src/roboframework/trading/bundle_month.py#settle_month), 명령 `bundle settle --month <달>`). 위의 "다시 셀 수 있는 것은 저장하지 않는다"의 하나뿐인 예외다. 전략의 규칙의 판, 1층·2층의 기준의 판, 날의 문턱(`MIN_MONTH_DAYS`, `MIN_TRADED_SHARE`), 견주는 바뀜(`COMPARED_CHANGES`)과 R79의 다른 상수가 바뀌면 다시 세어도 그때와 같은 답이 아니기 때문이다. 처음부터 자격이 없던 달과 판이 올라 자격이 없어진 달도 굳혀 둔 줄로만 가른다.

- **언제.** 다음 달의 첫 거래일이 **지난 뒤**(문제가 풀릴 틈이 끝난 뒤)이고 결과가 정해졌을 때다. 정해졌다는 것은 견줌이 아닌 조건 하나가 거짓이거나(채우지 못한 달), 굳힐 조건을 모두 아는 것이다. 그 밖에는 모르는 조건의 이름을 말하고 적지 않는다. **견줌에서 이기지 못했거나 견줌을 모르는데 모자란 것이 자격뿐인 달**도 그냥은 굳히지 않는다. 옛 판으로는 자격이 있어 진 달일 수 있어서다. 사람이 그때도 자격이 없었음을 확인하고 `--never-qualified --reason <까닭>`을 붙여야 `not_lost`로 굳는다. 장부, 견줌, 실전 묶음의 이력이 늦게 오면 온 뒤에 다시 부른다. 매매 서비스가 켜져 있으면 달마다 저절로 굳힌다([배포 설계 13.13](Deploy.md#1313-지난달의-묶음-굳히기켤-때만), 처음 값 꺼짐). 켜지 않았거나 서비스가 내내 꺼져 지나친 달은 **사람이 달마다, 판이나 상수를 올리기 앞에 부른다.** 문턱이나 견주는 바뀜을 먼저 바꾸면 진 달이 "채우지 못한 달"이나 "견주지 않는 달"로 굳고, 코드는 그것을 알지 못한다.
- **무엇을.** 그달의 묶음, 바뀐 층, 조건 일곱(`one_bundle`, `full_history`, `qualified`, `policy_allowed`, `days`, `problems`, `net_return`)의 답과 까닭, 거기서 나온 `outcome`([MonthOutcome](../../../src/roboframework/trading/bundle_month.py#MonthOutcome): `lost`, `not_lost`, `unknown`), 그때의 상수(`limits`, 사람이 볼 것), 사람이 적은 까닭(`note`), 줄 전체의 해시(`sha256`)다. 뒤에 바뀔 수 있는 사람의 표시(`fills_reviewed`, `not_closed`)는 굳히지 않고 늘 지금의 것을 본다.
- **한 번만.** 다시 불러도 한 줄이고 다시 세지 않는다. 굳힌 줄은 고치거나 지우지 않는다. 그래서 먼저 `bundle status --month <달>`로 조건을 본다. 잘못 굳힌 진 묶음은 `bundle close`로 닫는다.
- **굳힌 달을 셀 때**는 굳힌 묶음과 조건을 쓴다. 지금 다시 센 것과 답이 다르면 굳힌 것을 쓰고, 다른 조건의 이름(묶음이 다르면 `bundle`, 바뀐 층이 다르면 `change`)을 `settled.differs`에 보인다. 사람이 자격이 처음부터 없었다고 정해 굳힌 달은 `settled.never_qualified`가 참이고 `settled.note`에 그 까닭이 있다. 굳히지 않은 달은 `settled`가 `null`이다. 굳힌 `met`는 그달의 기록일 뿐 지금도 자격이 있다는 뜻이 아니므로, 실전에 넣는 쪽이 누르는 날의 자격을 지금의 판으로 다시 본다([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례)).
- **앞달의 진 여부**는 굳힌 줄이 있으면 그것으로, 없으면 다시 세어 안다. `lost`면 `lost:<달>`, `not_lost`면 막지 않는다. `--never-qualified`로 굳힌 달은 막지 않고 같은 묶음의 뒤의 달에 `never_qualified:<달>`로 드러낸다. `lost_unqualified`는 굳히지 않은 달에만 나온다. 사람의 닫기 표시는 굳힌 결과보다 앞선다.

- **굳힌 줄이 바뀐 것을 알아챈다.** 줄의 내용이 `sha256`과 맞지 않으면 깨진 줄이고 모름이다. 앞달의 사본에서 다시 읽은 묶음이 굳힌 묶음과 뚜렷이 다르면 뒤의 달에 `bundle_differs:<달>`을 드러낸다(줄이나 사본이 바뀌었거나, 묶음의 이름을 읽는 코드가 바뀐 것이다). 굳힌 달이 `lost`나 `unknown`이고 다시 읽은 이름으로는 지금 묶음의 달일 수 있으면 `not_closed`가 모름이다. 이때는 그 묶음을 `bundle close`로 닫아 정한다. 서명이 아니므로 해시와 사본을 함께 고친 것이나 줄을 통째로 지운 것은 알지 못한다(지우면 굳히지 않은 달로 다시 센다).

**끝내 알 수 없는 달**(목표의 사본이나 그달의 이력을 잃었고 되돌릴 수 없음)은 사람이 `bundle settle --month <달> --unknown --reason <까닭>`으로 모름(`unknown`)으로 굳힌다. 결과를 아는 달과 까닭이 없는 부름은 거절한다. 되돌릴 수 있는 파일(휴장일, 장부)이면 먼저 되돌린다. 주문 기록이나 표시 파일을 읽을 수 없으면 굳힐 수도 없다.

| 그달의 묶음 | 뒤의 달 |
| --- | --- |
| 앎 | 그 묶음은 졌을 수 있으므로 **닫힌 것이다**(`gave_up:<달>`). 굳힌 묶음의 모르는 칸 때문에 다르다고 할 수 없는 묶음도 막는다. 다른 묶음은 막지 않는다 |
| 모름(목표를 하나도 읽지 못함) | 아무 묶음도 막지 않고, `not_closed`가 참이어도 까닭에 `gave_up:<달>`을 보인다. 그달에 진 묶음이 있었다면 여기서 샌다. 그래서 까닭을 꼭 적는다 |

**굳히지 않았는데 `lost_unqualified:<달>`이 나오면 사람이 그달을 본다.** 그달에 자격이 있었는지를 `bundle status --month <달>`의 `qualified`의 까닭과, 장부에서 그달 앞에 옛 판으로 합격한 기록이 있는지로 안다. `portfolio:rules_changed`면 합격한 기록은 있고, 규칙의 판이 올랐거나 그달에 다른 값으로 돌린 것이다(기록의 `rules_version`과 `resolved`로 가른다). `needs_review`는 다시 보기를 옛 판으로 지났던 것일 수 있다. `not_accepted`면 1층은 확인 장부와 홀드아웃 장부, 2층은 그 확인 장부와 홀드아웃 장부의 기록과 끝난 날로 안다.

| 그달의 사실 | 할 일 |
| --- | --- |
| 자격이 있었음(진 것) | `bundle close --month <달>`로 닫는다. 까닭은 `declined`로 적히므로 `--reason`에 졌다고 적는다 |
| 자격이 처음부터 없었음(진 것이 아님) | `bundle settle --month <달> --never-qualified --reason <까닭>`으로 굳힌다. `not_lost`가 되고 뒤의 달이 풀린다 |

**표시 파일** `bundle_month.jsonl`. 한 줄에 하나를 덧붙인다(권한 600, 파일의 잠금). [read_marks](../../../src/roboframework/trading/bundle_month.py#read_marks)가 읽어 [BundleMarks](../../../src/roboframework/trading/bundle_month.py#BundleMarks)를 낸다.

| `type` | 칸 | 쓰는 함수 |
| --- | --- | --- |
| `closed` | `at`, `reason`(`declined`: 사람이 누르지 않기로 함, `lost`: 견줌에서 짐), `note`, `bundle` | [close_bundle](../../../src/roboframework/trading/bundle_month.py#close_bundle). 포트폴리오를 모르는 묶음은 닫지 못한다. 명령은 그달이나 앞의 달에 졌으면 `lost`, 아니면 `declined`로 적는다 |
| `settled` | `at`, `month`, `outcome`, `bundle`(모르면 `null`), `change`, `conditions`, `limits`, `note`, `sha256` | [settle_month](../../../src/roboframework/trading/bundle_month.py#settle_month). 읽을 때 해시가 내용과 다르거나, `outcome`이 조건과 어긋나거나, 한 달이 두 줄이면 깨진 것이다([SettledMonth](../../../src/roboframework/trading/bundle_month.py#SettledMonth)) |
| `fills_reviewed` | `at`, `month` | [mark_fills_reviewed](../../../src/roboframework/trading/bundle_month.py#mark_fills_reviewed). 달이 끝났고 그달의 모의 매매 기록이 있을 때만 |

- 파일이 없으면 닫힌 묶음이 없는 것이다. 한 줄이라도 깨졌거나 읽히지 않으면 [BundleMonthError](../../../src/roboframework/trading/bundle_month.py#BundleMonthError)이고, 세는 쪽은 `not_closed`와 `fills_reviewed`를 모름으로 두고 굳힌 줄도 쓰지 않는다. 닫힌 묶음을 열린 것으로 보이지 않는다. 깨진 파일에는 덧붙이지 않는다. 파일이 링크면 읽지도 쓰지도 않고, 없는 계좌 폴더를 만들지 않는다. 파일을 통째로 지운 것은 알 수 없다.
- 닫은 것을 다시 여는 명령은 없다.

**명령**([_bundle](../../../src/roboframework/trading/cli.py#_bundle)). `bundle status`, `bundle reviewed`, `bundle settle`, `bundle close`([9.4](#94-명령)). 자격은 아래의 변수로 읽는다. 엔진 API의 [한눈 보기](EngineApi.md#2171-실전-후보의-한눈-보기)와 같은 이름과 기본값이다.

| 변수 | 자리 | 정하지 않으면 |
| --- | --- | --- |
| `ROBOFRAMEWORK_JOURNAL_DIR` | 시도 기록. 두 구간 시험은 그 옆의 `policy_tests` | 자격이 모두 모름 |
| `ROBOFRAMEWORK_ALLOCATION_DIR` | 운용 시도 기록 | 시도 기록 옆의 `allocations` |
| `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR` | 세 장부 | 그 장부에 기대는 것이 모름 |
| `ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR` | 순수익 견줌의 답. 시도 기록, 운용 시도 기록, 장부, 목표와 모델, 에이전트, 계좌의 폴더와 떨어져 있어야 한다 | 순수익이 모름(`not_set`) |
| `ROBOFRAMEWORK_RESEARCH_SETTINGS` | 연구 설정 파일. 아침의 목표가 쓰는 것 | 같음 |
| `ROBOFRAMEWORK_POLICY_POINTER` | 다시 배운 정책의 `live/` 폴더. 아침의 목표에 주는 것과 같다 | 다시 배운 정책의 묶음만 `not_set` |
| `ROBOFRAMEWORK_LIVE_LEDGER_DIR` | [실전 장부](EngineLive.md#6-실전-장부)의 폴더 | 실전이 없는 것. 정했는데 장부를 읽을 수 없으면 `live`가 모름 |
| `ROBOFRAMEWORK_LIVE_TARGETS_DIR` | 실전 매매가 주문에 쓴 목표의 사본(`<실전 계좌 폴더>/service/targets`) | 순수익이 모름(`not_set`) |
| `ROBOFRAMEWORK_LIVE_POLICY_POINTER` | 다시 배운 정책의 실전 쪽 폴더 `live-account/` | 실전 묶음이 다시 배운 정책일 때만 `not_set` |
| `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_TARGETS_DIR`, `ROBOFRAMEWORK_TARGETS_MODELS_DIR` | 시세, 아침의 목표와 모델. 열지 않고 돌릴 명령에 적거나 답의 폴더와 떨어졌는지 볼 때만 쓴다 | 명령에 채울 자리(`<시세 폴더>`)로 남음. 목표는 시도 기록 옆의 `targets` |

- 실전의 세 변수는 읽기만 하는 폴더다. 절대 경로가 아니거나, 장부 없이 나머지만 정했으면 2로 끝난다. 답의 폴더는 이 셋과도 겹치지 않아야 한다.
- 시도 기록과 장부의 자리가 절대 경로가 아니면 2로 끝난다. 답의 폴더, 연구 설정, 시도 기록을 모두 주어 순수익을 견줄 때는 답, 연구 설정, 목표, 모델, 에이전트의 자리도 절대 경로여야 하고, 연구 설정 파일을 읽을 수 없거나 답의 폴더가 다른 폴더와 겹쳐도 2다. 하나라도 주지 않아 견주지 않을 때는 이 변수들이 명령을 막지 않는다. 시세와 휴장일의 자리는 말해 주는 명령에만 쓰므로 상대 경로면 지금 폴더에서 본 절대 경로로 적는다. 읽기만 한다.
- [bundle_sources](../../../src/roboframework/trading/bundle_sources.py)와 `roboframework.experiments`는 `bundle` 명령이 부를 때만 올린다. 매매 회차와 매매 서비스는 올리지 않는다.
- 지금의 모의 계좌(시도 33, 운용 시도 3)는 장부가 비어 있어도 자격 없음(`not_accepted`, `not_full_history`)이다.

에이전트는 이 기록을 읽지 못한다([EngineEvolution.md 7.5](EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽)).

거래일은 [TradingDayCalendar](../../../src/roboframework/trading/bundle_month.py#TradingDayCalendar)로 받는다. 명령은 매매 서비스의 [휴장일 파일](Deploy.md#132-거래일과-휴장일)을 쓴다. **휴장일 파일에서 지난해를 지우지 않는다.** 계좌를 처음 받아들인 해부터 모두 남겨야 한다. 지난해가 없으면 그해의 달을 다시 셀 수 없어, 실전 묶음이 있던 앞달의 진 것이 모름이 되고 뒤의 달도 지켰음이 되지 않는다. 새해의 것은 12월이 끝나기 앞에 더한다.

### 9.13 구현 부족분과 지정가 사후 시뮬레이션

독립 4층(주문 집행 계층)의 도입 판단은 M0~M10 완료 뒤 M11에서 한다(`S81`, `M11-T1`). 그 전에 저장된 실시간 10단계 호가(`order_book`)와 체결(`trade`)을 읽어 **시장가 대비 지정가 집행의 손익(구현 부족분)**을 오프라인으로 측정하는 순수 함수 모듈([execution_sim.py](../../../src/roboframework/trading/execution_sim.py))을 둔다. 주문·계좌·증권사 API에는 연결하지 않는다.

- **구현 부족분(Implementation Shortfall, bp)**: 양수면 기준가보다 나쁘게 체결, 음수면 유리하게 체결이다([shortfall_bps](../../../src/roboframework/trading/execution_sim.py#shortfall_bps)).
  - 매수: `(평균 체결가 - 기준가) / 기준가 × 10,000`
  - 매도: `(기준가 - 평균 체결가) / 기준가 × 10,000`
- **미체결 기회비용 포함 총 손실(bp)**: 체결된 수량의 실현 손실과 미체결 잔량을 대체 가격(`fallback_price`, 예: 종가 또는 타임아웃 가격)으로 평가한 기회비용의 수량 가중 합([total_shortfall_bps](../../../src/roboframework/trading/execution_sim.py#total_shortfall_bps)).
- **호가 지표**([BookMetrics](../../../src/roboframework/trading/execution_sim.py#BookMetrics), [summarize_order_book](../../../src/roboframework/trading/execution_sim.py#summarize_order_book)): 최우선 매수/매도, 중간가, 스프레드(bp), 1단계 및 10단계 전체 잔량 불균형(`(bid - ask) / (bid + ask)`).
- **시장가 시뮬레이션**([simulate_market_order](../../../src/roboframework/trading/execution_sim.py#simulate_market_order)): 10단계 반대 호가를 차례로 소진해 가중평균 체결가와 사용 단계 수를 돌려준다.
- **지정가 시뮬레이션**([simulate_limit_order](../../../src/roboframework/trading/execution_sim.py#simulate_limit_order)): 기본은 보수적 기준(매수는 지정가 미만 체결만, 매도는 초과 체결만 인정)으로 큐 우선순위 낙관 편향을 피한다. `include_touch=True`로 상한(접촉 체결)도 비교할 수 있다. `timeout_fallback_book`을 주면 남은 수량을 해당 시점 반대 호가로 즉시 체결한 것으로 계산한다.
- **시험**: [test_execution_sim.py](../../../tests/unit/roboframework/trading/test_execution_sim.py).

## 10. 잠정 결정과 남은 것

잠정 결정(사용자 검토에 올린다):

- 맞춰 보기에서 문제가 나오면 취소·정리하지 않고 멈춘다. 다시 시작은 사람이 확인한 뒤 계좌 받아들이기로 한다.
- 처음 쓸 때도 계좌 받아들이기를 사람이 한 번 한다. 받아들인 때의 평가액이 기준 평가액이다.
- 입출금은 사람이 기록한다. 적지 않으면 [5.2](#52-입출금)의 결과가 된다.
- 주문은 시장가로 낸다. 주문 하나가 실패하면 그 회차의 남은 주문을 내지 않는다.
- 주문 하나의 한도를 넘는 매도는 하루 한도 안에서 나눠 판다. 매수는 나누지 않는다. 조각의 여유는 가격 제한 폭(주식 30%, ETF 60%)이다([6.4](#64-한도를-넘는-매도-나누기)).
- 회차 ID는 서울 날짜와 회차 이름이다. 같은 날 같은 이름은 한 번만 돈다.

- 목표 파일은 연구 쪽의 `roboframework.daily-targets` 판 1이고 그날(`day`)의 것만 읽는다. 종목 비중과 현금의 합이 1에서 0.0001보다 더 벗어나면 거부하고, 그 안의 차이만 원화 현금으로 맞춘다(E873, E879).
- 목표 파일의 종목은 저장 일봉에 있어야 하고, 최근가는 원주가 종가다. 가장 늦은 봉이 7일보다 오래되면 주문하지 않는다.
- 시험 회차는 기록과 결과 파일에 아무것도 쓰지 않는다.
- 투자 이력은 끝난 회차만 올리고, 실전 계좌의 기록은 올리지 않는다. 계좌번호 끝자리는 보내지 않고 회차 메시지의 여섯 자리 이상 숫자는 가린다. 체결 표는 체결 조회를 기록할 때까지 비워 둔다([9.7](#97-투자-이력-올리기)).
- 평가는 회차를 마친 때의 계좌이고 그날 종가의 평가가 아니다.
- 체결은 증권사 주문마다 합친 값으로 기록하고, 비용은 증권사 값과 어림을 나눠 적는다. 표가 바뀔 때까지 체결은 Supabase에 올리지 않는다([9.7.2](#972-표와-열의-대응)).
- 모의 체결과 백테스트의 견줌은 날로 묶어 재고, 체결된 주문 200·날 15 이상에서 오차의 2배와 5bp를 넘을 때만 사람에게 권한다. 체결 실패의 확률은 모의 서버에서 온 것일 수 있어 까닭을 찾기 전에는 옮기지 않는다([9.11](#911-모의-체결과-백테스트의-견줌)).
- 묶음의 한 달은 기록에서 다시 세고 모름을 지켰음으로 보이지 않는다. 문제는 다음 달 첫 거래일까지 풀려야 한다. 일부만 거부된 날은 매매한 날로 센다([9.12](#912-묶음의-한-달)). R79의 셋은 답을 기다린다.

남은 것: 한국투자증권 모의 서버가 시장가 주문을 어떤 가격과 수량으로 체결하는지 공식 문서에서 확인하지 못했다(9.11). 회차를 정해진 때에 부르는 서비스(컨테이너)와 알림은 infra와 텔레그램 작업이 이 명령과 결과 파일로 붙인다. 기록 파일을 해마다 나누는 일은 기록이 커지면 정한다.

## 11. 테스트

`tests/unit/roboframework/trading/`에 둔다. 외부 API를 부르지 않는다. 가짜 증권사 `FakeBroker`는 [trading/conftest](../../../tests/unit/roboframework/trading/conftest.py)에 있다. 연결부터 회차까지 보는 시험은 모의 연결에 가짜 HTTP를 준다. 기록과 위험 관리 설정은 pytest의 임시 폴더에 둔다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [trading/test_journal](../../../tests/unit/roboframework/trading/test_journal.py) | [3. 주문 기록](#3-주문-기록): 줄 쓰기·읽기와 바꾸기, 잠금, 망가진 줄·끊긴 마지막 줄, 아는 계좌·기준 평가액·하루 시작 평가액·하루 손실의 기준·오늘 주문 금액의 계산, 평가액이 깨진 줄, 경로 검사 |
| [trading/test_reconcile](../../../tests/unit/roboframework/trading/test_reconcile.py) | [4.2 규칙](#42-규칙): 맞음, 증권사에만 있는 미체결, 기록의 미체결, 증권사에만·기록에만 있는 보유, 범위 안의 부분 체결, 범위 밖 수량, 정수 아닌·음수 보유 |
| [trading/test_live_ledger](../../../tests/unit/roboframework/trading/test_live_ledger.py) | [실전 장부](EngineLive.md#61-장부의-코드): 줄마다 끊기, 자르기(끝의 `length`도), 한 바이트 바꾸기, 해시를 다시 셈한 바꾸기, 머리 파일이 없거나 옛것, 쓰다 끊긴 것과 맞추기, 가득 찬 디스크, 정수가 아닌 번호, 앞날의 묶음에서 물러나기, 달마다의 답의 표, 적지 않는 줄, 가리키는 파일의 견줌, 묶음의 한 달에 이어 굳힘, 실전 목표의 사본 고르기, 실전 쪽 정책의 폴더, 변수를 빠뜨림, 남이 쥔 잠금 앞에서 읽기는 한도까지만 기다리고 쓰기는 풀릴 때까지 기다림 |
| [trading/test_live_permit](../../../tests/unit/roboframework/trading/test_live_permit.py) | [허가와 account.json](EngineLive.md#34-허가와-실전-연결의-코드): 칸을 하나씩 틀리게, 기간의 길이, 번호, 링크와 하드 링크, 주인과 권한, 큰 파일, 확인값, `live permit`이 지금은 어느 단계도 만들지 않음, 조건을 모두 채웠을 때의 만들기와 한 단계씩 건너뛰기, 이미지에서 번호 읽기(가짜 docker), `live revoke` |
| [trading/test_open_broker](../../../tests/unit/roboframework/trading/test_open_broker.py) | [실전 연결을 만드는 하나](EngineLive.md#34-허가와-실전-연결의-코드): 허가가 없으면 키도 읽지 않음, 확인값이 다름, 실전 모듈을 가져오거나 `allow_live`를 참으로 주는 곳이 하나뿐(소스를 훑음), 진짜 파일로 이은 첫 받아들이기와 시험 회차, 장부와 다른 묶음, 기록에 없는 오늘 주문, 다 읽지 못한 오늘 주문, 진짜 실전 구현과 가짜 HTTP로 이은 주문마다의 허가(단계, 연결 뒤와 토큰을 받는 사이의 바뀜)와 주문 기록, 상수가 거짓이면 요청 0건, [실전의 `auto on`](EngineLive.md#35-실전의-자동-투자-켜기)(단계마다 켜짐과 뜻, 조건을 하나씩 묻기 앞과 답하는 사이에 틀리게, 터미널과 끝 네 자리, 켜도 주문 요청 0건, 켜는 함수를 부르는 곳이 하나뿐) |
| [trading/test_live_stop](../../../tests/unit/roboframework/trading/test_live_stop.py) | [스스로 잠그기](EngineLive.md#73-이상이-났을-때): 이상마다 잠기고 다음 날도 부르지 않음, 주문하다 죽음, 잠그지 못하거나 풀지 못함, 읽을 수 없는 파일, 잠그지 않는 멈춤, 시험 회차, 체결 적기의 문제와 다시 하기, `live clear`가 다른 것을 풀지 않음과 거절, 모의에는 듣지 않음 |
| [trading/test_live_change](../../../tests/unit/roboframework/trading/test_live_change.py) | [묶음을 바꾸는 명령](EngineLive.md#75-묶음을-바꾸는-명령): 바꾸기의 사이마다 끊고 다시 치기, 파일을 바꾸지 못함, 낮의 거절과 물러나기의 요청, 날이 지난 현금, `enter`의 조건을 하나씩 틀리게, 되돌리기, 설정이 빠지면 아무것도 만들지 않음, 틀린 끝 네 자리, 허가 없이 끝난 물러나기 |
| [trading/test_live_buttons](../../../tests/unit/roboframework/trading/test_live_buttons.py) | [실전의 버튼](EngineLive.md#76-실전의-버튼): 넣기 앞에 다시 보는 자격과 허가, 규칙에서는 거절, 제안 파일의 칸과 권한 |
| [trading/test_live_days](../../../tests/unit/roboframework/trading/test_live_days.py) | [허가의 조건 셋](EngineLive.md#34-허가와-실전-연결의-코드): 시험 회차로 세지 않는 날, 탈이 난 날, 잠금을 푼 뒤, 번호가 다른 날, 오늘의 자격, 읽지 못하는 기록. 허가를 만들 때 스위치를 말함 |
| [trading/test_rehearsal](../../../tests/unit/roboframework/trading/test_rehearsal.py) | [연습의 판정과 기록](EngineLive.md#829-연습의-판정과-도구의-코드): 일부러 틀린 결과, 빠진 줄, 골라 돌린 것, 깨진 줄은 지난 것이 아님. 고장 중의 요청과 아침이 아닌 요청을 놓치지 않음. 허가마다 지나야 하는 바퀴 |
| [trading/test_practice](../../../tests/unit/roboframework/trading/test_practice.py) | [연습의 도구](EngineLive.md#829-연습의-판정과-도구의-코드): 진짜일 수 있는 것을 만나면 시작하지 않음, 지어낸 계좌의 허가만, 지어낸 한 달 |
| [trading/test_live_guard](../../../tests/unit/roboframework/trading/test_live_guard.py) | [8.2 실전에서만 보는 것](#82-실전에서만-보는-것): 허가 없음과 기간, 단계마다의 승인, 요청의 칸과 답의 때를 하나씩 틀리게, 바뀐 뒤 세 거래일, 휴장일과 모르는 해, 시작과 주문의 시간대, 하루 한 회차, `--name`·`--adjust`, 스위치 없음, 빠진 한도, `max_account_value`, 주문 도중 허가가 사라짐, 바깥에서 허가를 넣을 길이 없음, 모의에는 듣지 않음 |
| [trading/test_named_account](../../../tests/unit/roboframework/trading/test_named_account.py) | [8.1 정한 계좌](#81-정한-계좌): 이름 읽기와 모르는 이름, `live`인 목표를 모의가, 칸이 없거나 `paper`인 목표를 실전이 거절(조회·주문·기록 0건, 바른 목표로 다시 돎), 연결과 기록의 종류가 다름, 이름을 정한 때만 느는 칸과 그 밖의 바이트 같음, 실전으로 정한 명령이 모의 구현을 만들지 않고 멈춤, 다른 계좌의 폴더에 `transfer`·`auto`로 쓰지 않음, 남의 폴더에 `adopt`·`run`·`fills`·`transfer`를 돌린 앞뒤로 폴더의 파일과 바이트가 모두 같고 잠겼다고 하지 않음, 망가진 줄이 있어도 모의의 `fills`·`transfer`·`auto off`가 앞처럼 됨 |
| [trading/test_cli](../../../tests/unit/roboframework/trading/test_cli.py) | [8](#8-계좌-폴더)·[9](#9-명령): 계좌 폴더의 경로, 최근가와 종목 읽기(ETF, 오래된 가격), 목표 파일(backtest가 만든 모양 그대로의 파일과 `TargetsBook`이 쓴 파일, ETF, 허용 오차 안의 차이를 현금으로 맞춤, 형식·판·날이 틀림, 실수·없는 종목·종류가 다름·합이 허용 오차보다 더 벗어남), `adopt`·`transfer`·`run`(성공, 거부, 멈춤, 시험 회차)·`status`의 출력과 종료 코드, 결과 파일의 모양, 환경 변수 없음 |
| [trading/test_auto_switch](../../../tests/unit/roboframework/trading/test_auto_switch.py) | [6.3 자동 투자 스위치](#63-자동-투자-스위치): 파일 없음의 켜짐, 망가진 파일(JSON 아님, 모양 틀림, UTF-8 아님)의 꺼짐과 까닭, 원자적 600 쓰기와 같은 상태의 그대로, 망가진 파일로 멈춘 회차의 메시지에 까닭, 꺼짐에서 시험 회차(승인 전)도 계좌 조회 없이 `AUTO_OFF`(종료 코드 4)이고 진짜 회차는 그날을 남김, 승인 뒤 주문 전에 꺼짐, 주문 도중에 꺼짐(낸 주문과 뒤의 조회는 그대로), 켜도 긴급 정지가 남음, 꺼져도 체결 확인은 됨, 실전 계좌에서 켜기 거부, `auto` 명령 |
| [trading/test_session_keeper](../../../tests/unit/roboframework/trading/test_session_keeper.py) | [9.7.8 저절로 다시 로그인하기](#978-저절로-다시-로그인하기): 가짜 Supabase Auth로 상태마다(`ok`, `renewed`, `signed_in_again`, `signed_out_by_user`, `needs_password`, `wrong_password`, `other_user`, `unreachable`, `not_configured`), 갱신 거부 뒤 다시 로그인하고 `sync`가 이어 올림, 사람이 로그아웃한 뒤에는 하지 않고 사람이 로그인하면 다시 함, 틀린 비밀번호를 한 번만 보내고 저장된 비밀번호가 바뀌면 다시 함, 주인이 다르면 세션을 바꾸지 않음, 두 프로세스가 함께 갱신해도 세션이 깨지지 않음, `--json`의 모양과 종료 코드, 비밀번호·토큰·이메일이 출력·로그·기록 파일에 없음 |
| [trading/test_history](../../../tests/unit/roboframework/trading/test_history.py) | [9.7 투자 이력 올리기](#97-투자-이력-올리기): 표가 `auto_off`를 받기 전후(꺼진 날과 주문 도중 꺼진 날의 회차·주문·체결만 미루고 경고, SQL 적용 뒤 채움, 다른 상태의 제약 위반은 멈춤), `RunStatus`의 값이 모두 SQL 파일들에 있음(모의의 기록에 적히지 않는 `wrong_account`, `live_refused`는 뺌), 가짜 PostgREST(겹침 409, 1,000행 나눔)에 표마다 올린 행의 열, 두 번 돌려도 중복 없음, 끝나지 않은 회차와 실패한 주문, 승인 상태, 메시지와 별칭의 긴 숫자, 실전·받아들이지 않은 계좌, 다른 모드의 같은 별칭, 그 사이 들어온 행(409), 로그인 안 됨, 네트워크·서버 오류와 다시 돌리면 이어 감, 토큰이 로그·예외·출력에 없음, 체결(새 체결, 다시 올리기, 일부 체결 뒤 더 체결, 정정 주문, 비용 모름은 `null`, 숫자로 온 수량, 옛 표면 체결만 건너뛰고 성공, 새 표 적용 뒤 밀린 체결, 주문이 아직 올라가지 않은 체결), `sync`·`sign-in`·`sign-out` 명령과 종료 코드, 계좌 폴더의 회원(처음 올린 회원으로 정함, 다른 회원이면 아무것도 보내지 않고 1, 깨진 회원 파일, 주인 없이 로그아웃하면 그 회원을 주인으로 정함, 주인 파일을 못 쓰면 로그아웃하지 않음, 명령줄 로그인의 다른 회원 거부와 임시 파일, 남은 임시 파일 지우기, 틀린 이메일 모양) |
| [trading/test_preview](../../../tests/unit/roboframework/trading/test_preview.py) | [9.8 주문 미리 보기 파일](#98-주문-미리-보기-파일): 매수·매도가 섞인 날의 주문과 현금 어림(비용 포함), 1주 값이 배정 금액보다 비싼 종목과 건너뛰기 기준보다 작은 종목의 `unfilled`, 위험 관리가 막은 주문(현금 어림에서 빠짐), 긴급 정지, 판정까지 못 가면 파일 없음과 앞 파일 지움, 권한 600, `--dry-run` 없이 주면 2이고 아무것도 하지 않음, 표준 출력이 같음, [현금의 견줌](#53-현금의-견줌)(많음·적음, 입출금과 체결을 셈함, 기준 바로 안팎, 보유가 맞지 않으면 모름, 회차를 멈추지 않음) |
| [trading/test_adjust](../../../tests/unit/roboframework/trading/test_adjust.py) | [9.10 주문 조정 파일](#910-주문-조정-파일): 속성 시험(임의의 계좌·목표·한도·상한·가격 변화 300가지에서 조정 뒤 통과한 매수의 수량과 금액이 종목마다, 합으로도 원래 통과한 매수 이하이고 수량이 설계의 식과 같으며 매도는 그대로), 비중 한도에 막힌 매수가 "전부 절반"으로 풀리지 않음, 하루 한도에서 한 매수를 빼도 막혔던 매수가 사지지 않음, 오른 최근가는 금액 상한으로 줄어듦, 없던 매수는 0, 조정 뒤에도 한도와 긴급 정지가 걸림, `adjusted` 줄·결과 파일의 `adjust`·미리 보기의 `original_quantity`, 시험 회차는 기록을 안 씀, 같은 회차는 한 번, 틀린 모양·다른 날·다른 목표 파일·없는 파일·JSON 실수·큰 파일·너무 큰 수량과 금액·아주 긴 정수는 `AdjustError`와 종료 코드 2, 같은 목표의 다른 안(`-r1`·`-r2`)은 `--adjust-sha256`으로 가리고 진짜 회차는 그 값이 꼭 있어야 함, 2로 끝난 뒤 바른 명령이 그대로 돎(`run_started`를 쓰지 않음), 아주 작은 가격과 큰 상한에서도 적용이 예외를 내지 않음, 매수가 모두 0인 날은 `DONE`·0, `adjust_record`의 규칙 |
| [trading/test_compare](../../../tests/unit/roboframework/trading/test_compare.py) | [9.11 모의 체결과 백테스트의 견줌](#911-모의-체결과-백테스트의-견줌): 가짜 일지와 가짜 일봉으로 주문마다의 줄(체결, 일부 체결, 정정으로 번호가 둘인 주문의 합침, 체결 줄 없음, 상한가 잠김, 위험 관리 거부, 주문 실패와 내지 않은 주문, 봉 없음, 걸린 시간), 비운 날(`no_run`, `no_bars`, `no_fills`), 삼각 분포의 누적분포, 한 달의 묶음(날로 묶은 오차, 모자란 주문의 권하지 않음, 후한·박한 모델과 맞는 모델의 한 줄 말, 체결 실패의 권함, 거래되지 않은 주문 수와 체결 없는 날 수), 망가진 기록 줄의 종료 코드 1, `compare` 명령(하루, 한 달, 회차 없는 달, 틀린 날짜, 증권사를 만들지 않음) |
| [trading/test_bundle_month](../../../tests/unit/roboframework/trading/test_bundle_month.py) | [9.12 묶음의 한 달](#912-묶음의-한-달): 온전한 달과 도는 달, 밖의 답이 없을 때의 모름, 10거래일·5분의 4의 경계, 빠진 날의 까닭, 달 가운데 바뀜과 첫 거래일, 모든 날로 배움, 깨지거나 지워진 기록, 문제의 풀림, R79의 상수, 3층만 바뀐 달의 견줌, 닫힌 묶음과 깨진 표시 파일, 사람이 닫지 않은 진 묶음, 굳힌 달(판·문턱·견주는 바뀜이 바뀐 뒤, 처음부터 자격이 없던 달, 다시 부름, 늦게 온 자료, 끝내 모름, 깨진 줄, 이름이 바뀐 줄, 닫기가 앞섬), 잘린 주문 기록, 아침의 것이 아닌 회차, 실험 쪽과 이은 자격과 같은 묶음의 견줌, 매매 회차가 실험 쪽을 올리지 않음, 명령, 주문하는 길이 없음. 순수익의 견줌: 남은 답만 읽고 굴리지도 쓰지도 않음, 말해 준 명령이 같은 물음에 답함, 판정을 시작할 때의 시도 수, 모르는 까닭마다, 1층·2층이 바뀐 달에는 보이기만 함, 굳힌 줄에 수익이 없음 |
| [trading/test_split](../../../tests/unit/roboframework/trading/test_split.py) | [6.4 한도를 넘는 매도 나누기](#64-한도를-넘는-매도-나누기): 한도 안의 날은 받은 목록 그대로, 조각의 크기와 가격 제한 폭의 여유(주식, ETF, 1주씩, 나눌 수 없는 1주), 차례, 하루 금액·주문 수 한도와 나머지 하나, 임의의 계좌에서 수량이 보존되고 통과한 합이 하루 한도 안, 매수는 나누지 않음, 이름이 다르고 다시 셈해도 같음, 여러 날에 걸쳐 모두 팔림, 조각 실패·도중의 긴급 정지·프로세스가 죽은 뒤 이어 내지 않음, 일부 체결 뒤의 맞춰 보기, 망가진 설정, 미리 보기의 합침, 견줌의 묶음, 나눌 수 없는 매도의 표시(미리 보기와 결과의 그 항목에만, 기록은 그대로) |
| [trading/test_fills](../../../tests/unit/roboframework/trading/test_fills.py) | [9.9 체결 내역](#99-체결-내역): 모두 체결, 일부 체결 뒤 더 체결(새 줄, 옛 줄 그대로), 체결 없음, 모르는 주문, 정정 주문, 다른 날 같은 주문 번호, 두 번 돌림, 조회 실패(아무것도 적지 않음), 어림한 비용과 증권사 비용의 구별, 맞지 않음·줄어듦·넘침, `fill` 줄이 든 기록과 옛 기록을 회차와 `sync`가 그대로 읽음, `fills` 명령과 종료 코드 |
| [trading/test_live_cash_mismatch](../../../tests/unit/roboframework/trading/test_live_cash_mismatch.py) | [4.2 규칙](#42-규칙)·[5.3 현금의 견줌](#53-현금의-견줌): 실전 계좌의 큰 현금 불일치(`max(allowance, |기록 현금| × 5%)` 초과) 멈춤·잠금(`CASH_MISMATCH`), 기록 현금 0원 계좌, 작은 차이(`look_other_near`)와 기록된 `transfer` 통과 |
| [services/test_transfer_requests](../../../tests/unit/roboframework/services/test_transfer_requests.py) | [5.3 현금의 견줌](#53-현금의-견줌): 저녁 조회 소액 차액(5% 이하) `[자동보정]` 기록·보고, 큰 차액(5% 초과)·미체결 주문·다른 계좌 건너뜀, 텔레그램 `/transfer` 대기열과 매매 서비스 처리 |
| [trading/test_runner](../../../tests/unit/roboframework/trading/test_runner.py) | [4.3](#43-계좌-받아들이기)·[5](#5-평가액)·[6](#6-하루-주문-한-회): 정상 흐름(매도 먼저, 기록 내용, [모의 주문 회차의 목표 해시](../../../tests/unit/roboframework/trading/test_runner.py#test_paper_round_records_the_target_bytes_it_used)), 위험 관리 거부, 긴급 정지(시작 전·주문 중), 같은 회차 두 번, 끝나지 않은 회차, 받아들이지 않음, 맞춰 보기 문제로 멈춤, 첫 조회·주문의 증권사 오류, 모의 잔고의 `EGW00215` 뒤 회복하면 주문 한 번, 한도까지 거절되면 주문 없이 회차 종료, 두 경우 모두 같은 회차 재호출에서 추가 HTTP 요청 없음, 운영 복구가 원래 회차 ID에서 한 번만 돌아 주문을 내는지와 원래 오류·미확인 증권사 주문·주문 전송 흔적이 있는 경우의 구분, 실전 계좌, 잠금, 입출금과 기준 평가액, 하루 시작 평가액의 재사용, 하루 손실의 기준(하루 한 번 도는 회차에서 매수만 막힘, 첫 회차, 쉰 뒤, 막힌 다음 날, 입출금, 다시 받아들이기, 같은 날 여러 회차, 기준이 0 이하), `KisCostModel` 사용, 시험 회차(기록을 쓰지 않음), LLM 패키지를 가져오지 않음 |
