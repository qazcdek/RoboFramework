# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md).

## M2-T12 실험에서 느린 순수 계산을 재서 찾고 Rust로 옮기기

- 시작일: 2026-12-21
- 완료일: 2026-12-21
- 근거 문서: [시스템 구조의 기술 스택](../semantic/Architecture.md#5-기술-스택), [백테스트 설계](../semantic/design/Backtest.md), [통계량 설계](../semantic/design/Features.md)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 리드가 실제 시세로 실험 한 번(학습, 예측, 백테스트)과 알파 검사를 시도 기록에 남기지 않고 돌려 어디서 시간이 드는지 잰다.
- 학습 라이브러리(PyTorch, XGBoost)처럼 이미 네이티브인 것은 옮기지 않는다. 반복문이 많은 순수 계산만 고른다.
- 고른 함수만 Rust 확장 모듈로 만들어 Python에서 부르고, 겉의 Python 인터페이스는 그대로 둔다. 옛 값 테스트로 결과가 같은지 확인한다.
- 기술 스택(Rust 도구, 빌드 방법)과 옮길 대상은 사용자에게 확인받는다.

### 진행 기록
- 2026-12-21: 사용자가 정해(E601) 시작했다.
- 2026-12-21: 리드가 5일 선형 실험(`h5_linear`, 설정 v3)을 실제 시세로 시도 기록 없이 돌려 cProfile로 쟀다(scratchpad 스크립트). 시세 읽기 137초, 워크포워드 1,756초다. 시간의 약 55%(약 960초)는 날마다 종목별 시세 묶음(`backtest/history.py`의 `series`, `features/series.py`의 `DailySeries`)을 처음부터 다시 만들며 `Decimal`을 `float`로 바꾸는 데 들었다(변환 6.5억 번, `require_decimal` 7억 번). 비교 기준 전략(`references.py`의 `_least_volatile`, `comparison.py`의 `choose_largest`)이 이 일을 날마다 되풀이해 1,129초를 썼다. 통계량 계산(`features/selected.py`, `formula_values.py`)은 약 250~550초, 모델 학습은 수십 초다. 가장 큰 원인은 언어보다 같은 시세를 날마다 다시 만드는 구조다.
- 2026-12-21: 사용자가 rustup과 PyO3·maturin, 시세 저장·묶음부터 옮기는 순서를 정했다(E605). 시스템 구조의 기술 스택과 S36에 적었다.
- 2026-12-21: 리드가 rustup으로 Rust를 사용자 폴더에 설치했다(rustc 1.100.1). engine 역할에 `rust/`와 확장 모듈을 더하고 사용자에게 알렸다(E607). 첫 단계를 engine에 맡겼다(E608).
- 2026-12-21: engine이 Rust 확장 모듈과 `QuoteColumns`를 보고했다(E609). 300종목·250일 한 번에 67ms에서 3ms다. 평가자가 수락 권고하고(E610) 사용자가 구조와 개발 때 Rust 필수를 정해(E611) 수락했다(E612). `setup.sh`와 Docker를 infra에, `DailySeries`의 비공개 생성 경로를 models에 맡겼다(E613). 그다음 backtest가 `QuoteHistory`에서 쓴다.
- 2026-12-21: models가 `DailySeries._from_window`를 만들고(E616) 평가자가 수락 권고해(E617) 수락했다(E618). backtest의 읽는 곳에 Rust 쪽 파일을 더하고 `QuoteHistory`에서 쓰는 일을 맡겼다(E619).
- 2026-12-21: backtest가 `QuoteHistory`를 `QuoteColumns`로 바꾸고(E621) 평가자가 수락 권고해(E622) 수락했다(E623). 가짜 시세에서 6.05초가 0.68초(Rust), 1.65초(Python 대체)다. infra의 Rust 빌드와 `setup.sh`도 수락 권고되어 사용자 확인을 기다린다.
- 2026-12-21: infra가 두 Docker 이미지에 Rust 확장 빌드를, `setup.sh`에 Rust와 C 링커의 확인과 설치를 더했다(E620). 사용자가 `--json` 항목을 확정해(E624) 수락했다(E625). 디스크는 27GB가 남았고 사용자가 지금 정리하지 않기로 했다.
- 2026-12-21: 리드가 같은 실험(`h5_linear`, 설정 v3)을 Rust를 쓰는 상태로 다시 쟀다. 워크포워드가 1,756초에서 1,027초로 42% 줄었다(시세 읽기 137초 → 130초). 시세 묶음(`backtest/history.py`의 `series`)은 958초에서 185초가 되었다. 이제 큰 몫은 통계량 계산(`features/selected.py:31` 588초: 정렬한 시세 `features/series.py`의 `align_all`·`AlignedSeries` 206초, `features/history.py`의 `StockHistory` 생성 62초, 알파 식 `formula_values.py` 175초)과 그날의 시세 읽기(`stored_data.py`의 `quotes` 154초), 시작할 때의 시세 읽기 130초다. 수집 컨테이너를 Rust가 든 새 이미지로 다시 빌드했다.
- 2026-12-21: 2단계(통계량 계산)를 engine에 맡겼다(E627).
- 2026-12-21: engine이 2단계로 거래일에 맞추기를 Rust로 만들었다(E630, 300종목·250일에 37.8ms → 6.4ms). 평가자가 수락 권고하고(E631) 사용자가 모양과 잇는 방식을 정해(E632) 수락했다(E633). 연결을 models에, 1단계 테스트의 기준 고침을 engine에 맡겼다(E634).
- 2026-12-21: engine이 `test_native.py`의 비교 기준을 Decimal로 만든 `DailySeries`로 고치고(E635), models가 `DailySeries._from_aligned`로 맞춘 결과를 들게 했다(E636). 평가자가 둘 다 수락 권고해(E637) 수락했다(E638). 마지막 연결을 backtest에 맡겼다(E639).
- 2026-12-21: backtest가 `QuoteHistory`를 `put_factor`, `QuoteColumns.align`, `_from_aligned`로 이어(E640) 평가자가 수락 권고하고(E641) 수락했다(E642). 워크포워드 하나에서 맞추기를 다시 하지 않는다. 거래일 튜플을 값으로 견주는 비용은 남았다.
- 2026-12-21: 리드가 2단계 뒤 같은 실험을 다시 쟀다. 워크포워드 1,027초 → 818초, 시세 읽기 130초다(처음 1,756초와 137초). 이제 큰 몫은 `features/series.py`의 `_from_aligned`(198초, 맞춘 결과에서 행의 값을 Python으로 6.6억 번 골라 튜플을 만듦), 알파 식 계산(165초), 그날의 시세 읽기 `stored_data.py`의 `quotes`(155초)와 시작할 때의 시세 읽기(130초)다.
- 2026-12-21: 사용자가 3단계로 행의 값을 Rust가 넘기게 하기로 해(E644) engine에 맡겼다(E645).
- 2026-12-21: engine이 `QuoteColumns.window_aligned`를 만들어(E646, 300종목·250일에 9.58ms → 7.85ms) 평가자가 수락 권고하고(E647) 수락했다(E648). `DailySeries`가 그 항목을 받는 경로를 models에 맡겼다(E649).
- 2026-12-21: models가 `_from_window_aligned`를 만들어(E650) 평가자가 수락 권고하고(E651) 수락했다(E652). `QuoteHistory`의 전환을 backtest에 맡겼다(E653).
- 2026-12-21: backtest가 `QuoteHistory.series`를 `window_aligned`로 바꿔(E654) 평가자가 수락 권고하고(E655) 수락했다(E656). 옛 경로 정리를 models와 engine에 나눠 맡겼다(E657).
- 2026-12-21: engine이 `QuoteColumns.align`을(E658), models가 `_from_aligned`를 지웠다(E659). 평가자가 둘 다 수락 권고해(E660) 수락했다(E661).
- 2026-12-21: 리드가 3단계 뒤 같은 실험을 다시 쟀다. 워크포워드 818초 → 755초, 시세 읽기 131초다(처음 1,756초와 137초, 합계 약 32분 → 약 15분). 남은 큰 몫은 시세 묶음(`backtest/history.py`의 `series` 226초, 그 안의 날짜·배율 튜플 생성 약 66초), 그날의 시세 읽기(`market_data.py`의 `quotes` 173초), 알파 식(167초), 시작할 때의 시세 읽기(131초)다. 3단계의 절약은 어림한 198초보다 작은 63초였다.
- 2026-12-21: 사용자가 3단계까지로 마무리하기로 했다(E663). 남은 후보는 I60으로 올렸다. 사실·결정 목록은 작업 중에 올린 S36 말고 더 올릴 것이 없다. Rust 확장의 구조와 함수는 `Native.md`가 정본이다.

### 결정 사항
- 느린 순수 계산만 Rust로 옮기고 Python 인터페이스를 지킨다(사용자 결정, E601).
- Rust는 rustup으로 설치하고 PyO3·maturin으로 Python 확장 모듈을 만든다. 시세 저장·묶음을 먼저, 통계량 계산을 다음에 옮긴다(사용자 결정, E605).
- Rust 확장은 따로 된 배포판 `roboframework-native`로 두고 엔진은 `roboframework._native`에서만 가져온다. 개발할 때 Rust를 필수로 두고 `setup.sh`가 설치한다(사용자 결정, E611).
- 빌드 세부와 품질 도구는 잠정 결정이다(R25, R26).
- `setup.sh --json`에 `linker`와 `rust` 항목을 더하고 설치 차례를 C 링커 → Rust → uv → 엔진으로 한다(사용자 결정, E624).
- Rust 설치의 세부는 잠정 결정이다(R29).
- 거래일에 맞추기는 `align_columns`, `QuoteColumns.put_factor`, `QuoteColumns.align`으로 하고, `DailySeries`가 맞춘 결과를 비공개로 들어 `align_all`이 쓴다(사용자 결정, E632).
- 알파 식 계산은 이번에 옮기지 않는다(잠정 결정, R30).
- 맞춘 결과를 다시 쓰는 조건은 잠정 결정이다(R31).
- 3단계는 `QuoteColumns.align`이 행의 값도 넘기게 하는 것만 한다. 시세 읽기와 알파 식은 지금 하지 않는다(사용자 결정, E644).
- `window_aligned`는 E644가 받아들인 모양 넓힘 안으로 본다(리드가 정함, E648). 옮기는 순서와 값 고르기는 잠정 결정이다(R32).

### 변경 파일
- `knowledge/prospective/Roadmap.md`, `knowledge/episodic/Ongoing.md`, `knowledge/episodic/Events-M2.md`

### 결과
- 실험의 느린 순수 계산을 Rust 확장 모듈(`roboframework-native`, `rust/`)로 옮겼다. 1단계는 시세 열을 숫자 배열로 들고 하루치를 자르는 `QuoteColumns`, 2단계는 거래일에 맞추기(`align_columns`, 맞춘 결과를 `DailySeries`가 들어 `align_all`이 다시 쓰기), 3단계는 행의 값과 맞춘 값을 한 번에 내는 `window_aligned`다.
- 같은 실험(`h5_linear`, 설정 v3) 한 번이 약 32분(워크포워드 1,756초)에서 약 15분(755초)이 되었다. 모든 단계에서 지금 Python 구현과 비트까지 같고, Rust가 없으면 같은 결과의 Python 구현으로 돈다.
- 개발할 때 Rust를 필수로 두고 `setup.sh`가 설치하며, Docker 이미지는 빌드 단계에서만 Rust로 확장을 빌드한다.

### 검증
- 단계마다 `projinit check`가 모두 통과했고(평가자가 다시 실행), Rust와 Python 대체 구현 모두에서 옛 값 테스트가 통과했다. Docker 통합 테스트 11개가 통과했다. 리드가 실제 시세로 네 번 쟀다(scratchpad의 cProfile 스크립트, 시도 기록에는 남기지 않음).

## I56 한국투자증권 일봉 수정주가의 초당 호출 한도 오류 원인 찾기

- 시작일: 2026-12-21
- 완료일: 2026-12-21
- 근거 문서: [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [시세 저장·수집 설계](../semantic/design/Data.md)
- 참고 자료: `reference/api/kis/호출유량안내.md`
- 관련 이슈: 없음

### 계획
- data에 맡긴다. 수집기가 종목 하나에 몇 번 부르는지, 호출 간격이 모든 요청 사이에 지켜지는지(토큰, 다시 부르기, 여러 수집이 함께 도는지)를 테스트와 로그로 확인하고 원인을 고친다. 한국투자증권 연결 코드(connectors)를 고쳐야 하면 막힘으로 올린다.
- 진짜 서버는 부르지 않고, 진짜 수집 컨테이너의 로그만 리드가 넘긴다.

### 진행 기록
- 2026-12-21: data에 맡겼다(E570).
- 2026-12-21: data가 원인을 보고했다(E572). 모든 요청이 간격 조절기 하나를 지나고 동기식이라 0.1초면 초당 10건을 넘지 않고, 실제 평균은 약 3.7건이다. 서버의 분산 정책으로 일부 호출이 거부된다는 공지와 맞는다(약 330건에 1건). 수정주가 수집기가 종목 하나의 약 27번 호출을 통째로 다시 불러 거부를 키웠다. 평가자가 수락 권고해(E575) 수락했다(E576).
- 2026-12-21: 같은 시간에 같은 앱키로 돈 다른 작업은 없다. 수집 서비스는 수집을 차례로 돌리고 1분봉은 꺼져 있다(E536). 분봉 수집기도 날마다 여러 쪽을 통째로 다시 부르는 같은 구조로 보이나 이번 범위가 아니다.
- 2026-12-21: 사실·결정 목록에 올릴 것은 없다. 동작은 `Data.md` 9.4절이 정본이다.

### 결정 사항
- 없음
- 거부된 100일 창만 다시 부르고, 종목이 실패로 끝나면 받은 창도 저장하지 않는다(data가 정함, `Data.md` 9.4절).

### 변경 파일
- `knowledge/prospective/Issue.md`, `knowledge/episodic/Ongoing.md`, `knowledge/episodic/Board.md`, `knowledge/episodic/Events-M2.md`
- `knowledge/semantic/design/Data.md`, `src/roboframework/collector/daily_bars.py`, `tests/unit/roboframework/collector/test_daily_collector.py`(data)

### 결과
- 수정주가 수집이 거부된 100일 창 하나만 다시 부른다. 거부 빈도는 서버 쪽이라 그대로이지만, 거부 한 번에 종목 전체를 다시 부르지 않고 3번 연속 실패로 멈출 위험이 크게 준다. 실제 효과는 다음 실제 수집에서 본다.

### 검증
- `uv run pytest -q tests/unit/roboframework/collector` 154 통과, `projinit check` 모두 통과(평가자가 다시 실행).

## I52 `setup.sh`가 데이터 폴더 경로를 채우기

- 시작일: 2026-12-20
- 완료일: 2026-12-20
- 근거 문서: [배포 설계의 환경 확인](../semantic/design/Deploy.md#9-환경-확인), [배포 설계의 다른 컴퓨터로 옮기기](../semantic/design/Deploy.md#10-다른-컴퓨터로-옮기기)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra에 맡긴다. `setup.sh`가 `ROBOFRAMEWORK_DATA_DIR`이 비었거나 없는 폴더를 가리키면 `<프로젝트 폴더>/private/data`를 제안하고, 동의를 받아 `.env`에 절대 경로로 적는다. `.env`가 없으면 `.env.example`에서 만들기를 제안한다.
- 확인은 지금처럼 아무것도 바꾸지 않는 것이 기본이다. 바꾸기는 사람이 터미널에서 동의할 때만 하고, `--json`이나 터미널이 아닐 때는 적을 명령만 보여 준다.
- 리드는 `.env.example`의 설명을 맞춘다.

### 진행 기록
- 2026-12-20: Ubuntu에서 `setup.sh`로 확인하고 엔진 라이브러리를 깔았다. `private/`가 저장소 밖에 놓여 있어 안으로 옮기고 `.env`에 데이터 폴더를 직접 적었다. 이 일을 다음부터 `setup.sh`가 하도록 사용자가 정했다(E528). 안내의 경로 표기 선호를 S33으로 올렸다(E527).
- 2026-12-20: infra에 맡겼다(E529).
- 2026-12-20: infra가 보고하고(E531) 평가자가 수락 권고해(E532) 수락했다(E533). 평가자가 짚은 동의 답의 대소문자를 I53으로, `--json`의 적을 줄 필드를 I54로 올렸다.
- 2026-12-20: 사실·결정 목록에는 작업 중에 올린 S33 말고 더 올릴 것이 없다. 채우기의 동작은 `Deploy.md` 9.4절이 정본이다.

### 결정 사항
- 상대 경로를 받게 코드와 Compose를 바꾸지 않고, 설치할 때 절대 경로를 채운다(사용자 결정, E528).
- 묻지 않고 바꾸는 선택(`--yes`)은 두지 않는다. `--json`과 터미널이 아닐 때는 적을 줄만 보인다(리드가 맡길 때 정함).

### 변경 파일
- `knowledge/prospective/Issue.md`, `knowledge/episodic/Events-M2.md`, `knowledge/semantic/Facts.md`, `knowledge/episodic/Ongoing.md`, `knowledge/episodic/Board.md`, `.env.example`
- `deploy/setup.sh`, `knowledge/semantic/design/Deploy.md`, `tests/unit/roboframework/services/test_setup_script.py`(infra)

### 결과
- 터미널에서 `bash deploy/setup.sh`를 돌리면, `.env`의 데이터 폴더가 비었거나 옛 위치를 가리킬 때 `<저장소>/private/data`를 제안하고 `y`일 때만 적는다. `.env`가 없으면 `.env.example`에서 만들기를 제안한다. 다른 줄은 그대로 두고 권한은 600이다.
- 확인 자체는 여전히 아무것도 바꾸지 않고, 코드와 Compose가 절대 경로만 받는 것과 수집의 안전장치는 그대로다.
- Mac의 bash 3.2에서는 돌려 보지 못했다.

### 검증
- `uv run pytest tests/unit/roboframework/services` 137 통과, `bash -n deploy/setup.sh` 통과(작업자와 평가자가 각각 실행).

## I36 한국투자증권 서버가 거부한 접근 토큰을 버리고 새로 받기

- 시작일: 2026-12-17
- 완료일: 2026-12-17
- 관련 이슈: I41
- 근거 문서: [외부 연결 설계의 접근 토큰](../semantic/design/Connectors.md#613-접근-토큰)
- 참고 자료: `reference/api/kis/실제응답확인.md`, `reference/api/kis/호출유량안내.md`

### 계획
- 매일 도는 수집 서비스를 만들기 전에, 거부된 토큰이 만료될 때까지 남는 문제(I36)와 거래량이 0인 분봉에서 수집이 멈추는 문제(I41)를 connectors가 함께 고친다.

### 진행 기록
- 2026-12-17: connectors에 맡겼고(E441) 평가자의 수락 권고(E448)를 받아 수락했다(E449). 토큰 거부로 보는 코드 셋은 확인하지 못한 추정이라 실제 응답이 오면 다시 본다. 사실·결정 목록에 올릴 것은 없었다. 기준은 외부 연결 설계가 정본이다.

### 결정 사항
- 토큰은 조회 한 번에 한 번만 새로 받고, 또 거부되면 `AUTH`로 멈춘다(리드가 정함).
- 거래량이 0이어도 가격이 서로 맞는 분봉은 전처럼 봉으로 둔다. 이미 저장한 분봉과 뜻이 달라지지 않게 하기 위해서다(리드가 정함).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Done.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/marketdata/test_kis.py`

### 결과
- 서버가 토큰을 거부하면 사용자가 파일을 지우지 않아도 새로 받아 이어서 하고, 거래량이 0이고 가격이 맞지 않는 분봉 때문에 수집이 멈추지 않는다.

### 검증
- `uv run pytest tests/unit/roboframework/marketdata` 452개 통과. 실제 서버의 토큰 거부는 확인하지 못했다.

## I27 수집기가 연속으로 실패하면 멈추게 하기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 관련 이슈: I38
- 근거 문서: [외부 연결 설계](../semantic/design/Connectors.md), [시세 저장과 수집 설계](../semantic/design/Data.md)
- 참고 자료: `reference/api/kis/실제응답확인.md`, `reference/api/kis/호출유량안내.md`, `reference/api/data-go-kr/금융위원회_시세정보.md`

### 계획
- 지금 시세 구현은 연결 끊김과 형식이 다른 응답을 같은 예외로 내므로, connectors가 예외에 에러 종류를 붙이고 실제 에러 코드를 종류에 잇는다.
- data가 종류마다의 처리를 설계의 표로 적고 분봉 수집기와 일봉 수집기에 함께 쓴다.

### 진행 기록
- 2026-12-16: 사용자가 기준을 정했다(E190). connectors와 data에 맡겼다(E194, E195).
- 2026-12-16: connectors의 에러 종류와 코드표를 수락했다(E210, E216, E230). data의 고친 보고를 받았다(E225).
- 2026-12-16: data의 실패 처리를 수락했다(E244). 같은 종목들이 날마다 실패할 때 남은 한계는 I38로 고친다(E245).
- 2026-12-16: I38을 수락했다(E252, E254). 매일 도는 서비스를 만들 때 분봉 수집은 1년 전부터 부른다. 사실·결정 목록에 올릴 것은 없었다. 기준은 설계 8절이 정본이다.

### 결정 사항
- 같은 이유로 연속 3번 실패하면 멈추고, 에러 종류마다 정한 처리를 그대로 구현한다(사용자 결정, E190).
- 횟수는 수집기 한 곳에서만 센다. 한국투자증권 구현이 안에서 스스로 다시 부르면(지금 기본 5번) 3번 기준이 지켜지지 않으므로 그 기본값을 0으로 바꾼다.
- I27 connectors는 평가자의 수락 권고와 달리 반려했다(E209). 일부만 올라온 날을 세 번 실패로 세고 멈추면 E190과 어긋나고, data가 같은 종류를 지금 구현하는 중이라 나중에 고치면 두 번 일하게 되기 때문이다.
- 한 종목의 값만 저장할 수 없으면 적고 넘어가고, 한 공급원이 멈춰도 다른 공급원은 계속한다(사용자 결정, E228).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `reference/api/kis/실제응답확인.md`
- `reference/api/data-go-kr/금융위원회_시세정보.md`
- `knowledge/semantic/Reference.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/__init__.py`
- `src/roboframework/marketdata/source.py`
- `src/roboframework/marketdata/http.py`
- `src/roboframework/marketdata/kis.py`
- `src/roboframework/marketdata/datagokr.py`
- `tests/unit/roboframework/marketdata/test_source.py`
- `tests/unit/roboframework/marketdata/test_http.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `tests/unit/roboframework/marketdata/test_datagokr.py`
- `knowledge/semantic/design/Data.md`
- `src/roboframework/collector/__init__.py`
- `src/roboframework/collector/failures.py`
- `src/roboframework/collector/minute_bars.py`
- `src/roboframework/collector/daily_bars.py`
- `src/roboframework/storage/__init__.py`
- `src/roboframework/storage/collection_state.py`
- `tests/unit/roboframework/collector/test_failures.py`
- `tests/unit/roboframework/collector/test_minute_collector.py`
- `tests/unit/roboframework/storage/test_collection_state.py`

### 결과
- 수집기가 에러를 아홉 종류로 나눠 표대로 다시 시도하거나 멈추고, 멈춘 이유와 사용자가 할 일을 파일에 남긴다. 분봉과 일봉 수집기가 함께 쓴다.
- 늘 실패하는 종목이 있어도 나머지를 먼저 받고, 실패한 것은 오래된 것부터 다시 받는다.
- 한국투자증권 에러 코드 가운데 일부와 하루 한도가 0시에 풀린다는 것은 추정이다. 설계의 코드표에 추정이라고 적었다.

### 검증
- 평가자가 에러 종류마다 사용자 기준(E190)과 견주고, 늘 실패하는 종목이 있는 수집을 여러 날 흉내 내 확인했다(E219, E237, E252). 작업 끝의 `uv run pytest`는 1517개 통과, 3개 건너뜀이다.

## I28 분봉을 애프터마켓이 끝나는 20시까지 받게 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [외부 연결 설계](../semantic/design/Connectors.md), [시세 저장과 수집 설계](../semantic/design/Data.md)
- 참고 자료: `reference/api/kis/실제응답확인.md`

### 계획
- connectors가 첫 커서를, data가 수집기의 장 종료 시각을 고친다.

### 진행 기록
- 2026-12-16: 2026-09-14부터 20시 전까지 봉이 오는 것을 실제 응답으로 확인하고 맡겼다(E173, E174).
- 2026-12-16: 두 역할의 보고가 모두 수락 권고를 받았다(E179, E180, E186, E187). 사용자 답(E188)을 기다린다. 커밋하지 않은 파일은 connectors와 data의 결과뿐이다.
- 2026-12-16: 사용자가 세션을 다시 연다(작업자 칸의 웹 도구 적용). 다음 할 일의 순서는 이렇다.
  1. E188의 답을 받아 I28과 M2-T3의 connectors·data 몫을 수락하고 커밋한다.
  2. data에 일봉 수집기(M2-T3)를 맡긴다. 조건: 빈 결과(`is_empty`)를 휴장일로 굳히지 않음, 다음 영업일 13시 전에는 미완료, 락·분할 비율·상장주식수 변화·값 차이 가운데 하나라도 있으면 수정주가 전체 기간을 `replace`, 거래가 있던 마지막 날까지 겹쳐 받기, 멈춘 `update`는 같은 값으로 다시 부르기, 공공데이터포털 하루 10,000회 한도 세기.
  3. backtest에 일봉 저장소를 `DailyMarketData`로 잇는 구현(M2-T4)과 I30, I34를 맡긴다. 주식시세에 리츠 등이 `STOCK`으로 섞이는 것을 종목군에서 거르는 방법을 정한다.
  4. engine에 I31을 맡긴다.
  5. 사용자에게 묻는다: I27(연속 실패 때 멈추는 기준), M2-T5의 첫 전략과 정규장 분봉만 쓸지.
  6. I24의 마스터 파일은 사용자가 파일을 받아 주면 확인한다. Docker 빌드 수정은 Docker가 있는 환경이 필요하다.
- 2026-12-16: 새 세션에서 사용자 결정(E189)을 받아 connectors와 data의 결과를 수락했다(E192, E193). 사실·결정 목록의 S20을 S24로 대체했다.

### 결정 사항
- 없음
- 애프터마켓 분봉도 정규장 분봉과 함께 저장한다(사용자 결정, E189).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/Reference.md`
- `reference/api/kis/실제응답확인.md`
- `reference/api/data-go-kr/금융위원회_시세정보.md`
- `.env.example`
- `knowledge/semantic/design/Connectors.md`
- `knowledge/semantic/design/Data.md`
- `src/roboframework/collector/minute_bars.py`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/collector/test_minute_collector.py`
- `tests/unit/roboframework/marketdata/test_kis.py`

### 결과
- 1분봉을 애프터마켓이 끝나는 20시까지 받고, 수집기는 20시 30분 뒤에만 그날을 받아 완료로 적는다.
- 공공데이터포털 구현은 인코딩된 인증키와 디코딩된 인증키를 모두 받고 종목별 상장주식수를 준다. 일봉 저장소가 그 값을 저장한다.

### 검증
- 평가자가 두 역할의 검사를 다시 돌려 수락을 권고했다(E186, E187). 리드가 새 세션에서 `uv run pytest`를 돌려 1089개 통과, 3개 건너뜀을 확인했다.

## I23 엔진 설계의 모듈 표에 M2에서 더한 모듈 적기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [엔진 설계](../semantic/design/Engine.md)
- 참고 자료: 없음

### 계획
- engine이 모듈 표와 폴더 그림에 자금 배분, 백테스트, 저장소, 수집기를 더한다.

### 진행 기록
- 2026-12-16: engine에 맡겼다(E148).
- 2026-12-16: 보고(E151)와 간단 평가(E152)를 거쳐 수락했다(E153). 사실·결정 목록에 올릴 것은 없다.

### 결정 사항
- 없음

### 변경 파일
- `knowledge/semantic/design/Engine.md`

### 결과
- 엔진 설계에서 자금 배분, 백테스트, 저장소, 수집기의 역할과 설계 문서를 찾을 수 있다.

### 검증
- `projinit check` 통과, `uv run pytest` 629 통과·3 건너뜀.

## I25 한국투자증권 호출 간격 기본값을 공식 한도에 맞추기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처)
- 참고 자료: `reference/api/kis/호출유량안내.md`

### 계획
- connectors가 설계 6.1절을 고친 뒤 코드의 기본값과 테스트를 고친다.

### 진행 기록
- 2026-12-16: 포털 공지로 공식 한도를 확인하고 connectors에 맡겼다(E134).
- 2026-12-16: connectors가 보고했고(E138) 평가를 거쳐 수락했다(E139, E140). 공식 한도는 S17에 올렸고 더 올릴 것은 없다.

### 결정 사항
- 기본 간격은 한도보다 조금 느린 실전 0.06초, 모의 1.1초로 한다. 다른 프로그램이 같은 계좌로 부르거나 시간이 조금 어긋나도 한도를 넘지 않게 하기 위해서다.

### 변경 파일
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/Reference.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/marketdata/test_kis.py`

### 결과
- 한국투자증권 시세 호출이 기본값으로도 공식 한도를 넘지 않는다. 새 실전 앱키는 처음 3영업일 동안 부르는 쪽이 간격을 0.4초로 주어야 한다.

### 검증
- `uv run pytest` 521 통과·3 건너뜀, `projinit check` 통과. 실제 API로는 확인하지 않았다.

## M2-T6 목표 비중을 정수 주식 수로 바꾸는 국내 자금 배분

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [시스템 구조](../semantic/Architecture.md)
- 참고 자료: 없음

### 계획
- backtest 역할(worker-6)에 맡긴다. 작업자가 자금 배분 설계 문서를 먼저 쓰고 목업, 구현, 단위 테스트 순으로 만든다.
- R8 결정을 따른다: 주식 수 내림, 비용 모델로 수수료·세금을 미리 뗌, 0.5%p 미만 차이는 매매하지 않음, M2에서 달러 비중 거부.
- 수락하면 문서 인덱스에 자금 배분 설계 문서를 더한다(리드 범위).

### 진행 기록
- 2026-12-16: 사용자가 R8을 정했다(E101). backtest에 맡겼다(E102).
- 2026-12-16: 작업자가 보고했고(E104) 평가는 수락 권고와 올릴 결정 셋을 냈다(E106). 줄이는 방식의 남는 현금은 R11로 올렸다. 사용자가 올린 결정을 정했고(E110, E111) 지금 구현과 달라 반려했다(E112). 사실·결정 목록에 S10, S11을 더하고 S11을 S12로 대체했다.
- 2026-12-16: 작업자가 다시 보고했고(E114) 평가는 수락 권고였다(E115). 수락했다(E116). 문서 인덱스에 자금 배분 설계를 더했다. 엔진 설계의 모듈 표는 engine 범위라 I23으로 등록했다. 사실·결정 목록에 더할 것은 S10, S12 밖에 없다.

### 결정 사항
- 없음
- M7 전까지 원화 자산만 다루고 미국 자산과 옵션·선물 보유는 건드리지 않는다(사용자 결정, E110, S10).
- 미수금이 있으면 매수와 매도를 모두 멈추고 결과에 미수 금액을 담는다. 경고는 텔레그램 봇으로 보낸다(사용자 결정, E111, S12).
- 평가는 수락 권고였지만 사용자가 정한 내용이 구현과 달라 반려했다(E112).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/semantic/Architecture.md`
- `knowledge/index.md`
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Done.md`
- `knowledge/semantic/design/Allocation.md`
- `src/roboframework/allocation/__init__.py`
- `src/roboframework/allocation/costs.py`
- `src/roboframework/allocation/allocator.py`
- `tests/unit/roboframework/allocation/test_costs.py`
- `tests/unit/roboframework/allocation/test_allocator.py`

### 결과
- `roboframework.allocation`이 `TargetWeights`와 지금 보유·현금·가격·비용 모델을 받아 원화 주식의 목표 주식 수, 매매 수량, 예상 비용, 매매 뒤 현금, 미수 금액을 낸다([자금 배분 설계](../semantic/design/Allocation.md)).
- 주식 수는 내리고, 비용을 뗀 뒤 현금이 음수가 되지 않으며, 0.5%p 미만 차이는 건너뛰고, 목표 0인 원화 주식은 모두 판다. 원화가 아닌 자산과 옵션·선물 보유는 건드리지 않고, 미수금이 있으면 매매를 멈춘다.
- 남은 것: 매수를 줄일 때 남는 현금(R11, 설계 5절의 설명도 함께 고친다), 한국투자증권의 정확한 비용 기준(M3-T7), 엔진 설계 모듈 표(I23).

### 검증
- `uv run pytest`: 467 통과, 3 건너뜀(allocation 104건).
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check`: 통과.
- 평가자 퍼징 3,000건: 미수가 아니면 매매 뒤 원화 현금이 0 이상이고 현금 흐름 등식이 맞았다. 미수 94건은 결정대로 매매가 없었다.

## M2-T1 KRX·한국투자증권 Open API와 FMP Starter의 이용 조건과 제공 범위 확인

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [제품 비전의 미결정 사항](../semantic/ProductVision.md#8-미결정-사항), [외부 연결 설계](../semantic/design/Connectors.md)
- 참고 자료: 없음

### 계획
- 리드가 공개 문서를 조사해 KRX 데이터, 한국투자증권 Open API, FMP Starter의 이용 조건(개인 사용, 재배포, 화면 표시), 호출 제한, 일봉·분봉의 과거 기간과 상장폐지 종목 제공 여부를 정리한다. 조사는 백그라운드 조사 에이전트에 맡기고 리드가 1차 출처로 확인한다.
- FMP가 한국 시장과 분봉을 실제로 주는지는 사용자의 구독 키로 확인해야 하므로 사용자에게 올린다.
- 결과는 제품 비전의 미결정 사항과 시스템 구조에 반영하고, M2-T2·M2-T3의 데이터 출처를 정한다.

### 진행 기록
- 2026-12-16: PR #1을 병합한 뒤 M2를 시작했다(E97). M2의 역할을 한 번에 정했다(E98).
- 2026-12-16: 자금 배분 규칙(R8)과 검증 구간 나누기(R9)를 미루지 않는 결정으로 올렸다(E99).
- 2026-12-16: 백그라운드 조사 에이전트의 결과 중 한국투자증권 항목을 공식 저장소(커밋 f098dc7)에서 직접 맞춰 보고 시스템 구조 4.1에 적었다. 출처 결정은 R10으로 올렸다(E100).
- 2026-12-16: 사용자가 호출 횟수 분석을 요청했다(E105). 이 환경의 허용 목록에 두 포털을 더했다. KRX는 약관·서비스 목록·이용 방법·주식 명세 원문을, 한국투자증권은 포털이 해외 IP를 막아 공식 저장소의 API 설명을 `reference/api/`에 모으고, 호출 횟수 추산을 시스템 구조 4.1.1에 적었다. 리드 쓰기 범위에 `reference/**`와 참고 자료 목록을 더했다(E107).
- 2026-12-16: 사용자가 준 한국투자증권 오픈API 전체문서를 `reference/api/kis/`에 두고 시스템 구조 4.1을 고쳤다(E108).
- 2026-12-16: 사용자가 R10을 정했다(E109). 사실·결정 목록에 S8(시세 출처), S9(한국투자증권 포털 해외 차단)을 더했다. 이 작업에 쓴 참고 자료는 `reference/api/krx/`와 `reference/api/kis/` 전체다.

### 결정 사항
- 없음
- 국내 시세 출처는 R10 결정대로 한다(사용자 결정, E109, S8).
- 자금 배분 규칙(R8)과 검증 구간(R9)을 사용자가 정했다(E101, E103). 각 작업(M2-T6, M2-T4)이 따른다.
- 외부 API 문서는 `reference/api/`에 모으고 리드가 관리한다(E107).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/AutonomousRunLog.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/index.md`
- `knowledge/semantic/Facts.md`
- `projinit.toml`
- `knowledge/semantic/Architecture.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/semantic/Reference.md`
- `reference/api/krx/이용약관.md`
- `reference/api/krx/서비스목록.md`
- `reference/api/krx/이용방법.md`
- `reference/api/krx/주식명세.md`
- `reference/api/kis/국내주식시세.md`
- `reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx`
- `reference/api/kis/API목록.csv`
- `reference/api/kis/전체문서_국내주식시세발췌.md`
- `knowledge/episodic/Done.md`

### 결과
- 한국투자증권, KRX, FMP Starter의 제공 범위, 호출 한도, 이용 조건과 호출 횟수 추산이 [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처)에 있고, 원문이 `reference/api/`에 있다.
- M2-T2·M2-T3의 데이터 출처가 정해졌다(R10, S8).
- 남은 것: 한국투자증권 개인 고객의 초당 한도 수치와 이용약관 원문, FMP Starter의 한국 종목 범위는 확인하지 못해 제품 비전 미결정 사항과 시스템 구조 4.1에 남겼다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check --staged` 통과. 전체 검사는 아직 평가 중인 M2-T6 작업자 파일(`Allocation.md`가 인덱스에 없음) 때문에 `check_docs` 1건만 실패하며, 이 작업의 파일과는 관계없다.

## I22 로드맵의 M2를 다시 나누고 M3~M8 마일스톤 더하기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [제품 비전의 개발 단계](../semantic/ProductVision.md#7-개발-단계), [로드맵](../prospective/Roadmap.md)
- 참고 자료: 없음

### 계획
- 사용자가 M1이 끝나면 남은 할 일에 맞게 로드맵을 고치자고 했고, M2 하나로는 부족하니 마일스톤을 더 두자고 했다(E96). M1에서 바뀐 결정을 반영해 M2를 다시 나누고, 제품 비전의 개발 단계 3~8을 M3~M8 마일스톤으로 큰 줄기의 태스크와 함께 적는다.

### 진행 기록
- 2026-12-16: M2를 고쳤다. FMP Starter 확인을 M2-T1에 더하고, 데이터가 쌓이는 데 시간이 걸리는 분봉 수집기를 일봉 수집보다 앞에 두었다. 정책이 목표 비중만 내므로 정수 주식 수로 바꾸는 자금 배분을 더하고, 강화학습 전에 단순 정책으로 순환을 닫는 태스크를 더했다. 아직 시작하지 않은 태스크라 번호를 새로 매겼다. 옛 번호를 가리키는 곳은 외부 연결 설계의 M2-T1(이용 조건 확인)뿐이고 뜻이 같다.
- 2026-12-16: M3~M8을 제품 비전 7절의 단계 3~8로 더했다. 제품 비전 7절을 모든 단계를 마일스톤으로 적고 뒤 마일스톤의 태스크는 시작할 때 다시 나눈다고 고쳤다.

### 결정 사항
- 모든 개발 단계를 로드맵에 마일스톤으로 적고, 뒤 마일스톤의 태스크는 시작할 때 다시 나눈다(사용자 결정, E96).
- 실행 의존성을 처음 넣는 M2-T3의 완료 조건에 Docker 빌드 안의 PyPI 인증서 문제를 넣는다.

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/episodic/Done.md`

### 결과
- 로드맵에서 앱이 완성되기까지의 마일스톤 순서와 각 마일스톤의 큰 줄기를 볼 수 있다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check` 통과.

## I21 목표 비중을 여섯째 자리에서 내리도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R7에서 목표 비중을 넷째 자리가 아니라 여섯째 자리에서 내리기로 골랐다(E80). I18과 함께 `models`에 맡긴다.

### 진행 기록
- 2026-12-16: I18과 함께 `models`에 맡겼다(E82).
- 2026-12-16: `models`가 보고했다(E84). 평가자가 `test_values.py`에 넷째 자리 기대값이 남아 반려를 권고해(E88) 완료 조건 미달로 반려했다(E89).

- 2026-12-16: `models`가 다시 보고했다(E91). 맡긴 일의 검사 명령을 0.6.3으로 적은 리드의 실수를 0.6.4로 고치고 `평가: 간단`으로 맡겼다. 평가자의 수락 권고(E94)를 받아 수락했다(E95). 사실·결정 목록에 올릴 것이 없다.

### 결정 사항
- 목표 비중은 여섯째 자리(0.000001)에서 내린다(R7, E80).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/models/base.py`
- `tests/unit/roboframework/models/test_base.py`
- `tests/unit/roboframework/models/test_values.py`
- `knowledge/episodic/Done.md`

### 결과
- 목표 비중은 여섯째 자리에서 내려, 종목이 1,000개여도 한 통화 현금에 쏠리는 양이 0.001 안이다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check` 통과(작업자, 평가자가 각각 실행). `uv run pytest`에서 363개 통과, 3개 건너뜀.

## I18 목표 비중을 내릴 때 잘린 몫을 종목의 통화 현금에 넣도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R5에서 잘린 몫을 정책의 기준 통화가 아니라 각 종목의 통화 현금에 넣기로 골랐다(E78). `models` 역할에 맡겨 `decide`가 통화별 묶음으로 나눠 바꾸게 하고, 필요 없어진 설명서의 기준 통화를 뺀다.
- 같은 코드를 고치는 I21과 함께 맡긴다.

### 진행 기록
- 2026-12-16: R6, R7을 검토한 뒤 I21과 함께 `models`에 맡겼다(E81).
- 2026-12-16: `models`가 보고했다(E83). 첫 평가가 중간에 멈춰 0.6.4 규칙으로 다시 맡겼고, 평가자가 수락을 권고하면서 `float`를 가장 짧은 십진 표현으로 옮기는 방식을 올릴 결정으로 적었다(E87). 수락 전에 사용자에게 묻는다(E90).

- 2026-12-16: 사용자가 권장안대로 가장 짧은 십진 표현을 골라(E92) 수락했다(E93). 사실·결정 목록에 올릴 것이 없다. 정한 것은 투자 모델 설계 1.1과 8절에 있다.

### 결정 사항
- 잘린 몫은 각 종목의 통화 현금에 넣는다. 반올림 때문에 통화 사이에 환전이 생기지 않는다(R5, E78).
- 정책이 낸 `float` 비중은 가장 짧은 십진 표현(`repr`)으로 옮겨 셈한다(사용자 결정, E92).
- 설명서의 기준 통화를 빼 설명서 JSON은 `format_version` 1로 되돌린다. 판 2는 병합 전이라 밖에 내보낸 적이 없다.

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/models/base.py`
- `src/roboframework/models/manifest.py`
- `src/roboframework/models/manifest_json.py`
- `tests/unit/roboframework/models/test_base.py`
- `tests/unit/roboframework/models/test_manifest.py`
- `tests/unit/roboframework/models/test_manifest_json.py`
- `knowledge/episodic/Done.md`

### 결과
- 목표 비중을 내릴 때 잘린 몫은 같은 통화의 현금에만 가서, 반올림 때문에 원화와 달러 사이 환전이 생기지 않는다. 정책 설명서에 기준 통화가 필요 없다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check` 통과(작업자, 평가자가 각각 실행). `uv run pytest`에서 363개 통과, 3개 건너뜀. 평가자가 입력 20,000개 퍼즈로 늘 유효함을 확인했다.

## I16 ProjInit 0.6.4로 올리고 체크리스트로 선호 여부 정하기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [ProjInit 0.6.4 기대 개선점](../prospective/ProjInitChecklist.md), [작업 관리 규칙의 ProjInit 버전 올리기](../procedural/TaskRule.md#49-projinit-버전-올리기)
- 참고 자료: 없음

### 계획
- 사용자가 0.6.4가 나왔다며 올리고 체크리스트로 선호 여부를 정하자고 했다(E85). `projinit upgrade`로 올리고, 다시 쓰인 공통 파일로 체크리스트의 14개 항목을 확인한 뒤, 반영되지 않은 항목 가운데 리드가 지킬 수 있는 것을 사용자에게 하나씩 묻는다(S5).

### 진행 기록
- 2026-12-16: 작업자의 I18, I21 파일이 커밋되지 않아 별도 작업 폴더에서 0.6.3에서 0.6.4로 올렸다. 팀 규칙, 작업 관리 규칙 4.10, 검증 도구, 팀 skill과 작업자·평가자 칸 정의가 바뀌었다.
- 2026-12-16: 체크리스트를 확인했다. 반영 9개, 일부 4개, 없음 1개(C14)다. 선호 후보는 C5 하나다.

- 2026-12-16: 사용자가 C5를 선호로 올리기로 해(E86) 사실·결정 목록에 S6으로 올렸다. 나머지 일부 반영 항목(C4, C8, C11)과 C14는 다음 ProjInit 버전에 기대한다.

### 결정 사항
- 없음
- 맡긴 뒤 목표나 범위가 바뀌면 작업자에게 바로 알리고 옛 일로 낸 보고는 평가에 넘기지 않는다(사용자 결정, E86, S6).

### 변경 파일
- `projinit.toml`
- `.claude/`, `.githooks/`, `.github/`의 공통 파일
- `knowledge/procedural/TaskRule.md`
- `knowledge/procedural/TeamRule.md`
- `knowledge/procedural/VerificationTools.md`
- `knowledge/prospective/ProjInitChecklist.md`
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/Facts.md`
- `knowledge/episodic/Done.md`

### 결과
- 공통 규칙이 0.6.4가 되어 M1 분업 분석의 문제 대부분을 규칙이 막는다. 규칙에 없는 C5는 선호 S6으로 지킨다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check` 통과.

## I15 ProjInit 0.6.4 기대 개선점 체크리스트 만들기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [팀 규칙](../procedural/TeamRule.md), [사건 기록 M1](Events-M1.md)
- 참고 자료: 없음

### 계획
- 사용자가 M1 분업 분석을 바탕으로 ProjInit을 고치고 있어, 0.6.4가 나오면 그 버전을 보고 개선안을 선호로 올릴지 정하기로 했다(E77). 분석에서 나온 문제를 0.6.4에 기대하는 개선점으로 정리해 둔다.

### 진행 기록
- 2026-12-16: M1 사건 기록(E16~E76)에서 분업 문제를 찾아 팀 구성, 맡기기, 결정 미루기, 평가와 반려, 커밋과 기록의 14개 항목으로 정리했다. 항목마다 근거 사건, 확인할 공통 파일의 절, 리드가 선호로 대신 지킬 수 있는지를 적었다. 0.6.3에서 이미 고쳐진 것은 따로 적었다.
- 2026-12-16: 0.6.4가 나오면 할 일을 I16으로 등록하고, 판단 방법을 사실·결정 목록에 올렸다(S5).

### 결정 사항
- 개선안을 선호로 올릴지는 ProjInit 0.6.4를 본 뒤 체크리스트로 정한다(사용자 결정, E77).

### 변경 파일
- `knowledge/prospective/ProjInitChecklist.md`
- `knowledge/prospective/Issue.md`
- `knowledge/index.md`
- `knowledge/semantic/Facts.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/episodic/Done.md`

### 결과
- 0.6.4로 올릴 때 항목마다 반영 여부를 적어 선호 후보를 고를 수 있다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check` 통과.

## I13 매매 정책의 `float` 비중을 공개 메서드가 `Decimal`로 바꾸도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R3에서 정책 구현은 `float` 비중을 내고 공개 메서드가 `Decimal`로 바꾸기로 골랐고(E71), R4에서 종목과 현금 비중을 한 매핑으로 돌려주는 모양을 그대로 두기로 했다(E72). `models` 역할에 맡겨 `decide`가 모든 정책에 같은 규칙으로 바꾸게 하고 설계와 테스트를 맞춘다.
- 남는 몫을 받을 통화는 설명서의 기준 통화, 허용 오차는 0.000001, 자릿수는 넷째 자리로 잠정 결정하고 검토 대기 목록에 남긴다.
- M1 PR이 병합되지 않았으므로 같은 브랜치에서 한다.

### 진행 기록
- 2026-12-16: R4 검토 뒤 바로 시작해 `models`에 맡겼다(E73).

- 2026-12-16: `models`가 보고했다(E74). `_decide`는 `float` 매핑을 돌려주고, `decide`가 허용 오차 검사, 작은 음수 0으로 맞추기, 기준 통화를 뺀 칸의 넷째 자리 내림, 기준 통화 현금에 나머지 넣기를 한 뒤 `TargetWeights`로 다시 검사한다. 설명서에 정책만 갖는 `base_currency`를 더하고, 설계 7.1의 규칙에 따라 설명서 JSON의 `format_version`을 2로 올려 판 1을 읽지 않게 했다. 저장소에 판 1 설명서 파일은 없다.
- 2026-12-16: 평가자의 수락 권고(E75)를 받아 수락했다(E76). 기준 통화, 허용 오차, 자릿수를 검토 대기 R5~R7로 남겼다. 판 1을 읽지 않는 것은 내보낸 파일이 없어 검토에 올리지 않았다. 사실·결정 목록에 올릴 것이 없다. 정한 것은 투자 모델 설계에 있다.

### 결정 사항
- 매매 정책 구현은 종목과 통화별 현금 비중을 한 `float` 매핑으로 돌려주고, 공개 메서드 `decide`가 모든 정책에 같은 규칙으로 `Decimal`로 바꾼다(R3, E71, R4, E72).
- 남는 몫은 정책 설명서의 기준 통화 현금에 넣는다(잠정, R5).
- 비중 합의 허용 오차는 0.000001이다(잠정, R6).
- 비중은 넷째 자리에서 내린다(잠정, R7).
- 설명서 JSON은 `format_version` 2이고 판 1은 읽지 않는다.

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/models/base.py`
- `src/roboframework/models/manifest.py`
- `src/roboframework/models/manifest_json.py`
- `tests/unit/roboframework/models/test_base.py`
- `tests/unit/roboframework/models/test_manifest.py`
- `tests/unit/roboframework/models/test_manifest_json.py`
- `knowledge/episodic/Done.md`

### 결과
- 정책 구현은 softmax 같은 `float` 결과를 그대로 돌려주면 되고, 반올림과 합 맞추기는 모든 정책에 같은 규칙으로 바깥의 공개 메서드가 한다. 규칙을 어긴 결과는 `ModelError`로 막힌다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check` 통과(작업자, 평가자, 리드가 각각 실행). `uv run pytest`에서 367개 통과, 3개 건너뜀.

## I9 목표 비중을 매수만(0 이상) 허용하도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R1에서 목표 비중을 매수만 허용하기로 골랐다(E61). `models` 역할에 맡겨 `TargetWeights`의 검사를 종목마다 0 이상 1 이하, 합 1 이하로 좁히고 설계 문서와 테스트를 맞춘다.
- 정책 구현이 softmax처럼 합이 1인 `float` 비중을 `Decimal`로 바꿀 때 반올림으로 합이 1을 넘지 않게 하는 방법을 설계 1.1에 적는다.
- 사용자가 바로 처리하라고 했다(E62). M1 PR이 병합되지 않았으므로 같은 브랜치에서 한다.

### 진행 기록
- 2026-12-16: `models`에 맡겼다(E63).
- 2026-12-16: 사용자가 현금을 무위험 자산으로 보고 원화와 달러 현금을 따로 목표 비중의 항목으로 적기로 정해(E64), 맡긴 일에 통화별 현금 비중과 합이 정확히 1이라는 조건을 더했다(E65).
- 2026-12-16: `models`가 처음 맡긴 범위(매수만, 합 1 이하)로 보고했다(E66). 맡긴 일이 바뀐 뒤라 평가에 넘기지 않고 같은 작업자에게 바뀐 맡긴 일을 이어 하게 했다.

- 2026-12-16: `models`가 바뀐 맡긴 일로 다시 보고했다(E67). `TargetWeights`에 통화별 현금 비중 `cash`를 더하고, 종목과 현금 비중이 모두 0 이상 1 이하이며 합이 정확히 1이게 했다. 정책이 현금 비중을 내려면 `decide`를 고쳐야 해서, 맡긴 범위에 없던 `base.py`에서 `_decide`가 종목과 현금 비중을 한 매핑으로 돌려주게 바꿨다.
- 2026-12-16: 평가자의 수락 권고(E68)를 받아 수락했다(E69). `_decide`의 반환 모양은 새 인터페이스라 검토 대기 R4로 남겼다. 설계 1.1의 내림 방법은 내린 칸 수 × 0.0001만큼 남는 몫을 받는 현금이 커질 수 있어, 종목이 아주 많은 정책을 만들 때(M2) 자릿수를 다시 본다. 사실·결정 목록에 올릴 것이 없다. 정한 것은 투자 모델 설계에 있다.

### 결정 사항
- 목표 비중은 종목마다 0 이상 1 이하, 합이 1 이하다. 매도 포지션을 내지 않는다(R1, E61).
- 현금은 원화와 달러를 따로 목표 비중의 항목으로 적고, 종목 비중과 현금 비중의 합은 정확히 1이다(사용자 결정, E64).
- 정책 구현의 `_decide`는 종목과 통화별 현금 비중을 한 매핑으로 돌려준다(잠정, R4).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/models/values.py`
- `src/roboframework/models/base.py`
- `tests/unit/roboframework/models/test_values.py`
- `tests/unit/roboframework/models/test_base.py`
- `knowledge/episodic/Done.md`

### 결과
- 매매 정책은 매도 포지션을 낼 수 없고, 목표 비중은 종목과 원화·달러 현금을 더해 정확히 1이다. softmax에 현금 칸을 넣은 결과를 설계 1.1의 방법으로 바꾸면 그대로 목표 비중이 된다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check` 통과(작업자, 평가자, 리드가 각각 실행). `uv run pytest`에서 349개 통과, 3개 건너뜀.
