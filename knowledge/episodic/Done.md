# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md), [완료 보관 M2](Done-M2.md).

## M3-T3 에이전트 밖의 손실 한도, 주문 한도, 긴급 정지

- 시작일: 2026-12-23
- 완료일: 2026-12-23
- 근거 문서: [시스템 구조](../semantic/Architecture.md), [연결 설계](../semantic/design/Connectors.md) 5절, [제품 비전](../semantic/ProductVision.md)
- 참고 자료: `reference/api/kis/호출유량안내.md`
- 관련 이슈: 없음

### 계획
- 주문이 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐를 때의 위험 관리 단계를 만든다. 모델·에이전트·LLM이 고칠 수 없는 곳(사용자 설정 파일과 코드)에 손실 한도(하루·누적), 주문 한도(주문 하나·하루 금액, 종목 비중, 주문 수), 긴급 정지(파일이나 명령으로 켜면 새 주문을 모두 막음)를 둔다.
- 먼저 engine이 설계 문서(`EngineRisk.md`)를 쓰고 `src/roboframework/risk/`에 만든다. 주문 구성 요소(M3-T4)가 이것을 부른다. 한도의 기본값은 잠정으로 정해 검토 목록에 올린다.

### 진행 기록
- 2026-12-23: engine에 맡겼다(E826).
- 2026-12-23: 보고(E827), 평가 수락 권고(E829), 사용자가 기본값을 확정했다(E830).

### 결정 사항
- 없음
- 한도 기본값과 동작은 사용자가 확정했다(E830, S44). 설정을 주문 컨테이너에 붙이는 방법과 기준 평가액은 M3-T4가 정한다.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineRisk.md`, `knowledge/semantic/design/Engine.md`
- `src/roboframework/risk/`(`__init__.py`, `__main__.py`, `limits.py`, `review.py`, `emergency.py`, `gate.py`, `cli.py`)
- `tests/unit/roboframework/risk/`(test_limits, test_review, test_emergency, test_gate, test_cli)

### 결과
- 주문 앞의 위험 관리 단계 `roboframework.risk`를 만들었다. `review_orders`(순수 함수)가 한도 7종과 늘 거부하는 4가지(통화 다름, 최근가 없음, 현금 초과 매수, 보유 초과 매도)로 주문마다 통과·거부와 이유를 낸다. `RiskGate`는 판정마다 설정을 다시 읽고 거부를 로그에 남긴다.
- 긴급 정지는 정지 파일로 켜지고 `python -m roboframework.risk halt|resume|status`로 다룬다. 설정이 없거나 망가지면 모든 주문을 거부한다.

### 검증
- 평가자가 수락 권고했다(E829). risk 테스트 83개, 전체 `projinit check` 통과. NaN·Infinity 설정 거부, models·llm·네트워크 라이브러리를 가져오지 않음을 평가자가 확인했다.

