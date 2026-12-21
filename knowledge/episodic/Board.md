# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → infra
- 목표: 개발할 때 Rust를 필수로 두기로 했으니(E611), 새 컴퓨터의 확인·설치(`setup.sh`)와 Docker 이미지가 Rust 확장 모듈을 빌드하게 한다.
- 범위: infra의 쓰는 곳 안에서 `Deploy.md`를 먼저 고치고 `deploy/setup.sh`, `deploy/Dockerfile`과 그 테스트를 고친다. engine이 정한 빌드(`Native.md`): 따로 된 배포판 `rust/`(maturin, PyO3 0.30.1, abi3-py312), 묶음 `native`, `dev` 그룹에도 들어 있음, rustc 1.85 이상, C 링커 필요, 실행 단계에는 Rust가 필요 없음.
- 완료 조건: (1) `setup.sh`가 Rust 도구(`rustc`, `cargo`; `~/.cargo/bin`도 봄)와 C 링커를 확인하고, 없으면 공식 방법(rustup, `--no-modify-path`는 쓰지 않고 공식 기본)으로 설치하는 명령을 보여 주며 `install`에서 동의를 받아 설치한다. Mac은 Xcode Command Line Tools와 rustup이다. `engine` 확인과 그 설치 명령이 Rust가 없으면 먼저 Rust를 안내한다. (2) Docker의 GPU 이미지와 수집 이미지가 빌드 단계에서 rustup과 C 링커로 `--extra native`를 빌드하고, 실행 단계에는 확장 파일만 들어간다. 컨테이너 안에서 `roboframework._native.NATIVE`가 참이라는 통합 테스트가 있다. (3) Docker 통합 테스트(`ROBOFRAMEWORK_DOCKER_TESTS=1`)가 통과한다. 진짜 수집 컨테이너와 그 이미지 태그는 건드리지 않는다. (4) `projinit check`가 모두 통과한다.
- 참고: E605, E611, S36, `Native.md`, `Deploy.md` 3, 9, 9.5절.

### M2-T12 → models
- 목표: backtest가 Rust의 `QuoteColumns.window`가 이미 검사해 낸 float를 다시 바꾸거나 검사하지 않고 `DailySeries`로 만들 수 있게 한다(E611, `Native.md` 7절).
- 범위: models의 쓰는 곳 안에서 `Features.md`를 먼저 고치고 `features/series.py`와 그 테스트를 고친다. 공개 인터페이스는 바꾸지 않는다. 고칠 파일 예: `src/roboframework/features/series.py`.
- 완료 조건: (1) `DailySeries`에 검사를 마친 float 튜플(종가, 거래량, 배율 표시, 있으면 시가·고가·저가)을 받는 비공개 생성 경로를 둔다. 이름과 인자는 `QuoteColumns.window`가 내는 행 `(열 번호, 행, 종가, 거래량, 시가, 고가, 저가)`에 맞춘다(`src/roboframework/_native_fallback.py`를 읽어 맞춘다). 지금 생성자와 같은 객체가 나온다는 테스트가 있다. (2) 지금의 생성자와 동작은 그대로다. (3) 그 경로의 이름과 인자를 보고 본문에 적는다(backtest가 다음에 쓴다). (4) `projinit check`가 모두 통과한다.
- 참고: E611, `Native.md` 7절, `Features.md`의 `DailySeries`, 공유 요약 "실험 시간 재기".

## 공유 요약

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
