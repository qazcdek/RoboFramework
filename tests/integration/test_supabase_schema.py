"""투자 이력 표의 행 수준 보안을 로컬 PostgreSQL 컨테이너에서 검증한다.

Supabase의 auth 스키마(auth.users, auth.uid(), anon·authenticated 역할)를 흉내 내고
마이그레이션을 두 번 적용한 뒤, 본인 행만 읽고 쓰는지 본다. 실제 Supabase는 부르지 않는다.
ROBOFRAMEWORK_DOCKER_TESTS=1일 때만 돈다.

@doc: knowledge/semantic/design/Connectors.md#106-검증
"""

import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
IMAGE = "postgres:17-alpine"
USER_A = "11111111-1111-4111-8111-111111111111"
USER_B = "22222222-2222-4222-8222-222222222222"
TABLES = (
    "trading_accounts",
    "trading_runs",
    "trading_orders",
    "trading_fills",
    "account_valuations",
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ROBOFRAMEWORK_DOCKER_TESTS") != "1" or shutil.which("docker") is None,
    reason="set ROBOFRAMEWORK_DOCKER_TESTS=1 and install docker to run",
)

# Supabase의 auth 스키마를 흉내 낸다. 기본 권한은 Supabase처럼 anon·authenticated에 모두 열어 두어,
# 마이그레이션이 권한을 스스로 거두는지 본다.
_AUTH_STUB = """
create schema if not exists auth;
create table if not exists auth.users (id uuid primary key);
do $$ begin
    if not exists (select from pg_roles where rolname = 'anon') then create role anon nologin; end if;
    if not exists (select from pg_roles where rolname = 'authenticated') then
        create role authenticated nologin;
    end if;
end $$;
create or replace function auth.uid() returns uuid language sql stable as $$
    select nullif(current_setting('request.jwt.claims', true)::json ->> 'sub', '')::uuid
$$;
grant usage on schema auth to anon, authenticated;
grant execute on function auth.uid() to anon, authenticated;
grant usage on schema public to anon, authenticated;
alter default privileges in schema public grant all on tables to anon, authenticated;
"""


class Database:
    """docker exec psql로 SQL을 보내는 손잡이. 역할과 JWT의 sub를 골라 부른다.

    @doc: knowledge/semantic/design/Connectors.md#106-검증
    """

    def __init__(self, container: str) -> None:
        self.container = container

    def run(self, sql: str, *, role: str | None = None, sub: str | None = None) -> str:
        """SQL을 한 트랜잭션으로 돌리고 출력을 돌려준다. 실패하면 PostgresError."""
        prefix = ""
        if role is not None:
            prefix += f"set local role {role};\n"
        if sub is not None:
            claims = json.dumps({"sub": sub, "role": role or "authenticated"})
            prefix += f"select set_config('request.jwt.claims', '{claims}', true) \\g /dev/null\n"
        script = f"begin;\n{prefix}{sql}\ncommit;\n"
        done = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                self.container,
                "psql",
                "-U",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-X",
                "-q",
                "-A",
                "-t",
            ],
            input=script,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise PostgresError(done.stderr.strip())
        return done.stdout.strip()

    def as_user(self, sub: str, sql: str) -> str:
        """로그인한 사용자(authenticated, sub)로 돌린다."""
        return self.run(sql, role="authenticated", sub=sub)


class PostgresError(Exception):
    """psql이 실패했다. 글은 PostgreSQL의 오류다.

    @doc: knowledge/semantic/design/Connectors.md#106-검증
    """


