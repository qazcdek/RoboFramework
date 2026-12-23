# 완료 보관 M2 얇은 전략 순환

이 문서는 닫힌 마일스톤 M2의 완료 기록과, M2를 닫을 때 완료 문서에 있던 이슈의 완료 기록을 보관한다. 아직 닫히지 않은 마일스톤의 기록은 [완료](Done.md)에 있다.

## M2-T13 주기적으로 알파와 모델을 탐색하는 숙제와, 4주마다 숙제를 점검해 고치는 자기개선 순환

- 시작일: 2026-12-21
- 완료일: 2026-12-23
- 근거 문서: [제품 비전](../semantic/ProductVision.md), [실험 설계](../semantic/design/Experiments.md), [투자 모델 설계](../semantic/design/Models.md) 13절
- 참고 자료: `reference/research/공개알파목록.md`
- 관련 이슈: 없음

### 계획
- 사용자가 정한 대로(E692, S38) 매주 알파 검사 한 번과 모델 변형 실험 셋을 숙제로 저절로 돌리고, 4주마다 숙제 결과를 점검해 숙제 자체를 고친다.
- 먼저 설계 문서를 쓴다: 숙제의 계획 파일(무엇을 몇 개, 후보를 어디서 만드는지), 알파 후보 만들기(공개 알파 목록, 식 변형), 모델 변형 만들기(지금 가장 나은 실험에서 하이퍼파라미터·구조·통계량 조합 변형), 탐색(E690)과의 관계, 시도 세기와 홀드아웃(E310)을 지키는 방법, 결과 요약, 4주 점검 보고(무엇이 나아졌는지, 숙제가 정체되었는지 진단)와 숙제 계획을 고치는 방법, 컴퓨터 사용 시간(수집과 겹치지 않게).
- 4주 점검에서 숙제를 고도화하는 진단은 지금은 규칙(정체를 재는 지표)과 사람의 검토로 하고, M5의 에이전트(Gemini)가 생기면 에이전트가 진단해 새 숙제를 낸다.
- 그다음 역할에 나눠 만든다: 후보 만들기(models), 숙제 실행과 기록(backtest), 주기 실행 서비스(infra).

### 진행 기록
- 2026-12-21: 사용자가 정해(E692) 시작했다.
- 2026-12-21: 제품 비전의 전략 순환에 끝나지 않는 숙제의 원칙을 적었다. 설계 문서를 backtest에 맡겼다(E693).
- 2026-12-21: backtest가 설계를 쓰고(E694) 알파 숙제의 고도화가 빠져 반려되었다가(E695, E696) 단계 1~4를 더해 고쳤다(E697). 평가자가 수락 권고하고(E698) 사용자가 결정 넷을 정해(E699) 수락했다(E700). 후보 만들기를 models에, 계획·실행·명령을 backtest에 맡겼다(E701).
- 2026-12-22: models가 후보 만들기를(E702), backtest가 숙제의 계획·실행·점검과 명령을 만들었다(E703). 평가자가 둘 다 수락 권고하고(E704) 사용자가 더해진 인자를 확정해(E705) 수락했다(E706). 서비스를 infra에, 실제 후보 만들기와 이어지는 테스트를 backtest에 맡겼다(E707).
- 2026-12-22: infra가 주말 숙제 서비스를 만들어(E716) 평가자가 수락 권고하고(E717) 사용자가 모양을 확정해(E719) 수락했다(E720). 리드가 `.env`를 채우고 손으로 한 번 돌려 본 뒤 켠다.
- 2026-12-22: 리드가 첫 계획 파일(판 1, 5일 예측, 바탕 `h5_linear_a2`)을 넣고 2026-W52의 숙제를 정했다(알파 검사 하나 10개, 알파 실험 칸 하나, 변형 둘: 검증 길이 126→189, 변동성 창 20→15). `.env`에 숙제 변수를 넣고, 읽기 전용 데이터 폴더를 확인하려고 이번 주 숙제를 컨테이너 안에서 손으로 돌리기 시작했다.
- 2026-12-22: **첫 숙제(2026-W52)** 를 컨테이너에서 손으로 돌렸다. 읽기 전용 데이터 폴더로 끝까지 돌았고, 검사 2번(후보 265개 더해 M 552)과 실험 셋(시도 26~28번, 각 9~10분)을 했다. 1위가 시도 26번으로 바뀌었다(비교 기간 비용 후 +23.6%, 조정 샤프 2.25). 그러나 알파 칸이 고른 알파는 기본 지표를 빼면 문턱을 넘지 않아, 통과 판정의 결함을 I64로 올렸다(E728). 시도 26번은 가설로 둔다.

### 결정 사항
- 매주 알파 검사 한 번과 모델 변형 실험 셋을 숙제로 돌리고, 4주마다 숙제를 점검해 고친다(사용자 결정, E692).
- 매주 실험 셋의 첫 칸은 알파를 더한 실험이다. 4주 점검의 계획 고침은 사람이 확인해야 새 판이 된다. 알파 숙제는 단계 1~4로 고도화하고 내려가지 않는다. `homework/` 저장 구조와 명령, 서비스, 역할별 함수를 확정한다(사용자 결정, E699).
- 숙제의 세부 값은 잠정 결정이다(R38).
- 후보 만들기의 `overlaps`, `PastAlpha`, `answer_days`, `limit_days`, `alpha_key`와 새 계열이 생기면 `screening.levels`를 더하는 것을 확정한다(사용자 결정, E705).
- 후보 만들기와 실행의 세부는 잠정 결정이다(R39).
- 숙제 서비스 `run homework`, `status`의 숙제 절, `compose.homework.yaml`, 새 환경 변수 셋, `service/state.json`·`service.lock`을 확정한다(사용자 결정, E719).
- 서비스의 세부는 잠정 결정이다(R42).

### 변경 파일
- `knowledge/prospective/Roadmap.md`, `knowledge/semantic/Facts.md`, `knowledge/episodic/Ongoing.md`, `knowledge/episodic/Events-M2.md`

### 결과
- 주말 창의 주 회차 숙제(알파 검사 하나와 실험 셋, 계획 판, 4주 점검 틀)와 숙제 서비스, 일회성 예약(`book homework --at`, 회차 `<주>-B<n>`)을 만들었다(E813~E819).
- 첫 예약 회차 `2026-W52-B1`이 2026-12-23 13:30에 사람 손 없이 시작해 14:18에 할 일 4개를 모두 마쳤다. 검사 후보 265개(누적 817개, 강한 알파 2개), 실험 시도 30~32번이 더해졌고 연구 설정 v4의 1위가 시도 32번(adjusted Sharpe 2.17, 우연 기준은 넘지 못함)이 됐다(E821).
- 첫 4주 점검은 M3에서 확인한다(E812).

### 검증
- 평가자가 예약 숙제를 수락 권고했다(E818). 서비스 로그와 `status`에서 예약 시작·끝과 할 일 4/4개 끝남을 확인했다.

## M2-T4 진화가 볼 수 없는 검증 구간을 둔 백테스팅 환경

- 시작일: 2026-12-16
- 완료일: 2026-12-23
- 근거 문서: [검토 대기 목록의 R9](../prospective/ReviewQueue.md), [시스템 구조](../semantic/Architecture.md), [자금 배분 설계](../semantic/design/Allocation.md)
- 참고 자료: `reference/api/kis/실제응답확인.md`
- 관련 이슈: I30, I31, I34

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
- 2026-12-16: 실제 조회로 리츠를 가릴 증권그룹과 KOSPI 일별 종가를 한국투자증권에서 받을 수 있음을 확인했다. 종목군은 증권그룹 `ST`(주권)만 남겨 리츠, 인프라펀드 등을 뺀다. 일봉 저장소 연결과 I30, I34를 backtest에, I31을 engine에 맡겼다(E196, E197).
- 2026-12-16: I31의 엔진 설계 설명을 수락했다(E201~E203). 통계량 모듈과 일봉 수집기는 만들어진 뒤 모듈 표에 더한다.
- 2026-12-16: 저장소 연결과 I30, I34의 보고가 수락 권고를 받아(E211, E217) 사용자 결정(E229)을 받고 수락했다(E233). 커밋은 data의 저장소와 함께 한다.
- 2026-12-16: 일봉 저장소 연결을 data의 저장소와 함께 커밋했다.

### 결정 사항
- 없음
- 백테스트 엔진은 직접 만들고 성과 지표는 WorldQuant BRAIN의 정의를 빌린다(사용자 결정, E118, S13).
- 지표 묶음과 정의는 권장안대로 한다(사용자 결정, E120, S14).
- Turnover는 거래를 얼마나 많이 하는지이고 높을수록 나쁘다(비용). Fitness에서 분모에 들어가 높을수록 Fitness를 낮춘다. 백테스트 설계 문서와 결과 설명에 이 방향을 적는다(사용자 결정, E121).
- Turnover의 거래 금액은 매수와 매도의 평균이고, 채택 전략과의 상관은 베타 없이 지수 수익률을 그대로 뺀다. 지표 모듈의 공개 인터페이스를 확정한다(사용자 결정, E159).
- 실행기의 체결 방식, 상장폐지 평가, 잠금 범위와 시도 세기, 배율 규칙과 2020-01-02 시작, 공개 인터페이스와 장부 형식을 확정한다(사용자 결정, E184).
- 일봉 저장소를 잇는 시세 입력의 공개 인터페이스와 빠진 자료의 처리를 확정한다(사용자 결정, E229).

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
- `knowledge/semantic/design/Engine.md`
- `src/roboframework/backtest/stored_data.py`
- `tests/unit/roboframework/backtest/test_stored_data.py`

### 결과
- 직접 만든 일 단위 백테스트 실행기, BRAIN식 지표, 홀드아웃 잠금(장부, 분기 3번, 새 프로세스 평가), 일봉 저장소 연결, 무작위 체결 모델(삼각·균등 분포, 씨앗 여럿 평균, E799)을 갖췄다. 연구 설정 v4부터 삼각 분포·씨앗 5로 평가한다(E809).

### 검증
- 단계마다 평가자가 다시 돌린 `projinit check`가 통과했다. 체결 모델은 미래 정보를 쓰지 않음을 평가자가 확인했다(E808).

## M2-T2 국내 분봉을 매일 쌓는 수집기

- 시작일: 2026-12-16
- 완료일: 2026-12-23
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
- 2026-12-17: 거부된 토큰을 버리고 다시 받기(I36)와 거래량이 0인 분봉(I41)을 고쳐 수락했다(E449). 토큰 거부로 보는 코드 셋(`EGW00121`, `EGW00122`, `EGW00123`)은 추정이다. 매일 도는 수집 서비스를 infra에 맡겼다(E447). 이 컴퓨터에 Docker가 없어 Docker 없이도 돌게 한다.
- 2026-12-17: 날마다 시세를 받는 수집 서비스를 수락했다(E489, E492). 테마·업종 파일은 날마다 12시, 일봉은 평일 13시, 1분봉(기본은 꺼짐)은 평일 20시 30분에 받는다. 무작위로 켜고 끄는 모의에서 놓친 날이 없었다. 실제 서버와 컨테이너로는 아직 돌려 보지 않았다.
- 2026-12-17: 수집, 학습, 추론, 실험을 Ubuntu와 NVIDIA GPU의 컨테이너로 돌리는 구성을 맡겼다(E496).
- 2026-12-17: 수집 서비스가 국내 상장 ETF의 구성을 날마다 12시에 받게 한 것을 수락했다(E519). 실제 서버와 컨테이너로는 아직 돌려 보지 않았다.
- 2026-12-17: 환경을 확인하는 `deploy/setup.sh`와 다른 컴퓨터로 옮기는 절차(`Deploy.md` 9절, 10절)를 수락했다(E524). Mac에서는 실제로 돌려 봤고 Ubuntu에서는 가짜 명령으로만 시험했다.
- 2026-12-20: Ubuntu에서 수집 구성(`deploy/compose.collection.yaml`)을 처음 실제로 띄웠다(E530). `.env`에 `ROBOFRAMEWORK_COLLECTION_USER=1000:1000`을 더했고, 이미지 빌드와 healthy까지 되었으며 `status`가 테마·업종 파일 4개를 받은 것을 보였다. 2026-12-18의 테마·업종 파일은 빠졌다.
- 2026-12-20: 사용자가 M2를 Ubuntu에서 이어서 하라고 해(E534) 자율 실행을 다시 켜고, 남은 일을 infra에 다시 맡겼다(E535). 1분봉은 나중에 켠다(E536). 리드가 이 컴퓨터에서 `choose_device`로 PyTorch와 XGBoost 모두 CUDA를 쓰는 것과 RTX 5070 Ti에서 행렬 곱이 도는 것을 확인했다(I45의 일부. 모델 학습과 추론은 아직).
- 2026-12-20: infra가 이미지 둘(수집 0.3GB, GPU 6.2GB), `gpu-check`, 실험 구성(`compose.experiments.yaml`), `setup.sh install`, ETF를 5분 뒤 다시 묻기를 보고하고(E541) 평가자가 수락 권고했다(E542). 사용자가 다시 묻기의 예외와 새 모양을 확정해(E545) 수락했다(E547). 남은 확인: 컴퓨터를 실제로 다시 켜 수집이 이어지는지, 진짜 데이터로 실험을 컨테이너에서 끝까지 돌리는 것(`Deploy.md` 11절). 실험과 컨테이너의 경로를 `setup.sh`가 채우는 일은 I55로 올렸다.
- 2026-12-20: 리드가 전체 검사에서 포인터 14건 실패를 찾아 수락을 바로잡고 돌려보냈다(E549). infra가 9건을 고치고 남은 5건을 막힘으로 올려(E550), 리드가 아래 포인터 확인 줄을 적었다. 원래 `@doc`이 있던 통합 테스트 심볼에 `Deploy.md` 7.2절이 문서 쪽 포인터를 새로 단 것이고 동작은 같다.
- 포인터 확인: knowledge/semantic/design/Deploy.md → tests/integration/test_compose.py#run_docker: 7.2절이 통합 테스트의 도움 함수를 가리키게 함(E549), 동작은 같음
- 포인터 확인: knowledge/semantic/design/Deploy.md → tests/integration/test_compose.py#ComposeProject: 7.2절이 통합 테스트의 도움 함수를 가리키게 함(E549), 동작은 같음
- 포인터 확인: knowledge/semantic/design/Deploy.md → tests/integration/test_compose.py#compose_project: 7.2절이 통합 테스트의 도움 함수를 가리키게 함(E549), 동작은 같음
- 포인터 확인: knowledge/semantic/design/Deploy.md → tests/integration/test_compose.py#test_services_run_healthy_as_non_root: 7.2절 표가 테스트를 링크함, 검증 내용은 같음
- 포인터 확인: knowledge/semantic/design/Deploy.md → tests/integration/test_compose.py#test_killed_service_process_is_restarted: 7.2절 표가 테스트를 링크함, 검증 내용은 같음
- 2026-12-20: 평가자가 포인터 고침을 수락 권고해(E552) 수락하고(E553) 이미지 둘부터의 결과를 함께 커밋했다.
- 2026-12-20: 리드가 진짜 수집을 새 수집 이미지로 옮겨 healthy를 확인하고 옛 이미지를 지웠다(E555). 옮기기 전 `status`에서 ETF 구성은 1,200개 가운데 636개를 받고 564개는 목록이 오지 않았으며, 일봉 수정주가는 2026-12-18에서 초당 호출 한도(EGW00201)로 멈춰 00:40에 다시 한다.
- 2026-12-21: 맥의 수집이 꺼진 것을 사용자가 확인하고, 호출 간격을 0.1초로 늘려 수집을 다시 띄웠다(E558). 일봉 수정주가는 나아가지만 몇십 초마다 `EGW00201`을 받아 원인을 I56으로 올렸다.
- 2026-12-21: 사용자가 1분봉 수집을 켜고 1분봉을 긴급 알림 봇에 쓰기로 해(E606, S37) `.env`의 `ROBOFRAMEWORK_COLLECT`에 `minute_bars`를 더해 수집을 다시 띄웠다. 빠진 날 243일을 채우기 시작한다. 알림 봇은 M3-T9로 로드맵에 더했다.

