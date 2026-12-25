# Supabase SQL

Supabase 프로젝트에 붙여 넣어 실행하는 SQL이다. 설계는 [외부 연결 설계 10절](../knowledge/semantic/design/Connectors.md#10-supabase-표와-행-수준-보안)에 있다.

| 파일 | 하는 일 |
| --- | --- |
| [migrations/20261225000000_trading_history.sql](migrations/20261225000000_trading_history.sql) | 투자 이력 표 다섯 개(`trading_accounts`, `trading_runs`, `trading_orders`, `trading_fills`, `account_valuations`)와 "본인 행만 읽고 쓰기" 행 수준 보안 |
| [migrations/20261226000000_order_fill_summaries.sql](migrations/20261226000000_order_fill_summaries.sql) | `trading_fills`를 증권사가 주문마다 합쳐 주는 체결(누적 수량, 평균가, 체결 금액, 어림한 비용, 증권사 주문 번호, 원주문 번호)에 맞추고, 수수료와 세금을 비울 수 있게 한다 |
| [migrations/20261227000000_trading_runs_auto_off.sql](migrations/20261227000000_trading_runs_auto_off.sql) | 회차 표(`trading_runs`)가 "자동 투자를 꺼서 그날 매매를 쉰 회차"(`auto_off`)를 받게 한다 |

## 실행 순서

1. [Supabase 대시보드](https://supabase.com/dashboard)에서 프로젝트를 연다.
2. 왼쪽의 **SQL Editor** → **New query**를 누른다.
3. `migrations/20261225000000_trading_history.sql`의 내용을 통째로 붙여 넣고 **Run**을 누른다. "Success. No rows returned"가 나오면 된다.
   - 한 트랜잭션이라 중간에 실패하면 아무것도 바뀌지 않는다. 오류 글을 그대로 리드에게 알려 준다.
   - 다시 실행해도 된다. 이미 있는 표는 그대로 두고 권한과 정책만 다시 만든다.
   - 대시보드가 "destructive operation" 경고를 띄우면 `drop policy if exists`(정책을 지우고 다시 만듦) 때문이다. 표와 행은 지우지 않으므로 실행해도 된다.
4. **New query**를 하나 더 열어 `migrations/20261226000000_order_fill_summaries.sql`을 통째로 붙여 넣고 **Run**을 누른다. 위 파일을 이미 실행했으면 이 파일만 실행한다. 파일은 늘 이름 순서(번호 순서)로 실행한다.
   - 이 파일도 한 트랜잭션이고 다시 실행해도 된다.
   - `trading_fills`의 옛 열(`fill_key`, `quantity`, `price`, `filled_at`)을 지우므로 "destructive operation" 경고가 뜬다. 그 표에는 아직 자료가 없으므로 실행해도 된다. 자료가 있으면 실패하고 아무것도 바뀌지 않는다(그때는 리드에게 알린다).
5. **New query**를 하나 더 열어 `migrations/20261227000000_trading_runs_auto_off.sql`을 통째로 붙여 넣고 **Run**을 누른다. 앞의 두 파일을 이미 실행했으면 이 파일만 실행한다. "Success. No rows returned"가 나오면 된다.
   - 회차의 상태 목록에 `auto_off` 하나를 더할 뿐이다. 한 번만 실행하면 된다. 이미 올라간 행, 권한, 행 수준 보안, 다른 검사는 바꾸지 않는다. 실수로 두 번 실행해도 된다.
   - 상태 검사(`trading_runs_status_check`) 하나를 지우고 같은 이름으로 다시 만들기 때문에 "destructive operation" 경고가 뜰 수 있다. 표와 행은 지우지 않으므로 실행해도 된다.
   - **실행하지 않으면**: 앱이나 텔레그램으로 자동 투자를 끈 날의 회차만 Supabase에 올라가지 못한다. 매매와 다른 날의 기록은 그대로이고, 엔진은 올리지 못한 회차를 버리지 않고 나중에 다시 올린다. 이 파일을 실행한 뒤 그 회차가 늦게 올라간다.
6. 왼쪽의 **Table Editor**에서 다섯 표가 보이고 표마다 **RLS enabled**가 붙었는지 본다.
7. (선택) **Authentication → Policies**에서 표마다 정책이 `..._select_own`, `..._insert_own` 둘뿐인지 본다.

## 알아 둘 것

- 행은 고치거나 지울 수 없다(쌓기만 하는 기록). 바로잡기가 필요하면 대시보드에서 직접 하고, 그 일을 리드에게 알린다.
- 계좌번호 원문은 넣지 않는다. 계좌는 별칭과, 넣고 싶으면 끝 네 자리까지만 둔다.
- 서비스 역할 키(비밀 키)는 이 표를 쓰는 데 필요 없다. 엔진과 화면은 공개 키와 각자의 로그인으로만 쓴다.
- 표를 바꿀 때는 이미 실행한 파일을 고치지 않고 번호가 더 큰 새 파일을 더한다.
