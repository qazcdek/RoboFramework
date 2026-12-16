# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M2-T4 진화가 볼 수 없는 검증 구간을 둔 백테스팅 환경

- 시작일: 2026-12-16
- 근거 문서: [검토 대기 목록의 R9](../prospective/ReviewQueue.md), [시스템 구조](../semantic/Architecture.md), [자금 배분 설계](../semantic/design/Allocation.md)
- 참고 자료: 없음

### 계획
- 사용자가 쓸 만한 오픈소스 백테스트가 있는지 먼저 보라고 했다(E117). 리드가 조사 에이전트로 후보의 라이선스, 유지보수, 목표 비중 리밸런싱, 분봉, 강화학습 연동, 속도를 조사하고, 라이브러리를 엔진으로 쓸지, 일부만 쓸지, 얇은 루프를 직접 만들지 사용자에게 올린다.
- 정해지면 R9(홀드아웃)와 R12(저장 구조) 결정을 따라 backtest 역할에 맡긴다.

### 진행 기록
- 2026-12-16: 오픈소스 조사를 시작했다(E117).
- 2026-12-16: 사용자가 백테스트를 직접 만들고 WorldQuant BRAIN의 지표를 빌려 쓰기로 정했다(E118, S13). 조사 범위를 BRAIN 지표의 정의, 이용 조건, 지표 라이브러리로 바꿨다.
- 2026-12-16: 조사 결과를 받았다. BRAIN 공식 문서·약관과 관련 논문은 로그인과 네트워크 제한으로 읽지 못해, 정의는 서로 일치하는 공개 2차 자료(GitHub 정리글, API 클라이언트 코드)에 기댄다. Fitness = Sharpe × √(|Returns| ÷ max(Turnover, 0.125)), Returns = 연환산 PnL ÷ (장부/2), Margin = PnL ÷ 거래 금액, 합격 기준(delay-1) Sharpe 1.25·Fitness 1.0·Turnover 1~70%·한 종목 10% 미만이 공통으로 나온다. Turnover 분모, Margin 단위, 연환산 계수는 확인하지 못했다. 매수만 하는 정책은 Returns·Turnover·Drawdown 분모를 NAV로 바꾸고 지수 대비 지표와 잔차 상관을 더해야 하므로 지표 정의를 사용자에게 바로 물었다(E119). 지표 라이브러리는 empyrical-reloaded(Apache-2.0)가 가볍고 활발해 검산용으로 알맞고, Fitness·Margin·상관·부분 유니버스 검사는 어느 라이브러리에도 없다. 백테스트 라이브러리 가운데 backtrader·backtesting.py·pysystemtrade는 GPL·AGPL, vectorbt·PyBroker는 Commons Clause, nautilus_trader v2는 Python 3.12를 지원하지 않는다.
- 2026-12-16: 저장소가 필요 없는 성과 지표를 먼저 backtest에 맡겼다(E136).
- 2026-12-16: 지표 보고가 평가에서 수락 권고를 받았고(E141, E143) 올릴 결정을 사용자에게 물어 답을 기다린다(E144).
- 2026-12-16: 사용자 결정(E159)을 받아 지표를 수락했다(E161). 남은 일은 백테스트 실행기와 홀드아웃 잠금, 작은 종목군 검사다.
- 2026-12-16: 남은 일을 backtest에 맡겼다(E163).
- 2026-12-16: 실행기와 홀드아웃 잠금의 보고를 받아(E168) 평가에 맡겼다. 리드가 실제 시세로 확인하니 배율 추정이 카카오 5:1 분할을 4.98로 냈다(E172).
- 2026-12-16: 평가에서 잠긴 시세가 예외로 새는 것이 나와 배율 오류와 함께 반려했다(E175, E176).
- 2026-12-16: 고친 보고가 수락 권고를 받고(E178, E181) 사용자 결정(E184)을 받아 수락했다(E185). 남은 일은 일봉 저장소를 `DailyMarketData`로 잇는 구현이고, 일봉 저장소가 수락된 뒤 맡긴다. 평가자의 권장 사항은 I30으로 등록했다.

