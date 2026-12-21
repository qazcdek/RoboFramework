# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → engine
- 목표: Rust 확장 모듈을 들일 틀을 만들고, 실험 시간의 약 55%를 쓰는 시세 묶음 만들기의 핵심 계산을 Rust로 옮긴 첫 함수를 낸다(사용자 결정 E601, E605, S36). Python 쪽의 공개 인터페이스는 바꾸지 않는다.
- 범위: engine의 쓰는 곳 안에서 한다. 새 설계 문서 `knowledge/semantic/design/Native.md`를 먼저 쓰고, Rust 크레이트 `rust/`, 확장 모듈 `src/roboframework/_native*`, 테스트 `tests/unit/roboframework/native/`, 빌드 설정(`pyproject.toml`, `uv.lock`)을 고친다. `backtest/history.py`(backtest 칸)와 `features/series.py`(models 칸)는 읽기만 하고 고치지 않는다. 그 파일들이 Rust 함수를 부르게 바꾸는 일은 다음에 그 칸에 맡긴다.
- 완료 조건: (1) `Native.md`: 크레이트 구조, PyO3·maturin으로 만드는 확장 모듈과 uv가 그것을 빌드하는 방법(빌드 백엔드를 바꾸는지, 따로 된 패키지로 두는지와 그 까닭), Mac과 Ubuntu에서의 빌드, Rust 도구가 없을 때의 동작(권장: 같은 결과를 내는 Python 구현으로 돌아가고 그 사실을 알림), 옮길 함수의 입출력. (2) Rust 도구는 `~/.cargo/bin`에 있다(rustc 1.100.1, PATH에는 없음). `uv sync --locked --extra cnn --extra trees`와 `uv run pytest`가 이 컴퓨터에서 Rust 모듈을 빌드해 쓴다. (3) 첫 함수: `QuoteHistory.series`와 `DailySeries`가 날마다 하는 일(종목별 열에서 [first, stop) 구간을 잘라 가격·거래량·배율을 float 배열로 만들고 검사하는 일)을 Rust에서 한 번에 하는 함수. 리드가 잰 결과(공유 요약 "실험 시간 재기")를 보고 가장 큰 몫을 줄이는 모양을 고른다. 같은 시세를 날마다 다시 변환하지 않게 숫자 배열로 한 번 들고 있는 방식을 권한다. (4) 지금의 Python 구현과 무작위 자료 여러 벌에서 결과가 한 자리까지 같다는 테스트가 있다. (5) 새 공개 인터페이스(모듈 이름, 함수 모양)와 빌드 방식의 결정은 보고 본문에 따로 적는다. (6) `projinit check`가 모두 통과한다. Docker 이미지와 `setup.sh`에 Rust를 넣는 일은 infra에 따로 맡기니, 필요한 것을 보고에 적는다.
- 참고: E601, E605, S36, `Backtest.md` 4.3절(`QuoteHistory`), `Features.md`의 `DailySeries`, 공유 요약 "실험 시간 재기".

## 공유 요약

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
