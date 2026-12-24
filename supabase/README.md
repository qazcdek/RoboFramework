# Supabase SQL

Supabase 프로젝트에 붙여 넣어 실행하는 SQL이다. 설계는 [외부 연결 설계 10절](../knowledge/semantic/design/Connectors.md#10-supabase-표와-행-수준-보안)에 있다.

| 파일 | 하는 일 |
| --- | --- |
| [migrations/20261225000000_trading_history.sql](migrations/20261225000000_trading_history.sql) | 투자 이력 표 다섯 개(`trading_accounts`, `trading_runs`, `trading_orders`, `trading_fills`, `account_valuations`)와 "본인 행만 읽고 쓰기" 행 수준 보안 |

## 실행 순서

1. [Supabase 대시보드](https://supabase.com/dashboard)에서 프로젝트를 연다.
2. 왼쪽의 **SQL Editor** → **New query**를 누른다.
3. `migrations/20261225000000_trading_history.sql`의 내용을 통째로 붙여 넣고 **Run**을 누른다. "Success. No rows returned"가 나오면 된다.
   - 한 트랜잭션이라 중간에 실패하면 아무것도 바뀌지 않는다. 오류 글을 그대로 리드에게 알려 준다.
   - 다시 실행해도 된다. 이미 있는 표는 그대로 두고 권한과 정책만 다시 만든다.
   - 대시보드가 "destructive operation" 경고를 띄우면 `drop policy if exists`(정책을 지우고 다시 만듦) 때문이다. 표와 행은 지우지 않으므로 실행해도 된다.
4. 왼쪽의 **Table Editor**에서 다섯 표가 보이고 표마다 **RLS enabled**가 붙었는지 본다.
5. (선택) **Authentication → Policies**에서 표마다 정책이 `..._select_own`, `..._insert_own` 둘뿐인지 본다.

## 알아 둘 것

- 행은 고치거나 지울 수 없다(쌓기만 하는 기록). 바로잡기가 필요하면 대시보드에서 직접 하고, 그 일을 리드에게 알린다.
- 계좌번호 원문은 넣지 않는다. 계좌는 별칭과, 넣고 싶으면 끝 네 자리까지만 둔다.
- 서비스 역할 키(비밀 키)는 이 표를 쓰는 데 필요 없다. 엔진과 화면은 공개 키와 각자의 로그인으로만 쓴다.
- 표를 바꿀 때는 이 파일을 고치지 않고 번호가 더 큰 새 파일을 더한다.