### 결정 사항
- 없음
- 한국투자증권 시세 구현의 공개 인터페이스를 그대로 받고, 종목 목록은 주식과 ETF만, 락 구분과 분할 비율은 M2-T3에서 별도 메서드로 낸다(사용자 결정, E131, S16).
- 분봉 저장 형식과 공개 인터페이스를 확정하고, 거래일은 기준 종목의 일봉으로 판단한다(사용자 결정, E158).
- 개발은 Mac, 실행은 NVIDIA GPU가 있는 Ubuntu에서 Docker로 한다(사용자 결정, E495).
- 설치, 실행, 개발을 모두 두 환경에서 지원한다. 쓰임을 나누지 않는다. E495를 바꾼다(사용자 결정, E502).
- 묻지 않은 ETF가 남은 채 멈추면 5분 뒤 다시 묻되, AUTH, DAILY_LIMIT, STORAGE 멈춤은 예외로 한다(사용자 결정, E545).
- `gpu-check`와 `setup.sh install`의 출력과 종료 코드, 이미지 이름, 새 환경 변수, 실험 컨테이너가 수집과 같은 사용자로 도는 것을 확정한다(사용자 결정, E545).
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
- `.env.example`
- `README.md`
- `knowledge/semantic/design/Deploy.md`
- `src/roboframework/services/cli.py`
- `src/roboframework/services/runner.py`
- `tests/integration/test_compose.py`
- `tests/unit/roboframework/services/test_cli.py`
- `tests/unit/roboframework/services/test_runner.py`
- `deploy/compose.collection.yaml`
- `src/roboframework/services/collection.py`
- `src/roboframework/services/collection_jobs.py`
- `src/roboframework/services/collection_settings.py`
- `src/roboframework/services/collection_state.py`
- `src/roboframework/services/collection_status.py`
- `tests/unit/roboframework/services/test_collection_jobs.py`
- `tests/unit/roboframework/services/test_collection_loop.py`
- `tests/unit/roboframework/services/test_collection_settings.py`
- `tests/unit/roboframework/services/test_collection_state.py`
- `tests/unit/roboframework/services/test_collection_status.py`
- `deploy/setup.sh`
- `tests/unit/roboframework/services/test_setup_script.py`

### 결과
- 수집 서비스가 Ubuntu Docker에서 일봉·수정주가·1분봉·ETF 구성·테마 파일·CD 91일 금리를 날마다 받는다. 이미지 둘(수집, GPU), `gpu-check`, `setup.sh install`을 갖췄다.
- 컴퓨터를 다시 켠 뒤 수집이 이어지는지의 확인은 I66으로 넘겼다(사용자 결정 E812).

### 검증
- 2026-12-22 `status`에서 일봉(2026-12-21까지)·1분봉·ETF 구성의 빠진 날이 없다. 테마 파일만 2026-12-18 하루가 빠졌다(되살릴 수 없음). 평가자가 S42 기준으로 완료 가능을 판정했다.

## M2-T3 국내 일별 시세 수집과 Parquet 저장

