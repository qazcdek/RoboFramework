# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T11 → data
- 목표: DART 공시 목록을 매일 쌓는 저장소와 수집기를 만든다. 연결은 `roboframework.marketdata.dart`(Connectors.md 6.5)에 이미 있다. 종목 분석 모델(M10)이 쓸 글 자료를 미래 정보 없이 쌓는 것이 목적이다(E910, E916, S52).
- 범위: data의 쓰는 곳 안에서 Data.md에 새 절을 먼저 쓰고 `storage/`와 `collector/`에 만든다. 저장: 공시 하나가 한 행(접수번호가 키, 회사 고유번호, 종목코드, 회사명, 보고서명, 제출인, 접수일, 비고, 시장, `available_at`), 날짜별 Parquet(zstd), 같은 접수번호는 한 번만(다시 받아도 중복 없음). 고유번호 목록도 받은 날짜와 함께 저장한다(상장폐지 회사 포함이므로 "현재 상장 목록"으로 쓰지 않는다). 수집기: 마지막으로 저장한 날 다음 날부터 어제까지(한 번에 90일 이하) 받고, 첫 실행은 시작일을 인자로 받는다(기본: 백테스트 자료가 시작하는 날, 정해서 적는다). 한도 오류(`DartLimitError`)는 멈추고 다음 날 이어 받는다. 그날 받은 건수를 기록한다. 공시 원문은 범위가 아니다.
- 완료 조건: (1) Data.md에 저장 형식, 중복 처리, 수집기의 시작일·이어 받기·한도 처리, 읽는 쪽이 `available_at`으로 거르는 방법이 있다. (2) 단위 테스트는 외부 API를 부르지 않는다(가짜 소스). 중복 없음, 이어 받기, 90일 나누기, 한도 멈춤, 빈 날을 시험한다. (3) `uv run pytest -q tests/unit/roboframework/storage tests/unit/roboframework/collector`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 키 호출은 리드 허락 범위로 한 번: 최근 7일을 받아 건수와 파일 크기만 보고한다(하루 약 700건, 요청 수도 적는다). 수집 서비스에 붙이는 것은 infra 일이므로 하지 않는다. 다만 infra가 부를 함수 하나(예: `collect_disclosures(data_dir, today) -> 결과`)를 정해 보고에 적는다.
- 참고: E910, E916, S52, Connectors.md 6.5, `reference/api/dart/공시검색과고유번호.md`, Data.md 9.6과 13절(기존 저장소 모양).

### M3-T10 → infra
- 목표: 실시간 호가·체결 수집기(`collector/realtime.py`의 `RealtimeQuoteCollector.collect_day`, Data.md 13절)를 평일 장중에 자동으로 돌리는 서비스 단계를 만든다(E896, S48 다음 차례).
- 범위: infra의 쓰는 곳 안에서 Deploy.md를 먼저 고치고 `services/`와 `deploy/`를 고친다. 거래일(휴장일 파일, 늦게 여는 날 포함)마다 개장 전(08:30쯤)에 시작해 장 마감 뒤 끝내고, 그날 기록을 합친다. 같은 프로세스에서 나중의 장중 감시(M3-T9)가 `RealtimeSessions`를 나눠 쓸 수 있게 둔다(지금은 수집만). 키는 실시간 시세용(실전 키는 시세만, S43)으로, 서비스별 키 저장 파일(S51)에 필요한 이름이 있는지 본다. 끊기면 다시 붙고, 멈춤·다시 켜짐에도 그날 자료가 깨지지 않는다. 디스크 알림(E898)과 같은 데이터 폴더를 쓴다. 수집 컨테이너 안의 단계로 둘지 따로 서비스로 둘지는 정해서 까닭을 적는다(웹소켓을 오래 쥐므로 일봉 단계들을 막지 않아야 한다).
- 완료 조건: (1) Deploy.md에 때, 끝, 다시 켜짐, 실패와 알림, 컨테이너 구성이 있다. (2) 단위 테스트(가짜 세션, 외부 호출 없음)로 거래일만, 늦게 여는 날, 장 마감 뒤 끝, 다시 켜짐을 시험한다. (3) `uv run pytest -q tests/unit/roboframework/services`, `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest -q tests/integration -k "config or overlay"`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제로 띄우는 것은 리드가 한다.
- 참고: E889, E890(41구독 확인), E896, R59, R60, S43, S48, S51, Data.md 13절, Connectors.md의 KIS 실시간 절, Deploy.md 8장·13.2.

### M3-T1 → connectors
- 목표: Supabase 회원 계정의 로그인·세션 연결을 `src/roboframework/accounts/`에 만든다. 화면(M4-T2)과 투자 이력(M3-T6)이 이 연결을 쓴다.
- 범위: connectors의 쓰는 곳 안에서 Connectors.md에 계정 절을 먼저 쓰고 만든다. 이메일·비밀번호 가입, 로그인, 세션 갱신, 로그아웃, 현재 사용자 확인. Supabase Auth의 REST(GoTrue)를 표준 라이브러리 HTTP로 부르거나, 새 의존성이 꼭 필요하면 까닭을 보고에 적는다(새 의존성은 리드가 정한다). 주소는 `SUPABASE_URL`(.env), 키는 공개 키 `SUPABASE_PUBLISHABLE_KEY`(키 저장소)만 쓴다. 서비스 역할 키는 쓰지 않고 만들지 않는다. 세션 토큰은 사용자 컴퓨터에 주인만 읽는 파일로 두고, 토큰·비밀번호를 로그·repr·예외에 내지 않는다. 데이터베이스 표와 행 수준 보안 마이그레이션(`supabase/`)은 이번 범위가 아니다(역할 범위를 정한 뒤 따로).
- 완료 조건: (1) Connectors.md 계정 절에 타입, 메서드, 오류, 토큰 보관, 비밀 숨기기가 있다. (2) 단위 테스트는 외부 API를 부르지 않는다. (3) `uv run pytest -q tests/unit/roboframework/accounts`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 Supabase 호출은 하지 않는다. 실제 가입·로그인 확인에 사용자가 할 일(예: 이메일 확인 설정)이 있으면 보고에 적는다.
- 참고: Architecture.md 저장소 표, S43(키 값을 내지 않음), Connectors.md 8절(텔레그램 연결의 비밀 숨기기 모양).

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
