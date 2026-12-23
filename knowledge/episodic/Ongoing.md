# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M3-T5 한국투자증권 모의투자로 매일 자동 매매

- 시작일: 2026-12-24
- 근거 문서: [주문 구성 요소 설계](../semantic/design/EngineTrading.md), [위험 관리 설계](../semantic/design/EngineRisk.md), [연결 설계](../semantic/design/Connectors.md) 5.5, [실험 설계](../semantic/design/Experiments.md), [배포 설계](../semantic/design/Deploy.md)
- 참고 자료: `reference/api/kis/API목록.csv`
- 관련 이슈: 없음

### 계획
- 세 부분으로 나눈다. backtest는 지금 연구 설정의 1위 시도(또는 사용자가 고른 시도)로 그날의 목표 비중을 내는 일, engine은 주문 구성 요소를 부르는 명령(받아들이기, 입출금 기록, 회차 실행, 상태)과 경로 계약, infra는 그 둘을 장 시작 전·장 시작 때 매일 돌리는 서비스다. infra는 앞의 둘이 끝난 뒤 맡긴다.
- 첫 모의 주문 전에 사용자에게 확인을 받는다(시작 날짜, 투자 비율 등).

### 진행 기록
- 2026-12-24: backtest와 engine에 맡겼다(E853).

### 결정 사항
- 없음

### 변경 파일
- 없음

## M3-T8 사용자와 소통하는 텔레그램 봇과 미수금 경고

- 시작일: 2026-12-24
- 근거 문서: [제품 비전](../semantic/ProductVision.md), [연결 설계](../semantic/design/Connectors.md)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 봇 하나로 알림(주문·체결·하루 요약, 위험 관리 거부, 맞춰 보기 멈춤, 서비스 실패)과 명령(`/status`, `/halt`, `/resume`, 확인 요청에 승인·거절 버튼)을 한다. 등록된 대화(`TELEGRAM_CHAT_ID`)의 명령만 받고, 봇은 한도를 올리거나 실전을 켤 수 없으며, 승인 대기가 시간을 넘으면 주문하지 않는다(E826 뒤 사용자 대화).
- connectors가 텔레그램 연결(보내기, 받기, 버튼)을 먼저 만들고, 봇 서비스는 infra가 M3-T5 서비스와 함께 붙인다. 미수금 경고는 모의 계좌 조회의 미수 필드로 낸다.

### 진행 기록
- 2026-12-24: connectors에 맡겼다(E853).

### 결정 사항
- 없음

### 변경 파일
- 없음

