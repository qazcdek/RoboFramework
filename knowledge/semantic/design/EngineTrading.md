# 주문 구성 요소 설계

이 문서는 목표 비중을 실제 주문으로 바꾸는 주문 구성 요소 `roboframework.trading`의 상세 설계다. 하루 주문 한 회의 흐름, 주문 기록의 형식과 멱등, 다시 켜질 때 증권사 계좌와 맞춰 보는 규칙, 위험 관리에 넘기는 평가액 기준, 위험 관리 설정을 붙이는 계약, 테스트를 정한다. 증권사 타입은 [외부 연결 설계의 증권사 연결](Connectors.md#5-증권사-연결)에, 자금 배분은 [자금 배분 설계](Allocation.md)에, 위험 관리는 [위험 관리 설계](EngineRisk.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 주문은 `목표 비중 → 자금 배분(allocate) → 위험 관리(RiskGate) → 주문(BrokerClient)` 순서로만 흐른다([외부 연결 설계 5절](Connectors.md#5-증권사-연결)). 이 순서를 지키는 곳이 이 모듈 하나다. 위험 관리를 건너뛰고 주문을 내는 길은 두지 않는다.
- 모르면 주문하지 않는다. 기록이 망가졌거나, 증권사 계좌가 기록과 맞지 않거나, 지난 회차가 끝나지 않았거나, 증권사 조회가 실패하면 새 주문을 내지 않고 멈춘 이유를 결과와 기록에 남긴다. 사람이 확인한 뒤 [계좌 받아들이기](#43-계좌-받아들이기)로 다시 시작한다.
- 실전 계좌에는 주문하지 않는다(S43). 연결된 계좌가 실전이면 `BrokerClient`의 실전 보호와 별개로 이 모듈도 멈춘다.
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
├── accounts.py    # 계좌 폴더 하나의 파일 경로
├── prices.py      # 저장 일봉에서 최근가와 종목 읽기
├── targets.py     # 목표 비중 파일 읽기
├── results.py     # 회차 결과 파일과 종료 코드
├── cli.py         # adopt, transfer, run, status 명령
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
| `run_started` | 회차 시작 | `run`, `day` |
| `snapshot` | 회차의 계좌 조회 | `run`, `phase`(`before`·`after`), `snapshot` |
| `reconciled` | 맞춰 보기 | `run`, `issues`(문제마다 `kind`, `symbol`, `detail`) |
| `account_state` | 위험 관리에 넘긴 계좌 상태 | `run`, `state`(`AccountState`의 모든 필드) |
| `allocation` | 자금 배분 결과 | `run`, `trades`(종목과 매매 수량의 목록, 양수는 매수), `total_cost`, `unpaid` |
| `decision` | 위험 관리 판정, 주문마다 | `run`, `request`, `approved`, `rejections`(`reason`, `detail`), `value`(주문 금액) |
| `submitting` | `place_order`를 부르기 직전 | `run`, `request`, `value` |
| `placed` | 증권사가 주문을 받음 | `run`, `client_order_id`, `order` |
| `place_failed` | `place_order`가 `BrokerError`를 냄 | `run`, `client_order_id`, `error`(예외 종류와 메시지) |
| `error` | 회차를 멈춘 오류 | `run`, `error` |
| `run_finished` | 회차 끝 | `run`, `status`, `placed`(낸 주문 수) |

- 키 값은 기록에 넣지 않는다. 증권사 예외 메시지에 키가 섞이지 않게 하는 것은 증권사 구현의 일이다([외부 연결 설계 1절](Connectors.md#1-원칙)).

### 3.4 기록 읽기

[OrderJournal.append](../../../src/roboframework/trading/journal.py#OrderJournal.append)`(kind, *, at, **values)`가 줄 하나를 쓰고, [OrderJournal.records](../../../src/roboframework/trading/journal.py#OrderJournal.records)`()`가 모든 줄을 읽는다. [OrderJournal.view](../../../src/roboframework/trading/journal.py#OrderJournal.view)`() -> `[JournalView](../../../src/roboframework/trading/journal.py#JournalView)는 기록 전체를 처음부터 읽어 다음을 낸다. 줄이 JSON이 아니거나, 모양이 틀리거나, 마지막 줄이 줄바꿈 없이 끊겼으면 [JournalError](../../../src/roboframework/trading/journal.py#JournalError)다. 회차는 이때 멈춘다.

- `adopted`: 계좌를 받아들인 적이 있는지.
- `runs`: 회차 ID마다 끝난 상태(`run_finished`의 `status`, 끝나지 않았으면 `None`).
- `unfinished`: 끝나지 않은 회차 가운데 마지막 `adopted`보다 앞서 시작하지 않은 것.
- `known`: 맞춰 보기의 기준인 [KnownAccount](#41-아는-계좌).
- `baseline_equity`: [5.1](#51-기준-평가액과-하루-시작-평가액)의 기준 평가액.
- `day_start_equity(day)`: 그날 처음 쓴 `account_state`의 `day_start_equity`. 없으면 `None`.
- `ordered_today(day) -> (금액, 수)`: 그날 `submitting` 줄의 `value` 합과 줄 수. 결과를 모르는 주문도 낸 것으로 센다(안전한 쪽).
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
| 기록에만 있는 주문(미체결 목록에 없음) | 문제 아님 | 체결됐거나 취소·만료된 것이다. 그 결과는 보유 범위 검사가 본다. |

- 현금은 견주지 않는다. 체결가와 비용, 입출금으로 늘 달라지기 때문이다. 입출금은 [5.2](#52-입출금)로 기록한다.
- 문제는 종목 코드 순서로 낸다. `ReconcileIssue`는 `kind`, `instrument`(주문·보유 종목, 없으면 `None`), `detail`(설명)이다.

### 4.3 계좌 받아들이기

[OrderRunner.adopt](../../../src/roboframework/trading/runner.py#OrderRunner.adopt)`(*, prices, baseline_equity=None, note="") -> AccountSnapshot`는 지금 증권사 계좌를 기록이 아는 계좌로 받아들인다. 처음 쓸 때와, 회차가 멈춘 뒤 사람이 계좌를 확인했을 때 부른다.

- `snapshot()`으로 조회해 `adopted` 줄에 남긴다. 미체결 주문이 있으면 받아들이지 않는다(`ValueError`). 그 주문이 체결될지 모르는 채 기준을 잡지 않기 위해서다. 실전 계좌면 `ValueError`다.
- 기준 평가액: `baseline_equity`를 주면 그 값이다. 주지 않으면 처음 받아들일 때는 지금 평가액([5.1](#51-기준-평가액과-하루-시작-평가액))이고, 전에 받아들인 적이 있으면 그때의 기준 평가액을 그대로 잇는다. 다시 받아들이는 것으로 누적 손실이 지워지지 않게 하기 위해서다.
- 끝나지 않은 회차가 있어도 받아들일 수 있다. 사람이 확인했다는 뜻이기 때문이다. 받아들인 뒤에는 끝나지 않은 회차를 문제 삼지 않는다.

## 5. 평가액

### 5.1 기준 평가액과 하루 시작 평가액

- 평가액은 원화 예수금(`CashBalance.cash`)과 원화 보유 평가액(수량 × `prices`의 가격 × 승수)의 합이다. 원화 보유의 가격이 `prices`에 없으면 셀 수 없어 회차를 멈춘다.
- **기준 평가액**(누적 손실 한도의 기준): 마지막 `adopted`의 `baseline_equity`에 그 뒤의 `transfer` 금액을 모두 더한 값이다.
- **하루 시작 평가액**(하루 손실 한도의 기준): 그날(서울 날짜) 첫 회차가 맞춰 보기 뒤에 센 평가액이다. 같은 날 다음 회차는 기록의 값을 다시 쓴다. 장 시작 전에 첫 회차를 돌리면 장 시작 전 평가액이 된다.

### 5.2 입출금

[OrderRunner.record_transfer](../../../src/roboframework/trading/runner.py#OrderRunner.record_transfer)`(amount: Decimal, *, note: str = "") -> None`는 입출금을 `transfer` 줄로 남긴다. 입금은 양수, 출금은 음수다. 0이면 `ValueError`다. 실제 일은 [record_transfer](../../../src/roboframework/trading/runner.py#record_transfer)`(journal, amount, *, at, note="")`가 잠금 안에서 한다. 증권사를 부르지 않으므로 명령은 키 없이 이것을 부른다. 증권사 조회로는 입출금과 손익을 가를 수 없어 사람이 적는다.

- 적지 않은 입금은 이익처럼 보여 누적 손실 한도가 느슨해지고, 적지 않은 출금은 손실처럼 보여 매수가 막힌다(안전한 쪽). 하루 시작 평가액은 그날 첫 회차에 다시 세므로 하루 손실 한도에는 전날의 입출금이 들지 않는다.

## 6. 하루 주문 한 회

[OrderRunner](../../../src/roboframework/trading/runner.py#OrderRunner)`(*, broker: BrokerClient, gate: RiskGate, journal: OrderJournal, cost_model: CostModel, clock: Callable[[], datetime] = 지금 UTC, skip_threshold: Decimal = Decimal("0.005"))`는 계좌 하나의 주문 구성 요소다. 비용 모델은 `KisCostModel`을 넘기면 된다. 회차마다 그날로 `cost_model.on(day)`를 불러 쓴다.

[OrderRunner.run_once](../../../src/roboframework/trading/runner.py#OrderRunner.run_once)`(*, target: TargetWeights, prices: Mapping[Instrument, Decimal], run_name: str = "daily", dry_run: bool = False) -> `[RunResult](../../../src/roboframework/trading/runner.py#RunResult)는 한 회차를 돈다. 순서는 이렇다. 어느 단계에서 멈추든 `run_finished`를 쓴다(1, 2에서 멈추면 회차 줄을 쓰지 않는다).

1. 잠금을 건다. 이미 잠겨 있으면 `LOCKED`.
2. 기록을 읽는다. 망가졌으면 `JOURNAL_ERROR`. 회차 ID는 `<서울 날짜>-<run_name>`이다(`run_name`은 `[a-z0-9-]+`, 아니면 `ValueError`). 같은 회차가 이미 시작됐으면 **주문을 내지 않고** `ALREADY_RAN`이다. 끝나지 않은 다른 회차가 있으면(받아들이기 뒤의 것) `INTERRUPTED`. 계좌를 받아들인 적이 없으면 `NOT_ADOPTED`.
3. `run_started`를 쓴다. 이 줄이 멱등의 기준이다. 같은 날 같은 회차를 다시 돌리면 2에서 멈춘다.
4. `snapshot()`으로 조회해 `snapshot`(`before`)을 쓴다. `BrokerError`면 `BROKER_ERROR`. 실전 계좌면 `LIVE_ACCOUNT`.
5. [맞춰 보기](#42-규칙)를 하고 `reconciled`를 쓴다. 문제가 있으면 `RECONCILE_STOPPED`.
6. 평가액을 세고 [AccountState](EngineRisk.md#41-accountstate)를 만들어 `account_state`를 쓴다. 현금은 원화 `available`, 하루 시작·기준 평가액은 [5.1](#51-기준-평가액과-하루-시작-평가액), 오늘 낸 금액과 수는 기록의 `ordered_today`, 최근가는 `prices`다. 가격이 없거나 값이 맞지 않으면 `ACCOUNT_ERROR`.
7. `allocate`로 매매 수량을 정하고 `allocation`을 쓴다. 보유는 원화 종목의 정수 수량, 현금은 통화별 `available`이다. `ValueError`·`TypeError`면 `ALLOCATION_ERROR`.
8. 매매 수량을 시장가 주문으로 바꾼다. **매도 먼저, 매수 나중**이고 같은 방향 안에서는 종목 코드 순서다. `client_order_id`는 `<YYYYMMDD>-<run_name>-<순번 3자리>`다.
9. `RiskGate.review`로 판정하고 주문마다 `decision`을 쓴다. 판정 뒤 `RiskGate.is_halted()`가 참이면(긴급 정지, 망가진 설정) 아무 주문도 내지 않고 `HALTED`다.
10. 통과한 주문을 차례로 낸다. 주문마다 `RiskGate.is_halted()`를 다시 보고, 켜졌으면 남은 주문을 내지 않는다(`HALTED`). `submitting`을 쓴 뒤 `place_order`를 부르고 `placed`를 쓴다. `BrokerError`면 `place_failed`를 쓰고 남은 주문을 내지 않는다(`PLACE_FAILED`). 매도가 실패했는데 매수만 나가는 일을 막기 위해서다.
11. `snapshot()`으로 다시 조회해 `snapshot`(`after`)을 쓴다. 실패해도 회차의 상태는 바꾸지 않는다. 다음 회차는 앞선 조회와 `submitting` 줄로 맞춰 본다.
12. `run_finished`를 쓴다. 다 냈으면(낼 주문이 없었거나 모두 거부돼도) `DONE`이다.

- 증권사 오류가 아닌 예외(프로그램 오류)는 `error`와 `run_finished`(`CRASHED`)를 쓰고 다시 올린다.
- `dry_run`이 참이면 [6.2 시험 회차](#62-시험-회차)다.
- 시장가 주문으로 내는 것과, 위험 관리가 주문 금액을 최근가로 세는 것은 [위험 관리 설계 8절](EngineRisk.md#8-잠정-결정)과 같다.

### 6.1 결과

[RunResult](../../../src/roboframework/trading/runner.py#RunResult)는 `status: `[RunStatus](../../../src/roboframework/trading/runner.py#RunStatus), `run_id: str | None`, `issues: tuple[ReconcileIssue, ...]`, `decisions: tuple[RiskDecision, ...]`, `orders: tuple[Order, ...]`(증권사가 받은 주문), `message: str`, `dry_run: bool`이다. 알림(텔레그램 등)은 부르는 쪽이 이 결과로 보낸다. `DONE`이 아닌 상태는 모두 사람이 볼 일이다. 다만 `ALREADY_RAN`은 정상인 다시 부르기다.

| 상태 | 뜻 |
| --- | --- |
| `DONE` | 끝까지 돌았다 |
| `ALREADY_RAN` | 같은 날 같은 회차가 이미 있다. 아무것도 하지 않았다 |
| `LOCKED` | 다른 프로세스가 기록을 잡고 있다 |
| `JOURNAL_ERROR` | 기록이 망가졌다 |
| `NOT_ADOPTED` | 계좌를 받아들인 적이 없다 |
| `INTERRUPTED` | 끝나지 않은 회차가 있다 |
| `BROKER_ERROR` | 첫 계좌 조회가 실패했다 |
| `LIVE_ACCOUNT` | 실전 계좌다 |
| `RECONCILE_STOPPED` | 맞춰 보기에서 문제가 나왔다 |
| `ACCOUNT_ERROR` | 평가액이나 계좌 상태를 셀 수 없다 |
| `ALLOCATION_ERROR` | 자금 배분이 실패했다 |
| `HALTED` | 긴급 정지가 켜져 있거나(망가진 위험 관리 설정 포함) 주문을 내는 중에 켜졌다 |
| `PLACE_FAILED` | 주문 하나가 실패해 남은 주문을 내지 않았다 |
| `CRASHED` | 프로그램 오류 |

### 6.2 시험 회차

`dry_run=True`는 위험 관리 판정까지만 하고 주문하지 않는다. 사람이 목표 파일과 한도를 미리 볼 때 쓴다.

- 1~9를 그대로 한다(잠금, 기록 읽기와 멈춤 검사, 계좌 조회, 맞춰 보기, 계좌 상태, 자금 배분, 판정). 10과 11은 하지 않는다.
- 기록에 아무 줄도 쓰지 않는다. 그래서 같은 날 진짜 회차를 막지 않고, 하루 주문 금액·수와 하루 시작 평가액에도 들지 않는다.
- 결과의 `dry_run`이 참이고 `orders`는 비었다. 판정 뒤 긴급 정지가 켜져 있으면 `HALTED`, 아니면 `DONE`이다.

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
| `results_dir` | `results/` | 회차마다 결과 파일 `<회차 ID>.json`([9.6](#96-회차-결과-파일)) |
| `last_result_file` | `last_result.json` | 마지막 회차의 결과 |

- 계좌 폴더 밖에서 읽는 것은 둘이다. 위험 관리 설정 `ROBOFRAMEWORK_RISK_SETTINGS`(읽기 전용, [7절](#7-위험-관리-설정을-붙이는-계약))와 시세 데이터 폴더 `ROBOFRAMEWORK_DATA_DIR`(읽기만, [9.2](#92-최근가와-종목))다. 키는 [키 보관](EngineSecrets.md)에서 `get_secret`으로 읽는다.
- 컨테이너에 붙일 때 계좌 폴더는 읽고 쓰게, 나머지 둘은 읽기 전용으로 붙인다.

## 9. 명령

[main](../../../src/roboframework/trading/cli.py#main)`(argv=None, *, environ=None, clock=None, broker_factory=None) -> int`는 `python -m roboframework.trading`([진입점](../../../src/roboframework/trading/__main__.py))의 명령을 실행하고 종료 코드를 돌려준다. `clock`과 `broker_factory`는 테스트가 가짜를 넣는 자리다.

### 9.1 만들기

- 증권사: `KisPaperBroker.from_env(token_path=paths.token_file, order_journal_path=paths.broker_orders_file, instrument_for=…)`. 키는 `get_secret`으로 읽는다([외부 연결 설계 5.5.1](Connectors.md#551-만들기)). `instrument_for`는 [9.2](#92-최근가와-종목)의 종목표다.
- 비용 모델: `KisCostModel.bankis()`. 시장 표는 비운다(코스피·코스닥은 세금 합계가 같고, 코넥스는 다루지 않는다. [자금 배분 설계 3.5](Allocation.md#35-kiscostmodel)).
- 위험 관리: `RiskGate.from_env`. 주문 기록: 계좌 폴더의 `OrderJournal`.

### 9.2 최근가와 종목

[read_market](../../../src/roboframework/trading/prices.py#read_market)`(data_dir: Path, today: date) -> `[MarketView](../../../src/roboframework/trading/prices.py#MarketView)는 저장된 원주가 일봉(`RawDailyBarStore`, 국내)에서 `today` 앞 14일부터 `today`까지를 읽는다.

- `prices`: 종목마다 마지막 봉의 종가. 종가가 0 이하인 봉은 건너뛴다. 주문은 원주가로 나가므로 수정주가가 아니라 원주가를 쓴다.
- `instruments`: 종목 코드에서 `Instrument`로. 주식과 ETF는 저장 일봉의 `asset_class`로 가른다. [MarketView.instrument_for](../../../src/roboframework/trading/prices.py#MarketView.instrument_for)`(symbol)`는 표에 없는 코드를 국내 주식으로 본다(증권사 응답의 종목을 바꿀 때 쓴다).
- `last_day`: 가장 늦은 봉의 날. 봉이 하나도 없거나 `last_day`가 `today`보다 7일([MAX_PRICE_AGE_DAYS](../../../src/roboframework/trading/prices.py#MAX_PRICE_AGE_DAYS)) 넘게 이르면 [StalePricesError](../../../src/roboframework/trading/prices.py#StalePricesError)다. 수집이 멈춘 채 오래된 가격으로 주문하지 않기 위해서다.

### 9.3 목표 파일

[load_targets](../../../src/roboframework/trading/targets.py#load_targets)`(path: Path, market: MarketView, *, day: date) -> TargetWeights`는 연구 쪽이 낸 그날의 목표 파일, 곧 [실험 설계 5.6](Experiments.md#56-그날의-목표-비중)의 `roboframework.daily-targets` 판 1을 읽는다. `day`는 주문할 날(명령에서는 지금의 서울 날짜)이다. 파일은 실험 쪽의 `TargetsBook`이 `<목표 폴더>/<YYYY-MM-DD>.json`으로 둔다.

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

- `format`이 `"roboframework.daily-targets"`이고 `format_version`이 `1`이어야 한다. 아니면 모양을 모르는 파일이므로 [TargetsError](../../../src/roboframework/trading/targets.py#TargetsError)(`ValueError`의 하위 예외)다.
- `day`가 주문할 날과 같아야 한다. 다르면 다른 날의 목표이므로 `TargetsError`다.
- `target.weights[]`의 항목마다 `market`, `asset_class`, `symbol`, `weight`를 읽는다. 시장은 `KR`만 받는다. 종목은 저장 일봉에 있어야 하고(최근가가 있어야 하므로) 그 종류가 파일의 `asset_class`와 같아야 한다. 같은 종목이 두 번 나오면 틀린 것이다.
- `target.cash`는 원화(`KRW`) 현금 비중이다.
- 비중은 문자열로 쓴 수다. JSON 실수는 받지 않는다(이진 부동소수라). 음수도 받지 않는다.
- 현금은 파일에 한 종목처럼 이미 들어 있으므로 종목 비중과 현금의 합은 1이어야 한다. 1에서 [SUM_TOLERANCE](../../../src/roboframework/trading/targets.py#SUM_TOLERANCE)(`0.0001`, 백분율로 0.01%, E873·E879)보다 더 벗어나면 `TargetsError`다. 그 안의 차이(글로 쓴 수의 반올림)만 원화 현금에 더하거나 빼서 합을 정확히 1로 맞춘다. 그래서 현금이 0보다 작아지면 `TargetsError`다. 그 밖의 검사(0 이상 1 이하 등)는 `TargetWeights`가 한다.
- `TargetWeights.as_of`는 `close_day`(결정하는 날)의 장 마감 15:30(서울)이다.
- 파일을 읽을 수 없거나, JSON이 아니거나, 모양·값이 틀리면 `TargetsError`다. 명령은 2로 끝난다([9.5](#95-종료-코드)).

### 9.4 명령

| 명령 | 하는 일 |
| --- | --- |
| `adopt [--baseline N] [--note TEXT]` | [계좌 받아들이기](#43-계좌-받아들이기). 보유 종목 수, 원화 현금, 기준 평가액을 출력한다. |
| `transfer --amount N [--note TEXT]` | [입출금 기록](#52-입출금). `N`은 부호가 있는 원 금액이다. |
| `run --targets FILE [--name NAME] [--dry-run]` | 하루 회차([6](#6-하루-주문-한-회)). `FILE`은 그날의 [목표 파일](#93-목표-파일)이다. `--name`의 기본은 `daily`. `--dry-run`은 [시험 회차](#62-시험-회차)다. 상태, 맞춰 보기 문제, 판정(주문마다 통과·거부와 이유), 증권사가 받은 주문을 출력한다. |
| `status` | 계좌를 받아들였는지, 기준 평가액, 오늘의 하루 시작 평가액과 주문 금액·수, 마지막 회차와 그 상태·멈춘 이유, 긴급 정지 여부(위험 관리 설정이 없으면 `unknown`)를 출력한다. 증권사를 부르지 않는다. |

### 9.5 종료 코드

| 코드 | 뜻 |
| --- | --- |
| 0 | 성공. 회차가 `DONE`이고 거부된 주문이 없음, `ALREADY_RAN`(다시 부른 것), `adopt`·`transfer`·`status` 성공 |
| 1 | 멈춤. `DONE`·`ALREADY_RAN`이 아닌 회차 상태, 받아들이기 거부(미체결 주문, 실전 계좌, 가격 없음), 오래된 가격, 증권사 오류, 망가진 기록 |
| 2 | 설정·입력 오류. 환경 변수가 없거나 틀림, 목표 파일 오류, 잘못된 인자 |
| 3 | 거부. 회차는 `DONE`이지만 위험 관리가 거부한 주문이 하나 이상 있음 |

[exit_code_for](../../../src/roboframework/trading/results.py#exit_code_for)`(result: RunResult) -> int`가 회차 결과의 코드를 정한다.

### 9.6 회차 결과 파일

텔레그램 알림 같은 다른 구성 요소가 읽는 모양이다. `run`은 시험 회차가 아니면 끝날 때 [result_record](../../../src/roboframework/trading/results.py#result_record)`(result, *, at, exit_code) -> dict`로 만든 JSON을 [write_result](../../../src/roboframework/trading/results.py#write_result)`(paths, record)`로 `results/<회차 ID>.json`과 `last_result.json`에 쓴다(권한 600 임시 파일을 이름 바꿔). 회차 ID가 없는 결과(`LOCKED`, `JOURNAL_ERROR`, `INTERRUPTED`, `NOT_ADOPTED`)는 `last_result.json`에만 쓴다. 시험 회차는 파일을 쓰지 않는다.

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

## 10. 잠정 결정과 남은 것

잠정 결정(사용자 검토에 올린다):

- 맞춰 보기에서 문제가 나오면 취소·정리하지 않고 멈춘다. 다시 시작은 사람이 확인한 뒤 계좌 받아들이기로 한다.
- 처음 쓸 때도 계좌 받아들이기를 사람이 한 번 한다. 받아들인 때의 평가액이 기준 평가액이다.
- 입출금은 사람이 기록한다. 적지 않으면 [5.2](#52-입출금)의 결과가 된다.
- 주문은 시장가로 낸다. 주문 하나가 실패하면 그 회차의 남은 주문을 내지 않는다.
- 회차 ID는 서울 날짜와 회차 이름이다. 같은 날 같은 이름은 한 번만 돈다.

- 목표 파일은 연구 쪽의 `roboframework.daily-targets` 판 1이고 그날(`day`)의 것만 읽는다. 종목 비중과 현금의 합이 1에서 0.0001보다 더 벗어나면 거부하고, 그 안의 차이만 원화 현금으로 맞춘다(E873, E879).
- 목표 파일의 종목은 저장 일봉에 있어야 하고, 최근가는 원주가 종가다. 가장 늦은 봉이 7일보다 오래되면 주문하지 않는다.
- 시험 회차는 기록과 결과 파일에 아무것도 쓰지 않는다.

남은 것: 회차를 정해진 때에 부르는 서비스(컨테이너)와 알림은 infra와 텔레그램 작업이 이 명령과 결과 파일로 붙인다. 기록 파일을 해마다 나누는 일은 기록이 커지면 정한다.

## 11. 테스트

`tests/unit/roboframework/trading/`에 둔다. 외부 API를 부르지 않는다. 증권사는 테스트 안의 가짜 `BrokerClient` 구현이고, 기록과 위험 관리 설정은 pytest의 임시 폴더에 둔다. 가짜 증권사 `FakeBroker`는 [trading/conftest](../../../tests/unit/roboframework/trading/conftest.py)에 있다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [trading/test_journal](../../../tests/unit/roboframework/trading/test_journal.py) | [3. 주문 기록](#3-주문-기록): 줄 쓰기·읽기와 바꾸기, 잠금, 망가진 줄·끊긴 마지막 줄, 아는 계좌·기준 평가액·하루 시작 평가액·오늘 주문 금액의 계산, 경로 검사 |
| [trading/test_reconcile](../../../tests/unit/roboframework/trading/test_reconcile.py) | [4.2 규칙](#42-규칙): 맞음, 증권사에만 있는 미체결, 기록의 미체결, 증권사에만·기록에만 있는 보유, 범위 안의 부분 체결, 범위 밖 수량, 정수 아닌·음수 보유 |
| [trading/test_cli](../../../tests/unit/roboframework/trading/test_cli.py) | [8](#8-계좌-폴더)·[9](#9-명령): 계좌 폴더의 경로, 최근가와 종목 읽기(ETF, 오래된 가격), 목표 파일(backtest가 만든 모양 그대로의 파일과 `TargetsBook`이 쓴 파일, ETF, 허용 오차 안의 차이를 현금으로 맞춤, 형식·판·날이 틀림, 실수·없는 종목·종류가 다름·합이 허용 오차보다 더 벗어남), `adopt`·`transfer`·`run`(성공, 거부, 멈춤, 시험 회차)·`status`의 출력과 종료 코드, 결과 파일의 모양, 환경 변수 없음 |
| [trading/test_runner](../../../tests/unit/roboframework/trading/test_runner.py) | [4.3](#43-계좌-받아들이기)·[5](#5-평가액)·[6](#6-하루-주문-한-회): 정상 흐름(매도 먼저, 기록 내용), 위험 관리 거부, 긴급 정지(시작 전·주문 중), 같은 회차 두 번, 끝나지 않은 회차, 받아들이지 않음, 맞춰 보기 문제로 멈춤, 첫 조회·주문의 증권사 오류, 실전 계좌, 잠금, 입출금과 기준 평가액, 하루 시작 평가액의 재사용, `KisCostModel` 사용, 시험 회차(기록을 쓰지 않음), LLM 패키지를 가져오지 않음 |
