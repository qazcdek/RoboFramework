# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I72 → infra
- 목표: DART 키가 없는 컴퓨터에서도 수집 서비스가 뜨게 한다(사용자 결정 E941).
- 범위: infra의 쓰는 곳 안에서. 기본값으로 켜진 `disclosures`는 키(`DART_API_KEY`)가 없으면 그 단계만 끄고, 시작 로그와 `status`에 `공시: 키 없음, 꺼짐`을 남긴다. 사용자가 `ROBOFRAMEWORK_COLLECT`에 `disclosures`를 직접 적었을 때만 지금처럼 설정 오류 2로 끝낸다. `deploy/setup.sh`의 키 점검에 `DART_API_KEY`를 선택 키로 더해 없으면 경고하고, 수집용 키 파일 안내(copied 확인)에도 더한다. `.env.example`에 `DART_API_KEY=` 자리를 더한다(`.env.example`이 infra 범위 밖이면 보고에 적어 리드가 고친다). Deploy.md 8.1과 9.6 표를 맞춘다.
- 완료 조건: (1) 기본값·키 없음 → 공시만 꺼지고 서비스가 뜨는 테스트, 직접 켬·키 없음 → 설정 오류 2 테스트, status 표시 테스트. (2) setup.sh 테스트가 DART 키 없음 경고를 본다. (3) `uv run pytest -q tests/unit/roboframework/services`, `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest -q tests/integration -k "config or overlay"`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 컨테이너는 띄우지 않는다.
- 평가: 간단
- 참고: E940, E941, I72, Deploy.md 8.1·9.6, S51.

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
