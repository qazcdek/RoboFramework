# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T6 → connectors
- 목표: 투자 이력을 Supabase에 둘 표와 "본인 행만 읽고 쓰기" 행 수준 보안(RLS)을 SQL로 만든다. 사용자가 대시보드 SQL Editor에 붙여 넣어 실행할 파일이다(E947). 주문 기록은 사용자 컴퓨터(`journal.jsonl`, EngineTrading.md 3절·8절)에 먼저 적고 Supabase에 맞춘다(Architecture.md 저장소 표).
- 범위: connectors의 쓰는 곳 안에서(리드가 `supabase/**`와 `tests/integration/test_supabase_schema.py`를 범위에 더하고 trading 코드와 EngineTrading.md, Architecture.md를 읽기에 더했다). Connectors.md에 새 절(Supabase 표와 RLS)을 먼저 쓴다. 표는 주문 기록에서 화면(M4-T5 투자 이력과 계좌 상태)이 보여 줄 것을 담는다: 적어도 계좌(사용자당 여럿, 모의/실전 구분, 계좌번호 원문은 넣지 않고 끝 몇 자리나 별칭만), 회차(날짜, 결과, 승인 여부), 주문·체결(종목, 매수/매도, 수량, 가격, 수수료·세금, 시각, 엔진 기록의 주문 ID로 중복 없이 맞추기), 하루 계좌 평가(현금, 평가액). 모든 표에 `user_id uuid not null default auth.uid() references auth.users on delete cascade`와 RLS를 건다. 정책: 로그인한 사람은 자기 행만 select·insert. update·delete 정책은 두지 않는다(쌓기만 하는 기록, 바로잡기가 필요하면 까닭을 적어 제안). 정책은 `(select auth.uid()) = user_id` 꼴로 쓰고 `user_id`에 색인을 단다. anon 역할에는 아무 권한도 주지 않는다. 파일은 `supabase/migrations/<번호>_<이름>.sql` 하나와, 사용자가 붙여 넣을 순서를 적은 `supabase/README.md`. 다시 실행해도 깨지지 않게(`if not exists`, 정책은 지우고 다시 만들기 등) 한다. 엔진에서 올리는 코드(업로드)는 이번 범위가 아니다.
- 완료 조건: (1) Connectors.md에 표와 열, 주문 기록의 어느 값에서 오는지, RLS 정책, 바꿀 수 없는 기록인 까닭, 사용자 실행 순서가 있다. (2) `tests/integration/test_supabase_schema.py`: 로컬 Docker의 `postgres:17-alpine`(이미 있음)에 Supabase의 `auth` 스키마 흉내(`auth.users`, `auth.uid()`가 `request.jwt.claims`의 sub를 읽음, `authenticated`·`anon` 역할)를 만들고 마이그레이션을 두 번 적용한 뒤, 사용자 A가 쓴 행을 B와 anon이 못 읽고, B가 A의 `user_id`로 쓰지 못하고, update·delete가 막히는 것을 시험한다. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다(다른 통합 테스트와 같은 방식). (3) `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest -q tests/integration/test_supabase_schema.py`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 Supabase는 부르지 않는다.
- 참고: E947, R64, Architecture.md 저장소 표, EngineTrading.md 3절·8절·9.6, Connectors.md 9절, S43(키 값을 내지 않음, 실전 계좌번호를 남기지 않음).

## 공유 요약

### 실험 시간 재기(3차)
- 근거: M2-T12, E643. 2단계 뒤 같은 실험: 시세 읽기 130초, 워크포워드 818초(1차 1,756초, 2차 1,027초).
- 누적: `features/selected.py:31` 299초, `backtest/history.py:45 series` 287초, `features/series.py:123 _from_aligned` 198초, `formula_values.py:31 value` 166초, `backtest/stored_data.py:107 quotes` 155초.
- 자기 시간: `formula_values.py:35 _at` 52초, `features/series.py:141 <genexpr>` 43초(6.6억 번), `features/series.py:81 _from_window` 38초, `features/series.py:114 <genexpr>` 34초(3억 번), `features/series.py:140 pick` 32초(2,000만 번), `features/series.py:111 <genexpr>` 24초(3억 번).

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
