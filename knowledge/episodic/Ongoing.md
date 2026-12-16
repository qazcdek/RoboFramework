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