@pytest.fixture(scope="module")
def database() -> Iterator[Database]:
    """auth 흉내와 마이그레이션 두 번을 마친 PostgreSQL 컨테이너.

    @doc: knowledge/semantic/design/Connectors.md#106-검증
    """
    name = f"roboframework-supabase-schema-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test", IMAGE],
        check=True,
        capture_output=True,
        timeout=120,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "postgres", "-h", "127.0.0.1"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("postgres did not start")
            time.sleep(0.5)
        db = Database(name)
        # 초기화 중 한 번 다시 켜지므로 실제 질의가 될 때까지 기다린다.
        while True:
            try:
                db.run("select 1;")
                break
            except PostgresError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        db.run(_AUTH_STUB)
        db.run(f"insert into auth.users (id) values ('{USER_A}'), ('{USER_B}');")
        assert MIGRATIONS, "no migration files"
        for _ in range(2):
            for migration in MIGRATIONS:
                # 파일 안에 begin/commit이 있으므로 바깥 트랜잭션 없이 그대로 보낸다.
                done = subprocess.run(
                    ["docker", "exec", "-i", name, "psql", "-U", "postgres", "-v",
                     "ON_ERROR_STOP=1", "-X", "-q"],
                    input=migration.read_text(encoding="utf-8"),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                assert done.returncode == 0, done.stderr
        yield db
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def rows(database: Database) -> dict[str, str]:
    """사용자 A가 표마다 한 행씩 쓴 id.

    @doc: knowledge/semantic/design/Connectors.md#106-검증
    """
    account = database.as_user(
        USER_A,
        "insert into public.trading_accounts (mode, alias, account_suffix) "
        "values ('paper', '모의 1', '0101') returning id;",
    )
    run = database.as_user(
        USER_A,
        "insert into public.trading_runs (account_id, run_id, day, status, approval, placed_count) "
        f"values ('{account}', '2026-12-24-daily', '2026-12-24', 'done', 'approved', 1) "
        "returning id;",
    )
    order = database.as_user(
        USER_A,
        "insert into public.trading_orders (account_id, run_id, client_order_id, broker_order_id, "
        "market, symbol, asset_class, side, quantity, order_type, order_value, submitted_status, "
        f"submitted_at) values ('{account}', '{run}', '20261224-daily-001', '0000117057', 'KR', "
        "'005930', 'stock', 'buy', 10, 'market', 700000, 'pending', '2026-12-24T00:01:00Z') "
        "returning id;",
    )
    fill = database.as_user(
        USER_A,
        "insert into public.trading_fills (account_id, order_id, fill_key, quantity, price, fee, "
        f"filled_at) values ('{account}', '{order}', '0000117057-1', 10, 70000, 105, "
        "'2026-12-24T00:01:05Z') returning id;",
    )
    valuation = database.as_user(
        USER_A,
        "insert into public.account_valuations (account_id, day, cash, holdings_value, taken_at) "
        f"values ('{account}', '2026-12-24', 9299895, 700000, '2026-12-24T00:05:00Z') "
        "returning id;",
    )
    return {
        "trading_accounts": account,
        "trading_runs": run,
        "trading_orders": order,
        "trading_fills": fill,
        "account_valuations": valuation,
    }


def test_owner_reads_own_rows_with_defaults(database: Database, rows: dict[str, str]) -> None:
    """A는 자기 행을 읽고, user_id는 auth.uid() 기본값으로 채워지며 평가액은 현금+보유다.

    @doc: knowledge/semantic/design/Connectors.md#102-표와-열
    """
    for table, row_id in rows.items():
        owner = database.as_user(USER_A, f"select user_id from public.{table} where id = '{row_id}';")
        assert owner == USER_A, table
    equity = database.as_user(USER_A, "select equity from public.account_valuations;")
    assert equity == "9999895"


def test_other_user_and_anon_cannot_read(database: Database, rows: dict[str, str]) -> None:
    """B에게는 A의 행이 보이지 않고, anon은 표를 읽을 권한조차 없다.

    @doc: knowledge/semantic/design/Connectors.md#103-행-수준-보안
    """
    for table in TABLES:
        assert database.as_user(USER_B, f"select count(*) from public.{table};") == "0", table
        with pytest.raises(PostgresError, match="permission denied"):
            database.run(f"select count(*) from public.{table};", role="anon")
        with pytest.raises(PostgresError, match="permission denied"):
            database.run(
                f"insert into public.{table} default values;", role="anon", sub=USER_A
            )


def test_signed_out_authenticated_sees_and_writes_nothing(
    database: Database, rows: dict[str, str]
) -> None:
    """sub가 없는 authenticated는 아무 행도 보지 못하고 쓰지 못한다.

    @doc: knowledge/semantic/design/Connectors.md#103-행-수준-보안
    """
    assert database.run("select count(*) from public.trading_accounts;", role="authenticated") == "0"
    with pytest.raises(PostgresError):
        database.run(
            "insert into public.trading_accounts (mode, alias) values ('paper', 'x');",
            role="authenticated",
        )


def test_other_user_cannot_write_as_owner(database: Database, rows: dict[str, str]) -> None:
    """B는 A의 user_id로 쓰지 못하고, 자기 user_id로 A의 계좌·회차·주문에 행을 붙이지도 못한다.

    @doc: knowledge/semantic/design/Connectors.md#103-행-수준-보안
    """
    with pytest.raises(PostgresError, match="row-level security"):
        database.as_user(
            USER_B,
            "insert into public.trading_accounts (user_id, mode, alias) "
            f"values ('{USER_A}', 'paper', '가짜');",
        )
    account = rows["trading_accounts"]
    attempts = [
        "insert into public.trading_runs (account_id, run_id, day, status) "
        f"values ('{account}', 'x', '2026-12-24', 'done');",
        "insert into public.account_valuations (account_id, day, cash, holdings_value, taken_at) "
        f"values ('{account}', '2026-12-25', 1, 0, now());",
        "insert into public.trading_fills (account_id, order_id, fill_key, quantity, price, "
        f"filled_at) select id, '{rows['trading_orders']}', 'k', 1, 1, now() "
        "from public.trading_accounts;",
    ]
    own = database.as_user(
        USER_B,
        "insert into public.trading_accounts (mode, alias) values ('paper', 'B 계좌') returning id;",
    )
    assert own
    for sql in attempts:
        with pytest.raises(PostgresError, match="foreign key"):
            database.as_user(USER_B, sql)


def test_records_cannot_be_updated_or_deleted(database: Database, rows: dict[str, str]) -> None:
    """쌓기만 하는 기록이라 주인도 고치거나 지우지 못한다.

    @doc: knowledge/semantic/design/Connectors.md#104-바꿀-수-없는-기록
    """
    for table, row_id in rows.items():
        with pytest.raises(PostgresError, match="permission denied"):
            database.as_user(USER_A, f"update public.{table} set created_at = now() where id = '{row_id}';")
        with pytest.raises(PostgresError, match="permission denied"):
            database.as_user(USER_A, f"delete from public.{table} where id = '{row_id}';")
        with pytest.raises(PostgresError, match="permission denied"):
            database.as_user(USER_A, f"truncate public.{table} cascade;")


def test_same_engine_ids_are_kept_once(database: Database, rows: dict[str, str]) -> None:
    """같은 client_order_id, 체결 번호, 회차 ID, 날짜는 두 번 쌓이지 않고 on conflict do nothing으로 넘길 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#102-표와-열
    """
    account = rows["trading_accounts"]
    with pytest.raises(PostgresError, match="duplicate key"):
        database.as_user(
            USER_A,
            "insert into public.trading_orders (account_id, client_order_id, market, symbol, "
            "asset_class, side, quantity, order_type, submitted_at) values "
            f"('{account}', '20261224-daily-001', 'KR', '005930', 'stock', 'buy', 1, 'market', now());",
        )
    skipped = database.as_user(
        USER_A,
        "insert into public.trading_fills (account_id, order_id, fill_key, quantity, price, "
        f"filled_at) values ('{account}', '{rows['trading_orders']}', '0000117057-1', 10, 70000, "
        "now()) on conflict do nothing returning id;",
    )
    assert skipped == ""
    for sql in (
        "insert into public.trading_runs (account_id, run_id, day, status) "
        f"values ('{account}', '2026-12-24-daily', '2026-12-24', 'done');",
        "insert into public.account_valuations (account_id, day, cash, holdings_value, taken_at) "
        f"values ('{account}', '2026-12-24', 1, 0, now());",
    ):
        with pytest.raises(PostgresError, match="duplicate key"):
            database.as_user(USER_A, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "insert into public.trading_accounts (mode, alias, account_suffix) values ('paper', 'a', '12345678');",
        "insert into public.trading_accounts (mode, alias) values ('real', 'b');",
        "insert into public.trading_accounts (mode, alias) values ('paper', '');",
        "insert into public.trading_accounts (mode, alias) values ('paper', '모의 50123456');",
        "insert into public.trading_accounts (mode, alias) values ('paper', 'a123456');",
    ],
)
def test_account_number_and_values_are_checked(
    database: Database, rows: dict[str, str], sql: str
) -> None:
    """계좌번호는 끝 네 자리까지만, 모드와 별칭은 정한 값만 받고 별칭에 여섯 자리 넘는 숫자는 막는다.

    @doc: knowledge/semantic/design/Connectors.md#102-표와-열
    """
    with pytest.raises(PostgresError, match="check constraint"):
        database.as_user(USER_A, sql)


