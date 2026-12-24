# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T5 → infra
- 목표: 매매 컨테이너에서 주문 명령(`trading run`, 시험 회차 포함)이 실제로 돌게 한다. 리드가 띄워 본 시험 회차가 `error: ROBOFRAMEWORK_DATA_DIR is required`(종료 2)로 멈췄다(E918). 주문 명령은 최근가와 종목을 데이터 폴더의 원주가 일봉에서 읽는다(EngineTrading.md 9.2 `read_market`).
- 범위: `deploy/compose.trading.yaml`의 `trading`에 데이터 폴더를 `/data` 읽기 전용으로 붙이고 `ROBOFRAMEWORK_DATA_DIR=/data`를 준다. Deploy.md 13.1 표와 13.6 표를 고친다("매매 서비스는 데이터 폴더를 읽지 않는다"는 문장은 "서비스는 읽지 않지만 주문 명령이 최근가를 읽는다"로). `telegram`의 `/status`가 부르는 명령도 같은 것이 필요한지 보고(status는 데이터 폴더를 읽지 않는 것으로 안다), 필요하면 같이 고친다. 이번 일을 막을 통합 검사를 더한다: 예를 들어 compose 구성 테스트에서 trading 서비스에 `ROBOFRAMEWORK_DATA_DIR`와 `/data` 읽기 전용 마운트가 있는지 본다.
- 완료 조건: (1) compose.trading.yaml과 Deploy.md 13.1·13.6이 위처럼 바뀐다. (2) compose 구성 테스트가 trading의 데이터 폴더 마운트를 확인한다. (3) `uv run pytest -q tests/unit/roboframework/services`, `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest -q tests/integration -k "config or overlay"`, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. (4) 실제 컨테이너를 다시 띄우는 것과 시험 회차는 리드가 한다(띄우지 않는다).
- 참고: E918, EngineTrading.md 9.2와 7절(데이터 폴더는 위험 관리 폴더가 아니므로 7절과 충돌 없음), Deploy.md 13장, S43, S51.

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
