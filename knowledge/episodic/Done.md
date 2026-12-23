# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md), [완료 보관 M2](Done-M2.md).

## M3-T2 증권사·데이터·LLM 키를 사용자 컴퓨터에 암호화해 보관

- 시작일: 2026-12-24
- 완료일: 2026-12-24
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
- 열쇠 파일 방식과 옮기는 순서는 사용자가 정했다(E838, S45). 세부는 R55.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineSecrets.md`, `Engine.md`, `Deploy.md`, `pyproject.toml`, `uv.lock`
- `src/roboframework/secrets/`, `src/roboframework/services/collection_settings.py`, `deploy/compose.collection.yaml`, `deploy/compose.collection.secrets.yaml`, `deploy/setup.sh`
- 테스트 `tests/unit/roboframework/secrets/`, `services/`의 conftest·test_collection_settings·test_setup_script, `tests/integration/test_compose.py`
- 2026-12-24: infra 후속을 받아들이고(E844~E846) 키 9개를 저장소로 옮겼으며(E848), 사용자가 `.env`의 키 줄을 지운 뒤 서비스가 저장소로 도는 것을 확인했다(E852).

### 결과
- 키 암호화 보관 `roboframework.secrets`(열쇠 파일과 AES-256-GCM 저장 파일, `get_secret`, `set|list|delete|import-env`)를 만들고, 수집 서비스가 저장소를 읽게 했다. `.env`에는 이제 키가 없다.

### 검증
- 평가자가 두 번 수락 권고했다(E837, E845). 수집 컨테이너가 환경 변수 없이 저장소로 설정을 읽고, 모의 계좌 확인 명령이 저장소의 키로 돈다(E852).

## M3-T4 주문 구성 요소와 재시작 때 잔고·미체결 주문 맞추기

- 시작일: 2026-12-24
- 완료일: 2026-12-24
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
- 주문 처리 규칙과 모의 계좌 금액 한도는 사용자가 정했다(E850, S46). 세부는 R57.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineTrading.md`, `Engine.md`, `Connectors.md`
- `src/roboframework/trading/`(records, journal, reconcile, runner), `src/roboframework/broker/kis.py`, `src/roboframework/marketdata/kis.py`, `marketdata/http.py`
- 테스트 `tests/unit/roboframework/trading/`, `broker/test_kis.py`와 fixtures, `marketdata/test_kis.py`, `test_http.py`
- 2026-12-24: 두 쪽을 받아들였다(E843, E847, E849~E851). 리드가 조회 전용 확인 명령으로 모의 계좌를 불러 PAPER, 현금 10,000,000원을 받았다(E848).

### 결과
- 주문 구성 요소 `roboframework.trading`(맞춰 보기 → 자금 배분 → 위험 관리 → 주문, 덧붙이는 주문 기록, 회차 멱등, `adopt`와 입출금 기록)과 한국투자증권 모의투자 `KisPaperBroker`(모의 주소와 `VTTC` 코드만)를 만들었다.

### 검증
- 평가자가 수락 권고했다(E849). marketdata·broker·trading·risk 테스트 701개, 전체 `projinit check` 통과. 실제 모의 계좌 조회 성공(E848). 주문·취소의 실제 응답은 M3-T5의 첫 모의 매매에서 확인한다.

## M3-T7 한국투자증권의 수수료·세금 기준을 자금 배분의 비용 모델에 정확히 적용

- 시작일: 2026-12-23
- 완료일: 2026-12-24
- 근거 문서: [자금 배분 설계](../semantic/design/Allocation.md) 3절
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 한국투자증권 국내 주식의 매매 수수료(온라인·API 기준, 유관기관 제비용 포함)와 증권거래세·농어촌특별세(시장별, 시행 연도별)를 조사해 출처와 함께 적고, `CostModel` 구현으로 넣는다. 모의투자 계좌의 수수료 기준도 확인한다.
- 백테스트와 실험의 연구 설정 비용(지금은 `buy_fee_rate` 등 비율)과의 관계를 정한다. 연구 설정을 바꾸면 판이 바뀌므로 바꿀지는 잠정으로 정해 검토 목록에 올린다.

### 진행 기록
- 2026-12-23: backtest에 맡겼다(E826).
- 2026-12-23: `KisCostModel`을 받아들였고(E828, E829, E832), 사용자가 연구 설정을 지금 바꾸기로 해(E830) 연구 설정에 넣는 일을 다시 맡겼다.

### 결정 사항
- 없음
- 연구 설정을 지금 한국투자증권 기준으로 바꾼다(사용자, E830). 세부는 R54, R56.

### 변경 파일
- 없음
- `knowledge/semantic/design/Allocation.md`, `Backtest.md`, `Experiments.md`
- `src/roboframework/allocation/kis_costs.py`, `costs.py`, `__init__.py`, `src/roboframework/backtest/research.py`, `runner.py`, `allocation_run.py`
- 테스트 `test_kis_costs.py`, `test_costs.py`, `test_research.py`, `test_runner.py`, `test_allocation_run.py`
- 2026-12-24: 후속을 수락하고 연구 설정 v5를 만들었다(E840~E842).

### 결과
- 한국투자증권 비용 모델 `KisCostModel`(뱅키스 수수료, 매도 거래세·농특세를 시장과 시행 기간별로, 원 미만 버림, ETF 매도세 0)을 만들고 출처를 Allocation.md 3.5에 적었다.
- 연구 설정에 비용 모델 종류(`"rate"`, `"kis"`)를 두고 백테스트가 거래일마다 그날 세율을 쓰게 했다. 연구 설정 v5부터 `"kis"`로 평가한다.

### 검증
- 평가자가 두 번 수락 권고했다(E829, E841). `"rate"` 결과가 바뀌기 전과 비트까지 같음을 테스트가 지킨다. backtest·experiments·allocation 테스트 785개 통과.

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

