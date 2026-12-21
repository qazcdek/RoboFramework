# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → infra
- 목표: 개발할 때 Rust를 필수로 두기로 했으니(E611), 새 컴퓨터의 확인·설치(`setup.sh`)와 Docker 이미지가 Rust 확장 모듈을 빌드하게 한다.
- 범위: infra의 쓰는 곳 안에서 `Deploy.md`를 먼저 고치고 `deploy/setup.sh`, `deploy/Dockerfile`과 그 테스트를 고친다. engine이 정한 빌드(`Native.md`): 따로 된 배포판 `rust/`(maturin, PyO3 0.30.1, abi3-py312), 묶음 `native`, `dev` 그룹에도 들어 있음, rustc 1.85 이상, C 링커 필요, 실행 단계에는 Rust가 필요 없음.
- 완료 조건: (1) `setup.sh`가 Rust 도구(`rustc`, `cargo`; `~/.cargo/bin`도 봄)와 C 링커를 확인하고, 없으면 공식 방법(rustup, `--no-modify-path`는 쓰지 않고 공식 기본)으로 설치하는 명령을 보여 주며 `install`에서 동의를 받아 설치한다. Mac은 Xcode Command Line Tools와 rustup이다. `engine` 확인과 그 설치 명령이 Rust가 없으면 먼저 Rust를 안내한다. (2) Docker의 GPU 이미지와 수집 이미지가 빌드 단계에서 rustup과 C 링커로 `--extra native`를 빌드하고, 실행 단계에는 확장 파일만 들어간다. 컨테이너 안에서 `roboframework._native.NATIVE`가 참이라는 통합 테스트가 있다. (3) Docker 통합 테스트(`ROBOFRAMEWORK_DOCKER_TESTS=1`)가 통과한다. 진짜 수집 컨테이너와 그 이미지 태그는 건드리지 않는다. (4) `projinit check`가 모두 통과한다.
- 참고: E605, E611, S36, `Native.md`, `Deploy.md` 3, 9, 9.5절.

### M2-T12 → backtest
- 목표: 날마다 시세 묶음을 만드는 `QuoteHistory`가 Rust의 `QuoteColumns`와 `DailySeries._from_window`를 써서, 같은 시세를 날마다 `Decimal`로 다시 만들고 검사하지 않게 한다(E611). 실험 시간의 약 55%를 쓰던 곳이다(공유 요약 "실험 시간 재기").
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md` 4.3절을 먼저 고치고 `backtest/history.py`(필요하면 `stored_data.py`, `market_data.py`)와 그 테스트를 고친다. `roboframework._native`에서만 가져온다. 공개 인터페이스는 바꾸지 않는다. 이 칸은 `_native.py`, `_native_fallback.py`, `Native.md`를 읽을 수 있다.
- 완료 조건: (1) `QuoteHistory`가 종목 열을 `QuoteColumns`에 한 번 담고, `series(first, stop, full_bars=…)`가 `QuoteColumns.window`의 행을 `DailySeries._from_window(window, *, trading_days, share_factors=None)`로 바꿔 돌려준다. `trading_days[row]`가 그날이고, `share_factors`는 날 번호별 `Fraction`(1이 아닌 날만)이다. 행이 늘어나는 순서이고 범위 안인 것은 이 칸이 보장한다(R27). (2) 지금 구현과 결과가 같다: 옛 값 테스트(`test_twenty_day_result_is_unchanged`, `test_old_twenty_day_experiment_is_unchanged` 등)와 `QuoteHistory.series`를 견주는 테스트가 통과한다. Rust가 없을 때(`_native_fallback`)도 같다. (3) 실제 시세로 다시 재는 것은 리드가 하니, 빨라질 곳의 어림을 보고에 적는다. (4) `projinit check`가 모두 통과한다. 진짜 `private/`의 시도 기록에 시도를 더하지 않는다.
- 참고: E611, E616, R27, `Native.md` 5, 7절, `Backtest.md` 4.3절, `Features.md` 3.1절.

## 공유 요약

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
