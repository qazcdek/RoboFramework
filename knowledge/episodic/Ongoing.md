# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M2-T1 KRX·한국투자증권 Open API와 FMP Starter의 이용 조건과 제공 범위 확인

- 시작일: 2026-12-16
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

### 결정 사항
- 없음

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

## M2-T6 목표 비중을 정수 주식 수로 바꾸는 국내 자금 배분

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [시스템 구조](../semantic/Architecture.md)
- 참고 자료: 없음

### 계획
- backtest 역할(worker-6)에 맡긴다. 작업자가 자금 배분 설계 문서를 먼저 쓰고 목업, 구현, 단위 테스트 순으로 만든다.
- R8 결정을 따른다: 주식 수 내림, 비용 모델로 수수료·세금을 미리 뗌, 0.5%p 미만 차이는 매매하지 않음, M2에서 달러 비중 거부.
- 수락하면 문서 인덱스에 자금 배분 설계 문서를 더한다(리드 범위).

### 진행 기록
- 2026-12-16: 사용자가 R8을 정했다(E101). backtest에 맡겼다(E102).

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
