-- 투자 이력 표와 "본인 행만 읽고 쓰기" 행 수준 보안(RLS).
-- 설계: knowledge/semantic/design/Connectors.md 10절.
-- Supabase 대시보드의 SQL Editor에 통째로 붙여 넣어 실행한다. 다시 실행해도 깨지지 않는다.
-- 쌓기만 하는 기록이다. update·delete 정책을 두지 않으므로 로그인한 사용자도 고치거나 지우지 못한다.

begin;

-- 1. 계좌: 사용자당 여럿. 계좌번호 원문은 넣지 않고 별칭과 끝 네 자리까지만 둔다.
create table if not exists public.trading_accounts (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
    broker text not null default 'kis' check (broker ~ '^[a-z0-9_]{1,20}$'),
    mode text not null check (mode in ('paper', 'live')),
    -- 숫자가 여섯 자리 넘게 이어지면 막는다. 계좌번호 원문을 별칭에 넣지 않게 하기 위해서다.
    alias text not null check (char_length(alias) between 1 and 40 and alias !~ '[0-9]{6,}'),
    account_suffix text check (account_suffix ~ '^[0-9]{2,4}$'),
    created_at timestamptz not null default now(),
    unique (user_id, alias),
    unique (id, user_id)
);

-- 2. 회차: 엔진의 하루 주문 한 회(run_finished, last_result.json).
create table if not exists public.trading_runs (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
    account_id uuid not null,
    run_id text not null check (char_length(run_id) between 1 and 80),
    day date not null,
    status text not null check (status in (
        'done', 'already_ran', 'locked', 'journal_error', 'not_adopted', 'interrupted',
        'broker_error', 'live_account', 'reconcile_stopped', 'account_error',
        'allocation_error', 'halted', 'place_failed', 'crashed'
    )),
    dry_run boolean not null default false,
    approval text not null default 'not_required'
        check (approval in ('not_required', 'approved', 'rejected', 'expired')),
    placed_count integer not null default 0 check (placed_count >= 0),
    message text not null default '' check (char_length(message) <= 2000),
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz not null default now(),
    unique (account_id, run_id),
    unique (id, account_id, user_id),
    foreign key (account_id, user_id)
        references public.trading_accounts (id, user_id) on delete cascade
);

-- 3. 주문: 엔진 주문 기록의 submitting·placed 줄. client_order_id로 한 번만 쌓는다.
create table if not exists public.trading_orders (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
    account_id uuid not null,
    run_id uuid,
    client_order_id text not null check (char_length(client_order_id) between 1 and 80),
    broker_order_id text check (char_length(broker_order_id) between 1 and 80),
    market text not null check (market in ('KR', 'US')),
    symbol text not null check (char_length(symbol) between 1 and 40),
    asset_class text not null check (asset_class in ('stock', 'etf', 'option', 'future')),
    side text not null check (side in ('buy', 'sell')),
    quantity numeric not null check (quantity > 0),
    order_type text not null check (order_type in ('market', 'limit')),
    limit_price numeric check (limit_price > 0),
    order_value numeric check (order_value >= 0),
    submitted_status text check (submitted_status in (
        'pending', 'partially_filled', 'filled', 'cancelled', 'rejected'
    )),
    submitted_at timestamptz not null,
    created_at timestamptz not null default now(),
    check ((order_type = 'limit') = (limit_price is not null)),
    unique (account_id, client_order_id),
    unique (id, account_id, user_id),
    foreign key (account_id, user_id)
        references public.trading_accounts (id, user_id) on delete cascade,
    -- 회차는 같은 사용자의 같은 계좌 것이어야 한다. run_id가 비면 검사하지 않는다.
    foreign key (run_id, account_id, user_id)
        references public.trading_runs (id, account_id, user_id) on delete cascade
);

-- 4. 체결: 주문 하나에 여럿. 증권사의 체결 번호(fill_key)로 한 번만 쌓는다.
create table if not exists public.trading_fills (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
    account_id uuid not null,
    order_id uuid not null,
    fill_key text not null check (char_length(fill_key) between 1 and 80),
    quantity numeric not null check (quantity > 0),
    price numeric not null check (price > 0),
    fee numeric not null default 0 check (fee >= 0),
    tax numeric not null default 0 check (tax >= 0),
    filled_at timestamptz not null,
    created_at timestamptz not null default now(),
    unique (account_id, fill_key),
    foreign key (account_id, user_id)
        references public.trading_accounts (id, user_id) on delete cascade,
    -- 주문은 같은 사용자의 같은 계좌 것이어야 한다.
    foreign key (order_id, account_id, user_id)
        references public.trading_orders (id, account_id, user_id) on delete cascade
);

-- 5. 하루 계좌 평가: 계좌·날짜마다 하나(회차 뒤 계좌 조회).
create table if not exists public.account_valuations (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
    account_id uuid not null,
    day date not null,
    cash numeric not null,
    holdings_value numeric not null check (holdings_value >= 0),
    equity numeric generated always as (cash + holdings_value) stored,
    taken_at timestamptz not null,
    created_at timestamptz not null default now(),
    unique (account_id, day),
    foreign key (account_id, user_id)
        references public.trading_accounts (id, user_id) on delete cascade
);

-- 6. 색인: 정책이 user_id로 거르므로 표마다 단다.
create index if not exists trading_accounts_user_id_idx on public.trading_accounts (user_id);
create index if not exists trading_runs_user_id_idx on public.trading_runs (user_id);
create index if not exists trading_orders_user_id_idx on public.trading_orders (user_id);
create index if not exists trading_fills_user_id_idx on public.trading_fills (user_id);
create index if not exists account_valuations_user_id_idx on public.account_valuations (user_id);
create index if not exists trading_orders_run_id_idx on public.trading_orders (run_id);
create index if not exists trading_fills_order_id_idx on public.trading_fills (order_id);

-- 7. 권한과 정책: anon은 아무것도, authenticated는 select·insert만. 행은 자기 것만.
do $$
declare
    name text;
begin
    foreach name in array array[
        'trading_accounts', 'trading_runs', 'trading_orders', 'trading_fills', 'account_valuations'
    ]
    loop
        execute format('alter table public.%I enable row level security', name);
        execute format('revoke all on table public.%I from anon, authenticated, public', name);
        execute format('grant select, insert on table public.%I to authenticated', name);
        execute format('drop policy if exists %I on public.%I', name || '_select_own', name);
        execute format(
            'create policy %I on public.%I for select to authenticated '
            'using ((select auth.uid()) = user_id)',
            name || '_select_own', name
        );
        execute format('drop policy if exists %I on public.%I', name || '_insert_own', name);
        execute format(
            'create policy %I on public.%I for insert to authenticated '
            'with check ((select auth.uid()) = user_id)',
            name || '_insert_own', name
        );
    end loop;
end
$$;

commit;