- 시작일: 2026-12-16
- 완료일: 2026-12-23
- 근거 문서: [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처), [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [검토 대기 목록의 R10·R12](../prospective/ReviewQueue.md)
- 참고 자료: `reference/api/data-go-kr/금융위원회_시세정보.md`, `reference/api/krx/주식명세.md`, `reference/api/krx/호출주소와샘플응답.md`, `reference/api/krx/이용약관.md`, `reference/api/kis/전체문서_국내주식시세발췌.md`
- 관련 이슈: I35, I37, I40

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
- 2026-12-16: 사용자 결정(E189)을 받아 원주가 일봉 구현, 락 구분과 분할 비율을 주는 메서드, 일봉 저장소를 수락했다(E192, E193). 남은 일은 일봉 수집기다.
- 2026-12-16: 일봉 수집기와 백테스트에 필요한 증권그룹, KOSPI 종가 저장을 data에, 그 값을 주는 조회를 connectors에 맡겼다(E194, E195).
- 2026-12-16: 상장폐지 종목(003410, 140910)의 일봉을 불러 보니 거래가 멈춘 날의 시가·고가·저가가 앞 종가이고 거래량만 0이었다. 지금 구현이 가짜 봉을 만들므로 I35로 등록해 connectors에 함께 맡겼다.
- 2026-12-16: 리드가 실제 시세로 일봉 수집기를 임시 폴더에 돌렸다. 원주가(2020년 1월), KOSPI 종가, 증권그룹은 받았고, 수정주가에서 ETF의 분할 비율 `-0.17` 때문에 멈췄다. 실제 값은 기준가가 바뀐 백분율이라 I37로 고친다(E214).
- 2026-12-16: connectors의 조회와 I35, I37을 수락했다(E208, E223, E231). 고친 뒤 실제 시세로 2020년 1월의 열 종목을 처음부터 끝까지 받고, 다시 실행과 닷새 뒤의 실행, 백테스트 시세 입력으로 읽기까지 확인했다. ETF는 하루 약 1,200개 중 약 280개의 상장주식수가 바뀐다(2026년 12월). data의 고친 보고를 받았다(E224).
- 2026-12-16: 고친 수집기를 실제 시세로 다시 돌려 확인하고(E236, E237) 수락했다(E243). ETF의 분할을 공식 자료로 찾는 방법을 조사했다(E239, E242).
- 2026-12-17: 전체 종목의 일봉을 `private/data`에 받기 시작했다(E260).
- 2026-12-17: 원주가(1,707거래일), KOSPI 종가, 증권그룹은 모두 받았다. 수정주가는 일부 종목을 받은 뒤 거래 없던 ETF 0113P0의 2026-12-16 응답에서 멈췄다. I40으로 고친 뒤 이어서 받는다(E277).
- 2026-12-17: I40을 수락했다(E285, E286). 고친 코드로 수정주가를 멈춘 곳부터 이어 받고 있다.

### 결정 사항
- 없음
- 원주가 일봉은 KRX Open API 대신 공공데이터포털의 금융위원회 시세정보에서 받는다(사용자 결정, E164, S20).
- KRX 약관 제11조 ③에 걸려, 종료 전에 KRX에서 2010~2019년 자료를 받아 두지 않는다.
- 일봉 저장 형식(상장주식수, 거래 없는 종목의 빈 행)과 두 시세 구현의 공개 인터페이스를 확정하고, 2020-01-02부터의 시세만 쓴다(사용자 결정, E189, S24).
- 증권그룹, KOSPI 종가, 상태 기록의 저장 형식을 확정한다(사용자 결정, E226).
- ETF는 상장주식수 변화로 전체 기간을 다시 받지 않는다(사용자 결정, E227).
- 실패 기록 JSON 파일을 상태 파일에 더한다(사용자 결정, E238).
- 받은 시세는 프로젝트의 `private/data`에 둔다(사용자 결정, E260).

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
- `knowledge/semantic/design/Connectors.md`
- `knowledge/semantic/design/Data.md`
- `src/roboframework/marketdata/datagokr.py`
- `src/roboframework/marketdata/http.py`
- `src/roboframework/marketdata/pacing.py`
- `src/roboframework/marketdata/kis.py`
- `src/roboframework/marketdata/source.py`
- `src/roboframework/storage/__init__.py`
- `src/roboframework/storage/daily_bars.py`
- `src/roboframework/storage/files.py`
- `src/roboframework/storage/minute_bars.py`
- `src/roboframework/storage/tables.py`
- `tests/unit/roboframework/marketdata/test_datagokr.py`
- `tests/unit/roboframework/marketdata/test_http.py`
- `tests/unit/roboframework/marketdata/test_pacing.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `tests/unit/roboframework/storage/test_daily_bars.py`
- `tests/unit/roboframework/storage/test_minute_bars.py`
- `src/roboframework/storage/reference_data.py`
- `src/roboframework/storage/collection_state.py`
- `src/roboframework/storage/collection_log.py`
- `src/roboframework/collector/__init__.py`
- `src/roboframework/collector/daily_bars.py`
- `tests/unit/roboframework/storage/test_reference_data.py`
- `tests/unit/roboframework/storage/test_collection_state.py`
- `tests/unit/roboframework/collector/test_daily_collector.py`

### 결과
- 공공데이터포털 원주가, 한국투자증권 수정주가·증권그룹·KOSPI·KOSPI200 종가를 2020-01-02부터 Parquet으로 쌓고 날마다 받는다. 2020년 앞 시세 출처를 조사해 한국투자증권으로 2016년부터 채우기로 했다(E805, I65).

### 검증
- 2026-12-22 수정주가 갱신 failed=0, 빠진 날 없음. 리드가 키 호출로 공공데이터포털의 2020년 앞이 비고 한국투자증권이 2016년을 주는 것을 확인했다(`reference/research/과거시세출처.md`).

## M2-T5 사람이 쓴 전략 하나를 통계량으로 바꾸고 예측 모델 학습과 저장

- 시작일: 2026-12-16
- 완료일: 2026-12-23
- 근거 문서: [투자 모델 설계](../semantic/design/Models.md), [검토 대기 목록의 R9·R13](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- models가 먼저 통계량, 종목군, 예측 대상의 설계와 계산을 만든다. 저장소와 백테스트를 모르는 순수 계산이라 일봉 수집기를 기다리지 않는다.
- 그다음 가장 단순한 모델의 학습과 저장을 맡긴다.

### 진행 기록
- 2026-12-16: 사용자가 첫 전략을 중기 모멘텀으로 정했다(E191). 통계량 설계와 계산을 models에 맡겼다(E198).
- 2026-12-16: 통계량 계산을 수락했다(E206, E215, E232). 모델의 학습과 저장을 맡겼다(E235).
- 2026-12-16: 모델 학습과 저장의 보고와 평가를 받았다(E240, E241). 저장 형식과 공개 인터페이스를 사용자에게 묻는다.
- 2026-12-16: 고친 보고를 수락했다(E253, E255). 실제 시세로 학습하는 일은 전체 일봉을 받은 뒤에 한다(E248).
- 2026-12-17: 사용자가 모델 에이전트의 자기 개선 순환을 요청해(E297) 실험 틀을 설계했고, 두 번 고친 뒤 수락했다(E298~E306, E314).
- 2026-12-17: 실험 틀의 구현을 models와 backtest에 맡겼다(E317, E318).
- 2026-12-17: 실험 틀의 models 몫을 수락했다(E335). backtest 몫은 견줄 기준 하나와 홀드아웃 상한 때문에 반려해 고치고 있다(E336).
- 2026-12-17: 실험 틀의 backtest 몫을 수락했다(E343, E344). 설정 파일 하나로 학습, 예측, 백테스트, 채점, 기록까지 돈다.
- 2026-12-17: 새 틀을 실제 시세로 처음 돌렸다(선형 모델, 과거 평균만, 2분 52초). 비교 기간 2023-06-28~2024-07-08의 수익률은 +20.7%, KOSPI +10.7%, 저변동성 20종목 +19.1%, 200종목 같은 비중 -8.7%이고, 시장 영향을 뺀 성과는 1.68, 저변동성은 1.51이다. 비용과 시작 현금은 어림값이고, 점검이라 시도 기록은 임시 폴더에만 남겼다.
- 2026-12-17: 고르는 날을 넷으로 나누고 학습과 검증의 간격을 예측 기간만큼으로 줄이는 일을 맡겼다(E403). 끝나면 지금까지의 실험을 새 방식으로 다시 돌린다.
- 2026-12-17: 네 몫 매매와 짧은 간격을 수락했다(E419). 고르는 날의 운은 줄지만 남아, 시장 영향을 뺀 성과의 차이가 0.3쯤이면 우연으로 본다. 지금까지의 실험을 새 방식으로 다시 돌리고 있다.
- 2026-12-17: 새 방식(네 몫 매매, 짧은 간격)의 결과다. 비교 기간은 2023-06-28~2024-07-08이고 견줄 기준은 KOSPI +10.7%, 저변동성 20종목 +17.3%(시장 영향을 뺀 성과 1.50), 200종목 같은 비중 -9.6%다. 선형 +20.4%(1.70, 현금 5%), 보정을 켠 선형 +20.1%(1.68), 부스팅 +0.3%(0.20, 현금 96%), 보정을 켠 부스팅 +8.8%(1.48, 현금 3%, 최대 하락 25.4%), CNN +0.5%(0.30, 현금 92%)다. 검증 구간 넷의 순위 상관은 선형 0.228, 0.119, 0.218, 0.181, 부스팅 0.196, 0.114, 0.155, 0.180, CNN 0.158, 0.151, 0.128, 0.185다.
- 2026-12-17: **다음 할 일의 순서.** 사용자가 나머지를 다른 세션에서 하기로 했다(E424). 실험 파일은 `private/experiments/files`, 기록은 `private/experiments/journal`, 설정은 `private/experiments/settings.json`, 검사에 쓴 임시 스크립트는 `private/experiments/scripts`에 있다.
  - 1. 테마 마스터와 종목 마스터를 날마다 저장한다(I48, E423, data). 지나간 날은 되살릴 수 없어 가장 먼저 한다.
  - 2. `formula_path`(E428)의 평가가 끝나지 않았으면 마치고 커밋한다. 돌고 있던 실험(알파 셋, 알파 전부, 보정을 켠 CNN)의 결과를 기록에서 읽어 정리한다.
  - 3. 보정을 켠다(E387, E429). backtest가 연구 설정에 `requires_calibration`을 더하고 순위를 새로 시작한다.
  - 4. 약한 알파의 흐름을 CNN에 넣은 실험을 한다(E399). 서로 겹치지 않는 몇 개(#26, 밤사이 수익률, 변동성 수축)를 순위로 바꿔 시작한다.
  - 5. 장세 지표(M2-T11): 먼저 계산할 9개와 종목 지표와 곱할 네 쌍을 설계하고 시험한다. 2020년 앞의 지수를 더 받을지는 사용자에게 다시 묻는다(E424).
  - 6. 알파 검사를 실험 틀에 넣는다(투자 모델 설계 13.7절의 3~6). 확실함은 겹치는 날을 모두 쓰고 깎아 계산한다(E400). 이때 설계에 남은 210일 간격의 설명(11절, 13.1절, 14.2절)도 고친다.
  - 7. 예측 기간 5거래일의 시험을 사용자에게 다시 묻는다. 제안했으나 답을 받지 않았다.
  - 8. 강화학습 매매 정책(M2-T8)을 한다. 홀드아웃을 처음 쓰기 전에 I49를 고치고, 평가할 모델은 사용자가 고른다(E310).
  - 9. CI의 테스트 명령을 `uv run --extra cnn-cpu pytest`로 바꾼다(E406, E408). 매일 도는 수집 서비스 앞에 I36과 I41을 고친다.
  - 10. 끝난 작업을 완료로 옮기고, 검토 대기(R11, R13~R17)를 하나씩 물은 뒤 M2의 PR을 연다. 병합은 사용자가 한다.
- 2026-12-17: 위 순서의 3번을 바로잡는다. 작은 CNN은 보정의 기준을 통과하지 못했다(t 2.84, E430). 보정을 통과한 모델에만 켤지를 사용자에게 먼저 묻고, 답을 받은 뒤 켠다. 2번의 실험 가운데 셋이 끝났다. 보정을 켠 CNN은 비교 기간 +5.0%(0.90, 현금 29%, 최대 하락 21.7%), 알파 셋을 더한 선형은 +16.4%(1.47), 알파 셋을 더한 부스팅은 -0.3%(0.10, 현금 93%)다. 순위 상관은 알파 셋이 없을 때와 거의 같다. 알파 전부를 넣은 둘은 시도 15번과 16번으로 남는다.
- 2026-12-17: 위 순서의 8번(강화학습) 앞에 할 일을 더한다. 사용자가 예측 모델 → 포트폴리오를 짜는 전략 여럿 → 운용을 정하는 강화학습의 세 층을 말했다(E433). 제품 비전에는 가운데 층이 없으므로, 세 층으로 나눌지 사용자에게 확인하고 비전과 투자 모델 설계에 적은 뒤 설계한다. 지금의 가운데 층은 예측이 0보다 큰 상위 20종목을 5%씩 사는 고정 규칙 하나다.
- 2026-12-17: 사용자가 세 층 구조를 정했다(E434, S28). 8번은 이렇게 나눈다.
  - 가. 포트폴리오 명세의 형식과 포트폴리오 전략의 공통 모양을 설계한다. 명세의 값은 배우지 않은 기간의 성적과 그날까지 알 수 있던 것만 쓰고, 성적의 오차와 표본 수를 함께 담는다. 후보는 예측 상위 같은 비중, 저변동성, 시장 전체, 예측 크기에 따른 비중이다.
  - 나. 강화학습은 포트폴리오마다 같은 계산으로 점수를 매겨 수와 순서가 바뀌어도 되게 한다. 학습할 때 포트폴리오를 무작위로 빼고 바꿔 넣는다.
  - 다. 과거 자료로 먼저 학습하고, 켈리 참고 범위와 같은 단순한 배분 규칙과 견준다. 새 포트폴리오는 작은 비중의 상한에서 시작하고, 온라인 학습은 천천히 바꾸며 전으로 되돌릴 수 있게 한다.
- 2026-12-17: 알파 34개를 모두 넣은 두 실험이 끝나 새 방식의 실험 10개(시도 7~16번)가 모두 끝났다. 선형은 비교 기간 +20.8%, 시장 영향을 뺀 성과 2.21(넣지 않으면 1.70), 순위 상관 0.196, 0.120, 0.187, 0.146(넣지 않으면 0.228, 0.119, 0.218, 0.181)이다. 부스팅은 +0.5%, 0.59(0.20), 현금 98%, 순위 상관 0.214, 0.115, 0.160, 0.198(0.196, 0.114, 0.155, 0.180)로 네 구간 모두 조금 올랐다. 우연의 기준을 넘은 실험은 없다. 돌고 있는 실험과 맡긴 일은 없다.
- 2026-12-17: 위 순서의 4번 다음에 **예측을 합치는 실험**을 더한다(E435). 검증 구간 넷의 순위 상관 평균은 선형(지표 4개) 0.187, 선형(알파 3개) 0.184, 부스팅(알파 전부) 0.172, 부스팅(알파 3개) 0.170, 선형(알파 전부) 0.162, 부스팅(지표 4개) 0.161, CNN 0.156이고, 네 구간 모두 1등인 모델은 없다. CNN은 다른 모델이 약했던 둘째 구간에서 가장 높았다(0.151).
  - 먼저 날마다 모델끼리의 예측 순위의 상관과, 순위 상관이 함께 오르내리는지를 잰다. 서로 다르게 맞혀야 합치는 뜻이 있다.
  - 합치는 방법은 날마다의 순위를 같은 무게로 평균하는 것부터 한다. 무게를 배우는 방법은 이 검증 구간을 보고 정하지 않고 학습 구간 안에서 맞춘다.
  - 시도 기록에는 예측 표가 남지 않으므로 예측을 저장하거나 실험이 여러 모델을 받게 해야 한다. XGBoost와 PyTorch는 한 프로세스에서 함께 학습하면 죽으니(E406) 따로 학습해 예측만 합친다.
  - 견줄 기준은 가장 단순한 선형(지표 4개)이고, 합친 것도 시도로 센다.
- 2026-12-17: 이어서 시작했다. 종목·테마 파일 서버(`new.real.download.dws.co.kr`)는 이 네트워크에서 TCP 연결만 되고 HTTP와 HTTPS 모두 응답이 없다. 같은 네트워크에서 `https://1.1.1.1`도 응답이 없고 한국투자증권 API와 공공데이터포털의 포트는 열린다. 네트워크가 거르는지 서버가 막는지는 다른 네트워크에서 받아 봐야 안다.
- 2026-12-17: 작은 CNN에 약한 알파 셋(26번, 밤사이 수익률, 변동성 수축)의 60일 흐름을 순위로 더한 실험을 시작했다(E399).
- 2026-12-17: 지금의 예측 대상은 t일 종가에서 재지만 매매는 다음 날 시가에 한다. 1거래일 예측에서는 살 수 없는 밤사이 수익률이 정답에 들어가므로 예측 대상을 더 만들어야 한다. 날마다 모두 바꾸면 비용은 하루 약 0.23%(수수료 0.015%씩, 매도세 0.2%)다.
- 2026-12-17: 다음 날 시가에서 재는 예측 대상, 1·5거래일 예측, 모델별 보정 설정, 예측 표의 저장과 합치기를 수락했다(E476). 평가자가 HEAD와 견줘 20일 실험의 값이 같고, 학습 끝과 검증 첫날의 정답이 1일과 5일 모두 겹치지 않는 것을 확인했다. 연구 설정의 판이 3이 되어 순위를 새로 시작한다. 실험 파일 넷(`h1_linear`, `h1_boost`, `h5_linear`, `h5_boost`)을 만들어 두었다.
- 2026-12-17: 백테스트가 상한가로 잠긴 종목을 산 것으로 쳐서, 새 순위를 시작하기 전에 고친다(E477).
- 2026-12-17: 상한가로 잠긴 종목을 사지 못하고 하한가로 잠긴 종목을 팔지 못하게 한 것을 수락하고(E486) 1일과 5일 실험 넷을 시작했다. 평가자가 계좌를 따로 계산해 1,223번 견줬고 어긋난 것이 없었다. 합친 예측의 크기, 실제 수익률의 지문, 홀드아웃의 보정 검사도 수락했다(E504, E508).
- 포인터 확인: knowledge/semantic/design/Backtest.md → src/roboframework/backtest/validation.py#make_schedule: 5.6절의 예측 기간과 연구 설정으로 일정을 만드는 일은 make_schedule이 한다
- 포인터 확인: knowledge/semantic/design/Experiments.md → src/roboframework/experiments/summary.py#summarize_predictions: 4절의 합친 예측의 결과를 같은 키로 줄이는 일은 summarize_predictions가 한다
- 포인터 확인: knowledge/semantic/design/Experiments.md → src/roboframework/experiments/summary.py#summarize_agreement: 4절의 견준 값에 시도 번호를 붙이는 일은 summarize_agreement가 한다
- 2026-12-17: 1일 선형 실험(시도 18번)이 끝났다. 검증 구간 넷의 순위 상관은 0.041, 0.059, 0.043, 0.027(평균 0.043)이다. 비교 기간 1년은 비용을 빼기 전 -3.9%, 뺀 뒤 -40.1%(코스피 +10.7%, 같은 비중 -12.3%)이고, 2년 전체는 +25.7%와 -49.3%다. 한 해 비용은 약 47%다. 예측이 왕복 비용 0.23%를 넘는 종목은 하루 4.4개이고 실제 수익은 평균 0.11%로 비용에 못 미친다(`private/experiments/scripts/net_edge.py`).
- 2026-12-17: **이어서 할 일의 순서(Ubuntu 컴퓨터에서 이어받음, E517).** 앞에 적은 순서를 이것으로 바꾼다. 커밋되지 않는 `.env`와 `private/`(시세, 실험 파일과 기록)를 먼저 옮긴다. 사건은 `Events-M2.md`의 E468부터 읽는다.
  - 1. 1일 부스팅, 5일 선형, 5일 부스팅(실험 파일 `h1_boost`, `h5_linear`, `h5_boost`, 설정 `settings-v3.json`)의 결과를 기록에서 읽는다. 없으면 돌린다. 넷이 끝나면 한 표로 비교해 사용자에게 보인다: 순위 상관, 비용 앞뒤의 수익, 한 해 비용, 비용을 넘는 예측의 수와 실제 수익(`net_edge.py <시도 번호>`), 견줄 기준, 참고로 옛 20일 결과.
  - 2. 수집 서비스를 한 컴퓨터에서만 켠다. ETF 구성과 테마 파일은 지나간 날을 되살릴 수 없으므로 빨리 켠다. 테마 파일 서버는 네트워크에 따라 막히니 먼저 닿는지 확인한다. 분봉을 켤지는 사용자에게 묻는다.
  - 3. 두 환경의 설치와 실행(E499, E502)을 마친다. `Board.md`의 `M2-T2 → infra`가 맡긴 일이다. NVIDIA GPU에서 학습과 추론을 실제로 확인한다(I45).
  - 4. 포트폴리오 전략을 만든다(M2-T8, `Portfolio.md`). 비용은 기대수익률에서 빼고 양수인 종목만 산다(E509). 만들기 전에 사용자에게 물을 것 셋: 오른 종목을 언제 줄일지(추천 10%를 넘으면 5%로), 예측을 쓰지 않는 포트폴리오가 현금을 들지(추천 늘 주식을 담고 운용 층이 정함), 크기를 믿을 수 없는 모델을 어떻게 쓸지(추천 순서만 씀. 이 모델에는 비용 기준이 걸리지 않는다고 함께 알린다). 막힌 매도 때문에 덜 산 종목도 사는 중으로 되돌리는 규칙을 함께 정한다.
  - 5. 예측을 합치는 실험을 한다(E435). `compare-predictions`로 서로 다르게 맞히는지 먼저 보고 `combine`으로 합친다.
  - 6. 장세 지표(M2-T11): 먼저 계산할 9개와 곱할 네 쌍, 주가가 함께 움직이는 종목군, 테마와의 비교를 설계한다. 2020년 앞의 지수를 더 받을지는 다시 묻는다(E424).
  - 7. 알파 검사를 실험 틀에 넣고(투자 모델 설계 13.7절의 3~6, E400), 210일 간격의 남은 설명을 고친다(11절, 13.1절, 14.2절).
  - 8. 강화학습 정책(M2-T8). 홀드아웃을 처음 쓰기 전에 I49를 고치고, 평가할 모델은 사용자가 고른다(E310).
  - 9. CI의 테스트 명령을 `uv run --extra cnn-cpu pytest`로 바꾼다. 끝난 작업을 완료로 옮기고, 검토 대기(R11, R13~R17)를 하나씩 물은 뒤 M2의 PR을 연다. 병합은 사용자가 한다.
- 2026-12-17: **1일과 5일 실험 넷이 끝났다(시도 18~21번, 판 3의 새 순위).** 위 "이어서 할 일의 순서"의 1번을 마쳤다. 검증 구간 넷의 순위 상관 평균은 1일 선형 0.043, 1일 부스팅 0.049, 5일 선형 0.104(0.084, 0.090, 0.114, 0.130), 5일 부스팅 0.080이다. 비교 기간의 수익은 비용을 빼기 전과 뺀 뒤가 1일 선형 -3.9%와 -40.1%, 1일 부스팅 +8.7%와 -29.3%, 5일 선형 -1.1%와 -1.4%(현금 99%), 5일 부스팅 0%(한 번도 사지 않음)다. 같은 기간 코스피는 +10.7%, 저변동성은 5일 기준 +17.4%다.
  - 1일 예측은 한 해 비용이 43~47%라 지금의 매매로는 이길 수 없다. 예측이 비용 0.23%를 넘는 종목만 봐도 실제 수익은 2년 평균 0.11%(선형), 0.23%(부스팅)이고 뒤 1년은 둘 다 음수다.
  - 5일 모델은 종목군 평균을 -0.17%쯤으로 예측해 기대수익이 양수인 종목이 거의 없었다. 5일 선형의 상위 20종목은 5일에 실제로 평균 +0.37%(겹치는 날을 깎은 t 1.7), 종목군보다 +0.37%p(t 1.9)였다. 뒤 1년은 +0.70%(t 2.1)이고 앞 1년은 +0.05%(t 0.2)라 고르지 않다. 결과를 본 뒤에 찾은 값이므로 근거로 쓰지 않고 가설로만 둔다.
  - 다음에 확인할 것: 종목군 평균의 예측이 5일에서 쓸 만한지(지난 평균을 그대로 쓰는 것이 낫지 않은지)를 학습 구간 안에서 정해 시험한다. 5일 선형과 20일 선형이 서로 다르게 맞히는지도 본다. 예측 기간이 다르면 지금의 `combine`으로 합칠 수 있는지 먼저 확인한다.
  - 값은 `private/experiments/scripts/table.py <시도 번호>`와 `net_edge.py <시도 번호>`로 다시 뽑을 수 있다.
- 2026-12-21: 리드가 예측 합치기 실험을 시작했다(E664). `compare-predictions`는 예측 대상이 같은 시도만 견주므로 5일과 20일은 지금 견줄 수도 합칠 수도 없다. 설정 v3의 같은 기간끼리는 예측 상관이 5일 선형·부스팅(시도 20, 21) 0.662, 1일(18, 19) 0.689이고 함께 움직임은 0.849, 0.804다. 두 쌍을 `combine`으로 돌린다.
- 2026-12-21: **예측 합치기 결과(시도 22, 23번).** 5일 선형+부스팅의 합친 순위 상관은 0.101로 선형 혼자(0.104)보다 낫지 않고, 1일은 0.050으로 둘(0.043, 0.049)보다 조금 높을 뿐이다. 비교 기간 수익은 5일 합친 것이 비용 앞뒤 -0.1%(현금 100%, 사지 않음), 1일 합친 것이 +7.0%와 -31.2%(한 해 비용 44.1%)다. 같은 기간 코스피 +10.7%, 저변동성 +17.4%다. 예측 상관이 0.66~0.69로 낮아 보여도 맞히는 몫은 겹친다. 다음은 5일에서 종목군 평균의 예측이 쓸 만한지(지난 평균을 그대로 쓰는 것이 낫지 않은지)를 학습 구간 안에서 시험하는 일이다.
- 2026-12-21: I49(홀드아웃 평가를 새 프로세스에서)를 이 작업 안에서 처리하기로 하고 backtest에 맡겼다(E672).
- 2026-12-21: backtest가 I49로 홀드아웃 평가를 새 프로세스에서 하게 하고(E673) 평가자가 수락 권고해(E674) 사용자가 규칙을 정하고(E675) 수락했다(E676).

### 결정 사항
- 합친 예측은 순서를 순위의 평균으로, 살지와 크기를 모델들의 예측 평균으로 정한다. 어느 모델도 좋게 보지 않은 종목을 사지 않기 위해서다(리드가 정함, E261과 E267을 따름).
- 예측 크기의 보정은 기준을 통과한 모델(선형, 부스팅)만 켠다. 자기 개선 순환이 만들어지면 거기서 조절한다(사용자 결정, E438).
- 1거래일과 5거래일 예측을 실험하고 단타에 특화한다(사용자 결정, E439, S29).
- 예측 기간이 몫의 수로 나누어지지 않을 만큼 짧으면 몫의 수를 예측 기간에 맞춘다(리드가 정함).
- 돈을 넷으로 나눠 5거래일마다 4분의 1씩 다시 고른다(사용자 결정, E401).
- 학습 창은 연속으로 움직여 모든 날을 쓰고, 평가만 학습 자료와 겹치지 않게 한다(사용자 결정, E402). 홀드아웃 앞의 간격은 그대로 둔다(리드가 정함).
- 첫 전략은 일봉 종가만 쓰는 중기 모멘텀이다(사용자 결정, E191).
- 기간 길이와 시장 평균의 뜻은 잠정 결정이다(R13).
- 통계량 모듈의 공개 인터페이스를 확정한다(사용자 결정, E229).
- 이력이 모자라거나 거래가 끊긴 종목의 처리는 잠정 결정이다(R14).
- 모델은 폴더 하나에 JSON 파일 둘로 저장하고 덮어쓰지 못하며, 바뀐 파일은 체크섬으로 알아낸다(사용자 결정, E246).
- 첫 모델은 순위 점수의 선형 회귀이고 확신도는 0.5다. 공개 인터페이스를 확정한다(사용자 결정, E247).
- 에이전트는 설정 파일과 정해진 모양의 코드 부품으로 모델을 바꾼다(사용자 결정, E307).
- 통계량 창과 예측 기간을 더한 상한은 210거래일이다(사용자 결정, E308).
- 실험의 순위는 모두 같은 마지막 252거래일에서 시장의 영향을 뺀 성과로 매긴다(사용자 결정, E309).
- 홀드아웃 평가는 사용자가 고른 모델만 분기마다 3번까지 한다(사용자 결정, E310).
- 모델은 설명서, 실험, 모델 파일, 체크섬으로 나눠 저장한다(사용자 결정, E311).
- 워크포워드, 모델 전략, 홀드아웃 평가의 공개 인터페이스를 새 틀로 바꾼다(사용자 결정, E312).
- 에이전트가 쓴 코드는 격리 실행(M5-T2) 뒤에만 실행하고, 매매 정책은 고정하며, 다음 구조는 트리로 한다(리드가 정함).
- 홀드아웃 평가가 결과 없이 끝나도(오류, 강제 종료, 사용자의 멈춤) 기회 하나로 센다. `HoldoutEvaluator(load_data=…)`로 새 프로세스에서 평가한다(사용자 결정, E675).
- 새 프로세스의 세부는 잠정 결정이다(R35).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `projinit.toml`
- `knowledge/index.md`
- `knowledge/semantic/design/Features.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/features/__init__.py`
- `src/roboframework/features/windows.py`
- `src/roboframework/features/series.py`
- `src/roboframework/features/past.py`
- `src/roboframework/features/future.py`
- `tests/unit/roboframework/features/conftest.py`
- `tests/unit/roboframework/features/test_series.py`
- `tests/unit/roboframework/features/test_past.py`
- `tests/unit/roboframework/features/test_future.py`
- `src/roboframework/models/__init__.py`
- `src/roboframework/models/_ranks.py`
- `src/roboframework/models/rank_linear.py`
- `src/roboframework/models/training.py`
- `src/roboframework/models/model_folder.py`
- `tests/unit/roboframework/models/test_ranks.py`
- `tests/unit/roboframework/models/test_rank_linear.py`
- `tests/unit/roboframework/models/test_training.py`
- `tests/unit/roboframework/models/test_model_folder.py`
- `knowledge/semantic/design/Backtest.md`
- `src/roboframework/backtest/__init__.py`
- `src/roboframework/backtest/holdout.py`
- `src/roboframework/backtest/metrics.py`
- `src/roboframework/backtest/model_strategy.py`
- `src/roboframework/backtest/splits.py`
- `src/roboframework/backtest/validation.py`
- `src/roboframework/models/top_equal.py`
- `src/roboframework/models/universe_return.py`
- `tests/unit/roboframework/backtest/conftest.py`
- `tests/unit/roboframework/backtest/test_holdout.py`
- `tests/unit/roboframework/backtest/test_model_strategy.py`
- `tests/unit/roboframework/backtest/test_splits.py`
- `tests/unit/roboframework/backtest/test_validation.py`
- `tests/unit/roboframework/models/conftest.py`
- `tests/unit/roboframework/models/test_top_equal.py`
- `knowledge/semantic/design/Experiments.md`
- `src/roboframework/backtest/comparison.py`
- `src/roboframework/backtest/predictions.py`
- `src/roboframework/backtest/references.py`
- `src/roboframework/backtest/research.py`
- `src/roboframework/backtest/scoring.py`
- `src/roboframework/experiments/__init__.py`
- `src/roboframework/experiments/__main__.py`
- `src/roboframework/experiments/cli.py`
- `src/roboframework/experiments/journal.py`
- `src/roboframework/experiments/runner.py`
- `src/roboframework/experiments/summary.py`
- `src/roboframework/features/builtin_parts.py`
- `src/roboframework/features/history.py`
- `src/roboframework/features/parts.py`
- `src/roboframework/features/selected.py`
- `src/roboframework/features/table.py`
- `src/roboframework/models/_least_squares.py`
- `src/roboframework/models/architecture.py`
- `src/roboframework/models/experiment.py`
- `src/roboframework/models/experiment_folder.py`
- `src/roboframework/models/experiment_model.py`
- `src/roboframework/models/part_checks.py`
- `src/roboframework/models/rank_architectures.py`
- `tests/unit/roboframework/backtest/test_comparison.py`
- `tests/unit/roboframework/backtest/test_references.py`
- `tests/unit/roboframework/backtest/test_research.py`
- `tests/unit/roboframework/experiments/conftest.py`
- `tests/unit/roboframework/experiments/test_journal.py`
- `tests/unit/roboframework/experiments/test_runner.py`
- `tests/unit/roboframework/features/test_parts.py`
- `tests/unit/roboframework/features/test_selected.py`
- `tests/unit/roboframework/models/test_experiment.py`
- `tests/unit/roboframework/models/test_experiment_model.py`
- `tests/unit/roboframework/models/test_part_checks.py`
- `src/roboframework/backtest/runner.py`
- `src/roboframework/backtest/tranches.py`
- `src/roboframework/models/_time_blocks.py`
- `src/roboframework/models/boosted_trees.py`
- `src/roboframework/models/small_cnn.py`
- `tests/unit/roboframework/backtest/test_kelly.py`
- `tests/unit/roboframework/backtest/test_metrics.py`
- `tests/unit/roboframework/backtest/test_runner.py`
- `tests/unit/roboframework/backtest/test_tranches.py`
- `tests/unit/roboframework/models/small_cnn_cases.py`
- `tests/unit/roboframework/models/test_boosted_trees.py`
- `src/roboframework/backtest/combination.py`
- `src/roboframework/experiments/combination.py`
- `src/roboframework/experiments/prediction_file.py`
- `tests/unit/roboframework/backtest/test_combination.py`
- `tests/unit/roboframework/experiments/test_combination.py`
- `tests/unit/roboframework/experiments/test_prediction_file.py`
- `tests/unit/roboframework/models/test_short_horizons.py`
- `src/roboframework/backtest/price_limits.py`
- `tests/unit/roboframework/backtest/test_price_limits.py`

### 결과
- 설정 파일 하나로 학습 → 예측 → 백테스트 → 채점 → 기록이 도는 실험 틀과 중기 모멘텀 통계량, 선형 모델의 학습과 저장을 만들었다. 실제 시세로 시도 29개가 돌았다.

### 검증
- 실제 시세 실험이 끝까지 돎(E676, E791). 평가자가 S42 기준으로 완료 가능을 판정했다.

## M2-T7 예측값으로 목표 비중을 내는 단순 정책으로 처음부터 끝까지 백테스트

- 시작일: 2026-12-16
- 완료일: 2026-12-23
- 근거 문서: [투자 모델 설계](../semantic/design/Models.md), [백테스트 설계](../semantic/design/Backtest.md), [검토 대기 목록의 R15](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- models가 단순 매매 정책을, backtest가 모델과 정책을 묶는 전략과 워크포워드 실행을 만든다.
- 전체 일봉을 받은 뒤 실제 시세로 학습과 백테스트를 돌린다. 잠근 마지막 20% 구간은 이 작업에서 평가하지 않는다.

### 진행 기록
- 2026-12-16: 두 역할에 맡겼다(E256, E257).
- 2026-12-17: 단순 매매 정책과 워크포워드를 수락했다(E266, E270, E271).
- 2026-12-17: 무위험 수익률을 넘는 종목만 사는 모델과, 고르는 날에만 매매하는 것을 네 역할에 맡겼다(E272~E275).
- 2026-12-17: connectors의 CD 91일 금리 조회를 수락했다(E276, E282).
- 2026-12-17: data의 금리 수집을 수락했다(E287, E288). 금리 조회의 실패가 다른 수집을 막지 않게 맨 마지막에 받는다.
- 2026-12-17: 무위험 수익률을 넘는 몫의 예측과 고르는 날에만 하는 매매를 수락했다(E315, E316).
- 2026-12-17: 실제 시세로 첫 워크포워드를 돌렸다. 검증 구간 셋의 수익률은 -0.8%, +15.9%, +3.1%(KOSPI +4.3%, +3.9%, -3.7%)다. 시장 흐름을 써도 기울기가 모두 0이라 결과가 같았다. 평가자가 검산하고 있다.
- 2026-12-17: 평가자가 검산했다(E319). 숫자는 맞지만 저변동성 20종목만 산 전략(이어 붙여 약 +19.7%)과 차이가 없어, 모델이 시장을 이겼다고 보지 않는다. 예측이 과하게 높은 문제를 I43으로 올렸다.

### 결정 사항
- 종목 수와 바꾸는 주기는 잠정 결정이다(R15).
- 예상 수익률이 무위험 수익률보다 높은 종목만 산다. 종목군의 평균 수익률도 함께 예측한다(사용자 결정, E261, E267).
- 종목을 다시 고르는 날에만 매매한다(사용자 결정, E268).
- 전략 연결과 워크포워드의 공개 인터페이스를 확정한다(사용자 결정, E269).
- 학습·검증 구간의 길이(R16)와 무위험 수익률로 쓸 금리(R17)는 잠정 결정이다.
- 종목군 평균의 예측은 설정으로 고르고, 기본값은 과거 평균만 쓰는 쪽이다(사용자 결정, E292).
- 백테스트에서 현금의 이자는 0이다(사용자 결정, E293).
- 새 틀을 만드는 동안 지금의 선형 모델로 실제 시세를 먼저 돌린다(사용자 결정, E313).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/semantic/design/Models.md`
- `knowledge/semantic/design/Backtest.md`
- `src/roboframework/models/__init__.py`
- `src/roboframework/models/top_equal.py`
- `src/roboframework/models/training.py`
- `tests/unit/roboframework/models/test_top_equal.py`
- `tests/unit/roboframework/models/test_training.py`
- `reference/api/kis/실제응답확인.md`
- `src/roboframework/backtest/__init__.py`
- `src/roboframework/backtest/market_data.py`
- `src/roboframework/backtest/splits.py`
- `src/roboframework/backtest/history.py`
- `src/roboframework/backtest/model_strategy.py`
- `src/roboframework/backtest/validation.py`
- `tests/unit/roboframework/backtest/conftest.py`
- `tests/unit/roboframework/backtest/test_market_data.py`
- `tests/unit/roboframework/backtest/test_model_strategy.py`
- `tests/unit/roboframework/backtest/test_validation.py`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `knowledge/semantic/design/Data.md`
- `src/roboframework/collector/daily_bars.py`
- `tests/unit/roboframework/collector/test_daily_collector.py`
- `knowledge/semantic/design/Features.md`
- `src/roboframework/backtest/runner.py`
- `src/roboframework/backtest/stored_data.py`
- `src/roboframework/features/__init__.py`
- `src/roboframework/features/future.py`
- `src/roboframework/features/past.py`
- `src/roboframework/features/windows.py`
- `src/roboframework/models/model_folder.py`
- `src/roboframework/models/rank_linear.py`
- `tests/unit/roboframework/backtest/test_runner.py`
- `tests/unit/roboframework/backtest/test_stored_data.py`
- `tests/unit/roboframework/features/test_future.py`
- `tests/unit/roboframework/features/test_past.py`
- `tests/unit/roboframework/models/test_model_folder.py`
- `src/roboframework/models/risk_premium.py`
- `src/roboframework/models/universe_return.py`
- `tests/unit/roboframework/models/test_risk_premium.py`
- `tests/unit/roboframework/models/test_universe_return.py`

### 결과
- 예측으로 목표 비중을 내는 단순 정책과 워크포워드를 실제 시세로 처음부터 끝까지 돌렸다(무위험을 넘는 몫의 예측, 고르는 날에만 매매).

### 검증
- E271, E316, E319. 평가자가 완료 가능을 판정했다.

## M2-T9 부스팅 트리와 간단한 CNN을 실험 틀에 넣고 선형 모델과 견주기

- 시작일: 2026-12-17
- 완료일: 2026-12-23
- 근거 문서: [투자 모델 설계](../semantic/design/Models.md), [통계량 설계](../semantic/design/Features.md)
- 참고 자료: 없음

### 계획
- models가 두 구조의 입력과 설정값을 설계하고 라이브러리를 견준다. 새 의존성은 사용자가 정한다.
- 실험 틀(M2-T5)을 수락한 뒤 구현하고, 같은 비교 기간에서 선형 모델, 저변동성 20종목과 견준다.

### 진행 기록
- 2026-12-17: 사용자가 요청해(E322) 설계와 라이브러리 비교를 models에 맡겼다(E323).
- 2026-12-17: 설계를 수락했다(E337). 라이브러리와 입력 타입은 사용자에게 묻는다.
- 2026-12-17: 우리 학습 규모(350일 × 200종목, 약 7만 행)에서 LightGBM과 XGBoost를 쟀다(E339). 2020-08~2023-05 안의 학습·시험 네 쌍이며 비교 기간은 쓰지 않았다. 같은 방식으로 키우면 두 라이브러리의 순위 상관은 같고(잎 8개에서 깊이 우선 0.160과 0.161, 잎 우선 0.149와 0.150), 깊이 우선이 늘 낫다. 잎이 적을수록 낫고(4개 0.172, 32개 0.145) 같은 네 통계량의 선형 회귀는 0.186이다. 학습은 어느 쪽이든 0.3초 안팎이다.
- 2026-12-17: 부스팅 구현을 engine(의존성)과 models(구조)에 맡겼다(E347, E348).
- 2026-12-17: XGBoost 의존성을 수락했다(E352). 부스팅 구현의 보고를 받아 평가에 맡겼다(E356).
- 2026-12-17: 부스팅(깊이 2)을 실제 시세로 돌렸다. 비교 기간의 수익률은 +0.6%(선형 +20.7%, KOSPI +10.7%)이고 평균 현금이 44%였다. 검증 순위 상관은 0.087, 0.206, 0.155로 선형(0.117, 0.212, 0.162)과 비슷하거나 조금 낮다. 예측의 크기가 작아 마지막 구간에서 무위험보다 낫다고 본 종목이 다섯 번 고르는 동안 셋뿐이었다. 점검이라 시도 기록은 임시 폴더에 있다.
- 2026-12-17: 예측의 크기(I43)를 나눠 쟀다. 산 종목의 예측과 실제의 차이에서 시장 평균의 몫은 검증 구간마다 -3.07, +0.11, -3.09%p이고(두 모델이 거의 같음), 종목의 몫은 선형 +5.21, +1.36, +0.30%p, 부스팅 +2.09, -0.12, +6.70%p(마지막은 세 건뿐)다. 200종목 평균의 20거래일 수익률은 표준편차가 6.2%라 최근 2년의 평균이 1.2%p쯤 틀릴 수 있다.
- 2026-12-17: 부스팅 트리, 장치 선택, 결과의 장치 기록을 수락했다(E367, E372). CNN은 예측 크기의 보정과 알파 식 다음에 만든다.
- 2026-12-17: 학습 기간의 자료(2020-08~2023-05)로 켈리 비중을 쟀다. 선형 모델이 학습에 쓰지 않은 327일에 고른 20종목은 20거래일에 무위험보다 -0.09%(표준편차 4.73%, t -0.08)라 비중이 0이다. 변동성이 가장 낮은 20종목은 +0.63%(t 0.88)로 그대로면 전액, 오차를 감안하면 전액에서 0까지 방법에 따라 갈린다. 부스팅이 현금 44%를 든 것을 문제로 보지 않는다(E373).
- 2026-12-17: 켈리 범위를 지금 정책과 견줬다(E375, 임시 스크립트, 시도 기록에는 없음). 주식 비중의 위쪽은 μ ÷ σ², 아래쪽은 오차만큼 줄인 값의 절반이다. 우위는 학습 구간을 네 토막으로 나눠 빼 둔 날로 쟀고 선형은 구간마다 20거래일에 1.57, 1.40, 0.41%, 부스팅은 0.27, 0.48, 0.29%(표준오차 1.0~1.4%)다. 비교 기간에는 두 모델 모두 결과가 바뀌지 않았고, 검증 전체에서 부스팅만 12.67%에서 13.33%로 바뀌었다. 아래쪽 값을 비중으로 그대로 쓰면 비교 기간에 선형 +3.66%(현금 40%), 부스팅 +0.66%(현금 87%, 최대 하락 2.6%)다. 앞에서 선형의 우위가 0이라고 잰 것은 시험한 날과 재는 방법이 달라 값이 다르다.
- 2026-12-17: 예측 크기 보정(I43)의 설계를 한 번 고친 뒤 수락하고 구현을 맡겼다(E379, E387, E389).
- 2026-12-17: PyTorch 의존성과 예측 크기의 보정을 수락했다(E410, E411). 보정의 연결과 CNN은 하는 중이다(E396, E398).
- 2026-12-17: 작은 CNN, 보정의 연결, 켈리 참고 범위를 수락했다(E426, E427).
- 2026-12-17: 작은 CNN에 약한 알파 셋의 60일 흐름을 순위로 더한 실험(시도 17번)이 끝났다. 검증 구간 넷의 순위 상관은 0.204, 0.163, 0.132, 0.114(평균 0.153)로, 종가와 거래대금만 넣은 CNN의 0.158, 0.151, 0.128, 0.185(평균 0.156)보다 나아지지 않았다. 앞의 두 구간은 오르고 마지막 구간은 내렸다. 비교 기간에는 무위험보다 높은 예측이 하나도 없어 한 번도 사지 않았다(현금 100%). 씨앗 하나로 한 번 돌린 값이라 구간마다의 차이는 우연일 수 있다.

### 결정 사항
- 없음
- 켈리 비중은 현금 비중의 상한과 하한을 보는 참고 기준으로만 쓴다(사용자 결정, E375).
- 예측 크기의 보정은 종목의 몫의 제곱 오차가 뚜렷이 커지지 않으면(짝지은 t가 1 이하) 켠다. 성과로 고르지 않는다. 표준오차는 공개 입출력 타입에 더하지 않고 모델 안에만 둔다(리드가 정함).
- CNN의 라이브러리는 PyTorch로 한다(사용자 결정, E340).
- 모델의 입력 타입 `Observation`이 종목마다 숫자 묶음도 받게 넓힌다(사용자 결정, E341).
- 부스팅의 라이브러리는 XGBoost로 한다(사용자 결정, E346).
- 학습과 추론은 Mac과 NVIDIA GPU에서 모두 되게 하고 하드웨어에 따라 자동으로 고른다(사용자 결정, E350).
- 시장 평균은 CD 금리와 같다고 보고 증거만큼만 최근 평균을 반영한다. 종목의 몫의 크기는 모든 모델에 공통인 단계로 바로잡는다(사용자 결정, E360, E361).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `pyproject.toml`
- `uv.lock`
- `knowledge/semantic/design/Engine.md`
- `knowledge/semantic/Facts.md`
- `knowledge/prospective/Issue.md`
- `knowledge/semantic/design/Backtest.md`
- `knowledge/semantic/design/Experiments.md`
- `knowledge/semantic/design/Features.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/backtest/validation.py`
- `src/roboframework/experiments/cli.py`
- `src/roboframework/experiments/journal.py`
- `src/roboframework/experiments/runner.py`
- `src/roboframework/experiments/summary.py`
- `src/roboframework/models/__init__.py`
- `src/roboframework/models/architecture.py`
- `src/roboframework/models/experiment_folder.py`
- `src/roboframework/models/experiment_model.py`
- `src/roboframework/models/part_checks.py`
- `tests/unit/roboframework/experiments/test_journal.py`
- `tests/unit/roboframework/experiments/test_runner.py`
- `tests/unit/roboframework/models/test_experiment_model.py`
- `tests/unit/roboframework/models/test_part_checks.py`
- `src/roboframework/models/_time_blocks.py`
- `src/roboframework/models/_xgboost.py`
- `src/roboframework/models/boosted_trees.py`
- `src/roboframework/models/devices.py`
- `tests/unit/roboframework/models/test_boosted_trees.py`
- `tests/unit/roboframework/models/test_devices.py`
- `src/roboframework/models/calibration.py`
- `src/roboframework/models/experiment.py`
- `tests/unit/roboframework/models/test_calibration.py`
- `src/roboframework/experiments/__init__.py`
- `src/roboframework/features/builtin_parts.py`
- `src/roboframework/features/sequence.py`
- `src/roboframework/features/__init__.py`
- `src/roboframework/features/parts.py`
- `src/roboframework/features/table.py`
- `src/roboframework/features/selected.py`
- `src/roboframework/models/small_cnn.py`
- `src/roboframework/models/values.py`
- `src/roboframework/models/rank_architectures.py`
- `src/roboframework/models/_torch.py`
- `src/roboframework/backtest/runner.py`
- `src/roboframework/backtest/research.py`
- `src/roboframework/backtest/references.py`
- `src/roboframework/backtest/__init__.py`
- `src/roboframework/backtest/comparison.py`
- `src/roboframework/backtest/holdout.py`
- `src/roboframework/backtest/base_universe.py`
- `src/roboframework/backtest/model_strategy.py`
- `src/roboframework/backtest/tranches.py`
- `src/roboframework/backtest/kelly.py`
- `tests/unit/roboframework/experiments/conftest.py`
- `tests/unit/roboframework/features/test_sequence.py`
- `tests/unit/roboframework/models/small_cnn_cases.py`
- `tests/unit/roboframework/models/test_small_cnn.py`
- `tests/unit/roboframework/models/test_values.py`
- `tests/unit/roboframework/backtest/conftest.py`
- `tests/unit/roboframework/backtest/test_validation.py`
- `tests/unit/roboframework/backtest/test_research.py`
- `tests/unit/roboframework/backtest/test_kelly.py`
- `tests/unit/roboframework/backtest/test_base_universe.py`
- `tests/unit/roboframework/backtest/test_tranches.py`
- `tests/unit/roboframework/backtest/test_references.py`

### 결과
- XGBoost 부스팅 트리와 PyTorch 작은 CNN을 실험 틀에 넣고 장치 자동 선택과 예측 크기 보정을 더해 선형 모델과 같은 비교 기간에서 견줬다(시도 7~21번). GPU 학습을 확인했다.

### 검증
- E367, E411, E426, E427. 평가자가 완료 가능을 판정했다.

## M2-T10 공개된 알파(기술 지표와 매개변수)를 모아 실험 틀의 통계량으로 시험

- 시작일: 2026-12-17
- 완료일: 2026-12-23
- 근거 문서: [통계량 설계](../semantic/design/Features.md), [투자 모델 설계](../semantic/design/Models.md)
- 참고 자료: [공개 alpha·기술 지표·매매 규칙 목록](../../reference/research/공개알파목록.md)

### 계획
- 공개된 alpha와 유명 투자자의 지표, 손절·익절 규칙을 출처, 식, 매개변수, 필요한 데이터와 함께 모은다.
- 식으로 쓸 수 있는 것은 실험 틀의 통계량으로 계산할 방법을 설계한다. 손절·익절은 매매 정책의 일이라 따로 나눈다.
- 에이전트가 하는 자동 수집과 변환은 M5-T3, M5-T4에서 만든다.

### 진행 기록
- 2026-12-17: 사용자가 요청해(E322, E324) 목록을 모으기 시작했다.
- 2026-12-17: 사용자가 지표끼리의 상관을 강조했다. 지금 지표 4개를 쟀다(열린 구간, 10거래일마다 95일, 종목군 안의 순위 상관). 6개월 모멘텀과 변동성이 평균 0.48(0.15~0.71)로 겹치고 나머지 쌍은 평균 0.11 이하다. 앞으로의 20거래일 수익률과의 순위 상관은 변동성 -0.212, 모멘텀 -0.083, 1개월 수익률 -0.070, 거래대금 -0.012다. 알파는 값의 상관, 수익의 상관, 기존 지표를 뺀 예측력을 학습 구간 안에서 재어 고른다.
- 2026-12-17: 타깃과의 선형 관계가 틀어진 데이터만으로 지표의 상관을 다시 쟀다(E328, 95일 19,000행). 두 지표 모두 잔차가 큰 쪽 20%에 든 종목에서 모멘텀·거래대금은 0.09에서 0.20, 변동성·거래대금은 -0.01에서 0.12로 올라 관계만 흉내 낸 가짜 자료의 범위를 벗어났다. 날 단위로는 모멘텀과 변동성이 함께 틀린 날이 7일로, 따로 틀릴 때의 2.9일보다 많다. 가짜 자료는 날끼리의 겹침과 시장 전체의 움직임을 넣지 않아 범위가 실제보다 좁다.
- 2026-12-17: 공개 alpha와 지표, 매매 규칙 50개의 목록을 만들어 참고 자료에 넣었다. 리드가 Alpha#6, #7, #12, #43, #101의 식과 한국의 밤사이 수익률 연구의 숫자(-1.566%, t -2.39)를 원문과 대조해 맞는 것을 확인했다.
- 2026-12-17: 두 지표가 타깃과 맺은 선에서 지표끼리의 선을 이끌어 내고 벗어난 정도를 쟀다(E331). 2020-08~2022-05로 선을 맞추고 2022-07~2024-06의 48일로 확인했다. 1개월 수익률·변동성 쌍에서 가장 많이 벗어난 20%는 순위 상관이 0.04, 나머지는 0.22였다(차이의 t -4.7). 변동성의 영향을 빼면 0.10과 0.21(t -2.8), 두 지표의 극단적인 정도까지 빼면 차이가 없었다. 나머지 쌍은 변동성의 영향을 빼면 남는 것이 없었다.
- 2026-12-17: 알파 식, 알파 쌍의 후보, 지표 선별 검사의 설계를 models에 맡겼다(E332, E338).
- 2026-12-17: 알파 식과 검사, 쌍 후보의 설계를 받아 평가에 맡겼다(E345).
- 2026-12-17: 설계를 한 번 고친 뒤 수락하고(E354, E364, E369) 구현을 맡겼다(E370).
- 2026-12-17: 첫째 부분(시가·고가·저가와 `rank` 없는 알파 식)을 한 번 고친 뒤 수락했다(E380, E383, E385, E388). backtest가 시가·고가·저가를 잇고 있다(E381).
- 2026-12-17: 알파 10개의 첫 검사를 실제 시세로 했다(2020-09-07~2022-07-20, 5일마다 93일, 20일 묶음 23개, 임시 스크립트). 혼자의 순위 상관이 큰 것은 복권 성향 0.200, 밤사이 수익률 0.123, 추세의 곧음 -0.112, 가격·거래량 상관 0.102다. 기본 지표 넷과 그 제곱을 빼면 밤사이 수익률 +0.040(t 2.6), 거래량 충격 -0.042(t -2.6), 변동성 수축 +0.037(t 2.7), 종가의 하루 안 위치 -0.019(t -2.1), 가격·거래량 상관 +0.018(t 1.9), 복권 성향 +0.014(t 1.1)이고 나머지는 0에 가깝다. 10개를 시험했을 때의 기준 t 3.10을 넘은 것은 없다. 거래량 충격과 변동성 수축은 상관이 -0.83이라 거의 같은 정보다. 시험한 후보는 10개로 센다.
- 2026-12-17: 같은 기간과 방법으로 WorldQuant 알파 30개와 조합 하나(복권 성향 × 거래량), 알파 쌍 후보 273개를 검사했다(임시 스크립트, 쌍의 선은 앞뒤 절반을 서로 바꿔 맞춤). 기본 지표를 뺀 예측력의 |t|가 2.07을 넘은 것은 앞의 31개 가운데 12개(우연이면 1.6개쯤), 쌍 후보는 17개(우연이면 14개쯤)다. 원래 식의 방향으로 큰 것은 #44 +0.033(t 3.4), #26 +0.039(t 3.4), #15 +0.034(t 3.2), #16 +0.035(t 2.9)이고, 모두 고가와 거래량이 함께 움직인 종목을 피하는 생각이다. 조합은 -0.040(t -3.3)이다. 쌍 후보에서 가장 큰 거리는 종가의 하루 안 위치와 변동성의 -0.035(t -3.5)다. 시험한 수는 모두 314개이고 이때의 기준은 t 4.5쯤이라 넘은 것이 없다.
- 2026-12-17: 시가·고가·저가 연결과 `rank`를 수락했다(E393, E394).
- 2026-12-17: 알파 셋(밤사이 수익률, #44, 변동성 수축)을 더한 실험 둘을 비교 기간에서 돌렸다(시도 3, 4번. 기록은 `private/experiments/journal`). 검증 순위 상관은 선형 0.113, 0.212, 0.164(전 0.117, 0.212, 0.162), 부스팅 0.087, 0.209, 0.155(전 0.087, 0.206, 0.155)로 나아지지 않았다. 비교 기간의 수익률은 선형 +20.7%에서 +10.5%, 부스팅 +0.6%에서 +7.6%, 시장 영향을 뺀 성과는 1.68에서 1.06, 0.34에서 1.02로 엇갈렸다. 알파를 채택할 근거가 되지 않는다.
- 2026-12-17: 겹치는 날을 모두 쓰고 자기상관만큼 깎은 t값(Newey-West)으로 알파를 다시 검사했다(E400). 기준값은 지속성이 다른 가짜 알파 4,500개로 구했고 1개 2.20, 10개 3.20, 41개 3.80이다. 기본 지표를 뺀 예측력에서 41개의 기준을 넘은 것은 #26 하나(원래 방향 +0.040, t 4.3)다. 변동성 수축 +0.039(t 3.5)와 밤사이 수익률 +0.044(t 3.2), #44 +0.032(t 3.6)는 넘지 못했다. WorldQuant 알파는 5일마다의 값으로 쟀다. 쌍 후보까지 314개로 세면 기준이 4.25~4.74라 #26도 분명하지 않다.
- 2026-12-17: 알파 흐름 `formula_path`를 수락했다(E432). 실제 시세의 실험은 아직 하지 않았다.
- 2026-12-20: `Models.md` 13.7절의 3, 4와 210일 간격의 남은 설명을 models에 맡겼다(E557).
- 2026-12-21: models가 적합 통계량과 `pair_deviation`, 알파 검사(`screen_alphas`)를 만들고 210일 간격의 설명을 고쳐 보고했다(E559). 평가자가 수락 권고하고(E561) 사용자가 검사 방법과 공개 인터페이스를 확정해(E563) 수락했다(E564). 다음은 13.7절의 5(검사 기간을 자르고 통계량과 수익률을 넘기는 함수)와 6(검사 기록과 명령)이다.
- 2026-12-21: 13.7절의 5, 6을 backtest에 맡겼다(E570).
- 2026-12-21: backtest가 알파 검사의 기간 자르기, 검사 기록 `screenings/`, `screen`·`screenings` 명령을 보고하고(E574) 평가자가 수락 권고했다(E577). 사용자가 공개 인터페이스와 저장 구조를 확정해(E579) 수락했다(E581). `Models.md`의 두 문장은 models에 맡긴다.
- 2026-12-21: 리드가 13.7절의 첫 실행으로 9.2절의 알파 10개를 5일 예측 대상으로 실제 시세에서 검사하기 시작했다(검사 파일 `private/experiments/files/screen_first10_h5.json`, E672).
- 2026-12-21: **알파 첫 검사(검사 1번, 5일 예측, 2020-08-03~2023-06-19의 710일, 후보 287개).** 그 자체의 예측력은 기본 지표 `volatility_60d`(t −11.4)와 그것과 짝지은 쌍이 가장 크지만 기본 지표의 힘을 물려받은 것이다. 기본 지표 넷을 뺀 예측력(검사 4)이 M=287의 문턱을 넘은 것은 둘이다: 밤사이 수익률 `mean(open/delay(close,1)-1, 20)`(t −3.99, 문턱 3.56)과 가격·거래량 상관 `correlation(close, volume, 10)`(t −4.03, 문턱 3.81). 둘 다 설계의 "반대" 방향과 맞는다. 쌍 후보는 하나도 넘지 못했다. 두 알파를 `h5_linear`에 더한 실험(`h5_linear_a2`)을 돌린다.
- 2026-12-21: **두 알파를 더한 5일 선형(시도 24번, 부모 시도 20번).** 검증 구간 넷의 순위 상관 평균은 0.101(0.095, 0.084, 0.105, 0.121)로 시도 20번(0.104)과 같다. 비교 기간 수익은 비용 앞뒤 +14.5%와 +11.7%(한 해 비용 2.5%, 현금 73%, 조정 샤프 1.75, 낙폭 6.2%)로 시도 20번의 -1.1%와 -1.4%(현금 99%)보다 크게 높고, 2년 전체는 +15.0%와 +6.9%다. 같은 기간 코스피 +10.7%, 저변동성 +17.4%다. 순위의 힘이 아니라 예측의 크기가 바뀌어 비용을 넘는 종목이 생긴 것이다. 알파는 비교 기간 앞의 자료로 골랐지만 1년 결과 하나라 가설로만 둔다. 확인은 홀드아웃(사용자가 고름, E310)으로 한다. 처음 돌릴 때 `--parent`에 시도 번호를 넣어 시도로 세기 전에 거부되었다.
- 2026-12-21: 사용자가 알파를 고르는 방식에 탐색을 더하라고 해(E684) 고르는 규칙을 models에, 기록과 명령을 backtest에 맡겼다(E685). 확률은 잠정 5%다(R36).
- 2026-12-21: models가 `explore_candidates`를(E688), backtest가 검사 기록과 명령의 탐색을 만들었다(E687). 평가자가 둘 다 수락 권고하고(E689) 사용자가 모양을 정해(E690) 수락했다(E691).
- 2026-12-22: 숙제의 검사 2번에서 기본 지표를 뺀 예측력이 문턱(약 3.8)을 넘은 알파는 셋이다: 연속 상승·하락 조건부 수익률 #46(t 6.38), 하루 안의 몸통 비율 #101(t −5.63), 거래량 방향과 수익률의 곱 #12(t −4.43). 통과 판정의 결함은 I64로 고친다(E728).
- 2026-12-22: models가 I64의 두 단계 판정을 만들었다(E731). 실험 쪽 `judge`와 숙제의 알파 칸이 옛 판정이라 테스트 하나가 깨져, backtest가 3층 백테스트를 마친 뒤 옮기고 함께 평가·커밋한다.
- 2026-12-22: I64 두 단계 판정을 수락하고 커밋했다(E745). 사용자가 풀과의 겹침을 다시 재기로 해(E744, S41) models에 맡겼다(E746).
- 2026-12-22: 풀 겹침 다시 재기의 models 몫을 수락했다(E753). 실험 쪽에 잇는 일을 backtest에 맡겼다(E754).

### 결정 사항
- 지표를 고를 때 값의 상관, 날마다의 예측력의 상관, 기존 지표를 뺀 예측력에 더해, 타깃과의 선형 관계가 틀어진 데이터만의 상관을 잰다(사용자 결정, E328). 같은 관계를 넣은 가짜 자료와 견준다.
- 두 지표의 선에서 벗어난 정도는 두 지표가 엇갈릴 때의 추가 정보로 쓴다. 함께 틀리는 경우를 못 가리는 것은 문제로 보지 않는다(사용자 결정, E333). 멀 때 덜 믿는 쪽으로만 쓰고, 가깝다고 더 믿지 않는다(리드가 정함).
- 알파 쌍의 선에서 벗어난 정도는 새 알파 후보로 만들어 다른 알파와 같은 검사로 고른다. 멀 때만 덜 믿는다는 앞의 조건은 없앤다(사용자 결정, E338).
- 알파 쌍의 후보는 두 예측이 같아지는 선과 타깃으로 이은 선을 모두 쓴다(사용자 결정, E355). `rank`를 처음 만드는 범위에 넣고, 빈 종목은 그날 빼며, 검사를 못 넘은 알파는 표시만 한다(리드가 정함).
- 알파 검사는 겹치는 날을 모두 쓰고 Newey–West로 깎은 t를, 같은 지속성의 가짜 알파 50개로 잰 크기와 후보 수로 보정한 기준과 견준다(사용자 결정, E563).
- 알파 검사의 명령, 검사 파일, 검사 기록 구조, M을 세는 법(멈추거나 실패한 것과 기본 지표 넷 포함)을 확정한다(사용자 결정, E579).
- 검사 기간의 마지막 날은 c−A−1이다(잠정 결정, R18).
- 알파 탐색: 문턱에 못 미친 후보를 후보마다 따로 확률(기본 5%)로 고르고 기본 지표는 빼며, 씨앗·확률·고른 때의 M·고른 것을 `explorations.json`에 남기고 실험 결과에 표시한다. M과 시도 수에서 빼지 않는다(사용자 결정, E690).
- 난수를 뽑는 차례는 잠정 결정이다(R37).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/semantic/Reference.md`
- `reference/research/공개알파목록.md`
- `knowledge/semantic/design/Features.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/features/__init__.py`
- `src/roboframework/features/builtin_parts.py`
- `src/roboframework/features/formula_text.py`
- `src/roboframework/features/formula_values.py`
- `src/roboframework/features/history.py`
- `src/roboframework/features/parts.py`
- `src/roboframework/features/series.py`
- `src/roboframework/models/experiment.py`
- `src/roboframework/models/part_checks.py`
- `tests/unit/roboframework/features/test_series.py`
- `tests/unit/roboframework/features/test_formula_text.py`
- `tests/unit/roboframework/features/test_formula_values.py`
- `tests/unit/roboframework/models/test_experiment.py`
- `tests/unit/roboframework/models/test_part_checks.py`
- `src/roboframework/features/market_track.py`
- `src/roboframework/features/selected.py`
- `src/roboframework/features/windows.py`
- `tests/unit/roboframework/features/test_market_track.py`
- `knowledge/semantic/design/Backtest.md`
- `src/roboframework/backtest/history.py`
- `src/roboframework/backtest/market_data.py`
- `src/roboframework/backtest/predictions.py`
- `src/roboframework/backtest/validation.py`
- `tests/unit/roboframework/backtest/test_market_data.py`
- `tests/unit/roboframework/backtest/test_stored_data.py`
- `tests/unit/roboframework/backtest/test_validation.py`
- `src/roboframework/features/sequence.py`
- `src/roboframework/features/table.py`
- `src/roboframework/models/_torch.py`
- `src/roboframework/models/small_cnn.py`
- `tests/unit/roboframework/features/test_sequence.py`
- `tests/unit/roboframework/models/small_cnn_cases.py`
- `tests/unit/roboframework/models/test_small_cnn.py`

### 결과
- 공개 알파 목록과 식, 알파 검사(Newey–West, 가짜 알파 기준), 검사 기록과 명령, 탐색 5%, 두 단계 판정(강한 알파와 약한 풀, FDR q ≤ 0.2), 풀 겹침 다시 재기와 비교용 알파를 만들었다. 검사 후보는 누적 552개다.

### 검증
- E691, E745, E753, E762, E768. 평가자가 완료 가능을 판정했다.

## M2-T11 시장과 테마의 장세 지표를 조사하고 실험 틀에서 시험

- 시작일: 2026-12-17
- 완료일: 2026-12-23
- 관련 이슈: I48, I51
- 근거 문서: [통계량 설계](../semantic/design/Features.md), [투자 모델 설계](../semantic/design/Models.md)
- 참고 자료: [공개 alpha·기술 지표·매매 규칙 목록](../../reference/research/공개알파목록.md), [장세 지표 목록](../../reference/research/장세지표목록.md)

### 계획
- 시장 전체의 추세, 위험, 폭, 과열과 테마의 장세를 재는 지표를 출처와 함께 모은다.
- 지금 가진 일봉으로 되는 것부터, 장세에 따라 종목 지표의 힘이 달라지는지 잰다.
- 하루에 모든 종목이 같은 값이라 순위를 바꾸지 못하므로, 트리의 조건이나 종목 지표와의 곱, 투자 비중의 참고로 쓰는 방법을 설계한다.

### 진행 기록
- 2026-12-17: 사용자가 요청해(E412) 조사를 시작했다.
- 2026-12-17: 장세 값 다섯(120일 평균 대비 KOSPI, 20일 변동성, 60일 평균 위 종목의 비율, 종목 수익률의 흩어짐, 거래대금의 20일 대 120일 비)으로 나눠 지표 다섯의 예측력을 쟀다(2020-09~2022-07의 462일, 기간의 중앙값으로 둘로 나눔, 임시 스크립트). 장세에 따른 차이 25개의 t는 모두 절댓값 1.7 이하다. 200종목 평균의 다음 20거래일 수익률은 흩어짐이 클 때 +0.6%, 작을 때 -3.6%(t 2.7)로 가장 크게 갈렸고 나머지는 t 1.7 이하다. 30개를 시험한 값이고, KOSPI의 추세는 이 기간에 한 번만 바뀌어 장세의 효과와 시기의 차이를 가를 수 없다.
- 2026-12-17: 장세 지표의 조사를 마치고 참고 자료에 넣었다. 잠근 기간의 장세에 관한 문장은 뺐다. 바로 계산할 9개와, 종목 지표와 곱해 볼 네 쌍(변동성 × 단기 되돌림, 약세장·분산 × 모멘텀, 거래 과열 × 종목 변동성, 횡단면 분산 × 모멘텀)을 골랐다.
- 2026-12-17: 테마·업종 원본을 받는 코드와 날짜별로 저장하는 코드를 수락했다(E449, E456). data는 두 번 반려했다(E450, E453). 파일 서버가 응답하지 않아 실제로 받은 것은 아직 없다. 날마다 받는 일은 수집 서비스(M2-T2)가 맡는다.
- 2026-12-17: 다른 네트워크에서 파일 넷을 받아 저장했다(E457, E458). 평소 네트워크는 이 파일 서버를 막는다. 종목 파일 둘은 그날 07:35에 만든 것이고, 코스피200과 코스닥150의 구성이 200개와 150개로 읽혀 칸 위치가 맞다.
- 2026-12-17: **테마 파일은 거의 갱신되지 않는다.** 압축 안의 날짜가 2025-11-06이다. 테마 302개, 종목 2,333개이고 그 가운데 2,067개가 지금 상장된 주권이다. 2025-11-06 뒤에 상장일이 있는 주권 129개 가운데 15개만 들어 있고, "신규 상장주" 69개 가운데 지금도 상장된 것의 상장일은 2018~2020년이다. 업종 이름 파일은 2026-05-21에 만든 것이다. 그래서 빠진 날의 손실은 작고, 테마의 장세를 재는 자료로는 약하다. 날마다 바뀌는 것은 종목 파일의 업종 코드와 지수 구성이다.
- 2026-12-17: 테마 공급원을 조사해 참고 자료에 넣었다(E468). 한국투자증권의 ETF 구성 조회가 국내 테마 ETF의 종목과 비중을 30개까지 주는 것을 확인했다.
- 2026-12-17: 국내 ETF의 구성을 한국투자증권에서 받는 것을 수락했다(E498). 국내 상장 ETF 1,201개를 실제로 모두 불러 오류가 없었다. 테마 분류표의 초안(큰 테마 10개, 작은 테마 49개)을 실제 구성과 견줬다.
- 2026-12-17: 국내 상장 ETF 모두의 구성을 날짜별로 저장하는 것과 테마 분류표를 수락했다(E516). 큰 테마 10개, 작은 테마 50개에 ETF 335개를 이었고 2026-12-18부터 유효하다. 원유·가스 기업, 명품, 핀테크, 농업, 희토류·금광은 구성이 오는 ETF가 없어 종목이 없다. 분류가 그날부터 유효하므로 과거의 검증은 자료가 쌓인 뒤에 한다.
- 2026-12-21: 장세 지표 9개와 네 쌍의 부품을 models에 맡겼다(E570). 2020년 앞의 지수를 더 받을지는 M2가 끝날 때 묻는다(E424).
- 2026-12-21: models가 장세 지표 8개와 쌍 넷을 보고하고(E573) 평가자가 수락 권고했다(E575). 사용자가 `MarketView`와 줄인 창을 확정하고(E579) 시장 값을 KOSPI200 종가와 상위 200종목의 혼합으로 정해(E580) 수락했다(E582). KOSPI200 종가 조회를 connectors에, 지표를 바꾸고 쏠림을 더하는 일을 models에 맡겼다(E583). 그 뒤 data가 KOSPI200 종가를 쌓고 backtest가 부품에 넘긴다.
- 2026-12-21: models가 지표 셋과 쌍 둘을 지수 종가(기본 KOSPI200)로 바꾸고 쏠림을 더했다(E586). connectors는 지수를 고르는 조회를 만들었고(E584), 리드가 수집 컨테이너에서 KOSPI200(`2001`)의 실제 응답을 확인했다(E585). 평가자가 models는 수락 권고, connectors는 반려 권고했다(E587, E588). 사용자가 공개 인터페이스와 범위를 확정해(E589) models를 수락했다(E590). 장세 부품을 쓴 시도는 시도 기록에 없다(`uses_market_trend`만 이름이 비슷함).
- 2026-12-21: connectors가 고친 보고를 평가자가 수락 권고해(E592) 수락했다(E593). KOSPI200 종가를 쌓는 일을 data에, 실험에 넘기는 일을 backtest에 맡겼다(E594).
- 2026-12-21: data가 일봉 수집에 KOSPI200 종가 단계를 더하고(E595), backtest가 저장된 지수 종가를 그날까지만 실험에 넘겼다(E596). 평가자가 둘 다 수락 권고하고(E597) 사용자가 새 모양을 확정해(E598) 수락했다(E599). 지수 종가의 첫 채우기를 통째로 다시 부르는 것은 I58로 미뤘고, 상태 보기의 단계 이름은 infra에 맡겼다(E600).
- 2026-12-21: infra가 `status`에 KOSPI200 종가 단계의 멈춤을 보이게 해(E602) 평가자가 수락 권고하고(E603) 수락했다(E604). 수집 컨테이너를 새로 빌드했다.
- 2026-12-21: 리드가 KOSPI200 종가가 2020년부터 쌓인 것을 보고 장세 지표를 실험에 넣으려 했다. `boosted_trees`가 시장 전체 지표를 받지 않아 쌍 넷만 5일 부스팅에 두 알파와 함께 넣어 돌리고(`h5_boost_a2_pairs`), 시장 지표를 받게 하는 일을 models에 맡겼다(E679).
- 2026-12-21: models가 부스팅 트리가 시장 전체 지표를 받게 하고(E680) 평가자가 수락 권고해(E681) 사용자가 모양을 정하고(E682) 수락했다(E683).
- 2026-12-21: **장세 쌍 실험(시도 25번, 5일 부스팅 + 두 알파 + 쌍 넷).** 순위 상관 0.074(시도 21번 0.080), 비교 기간 비용 앞뒤 -1.0%와 -5.5%(현금 39%, 낙폭 18.5%), 2년 전체 -24.1%와 -29.9%다. 시도 25번은 이 컴퓨터의 GPU, 시도 21번은 맥 CPU에서 학습되어 장치 차이가 섞인다. 같은 실험 ID는 다시 돌리지 않으므로 기준을 GPU로 다시 잴 수 없다. 시장 지표 9개까지 넣은 실험은 보정과 함께 쓸 수 없다는 검사에 걸려 돌지 않았다(I62, E686).
- 2026-12-22: I62(보정과 시장 지표)를 이 작업 안에서 처리하기로 하고 models에 맡겼다(E712).
- 2026-12-22: models가 I62로 보정을 켠 부스팅이 시장 지표를 받게 하고(E713) 평가자가 수락 권고했다(E714). 공개 인터페이스가 바뀌어 사용자 확인을 기다리는 멈춤 항목 R40으로 두고 커밋하지 않았다. 장세 시장 지표 실험도 이 결정을 기다린다.
- 2026-12-22: 사용자가 R40을 확정해(E719) I62의 결과를 수락했다(E720).

### 결정 사항
- 없음
- 테마·업종 파일은 받은 원본 그대로 날짜마다 저장하고, 날마다 받는 일은 수집 서비스에 넣는다(사용자 결정, E436, E437).
- 테마 정보와 주가로 묶은 종목군은 독립된 자료로 쓰고, 테마 정보는 수집기가 정기적으로 받는다(사용자 결정, E459, S30). 종목·날짜마다 어떤 테마 파일을 알고 있었는지는 받은 시각으로 가리고, 받기 전의 날에는 쓰지 않는다(리드가 정함).
- 테마는 테마 ETF가 담은 종목으로 한국부터 모으고, 두 나라에 함께 쓸 분류표를 우리가 둔다. 미국은 M7에서 잇는다(사용자 결정, E469).
- 테마에 업종은 넣고 그룹주는 빼며, 겹치는 테마는 나눠 두고 겹침을 기록한다. 국내 상장 ETF 모두의 구성을 날마다 날짜별 표와 받은 기록으로 저장한다(사용자 결정, E483, E484).
- 부품이 받는 시장 값 `StockHistory.market`(`MarketView`)과 210일 상한에 맞춘 창을 확정한다(사용자 결정, E579).
- 추세·변동성·변동성의 추세는 KOSPI200 종가로, 종목을 봐야 하는 지표는 그날의 상위 200종목으로 계산하고, 쏠림은 둘의 수익률 차이로 만든다(사용자 결정, E580).
- 거래 과열, 상·하한가 기준, 쌍을 곱하는 법, 종목 묶음의 크기, 계산할 수 없는 날은 잠정 결정이다(R19~R23).
- 부품은 자료 종류 `INDEX_CLOSES`와 `Feature.indexes`로 지수 종가를 받고, 지수 이름은 매개변수(기본 KOSPI200)이며 열 이름에 들어간다. 증권사 연결은 `KisIndexSeries`와 `get_index_closes`로 지수를 고른다(사용자 결정, E589).
- 쏠림의 두 쪽은 종목 묶음이 다르다(잠정 결정, R24).
- KOSPI200 종가는 일봉 수집의 단계 `kospi200_close`로 `IndexCloseStore`의 `"KOSPI200"`에 쌓고, 실험은 `require_stored_indexes`로 미리 보아 없으면 시도로 세지 않는다(사용자 결정, E598).
- 부스팅 트리는 종목 통계량과 함께 시장 전체 지표를 그날 모든 종목 행에 같은 값으로 받고, 그 모델은 `training.json`에 `market_features`를 둔다. 순위 선형 구조는 받지 않는다(사용자 결정, E682).
- 보정과 시장 전체 지표는 `market_features_for_stocks`가 참인 구조(부스팅)에서만 함께 쓴다(사용자 결정, E719).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/semantic/Reference.md`
- `reference/research/장세지표목록.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/design/Data.md`
- `knowledge/semantic/design/Connectors.md`
- `knowledge/prospective/Issue.md`
- `src/roboframework/marketdata/kis.py`
- `src/roboframework/storage/__init__.py`
- `src/roboframework/storage/master_files.py`
- `src/roboframework/collector/__init__.py`
- `src/roboframework/collector/master_files.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `tests/unit/roboframework/storage/test_master_files.py`
- `tests/unit/roboframework/collector/test_master_collector.py`
- `reference/api/kis/종목마스터파일.md`
- `reference/research/테마공급원.md`
- `src/roboframework/collector/failures.py`
- `src/roboframework/storage/collection_state.py`
- `src/roboframework/collector/etf_components.py`
- `src/roboframework/storage/etf_components.py`
- `src/roboframework/storage/theme_data/theme_exclusions.csv`
- `src/roboframework/storage/theme_data/theme_links.csv`
- `src/roboframework/storage/theme_data/themes.csv`
- `src/roboframework/storage/theme_membership.py`
- `src/roboframework/storage/theme_taxonomy.py`
- `tests/unit/roboframework/collector/test_etf_collector.py`
- `tests/unit/roboframework/storage/test_etf_components.py`
- `tests/unit/roboframework/storage/test_theme_membership.py`
- `tests/unit/roboframework/storage/test_theme_taxonomy.py`

### 결과
- 장세 지표 9개와 종목 지표와의 쌍 넷, KOSPI200 종가 수집, 시장 지표를 받는 부스팅과 보정을 만들었다. 테마는 국내 ETF 구성을 날마다 받아 분류표(큰 테마 10개, 작은 테마 50개)로 묶는다. 분류표의 과거 검증은 자료가 쌓인 뒤의 일이다.

### 검증
- 실제 시세 실험(시도 29번)이 15분에 끝까지 돌았다(E791). 평가자가 완료 가능을 판정했다.

## M2-T8 통계량과 예측값으로 강화학습 매매 정책을 학습하고 백테스트

- 시작일: 2026-12-17
- 완료일: 2026-12-23
- 근거 문서: [투자 모델 설계](../semantic/design/Models.md), [백테스트 설계](../semantic/design/Backtest.md)
- 참고 자료: [켈리 원칙 조사 메모](../../reference/research/켈리원칙.md)

### 계획
- 먼저 가운데 층인 포트폴리오 전략의 공통 모양과 명세를 설계하고 만든다. 그 위에서 강화학습이 포트폴리오와 현금의 비중을 정한다(S28).
- 포트폴리오 전략은 비용을 못 버는 매매를 막고, 비중에 따라 일부를 사고 일부를 판다.

### 진행 기록
- 2026-12-17: 사용자가 세 층(E434), 일부 매수와 일부 매도(E440), 비용을 막는 두 방법(E464)을 정했다. models에 설계를 맡겼다(E465).
- 2026-12-17: 포트폴리오 설계를 한 번 반려한 뒤 수락했다(E480, E505). 평가자가 규칙을 따로 만들어 28,800일을 흉내 냈고 비중의 합이 늘 1이었다. 사용자가 정할 네 가지는 1일 실험의 숫자와 함께 묻는다.
- 2026-12-20: 사용자가 9절의 남은 셋을 정했다. 예측을 쓰지 않는 포트폴리오는 늘 주식을 담고(E537, S35), 비중을 줄이는 기준과 크기를 믿을 수 없는 모델을 쓰는 법은 하이퍼파라미터로 두어 강화학습이 행동으로 고른다(E538, S34가 S28을 대체). models에 맡겼다(E539).
- 2026-12-20: models가 포트폴리오 전략의 공통 모양, 비용 기준, 저변동성·시장 전체·예측 크기 비중 전략, 하이퍼파라미터를 밝히는 모양을 보고하고(E540) 평가자가 수락 권고했다(E542). 사용자가 공개 인터페이스를 확정하고 skip의 동작만 바꿔(E544) 수락하고(E546) 고침을 맡겼다(E548).
- 2026-12-20: models가 skip이면 지금 종목을 그대로 두게 고치고(E551) 평가자가 수락 권고해(E552) 수락했다(E554). 다음은 `Portfolio.md` 8절의 3(자금 배분이 `kept`의 주식 수를 그대로 둠), 4(백테스트가 전략을 부르고 지금 정책과 견줌), 7(명세)이다.
- 2026-12-20: 8절의 3, 4, 7을 backtest에 맡겼다(E556).
- 2026-12-21: backtest가 8절의 3, 4, 7을 보고하고(E560) 포인터 하나로 반려된 뒤(E562) 고쳐(E565) 평가자가 수락 권고해(E566) 수락했다(E567). 남은 것: 8절 5의 통계량 계산(`volatility_60d`가 없어 저변동성과 크기 비례 전략은 아직 돌 수 없음), 6(속도), 명세의 빈 값(`rank_correlation`, `outlook.error_per_day`, `kept_periods`, `chosen_on`), 8(3층).
- 2026-12-21: 8절 순서 5의 backtest 몫(전략의 통계량 계산)을 backtest에, 순서 6의 models 몫(속도)을 models에 맡겼다(E665).
- 2026-12-21: backtest가 전략의 통계량을 고르는 날의 자료로 계산해 저변동성·크기 비례 전략이 돌게 하고(E666), models가 4절의 속도를 `speed`로 넣었다(E667). 평가자가 둘 다 수락 권고하고(E669) 사용자가 새 이름을 확정해(E670) 수락했다(E671). 남은 것: 명세의 빈 값(`rank_correlation`, `outlook.error_per_day`, `kept_periods`, `chosen_on`)과 8절 순서 8(3층).
- 2026-12-22: 명세의 빈 값 넷을 채우는 일을 backtest에 맡겼다(E712).
- 2026-12-22: backtest가 명세의 빈 값 넷을 채워(E715) 평가자가 수락 권고하고(E717) 사용자가 모양을 확정해(E719) 수락했다(E720). 재는 자료는 잠정이다(R41). 남은 것: 8절 순서 8(3층의 단순한 규칙, 그다음 강화학습).
- 2026-12-22: 3층(운용 층)의 설계를 models에 맡겼다(E721).
- 2026-12-22: models가 3층 설계를 쓰고(E722) 사용자 결정 E723으로 GRPO로 고쳤다(E724). 평가자가 수락 권고하고(E725) 사용자가 시도 세기·홀드아웃·모양을 정해(E726) 수락했다(E727). 만드는 순서 2를 backtest에 맡겼다(E729).
- 2026-12-22: GRPO 학습 고리를 수락했고(E771, E775) 실제 시세로 첫 운용 시도를 돌렸다. GRPO는 같은 비중과 구별되지 않았고, 예측 상위 포트폴리오는 예측이 대부분 음수라 거의 현금이었다(E776).
- 2026-12-22: backtest가 3층 순서 2를 만들었고(E734) 리드가 실제 시세로 그룹 하나의 시간을 잰다. I64의 실험·숙제 쪽을 backtest에 맡겼다(E735).
- 2026-12-22: 순서 1은 반려(E737) 뒤 고쳐 수락하고, 순서 2와 함께 커밋했다(E745). 실제 시세로 그룹 하나 1.49초(E740). 사용자가 3층 백테스트를 models 모양으로 맞추기로 해(E744) 순서 3을 backtest에 맡겼다(E746).
- 2026-12-22: 3층 순서 3을 수락하고 커밋했다(E753). 순서 4의 models 몫(GRPO 정책과 갱신)을 맡겼다(E754).

### 결정 사항
- 비용을 못 버는 매매는 새로 사는 기준을 먼저 만들고, 목표 비중으로 조금씩 옮기는 매매를 더해 각각의 효과를 잰다(사용자 결정, E464).
- 합친 예측을 비용 기준에 쓸 때는 순위 평균이 아니라 예측값의 순서로 종목을 세운다. 갈아타기가 값의 차이를 비용과 견주기 때문이다(리드가 정함).
- 매매 비용은 기대수익률에 반영한다. 비용을 뺀 기대수익률이 양수인 종목만 새로 산다. 여러 날에 나눠 갚는 것으로 보지 않는다(사용자 결정, E509).
- 예측을 쓰지 않는 포트폴리오는 늘 주식을 담고 현금은 운용 층이 정한다(사용자 결정, E537).
- 비중을 줄이는 기준과 크기를 믿을 수 없는 모델을 쓰는 법은 정해 두지 않고, 하이퍼파라미터를 행동으로 만들어 강화학습이 고른다(사용자 결정, E538).
- 포트폴리오 전략의 공개 인터페이스와 하이퍼파라미터 어휘(rebalance, band_upper, band_lower, uncalibrated, exit_rank_multiple)를 확정한다. 값은 포트폴리오의 정체에 넣지 않고 날마다 적으며, 돈을 맡기지 않은 포트폴리오는 기본값으로 돈다(사용자 결정, E544).
- `uncalibrated=skip`이면 지금 종목을 그대로 둔다(사용자 결정, E544).
- 전략 비교도 시도로 센다. 전략 파일 하나가 시도 하나이고, 모델 순위의 시도 수에 들지만 순위에는 서지 않는다. 전략 파일, `compare-strategies`, 하루치 무위험 수익률 식(연이율 ÷ 100 × 7/5 ÷ 365)을 확정한다(사용자 결정, E563).
- 하이퍼파라미터 어휘에 `speed`(0.05~1, 기본 1)를 더하고, 전략의 통계량은 `strategy_feature_choices`로 기본 지표 넷의 열 이름에서 찾는다(사용자 결정, E670).
- 전략 통계량 계산과 속도의 세부는 잠정 결정이다(R33, R34).
- 명세의 빈 값(기간마다 순위 상관, L, 전망 오차, 고른 날)과 `compare_strategies`의 새 인자를 확정한다(사용자 결정, E719).
- 재는 자료는 잠정 결정이다(R41).
- 3층 강화학습은 GRPO로, 어드밴티지의 기준은 그룹의 실제 결과 평균(단순 규칙 둘 포함)이다(사용자 결정, E723).
- 운용 시도는 실험 시도와 따로 세고, 운용 규칙의 홀드아웃은 분기 3번을 실험·포트폴리오와 합쳐 센다. `allocations/`와 3층의 공개 모양을 확정한다(사용자 결정, E726).
- 3층의 세부 값은 잠정 결정이다(R43).
- 리드 판단: GRPO의 어드밴티지는 수락한 설계 11.5대로 그룹(단순 규칙 둘 포함) 평균을 빼고 표준편차로 나눈다. 사용자 결정 E723의 "기준은 그룹의 실제 결과 평균"을 지키고, 표준편차로 나누는 것은 GRPO의 표준 형태라 보상의 크기와 무관하게 학습 속도를 맞춘다. blackboard 문구가 줄여 적은 것이다(E758).
- GRPO는 검증 구간의 마지막 `comparison_days`일을 한 번 평가하는 것으로 시작하고, 끝나지 않은 같은 설정의 시도는 같은 번호로 이어 간다. 학습 고리의 공개 모양과 저장 구조를 확정하고, 바퀴마다 뽑는 포트폴리오는 최소 둘로 한다(사용자 결정, E770).
- 학습 고리의 세부 값은 잠정 결정이다(R49).
- 예측을 쓰는 포트폴리오는 새로 살지를 시장의 몫을 뺀 종목의 몫으로 판단하고 늘 종목을 담는다. 현금은 3층이 정한다(사용자 결정, E777).
- 크기를 맞추지 않은 예측도 그날 평균 기준으로 판단하고, 2층 규칙의 판을 전략 시도·운용 시도의 ID에 넣으며, `market_relative`를 공개한다(사용자 결정, E783). 종목의 몫의 세부는 잠정이다(R50).
- GRPO는 무작위 에피소드로 배우고 검증 구간으로 최선 바퀴를 고르며, 시험은 시간순 워크포워드 구간으로 한다. 시험 기간을 무작위로 골라 나머지로 배우는 방식은 미래 정보가 섞여 쓰지 않는다(사용자 결정, E796, E803). 기본값은 잠정이다(R51).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `projinit.toml`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/semantic/design/Portfolio.md`
- `knowledge/index.md`
- `knowledge/semantic/design/Features.md`
- `knowledge/semantic/design/Models.md`

### 결과
- 세 층의 가운데와 위를 만들었다. 포트폴리오 전략 넷과 날마다의 명세, 종목의 몫으로 사고파는 규칙(2층 판 2), 단순 운용 규칙 둘, Deep Sets식 GRPO 정책, 무작위 에피소드·검증 구간·시간순 워크포워드 3구간의 학습 틀, 운용 시도 기록이다.
- 실제 시세 워크포워드 GRPO(allocations 3번)에서 검증이 첫 바퀴보다 나아지지 않아 정책이 처음 정책과 거의 같았다(이은 시험 하루 보상 3.94bp, 같은 비중 5.30bp). 성과는 S42대로 완료 조건이 아니다. 설계 순서 5·6은 I67로 넘겼다.

### 검증
- 평가자가 학습·검증·시험 사이에 미래 정보가 새지 않고 홀드아웃을 열지 않음을 확인했다(E802). 실제 시세로 allocations 1~3번이 끝까지 돌았다(E776, E795, E811).

## M2-T14 백테스트에 남은 느린 계산(자금 배분, 모의 계좌의 매매와 평가, 전략의 결정)을 재서 Rust로 옮기기

- 시작일: 2026-12-22
- 완료일: 2026-12-23
- 근거 문서: [Rust 확장 설계](../semantic/design/Native.md), [백테스트 설계](../semantic/design/Backtest.md)
- 참고 자료: 없음
- 관련 이슈: I60

### 계획
- engine이 백테스트(3층 그룹 다시 돌리기 포함)를 재서 시간 몫이 큰 순서로 옮길 후보를 고르고, 경계와 결과가 같은지 보는 법을 `Native.md`에 적은 뒤 첫 후보부터 Rust와 Python 대체 경로로 만든다.
- backtest 쪽에서 부를 곳을 잇는 일은 engine의 설계가 나온 뒤 backtest에 맡긴다. 리드가 실제 시세로 전후 시간을 잰다.

### 진행 기록
- 2026-12-22: 사용자가 백테스트에 남은 계산도 Rust로 옮기자고 했다(E742). 3층 GRPO 그룹 하나가 실제 시세에서 포트폴리오·일 5.5밀리초다(E740). engine에 맡겼다(E746).
- 2026-12-22: engine이 재고 `allocate_shares`를 Rust로 옮겼다(E750, 수락 E753). 큰 이득은 `Instrument` 해시와 `equity` 다시 세기에 있어 connectors와 backtest에 맡겼다(E754).

### 결정 사항
- 없음

### 변경 파일
- 없음

### 결과
- 백테스트를 재서 후보를 정하고(Native.md 9절), Rust `allocate_shares`(Python decimal과 같은 값)와 대체 경로, `Instrument` 해시 캐시, `equity`·`weights` 캐시를 들였다. 실제 시세 3층 그룹 하나가 1.49초에서 0.80초가 됐다.
- 계좌 하루를 Rust로 옮기는 남은 후보는 I60과 함께 나중으로 넘겼다.

### 검증
- E750, E753, E762, E763. Rust와 대체 경로가 같은 값을 내는 테스트가 통과한다.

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