def test_policies_indexes_and_grants(database: Database) -> None:
    """정책은 (select auth.uid()) = user_id 꼴의 select·insert 둘뿐이고, user_id 색인과 권한이 맞다.

    @doc: knowledge/semantic/design/Connectors.md#103-행-수준-보안
    """
    policies = database.run(
        "select tablename || ':' || cmd || ':' || coalesce(qual, with_check) "
        "from pg_policies where schemaname = 'public' order by 1;"
    ).splitlines()
    assert len(policies) == 2 * len(TABLES)
    for line in policies:
        table, command, expression = line.split(":", 2)
        assert command in ("SELECT", "INSERT")
        assert expression == "(( SELECT auth.uid() AS uid) = user_id)", line
    for table in TABLES:
        assert database.run(
            f"select relrowsecurity from pg_class where oid = 'public.{table}'::regclass;"
        ) == "t"
        index = database.run(
            f"select count(*) from pg_indexes where schemaname = 'public' and tablename = '{table}' "
            "and indexdef like '%(user_id)';"
        )
        assert index == "1", table
        grants = database.run(
            "select string_agg(grantee || ':' || privilege_type, ',' order by grantee, privilege_type) "
            f"from information_schema.role_table_grants where table_name = '{table}' "
            "and grantee in ('anon', 'authenticated', 'PUBLIC');"
        )
        assert grants == "authenticated:INSERT,authenticated:SELECT", table


