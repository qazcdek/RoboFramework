-- 회차 표의 상태에 auto_off(자동 투자를 꺼서 그날 새 매매를 하지 않은 회차)를 더한다(M4-T6).
-- 엔진의 RunStatus.AUTO_OFF(EngineTrading.md 6.3)다. 이 파일을 실행하기 전에는 그 회차가 올라가지 않고
-- 엔진이 다음에 다시 올린다(그날 회차만 늦게 올라감). 다른 상태와 표의 행은 바꾸지 않는다.
-- 이름이 trading_runs_status_check인 상태 검사 하나만 지우고 같은 이름으로 다시 만든다.
-- 다른 검사(status와 다른 열을 함께 보는 검사 등), 행 수준 보안, 권한, 정책은 건드리지 않는다.
-- 한 트랜잭션이고 다시 실행해도 깨지지 않는다.

begin;

-- 1. 지금의 상태 검사를 지운다. 20261225000000_trading_history.sql이 status 열에 붙인 검사라
--    Postgres가 지은 이름이 trading_runs_status_check다. 없으면(이미 지웠으면) 그냥 지나간다.
alter table public.trading_runs drop constraint if exists trading_runs_status_check;

-- 2. auto_off를 더한 상태 검사. 있는 행은 모두 옛 목록 안이라 이 검사를 지난다.
alter table public.trading_runs
    add constraint trading_runs_status_check check (status in (
        'done', 'already_ran', 'locked', 'journal_error', 'not_adopted', 'interrupted',
        'broker_error', 'live_account', 'reconcile_stopped', 'account_error',
        'allocation_error', 'halted', 'place_failed', 'crashed', 'auto_off'
    ));

commit;
