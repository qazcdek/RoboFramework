# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M3-T2 증권사·데이터·LLM 키를 사용자 컴퓨터에 암호화해 보관

- 시작일: 2026-12-24
- 근거 문서: [시스템 구조](../semantic/Architecture.md) 4절·9절, [제품 비전](../semantic/ProductVision.md)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 지금 `.env`에 평문으로 둔 키(한국투자증권 실전·모의, 공공데이터포털, Gemini, 텔레그램 등)를 사용자 컴퓨터에 암호화해 두고, 엔진과 서비스(Docker 포함)가 화면 없이도 다시 켜질 때 읽을 수 있게 한다. 암호화 열쇠를 어디에 두는지(Architecture.md 9절의 미결정)는 engine이 선택지를 조사해 추천과 함께 올리고 잠정안으로 만든다.
- `.env`에서 옮기는 명령과, 키 값을 화면·로그에 내지 않는 규칙을 둔다.

### 진행 기록
- 2026-12-24: engine에 맡겼다(E833).
- 2026-12-24: `roboframework.secrets`를 받아들였다(E834, E837, E839). 사용자가 열쇠 파일 방식을 정했고(E838, S45) 서비스가 저장소를 읽게 하는 일을 infra에 맡겼다.

### 결정 사항
- 없음

### 변경 파일
- 없음

## M3-T4 주문 구성 요소와 재시작 때 잔고·미체결 주문 맞추기

- 시작일: 2026-12-24
- 근거 문서: [연결 설계](../semantic/design/Connectors.md) 5절, [위험 관리 설계](../semantic/design/EngineRisk.md), [자금 배분 설계](../semantic/design/Allocation.md)
- 참고 자료: `reference/api/kis/API목록.csv`, `reference/api/kis/호출유량안내.md`
- 관련 이슈: 없음

### 계획
- connectors가 한국투자증권 모의투자 `BrokerClient` 구현(모의 주소와 `VTTC…` 거래 코드만, 실전 주소로는 주문할 수 없게)을 만들고, engine이 주문 구성 요소(목표 비중 → 자금 배분 → 위험 관리 → 주문, 주문 기록, 재시작 때 `snapshot()`으로 맞춰 보기)를 만든다. 둘의 계약은 기존 `BrokerClient`다.
- 실제 모의투자 호출 확인은 작업자가 `.env`를 읽지 못하므로 리드가 한다(S43: 모의투자 키로만).

### 진행 기록
- 2026-12-24: connectors와 engine에 맡겼다(E835).

### 결정 사항
- 없음

### 변경 파일
- 없음

