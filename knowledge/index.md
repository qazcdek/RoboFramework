# 문서 인덱스

프로젝트의 모든 문서로 들어가는 진입점이다. 작업을 시작하기 전에 이 문서에서 해당 작업에 필요한 문서를 찾아 읽는다.

모든 문서는 이 인덱스에서 링크를 따라 도달할 수 있어야 한다. 새 문서를 추가하면 반드시 이 인덱스(또는 인덱스에서 도달 가능한 상위 문서)에 링크를 추가한다. 자세한 규칙은 [문서 작업 규칙](procedural/DocumentationRule.md)을 따른다.

문서는 담는 기억의 종류에 따라 네 폴더에 있다. `procedural/`은 일하는 방법(규칙), `semantic/`은 참인 사실(제품 비전, 구조, 설계), `episodic/`은 일어난 일(작업 기록), `prospective/`는 앞으로 할 일(로드맵, 이슈)이다([문서 위치](procedural/DocumentationRule.md#21-문서-위치)).

## 작업별 읽어야 할 문서

### 제품 이해

이 프로젝트가 무엇을 만들고 어떤 구조로 만드는지 이해할 때 읽는다. 아직 없는 문서는 첫 세션에서 사용자와 함께 만들고 여기에 링크한다.

| 문서 | 설명 |
| --- | --- |
| [제품 비전](semantic/ProductVision.md) | 목적, 핵심 요구사항, 범위 |
| [시스템 구조](semantic/Architecture.md) | 구성 요소, 기술 스택, 디렉터리 구조, 개발 언어와 스타일, 테스트 방식 |
| [README](../README.md "선택") | 저장소 소개와 설치·실행 방법. 없어도 되며, 있으면 사용법이 바뀔 때 함께 고친다. |
| [참고 자료 목록](semantic/Reference.md "선택") | `reference/`의 자료와 어디에 쓰는지. 작업을 시작할 때 관련 자료를 찾는다. |
| [기존 프로젝트 목록](semantic/Legacy.md "선택") | `legacy/`의 기존 프로젝트. 예전 동작이나 결정을 확인할 때 읽는다. |

### 작업 관리

작업을 시작하거나 끝낼 때, 할 일을 계획하거나 이슈를 등록할 때, 커밋하거나 PR을 만들 때 읽는다. 모든 작업은 [로드맵](prospective/Roadmap.md) 또는 [이슈](prospective/Issue.md)의 ID로 시작한다.

| 문서 | 설명 |
| --- | --- |
| [작업 관리 규칙](procedural/TaskRule.md) | 작업 ID(M-T, I, H), 상태 표기(`[ ]`, `[~]`, `[x]`), 작업 흐름, 기록 형식 |
| [로드맵](prospective/Roadmap.md) | 마일스톤별 할 일 목록과 상태 (한 줄씩) |
| [다시 시작할 때 볼 것](prospective/ResumePlan.md) | **2027-01-02 이후 개발을 다시 시작할 때 가장 먼저 읽는다.** 멈춘 때의 상태와 할 차례. 다 하면 지운다. |
| [진행 중](episodic/Ongoing.md) | 진행 중인 작업의 상세 내역 |
| [완료](episodic/Done.md) | 끝난 작업의 상세 기록 |
| [이슈](prospective/Issue.md) | 작업 중 발생한 문제, 계획과 별도의 사용자 요구사항 |
| [검토 대기 목록](prospective/ReviewQueue.md "선택") | 사용자 검토를 미룬 결정. 미룬 결정이 생기면 만든다. |
| [ProjInit 0.6.4 기대 개선점](prospective/ProjInitChecklist.md) | M1 분업 분석에서 ProjInit 0.6.4에 기대하는 개선점 체크리스트. 0.6.4로 올릴 때 반영 여부를 적고 선호로 올릴지 정한다. |
| [자율 실행 기록](episodic/AutonomousRunLog.md "선택") | 작업 하나보다 긴 범위를 맡았을 때 그 범위와 상태. 필요할 때 만든다. |
| [blackboard](episodic/Board.md "선택") | 리드·작업자 팀의 작업 기억. 리드만 쓰고 고치고 지운다. 팀을 켜면 만든다. |
| [사실·결정 목록](semantic/Facts.md "선택") | 작업 뒤에도 다시 쓸, 지금 참인 사실·결정·선호. 작업을 시작할 때 유효한 항목을 읽는다. |
| 사건 기록 (`episodic/Events-M<n>.md`) | 마일스톤마다 그 진행 중에 생긴 사용자·에이전트 사이의 사건. 만들면 여기에 링크한다. |
| [사건 기록 M0](episodic/Events-M0.md) | M0 진행 중에 생긴 사건 |
| [사건 기록 M1](episodic/Events-M1.md) | M1 진행 중에 생긴 사건 |
| [사건 기록 M2](episodic/Events-M2.md) | M2 진행 중에 생긴 사건 |
| [사건 기록 M3](episodic/Events-M3.md) | M3 진행 중에 생긴 사건 |
| [사건 기록 M10](episodic/Events-M10.md) | M10 모델 고도화 진행 중의 사건 |
| [팀 규칙](procedural/TeamRule.md) | 리드·작업자·평가자 팀을 켰을 때의 구성, 범위, 보고·평가 형식, 수락과 반려, 커밋 |
| [커밋 규칙](procedural/CommitRule.md) | 작업 ID 기준 커밋 단위·시점·메시지 형식, `commit-msg` hook |
| [PR 규칙](procedural/PullRequestRule.md) | 쌓는 작업 브랜치, 커밋 후 push, PR 제목·본문, 번호 순서 merge commit, CI |
| [전체 검사 규칙](procedural/CheckRule.md) | 전체 검사를 돌리는 때와 관련 시험만 돌리는 때 |
| [협업 규칙](procedural/CollaborationRule.md) | 두 사람이 함께 개발할 때의 업무 분담, 고치는 곳, 브랜치와 PR, 번호 붙이기, 나누지 않는 것, 시작하는 방법 |

### 상세 설계

구성 요소를 구현하기 전에 읽는다. 구성 요소별 상세 설계 문서는 `knowledge/semantic/design/`에 둔다.

| 문서 | 설명 | 관련 태스크 |
| --- | --- | --- |
| [엔진 설계](semantic/design/Engine.md) | 엔진 Python 패키지의 구조와 공개 심볼, 테스트 위치 | M1-T1 |
| [Rust 확장 모듈 설계](semantic/design/Native.md) | 느린 순수 계산을 옮긴 Rust 확장 모듈, 빌드, Rust가 없을 때의 Python 구현 | M2-T12 |
| [데스크톱 앱 설계](semantic/design/Desktop.md) | 데스크톱 앱의 폴더 구조, 주 프로세스와 화면의 나눔, 빌드와 테스트 | M1-T1 |
| [외부 연결 설계](semantic/design/Connectors.md) | 공통 시장 타입과 `LLMClient`, `BrokerClient`, `MarketDataSource` 추상 클래스 | M1-T2 |
| [투자 모델 설계](semantic/design/Models.md) | `PredictionModel`, `TradingPolicy` 추상 클래스와 투자 모델 설명서, 설명서 파일 | M1-T3 |
| [통계량 설계](semantic/design/Features.md) | 첫 전략(중기 모멘텀)의 종목군, 통계량, 예측 대상의 계산 | M2-T5 |
| [배포 설계](semantic/design/Deploy.md) | 학습·추론 컨테이너 구성과 자동 되살리기, 서비스 실행기 | M1-T4 |
| [피드백 에이전트 설계](semantic/design/EngineFeedback.md) | 텔레그램 승인 요청에 자유 글로 준 피드백으로 그날 매수를 줄여 다시 승인받는 흐름 | M5-T7 |
| [에이전트 설계](semantic/design/EngineAgents.md) | 연구를 자동으로 하는 에이전트의 공통 틀(키, 폴더, 비용, 멈추기, 자료로 잇기)과 전략 수집 에이전트 | M5-T3 |
| [평가와 진화 설계](semantic/design/Evolution.md) | 에이전트와 모델이 나아졌는지 재는 지표, 검증 구간을 막은 진화 순환, 실전 후보 고르기 | M6-T1 |
| [다시 학습 설계](semantic/design/EngineRetrain.md) | 운용 정책을 한 달마다 다시 배우고 사람의 확인 뒤 갈아 끼우는 차례, 견줌, 잠금, 되돌리기 | M6-T4 |
| [실전 투자 설계](semantic/design/EngineLive.md) | 실전 주문을 막고 있는 것과 켜는 차례, 모의와 실전 계좌의 가르기, 멈추기와 되돌리기, 만드는 단계와 사용자가 정할 것 | M7-T4 |
| [평가·진화 순환 설계](semantic/design/EngineEvolution.md) | 에이전트의 제안을 평가해 다음 제안에 돌려주는 순환, 돌려줄 것과 감출 것, 새는 길을 막는 방법, 만들 단계 | M6-T2 |
| [격리 실행 설계](semantic/design/Isolation.md) | 에이전트가 쓴 코드를 파일, 네트워크, 키, 시간, 메모리를 막고 돌리는 구성 도구 | M5-T2 |
| [자금 배분 설계](semantic/design/Allocation.md) | 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 자금 배분과 비용 모델 | M2-T6 |
| [백테스트 설계](semantic/design/Backtest.md) | 성과 지표, 일 단위 실행기, 검증 구간과 홀드아웃 잠금 | M2-T4 |
| [포트폴리오 설계](semantic/design/Portfolio.md) | 예측을 종목과 비중으로 바꾸는 전략, 비용을 보는 매매, 강화학습이 읽을 포트폴리오 명세 | M2-T8 |
| [3계층 모의투자 모델 방법론](semantic/design/ThreeLayerMethods.md) | 실제 운용 조합의 시점·입력·학습·자금 배분, 도식과 재현 절차 | M3-T12 |
| [실험 실행기 설계](semantic/design/Experiments.md) | 모델 실험의 실행, 시도 기록, 명령 | M2-T5 |
| [자기개선 순환(탐색 숙제) 설계](semantic/design/ExperimentsHomework.md) | 매주 알파·모델 탐색 숙제와 4주마다 숙제를 점검해 고치는 순환 | M2-T13 |
| [시세 저장과 수집 설계](semantic/design/Data.md) | 분봉과 일봉의 Parquet 저장소, 수집 기록, 수집기 | M2-T2, M2-T3 |

### 문서 작업

문서를 새로 만들거나 수정할 때 읽는다.

| 문서 | 설명 |
| --- | --- |
| [문서 작업 규칙](procedural/DocumentationRule.md) | 문서 작성 형식, 링크·앵커 규칙, 고아 문서 금지, 문서 우선 원칙 |
| [포인터 규약](procedural/Traceability.md) | 문서에 코드 포인터를 걸 때의 형식 |
| [자료 폴더 규칙](procedural/MaterialRule.md) | 참고 자료 `reference/`, 기존 프로젝트 `legacy/`, 로컬 자료 `private/`, 목록 문서 |
| [검증 도구](procedural/VerificationTools.md) | 링크·고아 문서·포인터 검사 실행 방법 |

### 코드 작업

코드를 작성하거나 수정할 때 읽는다. 코드 작업 전에는 항상 [문서 작업 규칙](procedural/DocumentationRule.md)의 문서 우선 원칙을 먼저 확인한다.

| 문서 | 설명 |
| --- | --- |
| [코드 작업 규칙](procedural/CodeRule.md) | 문서 우선 작업 절차, 디렉터리 구조, 스타일, 테스트, 완료 조건 |
| [포인터 규약](procedural/Traceability.md) | 문서 ↔ 코드 양방향 포인터(구문 트리 심볼 포인터, `@doc:` 포인터, 언어별 심볼 규칙) 규칙 |
| [검증 도구](procedural/VerificationTools.md) | 검사기가 무엇을 검사하는지, 실행 방법, 자동 실행 장치, 설정 |