def test_deleting_the_user_removes_their_rows(database: Database, rows: dict[str, str]) -> None:
    """회원을 지우면 그 회원의 행이 모두 지워진다(on delete cascade).

    @doc: knowledge/semantic/design/Connectors.md#102-표와-열
    """
    temporary = "33333333-3333-4333-8333-333333333333"
    database.run(f"insert into auth.users (id) values ('{temporary}');")
    database.as_user(
        temporary, "insert into public.trading_accounts (mode, alias) values ('live', '실전');"
    )
    database.run(f"delete from auth.users where id = '{temporary}';")
    left = database.run(f"select count(*) from public.trading_accounts where user_id = '{temporary}';")
    assert left == "0"


def test_rows_must_stay_in_one_account(database: Database, rows: dict[str, str]) -> None:
    """주문은 같은 계좌의 회차에만, 체결은 같은 계좌의 주문에만 붙는다. 다섯 자리 숫자 별칭은 된다.

    @doc: knowledge/semantic/design/Connectors.md#102-표와-열
    """
    other = database.as_user(
        USER_A,
        "insert into public.trading_accounts (mode, alias) values ('paper', '모의 12345') "
        "returning id;",
    )
    with pytest.raises(PostgresError, match="foreign key"):
        database.as_user(
            USER_A,
            "insert into public.trading_orders (account_id, run_id, client_order_id, market, "
            "symbol, asset_class, side, quantity, order_type, submitted_at) values "
            f"('{other}', '{rows['trading_runs']}', 'cross-run-001', 'KR', '005930', 'stock', "
            "'buy', 1, 'market', now());",
        )
    with pytest.raises(PostgresError, match="foreign key"):
        database.as_user(
            USER_A,
            "insert into public.trading_fills (account_id, order_id, fill_key, quantity, price, "
            f"filled_at) values ('{other}', '{rows['trading_orders']}', 'cross-fill-1', 1, 1, "
            "now());",
        )
    unlinked = database.as_user(
        USER_A,
        "insert into public.trading_orders (account_id, client_order_id, market, symbol, "
        f"asset_class, side, quantity, order_type, submitted_at) values ('{other}', "
        "'no-run-001', 'KR', '005930', 'stock', 'buy', 1, 'market', now()) returning id;",
    )
    assert unlinked