### 결정 사항
- 없음
- 백테스트 엔진은 직접 만들고 성과 지표는 WorldQuant BRAIN의 정의를 빌린다(사용자 결정, E118, S13).
- 지표 묶음과 정의는 권장안대로 한다(사용자 결정, E120, S14).
- Turnover는 거래를 얼마나 많이 하는지이고 높을수록 나쁘다(비용). Fitness에서 분모에 들어가 높을수록 Fitness를 낮춘다. 백테스트 설계 문서와 결과 설명에 이 방향을 적는다(사용자 결정, E121).
- Turnover의 거래 금액은 매수와 매도의 평균이고, 채택 전략과의 상관은 베타 없이 지수 수익률을 그대로 뺀다. 지표 모듈의 공개 인터페이스를 확정한다(사용자 결정, E159).
- 실행기의 체결 방식, 상장폐지 평가, 잠금 범위와 시도 세기, 배율 규칙과 2020-01-02 시작, 공개 인터페이스와 장부 형식을 확정한다(사용자 결정, E184).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/design/Backtest.md`
- `knowledge/index.md`
- `src/roboframework/backtest/__init__.py`
- `src/roboframework/backtest/metrics.py`
- `tests/unit/roboframework/backtest/test_metrics.py`
- `src/roboframework/backtest/market_data.py`
- `src/roboframework/backtest/runner.py`
- `src/roboframework/backtest/splits.py`
- `src/roboframework/backtest/holdout.py`
- `tests/unit/roboframework/backtest/conftest.py`
- `tests/unit/roboframework/backtest/test_market_data.py`
- `tests/unit/roboframework/backtest/test_runner.py`
- `tests/unit/roboframework/backtest/test_splits.py`
- `tests/unit/roboframework/backtest/test_holdout.py`
- `knowledge/prospective/Issue.md`

## M2-T2 국내 분봉을 매일 쌓는 수집기

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처), [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [검토 대기 목록의 R10·R12](../prospective/ReviewQueue.md)
- 참고 자료: `reference/api/kis/전체문서_국내주식시세발췌.md`, `reference/api/kis/API목록.csv`, `reference/api/kis/국내주식시세.md`

### 계획
- 네 역할로 나눈다. engine이 실행 의존성(pyarrow)과 검산용 개발 의존성(empyrical-reloaded)을 먼저 더한다. 그동안 connectors가 한국투자증권 시장 데이터 구현(1분봉, 종목 목록, 토큰 보관, 호출 간격)을 만든다.
- engine이 끝나면 data가 Parquet 저장소(분봉, 수집 기록)와 분봉 수집기(하루 받기, 빠진 날 찾기, 처음 1년 받기)를 만들고, infra가 Docker 빌드에서 실행 의존성을 받게 고친다(I22의 인증서 문제).
- 매일 정해진 때 도는 서비스는 수집기와 한국투자증권 구현이 생긴 뒤 infra에 맡긴다.

### 진행 기록
- 2026-12-16: 사용자가 R12를 정했다(E122, S15). connectors와 data가 `reference/api/**`를 읽게 했다.
- 2026-12-16: engine과 connectors에 맡겼다(E124, E125). engine 의존성을 수락했다(E126~E128). 작업자와 평가자의 `projinit check` 명령은 auto mode 분류기에 막혀, 리드가 전체 검사를 돌려 통과를 확인했다.
- 2026-12-16: connectors의 한국투자증권 시세 구현을 사용자 결정(E131)을 받아 수락했다(E129~E132). 사용자가 작업 환경을 로컬 Claude Code로 옮기기로 해, data·infra·backtest는 로컬에서 맡긴다. 마스터 파일 형식 출처를 참고 자료 `reference/api/kis/종목마스터파일.md`로 넣었다.
- 2026-12-16: 로컬로 옮겨 해외 IP에서 막혔던 것을 다시 시도했다(E133). 한국투자증권 포털은 열려 공식 호출 한도와 고객 약관 원문을 확인했고(S17), 호출 간격 기본값이 한도를 넘어 I25로 고친다. API 서버는 연결된다.
- 2026-12-16: 종목 마스터 파일 서버는 이 컴퓨터에서도 받지 못했다. TCP 연결은 되지만 HTTPS와 HTTP 모두 응답이 없다. 두 주소, 다른 TLS 설정, Python으로도 같았다. 이 네트워크의 방화벽 때문인지 서버 문제인지는 모른다. 그래서 I24의 마스터 파일 칸 위치는 아직 확인하지 못했고, 나머지 둘은 실전 앱키가 있어야 확인한다.
- 2026-12-16: FMP 가격 페이지는 자동으로 읽는 것을 거부해(403) 확인하지 못했다.
- 2026-12-16: data에 분봉 저장소와 수집기를 맡겼다(E135).
- 2026-12-16: data의 보고를 완료 조건 미달로 반려했고(E142, E145, E146) 고친 보고를 받아 다시 평가에 맡겼다(E147). 연속 실패 때 멈추는 장치는 I27로 등록했다.
- 2026-12-16: 다시 한 평가에서 수락 권고를 받고(E149) 사용자 결정(E158)을 받아 수락했다(E160). 남은 일은 Docker 빌드 수정(이 컴퓨터에 Docker가 없어 확인하지 못함), I27, 매일 도는 서비스다.

### 결정 사항
- 없음
- 한국투자증권 시세 구현의 공개 인터페이스를 그대로 받고, 종목 목록은 주식과 ETF만, 락 구분과 분할 비율은 M2-T3에서 별도 메서드로 낸다(사용자 결정, E131, S16).
- 분봉 저장 형식과 공개 인터페이스를 확정하고, 거래일은 기준 종목의 일봉으로 판단한다(사용자 결정, E158).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Facts.md`
- `projinit.toml`
- `pyproject.toml`
- `uv.lock`
- `knowledge/semantic/design/Engine.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `knowledge/semantic/Reference.md`
- `reference/api/kis/종목마스터파일.md`
- `reference/api/kis/호출유량안내.md`
- `reference/api/kis/이용약관_고객.md`
- `knowledge/semantic/Architecture.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/prospective/Issue.md`
- `knowledge/semantic/design/Data.md`
- `knowledge/index.md`
- `src/roboframework/collector/__init__.py`
- `src/roboframework/collector/minute_bars.py`
- `src/roboframework/storage/__init__.py`
- `src/roboframework/storage/collection_log.py`
- `src/roboframework/storage/files.py`
- `src/roboframework/storage/minute_bars.py`
- `tests/unit/roboframework/collector/test_minute_collector.py`
- `tests/unit/roboframework/storage/test_collection_log.py`
- `tests/unit/roboframework/storage/test_files.py`
- `tests/unit/roboframework/storage/test_minute_bars.py`

## M2-T3 국내 일별 시세 수집과 Parquet 저장

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처), [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [검토 대기 목록의 R10·R12](../prospective/ReviewQueue.md)
- 참고 자료: `reference/api/data-go-kr/금융위원회_시세정보.md`, `reference/api/krx/주식명세.md`, `reference/api/krx/호출주소와샘플응답.md`, `reference/api/krx/이용약관.md`, `reference/api/kis/전체문서_국내주식시세발췌.md`

### 계획
- connectors가 KRX 원주가 일봉과, 한국투자증권 일봉의 락 구분·분할 비율을 주는 구현을 먼저 만든다. 저장 형식과 관계없는 일이라 M2-T2의 답(E150)을 기다리지 않는다.
- M2-T2의 저장 형식이 정해지면 data가 일봉 저장소와 수집기를 만든다.

### 진행 기록
- 2026-12-16: KRX 포털의 공개 샘플로 호출 주소와 ETF 응답 필드를 확인해 참고 자료에 넣었다. 인증키로 부른 실제 응답은 확인하지 못했다.
- 2026-12-16: connectors에 맡겼다(E156).
- 2026-12-16: 일봉 저장소를 data에 맡겼다(E162).
- 2026-12-16: 사용자가 원주가 일봉의 출처를 공공데이터포털로 바꿨다(E164). KRX 공지(2027-01-29 종료)와 공공데이터포털 명세를 확인해 참고 자료에 넣고 connectors에 다시 맡겼다(E166). 인증키로 부른 실제 응답은 확인하지 못했다.
- 2026-12-16: data의 일봉 저장소가 평가에서 수락 권고를 받았고(E167, E170), connectors의 원주가 일봉 보고를 받았다(E169).
- 2026-12-16: 사용자의 키로 실제 응답을 확인하고(E172) 고칠 일을 I28로 두 역할에 맡겼다(E173, E174). 저장 형식의 확정은 상장주식수를 더한 뒤 사용자에게 묻는다.

### 결정 사항
- 없음
- 원주가 일봉은 KRX Open API 대신 공공데이터포털의 금융위원회 시세정보에서 받는다(사용자 결정, E164, S20).
- KRX 약관 제11조 ③에 걸려, 종료 전에 KRX에서 2010~2019년 자료를 받아 두지 않는다.

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Reference.md`
- `reference/api/krx/호출주소와샘플응답.md`
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/Architecture.md`
- `knowledge/semantic/ProductVision.md`
- `reference/api/data-go-kr/금융위원회_시세정보.md`
- `reference/api/krx/공공데이터포털 오픈API 이용 안내.pdf`
- `.env.example`
- `projinit.toml`
- `knowledge/prospective/Issue.md`
- `reference/api/kis/실제응답확인.md`

## I28 분봉을 애프터마켓이 끝나는 20시까지 받게 고치기

- 시작일: 2026-12-16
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

### 결정 사항
- 없음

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
