# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T1 → connectors
- 목표: Supabase 회원 계정의 로그인·세션 연결을 `src/roboframework/accounts/`에 만든다. 화면(M4-T2)과 투자 이력(M3-T6)이 이 연결을 쓴다.
- 범위: connectors의 쓰는 곳 안에서 Connectors.md에 계정 절을 먼저 쓰고 만든다. 이메일·비밀번호 가입, 로그인, 세션 갱신, 로그아웃, 현재 사용자 확인. Supabase Auth의 REST(GoTrue)를 표준 라이브러리 HTTP로 부르거나, 새 의존성이 꼭 필요하면 까닭을 보고에 적는다(새 의존성은 리드가 정한다). 주소는 `SUPABASE_URL`(.env), 키는 공개 키 `SUPABASE_PUBLISHABLE_KEY`(키 저장소)만 쓴다. 서비스 역할 키는 쓰지 않고 만들지 않는다. 세션 토큰은 사용자 컴퓨터에 주인만 읽는 파일로 두고, 토큰·비밀번호를 로그·repr·예외에 내지 않는다. 데이터베이스 표와 행 수준 보안 마이그레이션(`supabase/`)은 이번 범위가 아니다(역할 범위를 정한 뒤 따로).
- 완료 조건: (1) Connectors.md 계정 절에 타입, 메서드, 오류, 토큰 보관, 비밀 숨기기가 있다. (2) 단위 테스트는 외부 API를 부르지 않는다. (3) `uv run pytest -q tests/unit/roboframework/accounts`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 Supabase 호출은 하지 않는다. 실제 가입·로그인 확인에 사용자가 할 일(예: 이메일 확인 설정)이 있으면 보고에 적는다.
- 참고: Architecture.md 저장소 표, S43(키 값을 내지 않음), Connectors.md 8절(텔레그램 연결의 비밀 숨기기 모양).

### M3-T11 → infra
- 목표: DART 공시 수집(`collector/disclosures.py`의 `collect_disclosures(data_dir, today)`, Data.md 14절)을 수집 서비스의 새 단계 `disclosures`로 붙여 매일 돌린다(E910, E931).
- 범위: infra의 쓰는 곳 안에서 Deploy.md를 먼저 고치고 `services/`를 고친다. 때는 매일 06:00쯤(07:30 목표보다 먼저, 주말·휴일에도 돌아 빈 날을 기록해도 됨)이고 하루 한 번이다. 첫 실행은 2020-01-02부터 받아 오래 걸릴 수 있으니(약 1만 3천 번 요청) 다른 단계를 오래 막지 않게 한다(예: 한 번에 받는 구간 수를 나누어 여러 번에 걸쳐 받기, 또는 다른 단계가 급하면 끊고 다음에 이어 받기). 한도 멈춤(`CollectionStopped`)은 그날 멈추고 다음 날 잇는다. 상태(`status`) 표에 `공시`로 보인다. 수집용 키 저장 파일에는 이미 `DART_API_KEY`가 있다(S51). `ROBOFRAMEWORK_COLLECT` 기본값에 넣을지 정해서 적는다.
- 완료 조건: (1) Deploy.md에 단계의 때, 첫 실행, 한도, 다른 단계와의 순서가 있다. (2) 단위 테스트(가짜 소스, 외부 호출 없음)로 하루 한 번, 한도 멈춤 뒤 다음 날, 첫 실행이 다른 단계를 막지 않음을 시험한다. (3) `uv run pytest -q tests/unit/roboframework/services`, `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest -q tests/integration -k "config or overlay"`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제로 띄우는 것은 리드가 한다.
- 참고: E910, E916, E931, S51, S52, Data.md 14절, Deploy.md 8장, R62.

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
