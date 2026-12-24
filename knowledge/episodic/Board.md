# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T11 → connectors
- 목표: DART 오픈API(금융감독원 전자공시)에서 공시 목록을 받는 연결을 `marketdata/`에 만든다. 종목 분석 모델(M10)에 쓸 글 자료를 지금부터 공개 시각과 함께 쌓기 위한 첫 단계다(사용자 결정 E910, 자료는 미리 쌓는다 E862).
- 범위: 공시검색 API(`list.json`)로 날짜 구간과 시장(유가·코스닥)별 공시 목록을 페이지를 넘기며 받는 클라이언트. 필드는 회사 고유번호, 종목코드, 회사명, 보고서명, 접수번호, 제출인, 접수일자, 비고(유·코·정 등)를 담는 불변 값 타입으로. 회사 고유번호 목록(`corpCode.xml`, zip) 받기와 종목코드 대응. 원문 본문(`document.xml`)은 이번 범위가 아니다. 다만 나중에 붙일 수 있게 접수번호를 꼭 보존한다. 키는 `get_secret("DART_API_KEY")`로만 읽는다. 값을 로그·예외 메시지·repr에 내지 않는다(요청 URL에 키가 들어가므로 URL을 로그에 남기지 않는다). 호출 한도: DART 공식 한도(하루 20,000회로 알려짐, 확인해서 적는다)와 오류 코드(예: 020 한도 초과, 013 자료 없음)를 다룬다. 013은 빈 결과로, 한도 초과와 키 오류는 멈춤으로. 공개 시각: 목록에는 접수일자만 있고 시각이 없다. 이것을 어떻게 다룰지(예: 접수일 장 마감 뒤 공개로 보수적으로 본다) 설계 문서에 적고 보고에 올릴 결정으로 남긴다.
- 완료 조건: 1. Connectors.md에 DART 연결 절이 있고 타입·메서드·오류·한도·공개 시각 처리가 적혀 있다. 2. 단위 테스트는 외부 API를 부르지 않는다(가짜 응답). 페이지 넘김, 013 빈 결과, 한도 초과, 키 오류, 키가 로그에 나오지 않음을 시험한다. 3. `uv run pytest -q tests/unit/roboframework/marketdata` 통과, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. 4. 리드 허락 범위 안에서 실제 키로 최근 하루의 공시 목록 한 번과 고유번호 목록 한 번을 받아, 건수와 필드 모양만 보고한다(값 일부도 키는 내지 않는다). 5. 보고에 DART API 명세 요약(엔드포인트, 요청 필드, 응답 필드, 오류 코드, 한도, 출처 URL)을 따로 적는다. 리드가 `reference/api/dart/`에 넣는다.
- 참고: S43(주문·계좌 API 금지와 무관, DART는 공시 조회만), Connectors.md의 기존 시세 연결(data-go-kr, KIS) 모양, `reference/research/Winnow12B검토.md` 4절.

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
