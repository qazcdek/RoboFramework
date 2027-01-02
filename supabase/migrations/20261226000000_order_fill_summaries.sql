-- 체결 표를 증권사가 주문마다 합쳐 주는 체결에 맞춘다(E986, E1026).
-- 한국투자증권은 체결 한 건마다가 아니라 주문마다 누적 수량과 평균가를 준다(Connectors.md 5.5.8).
-- 그래서 행 하나는 "그 주문의 누적 체결이 이 수량이 된 때"다. 같은 날 같은 주문의 같은 누적 수량은 한 번만
-- 들어간다. 증권사 주문 번호는 날마다 새로 매겨질 수 있어 날짜를 함께 묶는다(Connectors.md 5.5).
-- 이 파일을 적용하기 전에 trading_fills에는 자료가 없다(옛 열을 지운다). 자료가 있으면 not null 열을
-- 더하다 실패하고, 한 트랜잭션이라 아무것도 바뀌지 않는다.
-- 행 수준 보안, 권한, 정책은 20261225000000_trading_history.sql 그대로다(표를 새로 만들지 않는다).
-- 다시 실행해도 깨지지 않는다.

begin;

-- 1. 옛 열: 체결 한 건마다 쓰려던 것. 자료가 없으므로 지운다.
alter table public.trading_fills drop column if exists fill_key;
alter table public.trading_fills drop column if exists quantity;
alter table public.trading_fills drop column if exists price;
alter table public.trading_fills drop column if exists filled_at;

-- 2. 새 열: 엔진 주문 기록의 fill 줄(EngineTrading.md 9.9) 그대로.
alter table public.trading_fills
    add column if not exists day date not null,
    add column if not exists broker_order_id text not null
        check (char_length(broker_order_id) between 1 and 40),
    add column if not exists original_order_id text
        check (original_order_id is null or char_length(original_order_id) between 1 and 40),
    add column if not exists filled_quantity numeric not null check (filled_quantity > 0),
    add column if not exists added_quantity numeric not null check (added_quantity > 0),
    add column if not exists average_price numeric not null check (average_price > 0),
    add column if not exists filled_amount numeric check (filled_amount is null or filled_amount > 0),
    add column if not exists estimated_cost numeric not null check (estimated_cost >= 0),
    add column if not exists ordered_at timestamptz not null,
    add column if not exists notified_at timestamptz;

-- 3. 수수료와 세금: 증권사가 주지 않으면 비운다(0으로 적지 않는다). 0 이상 검사는 그대로다.
alter table public.trading_fills alter column fee drop default;
alter table public.trading_fills alter column fee drop not null;
alter table public.trading_fills alter column tax drop default;
alter table public.trading_fills alter column tax drop not null;

-- 4. 겹침 막기와 이어진 수량: 같은 계좌·날짜·증권사 주문의 같은 누적 수량은 하나, 더한 수량은 누적 이하.
--    겹침 막기는 늘 지우고 다시 만든다. 그래서 날짜 없이 만든 옛 제약이 있어도 다시 돌리면 새 제약이 된다.
alter table public.trading_fills drop constraint if exists trading_fills_order_cumulative_key;
alter table public.trading_fills
    add constraint trading_fills_order_cumulative_key
    unique (account_id, day, broker_order_id, filled_quantity);

do $$
begin
    if not exists (
        select from pg_constraint
        where conname = 'trading_fills_added_within_total'
            and conrelid = 'public.trading_fills'::regclass
    ) then
        alter table public.trading_fills
            add constraint trading_fills_added_within_total
            check (added_quantity <= filled_quantity);
    end if;
end
$$;

commit;
