# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md), [완료 보관 M2](Done-M2.md).


## I128 완화·정식 모델 심사와 모의 운용 확인을 연결하기

- 시작일: 2027-01-02
- 완료일: 2027-01-02
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 두 층의 열린 관문 1을 같은 예측·포트폴리오 조합으로 확인하고, 통과한 후보만 격리된 곳에서 강화학습을 돌린다.
- 모의 앱과 매매 장부에서 동일한 정책·목표로 대사한 거래일의 증거를 검사한다. 완화의 20거래일과 정식의 5거래일을 따로 판정하고 실전 허가는 기존 절차로 확인한다.

### 진행 기록
- 2027-01-02: 작업을 시작했다.
- 2027-01-02: 격리 학습과 모의 목표 받기, 거래일별 장부 대사와 정책 전환을 연결했다. 정식의 모의 판정에 수익률 조건을 두지 않았다. 시도 33은 열린 1층 비교에 필요한 504일보다 짧은 378일의 예측을 지니므로 해당 관문으로 실행하지 않는다. 별도의 시도 34 archive26-v5 후보는 열린 1층을 통과했으나 결합 포트폴리오의 상관 0.908이 2층 상한 0.90을 넘어 학습을 시작하지 않았다.
- 2027-01-02: 앞 기록에서 archive26-v5와 짝지은 후보는 forecast_size였다. pressure-six의 forecast_size 조합도 2층에서 거절됐다. archive26-v5와 slow_trade는 2층의 조정 샤프 1.636, 추가 기여 점수 0.999, 최대 상관 0.868로 열린 두 관문을 통과했다.
- 2027-01-02: 같은 시세로 열린 두 관문을 다시 통과하고 RTX 5070 Ti에서 폭 32·씨앗 0의 첫 학습 바퀴를 마쳤다. 결정은 39회, 학습·검증 기록은 94.2초다. 폭과 비용 후 성과는 별도 비교 대상으로 남았다.
- 2027-01-02: 완료 절차의 `facts` 절차: E3296의 운영 원칙을 S93과 설계에 반영했다.
- 2027-01-02: 완료 절차의 정본 병합: EngineLive 7.8·7.8.1절, EngineTrading 3.3·9.3절, Experiments 5.9·9.16.1절, Portfolio 11.11·12절과 ResumePlan에 반영했다.

### 결정 사항
- 완화는 열린 관문 1과 격리 GRPO, 모의 20거래일과 사전 성과다. 정식은 현행 심사 통과 뒤 모의 5거래일 운영 검사만 보며, 두 경로 모두 실전 전환의 별도 승인이 필요하다. (사용자 결정, E3296)

### 변경 파일
- `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/EngineLive.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Portfolio.md`, `src/roboframework/experiments/allocation.py`, `src/roboframework/experiments/candidates.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_pointer.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/replay.py`, `src/roboframework/experiments/research_gate.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/models/allocation_policy.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/trading.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/live_access.py`, `src/roboframework/trading/live_change.py`, `src/roboframework/trading/live_commands.py`, `src/roboframework/trading/live_days.py`, `src/roboframework/trading/live_ledger.py`, `src/roboframework/trading/paper_import.py`, `src/roboframework/trading/paper_pilot.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/soft_live_evidence.py`, `src/roboframework/trading/soft_live_guard.py`, `tests/unit/roboframework/experiments/test_research_gate.py`, `tests/unit/roboframework/experiments/test_tool_columns.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/trading/test_fills.py`, `tests/unit/roboframework/trading/test_live_change.py`, `tests/unit/roboframework/trading/test_live_ledger.py`, `tests/unit/roboframework/trading/test_open_broker.py`, `tests/unit/roboframework/trading/test_paper_import.py`, `tests/unit/roboframework/trading/test_paper_pilot.py`, `tests/unit/roboframework/trading/test_runner.py`, `tests/unit/roboframework/trading/test_soft_live_evidence.py`, `tests/unit/roboframework/trading/test_soft_live_guard.py`

### 결과
- 완화 열린 관문과 격리 GRPO, 모의 20거래일 및 사전 성과, 정식 합격 후보의 성과 조건 없는 모의 5거래일을 구현했다. 두 경로가 실제 목표 지문, 주문·체결·마감 대사와 기존 실전 허가를 함께 확인한다. 실제 모의 시작과 실전 전환은 운영에서 따로 승인한다.
- 명령과 자격의 연결은 [묶음을 바꾸는 명령](../semantic/design/EngineLive.md#75-묶음을-바꾸는-명령), [모의 검증](../semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증), [연구용 명령](../semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습)에 정리했다.

### 검증
- 로컬 관련 통합 시험 934건, 마지막 수정 영역 126건과 PyTorch 없이 증거를 읽는 시험을 통과했다. [GitHub 전체 검사](https://github.com/qazcdek/RoboFramework/actions/runs/53298010208)가 082eaed7에서 성공했다. archive26-v5와 slow_trade가 실제 시세의 열린 두 관문을 통과했고 RTX 5070 Ti에서 학습 첫 바퀴까지 관측했다.


## I127 모델 실험의 환경 명세 저장과 재현

- 시작일: 2027-01-02
- 완료일: 2027-01-02
- 근거 문서: [실험 환경 명세와 재현](../semantic/design/Experiments.md#511-실험-환경-명세와-재현)
- 참고 자료: 로컬 자료

### 계획
- 열린 연구의 실제 실행 입력과 장치를 시도마다 고정하고, 저장 명세로 새 폴더에서 재현한다.

### 진행 기록
- 2027-01-02: 저장 시도 29를 CPU와 CUDA로 각각 재현한 차이를 바탕으로 계산 장치와 시세 사본을 보존할 항목으로 정했다.

- 2027-01-02: 예측, 전략, 운용 시도를 실행 사본과 환경 명세에 묶고, 새 장부에서 사본 지문과 입력을 검증하도록 구현했다.
- 2027-01-02: 임시 Git 저장소를 다음 커밋으로 옮겨도 원래 커밋의 코드와 스레드 설정으로 예측·정답 지문을 재현했다. 독립 평가에서 사본 손상, 현재 학습 관문, 중단 시도의 씨앗과 예측 번호를 확인했다.
- 2027-01-02: E3295를 사실·결정 S92로 기록했다. 정본은 실험 실행기 설계 5.11과 이어받기 문서에 반영했다.

### 결정 사항
- 새 모델 실험은 실행 환경을 자동 저장하고 동일한 조건에서 다시 돌릴 수 있게 한다. (사용자 요청, E3295)

### 변경 파일
- `src/roboframework/experiments/`, `tests/unit/roboframework/experiments/`, `knowledge/semantic/design/Experiments.md`

### 결과
- 새 열린 연구 시도에 `environment.json`과 입력 사본을 남긴다. 새 폴더에서 `replay` 명령으로 저장한 조건을 복원하고 예측·정답 또는 일별 결과 지문을 대조한다.
- 로컬에 있는 커밋은 임시 폴더에 펼쳐 그 소스를 검증한다. 이후 사라진 미커밋 소스를 Git에서 되살릴 수는 없다.

### 검증
- 재현 및 기존 호환 시험 19건과 독립 재현 시험 15건을 통과했다.
- 저장소 밖에 임시 폴더를 둔 ProjInit 전체 검사에서 Python 시험, 앱 시험·타입 검사, 문서 및 포인터 검사까지 통과했다.


## I124 모델 관리 화면의 시도 목록을 칸마다 오름·내림차순으로 정렬하기(GitHub #17)

- 시작일: 2027-01-01
- 완료일: 2027-01-01
- 근거 문서: [모델 관리 화면](../semantic/design/Desktop.md#57-모델-관리-화면)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- Desktop.md 5.7의 시도 목록에 칸 정렬 규칙(정렬 기준, 순서 바꾸기, 빈 값과 실패 행, 동률)을 먼저 적는다.
- models.ts에 정렬 함수를 두고 ModelsPanel.vue의 칸 머리에 정렬 단추와 aria-sort를 붙인다.
- 단위 시험과 화면 시험을 더하고 npm test, npm run typecheck를 통과시킨다.

### 진행 기록
- 2027-01-01: 작업을 시작했다.
- 2027-01-01: Desktop.md 5.7에 칸 정렬 규칙을 먼저 적고, models.ts에 nextAttemptSort, attemptSortKey, sortAttempts를, ModelsPanel.vue에 칸 머리의 정렬 단추와 aria-sort를 더했다. 앱 단위 시험 628건, Electron 시험 7건, 타입 검사와 빌드를 통과했다.
- 2027-01-01: 완료 절차의 `facts` 절차: 사실·결정 목록은 운영 담당만 쓰므로(협업 규칙 4절) 올리지 않았다. 잠정 결정은 PR 본문의 확인 필요에 적는다.
- 2027-01-01: 완료 절차의 정본 병합: Desktop.md 5.7에 칸 정렬 규칙을 먼저 적었고 구현이 그대로 따른다.

### 결정 사항
- 정렬 단추는 오름차순, 내림차순, 정렬 없음(엔진의 차례) 차례로 돈다. GitHub #17이 열어 둔 두 방식 가운데 엔진의 차례로 돌아갈 수 있는 쪽을 잠정으로 골랐고, PR 본문의 확인 필요에 적는다.
- 화면이 숨긴 숫자(기간이나 견준 지수를 모르는 수익률)는 값이 없는 것으로 보아 맨 아래에 둔다. 숨긴 값이 차례로 드러나지 않게 하기 위해서다.
- 탭을 바꾸면 정렬을 푼다. 예측 탭의 성적은 조정 샤프, 운용 탭의 성적은 하루 평균 수익률이라 같은 칸의 뜻이 다르다.
- 이슈 번호 I124는 사용자의 지시로 앱 담당이 붙였다. 협업 규칙 4절은 새 번호를 운영 담당만 붙이게 하므로 PR 본문에 알린다.
- 2027-01-01 사용자가 대화에서 정렬 차례를 기본(엔진의 차례), 오름차순, 내림차순, 기본으로 확정했다. 잠정으로 고른 차례와 같다.
- 2027-01-01 사용자가 대화에서 성적 칸은 종류가 섞인 그대로의 값으로 견주라고 정했다. Desktop.md 5.7의 성적 줄에 적었다.

### 변경 파일
- `knowledge/semantic/design/Desktop.md`, `src/desktop/renderer/models.ts`, `src/desktop/renderer/ModelsPanel.vue`, `tests/unit/desktop/renderer/models.test.ts`, `tests/unit/desktop/renderer/ModelsPanel.test.ts`

### 결과
- 모델 관리 화면의 시도 목록 여덟 칸에 오름·내림차순 정렬 단추와 aria-sort를 더했다. 값이 없는 시도는 늘 맨 아래, 같은 값은 번호 차례다.

### 검증
- 2027-01-01 Mac 전체 검사: 검사기와 pytest 통과. npm test는 pytest 직후 부하에서 DockerCleanupPanel.test.ts의 60ms 실시간 대기 시험 1건이 떨어졌고, 그 파일을 세 번, npm test 전체(628건)를 다시 돌려 모두 통과했다. 이 작업과 관계없는 시각 의존 시험이다. typecheck, build, Electron 7건 통과.


## M3-T8 사용자와 소통하는 텔레그램 봇과 미수금 경고

- 시작일: 2026-12-24
- 완료일: 2026-12-30
- 근거 문서: [제품 비전](../semantic/ProductVision.md), [연결 설계](../semantic/design/Connectors.md)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 봇 하나로 알림(주문·체결·하루 요약, 위험 관리 거부, 맞춰 보기 멈춤, 서비스 실패)과 명령(`/status`, `/halt`, `/resume`, 확인 요청에 승인·거절 버튼)을 한다. 등록된 대화(`TELEGRAM_CHAT_ID`)의 명령만 받고, 봇은 한도를 올리거나 실전을 켤 수 없으며, 승인 대기가 시간을 넘으면 주문하지 않는다(E826 뒤 사용자 대화).
- connectors가 텔레그램 연결(보내기, 받기, 버튼)을 먼저 만들고, 봇 서비스는 infra가 M3-T5 서비스와 함께 붙인다. 미수금 경고는 모의 계좌 조회의 미수 필드로 낸다.

### 진행 기록
- 2026-12-24: connectors에 맡겼다(E853).
- 2026-12-24: 텔레그램 봇 연결을 받아들였다(E855, E857, E860). 리드가 실제 봇으로 보내기와 만료 처리를 확인했다. 봇 서비스와 미수금 경고가 남았다.
- 2026-12-24: 버튼 응답 뒤 메시지를 고쳐 버튼을 없애고 결과를 남기게 했고 사용자와 실제 봇에서 확인했다(E887~E897).
- 2026-12-29: 가짜 모의 계좌에서 원화 D+2 예수금이 음수이고 주문 가능액이 양수이면 매수·매도가 모두 나가던 문제를 재현했다. 새 주문을 모두 막고 미수금을 알리게 했다. 승인과 자동 목록, 승인 뒤 잔고가 바뀐 당일 회차에 적용한다. 미리 보기 저장 실패와 회차 결과 저장 사이의 재시작에서도 경고를 확인했다. 가짜 엔진·서비스 시험 554건, API 8건, Compose 구성 3건이 통과했고 독립적으로 엔진·명령·서비스 334건을 다시 통과했다. 운영 적용은 별도 승인에 남았다.
- 2026-12-30: E3263의 모의 매매 교체로 미수금 주문 차단과 경고를 운영 이미지에 함께 반영했다. 정상 시작과 버전을 확인했다.
- 2026-12-30: 완료 절차의 `facts` 절차: 텔레그램 경고와 음수 원화 예수금 대응은 기존 S12에 있다. 새로 올릴 항목은 없다.
- 2026-12-30: 완료 절차의 정본 병합: Connectors.md 8.3, Deploy.md 13.3~13.5, EngineTrading.md 6·9.6에 차단과 알림이 이미 반영돼 있다.

### 결정 사항
- 없음

### 변경 파일
- `src/roboframework/services/trading.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/results.py`, `src/roboframework/trading/runner.py`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/EngineTrading.md` 등. 승인 알림 변경 `7579ac0a`, `4c259968`과 미수금 차단 변경 `d4fa1643`에 전체 목록이 있다.

### 결과
- 모의 텔레그램 승인·만료와 알림을 확인했다. 원화 D+2 예수금이 음수이면 모의 매수와 매도를 막고 미수 금액을 알린다. 음수 잔고는 가짜 계좌에서 검증했고 E3263 승인으로 12월 30일 18:39 모의 매매에 반영했다.

### 검증
- 가짜 계좌와 모의 봇의 관련 시험 456건 통과. GitHub 전체 검사 52769941366은 소스 aa380ef5에서 통과했다. 배포된 모의 매매와 텔레그램 컨테이너는 정상 상태였다.


## I117 모의 매매에서 검증한 이미지의 실전 반영 절차와 동일 이미지 검사 만들기

- 시작일: 2026-12-30
- 완료일: 2026-12-30
- 근거 문서: [배포 설계](../semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 실전 영향을 태스크에서 확인하고 재빌드 없이 같은 이미지를 모의·가짜 실전 구성에서 확인한다.
- 후보 검증의 결과를 남기고 실제 실전 배포와 주문 권한은 현행 절차에 맡긴다.

### 진행 기록
- 2026-12-30: 작업을 시작했다.
- 2026-12-30: 같은 이미지 ID와 소스 리비전을 실전 반영 후보의 기록으로 남기고 계좌별 기능의 검증 범위를 구분하는 절차를 정했다. 네트워크와 호스트 코드 없이 후보의 설치 코드로 두 매매 구성을 확인하는 시험을 더했다.
- 2026-12-30: 독립 평가에서 시작 전 임시 마운트 경로, 외부 Compose 환경 설정 차단과 코드 잠금의 거절 문구를 보강했다. `m3-f24e5bda`로 모의·실전 구성 두 건을 통과했고 다른 리비전은 두 구성 모두 띄우기 전에 거절했다.
- 2026-12-30: 완료 절차의 `facts` 절차: 적용 절차를 설계 문서에 기록했다.
- 2026-12-30: 완료 절차의 정본 병합: 배포 설계 7.2절과 13.15.3절에 모의·실전 후보의 동일 이미지 검사와 운영 반영 절차를 적었다.

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/ResumePlan.md`, `knowledge/semantic/design/Deploy.md`, `tests/integration/test_live_trading.py`

### 결과
- 모의에서 확인한 동일 이미지를 다시 빌드하지 않고 가짜 실전 구성까지 검증하는 절차와 시험을 갖췄다. 실제 실전 적용은 기존의 배포 승인과 주문 잠금 절차를 따른다.

### 검증
- 실제 후보 f24e5bda의 격리 모의·실전 시작 2건 통과. 다른 리비전은 두 구성에서 시작 전에 거절. 매수·매도·취소는 코드 잠금으로 가짜 통신 호출 0건.


## I115 실시간 시세의 세션별 수신 지연을 계측하고 한 세션의 대기가 다른 세션을 늦추는 경로를 줄이기

- 시작일: 2026-12-29
- 완료일: 2026-12-29
- 근거 문서: [실시간 수집과 하루 기록](../semantic/design/Data.md#139-하루-기록-읽기)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 한 세션의 정상적인 대기가 다른 세션의 시세를 밀리게 하는 재현을 회귀 시험으로 남긴다. 세션별 수신 대기, 거래소 시각과의 차이, 저장 시간을 재어 원인을 구분한다. 읽기 순서를 바꾸는 일은 소켓의 빈 읽기와 부분 메시지, 재접속을 검토한 뒤 진행한다.

### 진행 기록
- 2026-12-29: `bd8a67bb` 인수인계 뒤 시작했다. 저장 시세에서 실전 체결의 202초 차이를 확인했으며, 가짜 시세에서 다른 세션의 대기로 처리량이 줄어드는 조건을 독립적으로 재현했다.
- 2026-12-29: 실시간 수집기의 저장 구간마다 세션별 읽기 대기·메시지 수·채널별 시세 지연과 저장 시간을 집계하도록 했다. 가짜 웹소켓에서 실전 단독은 120건, 모의 동시 연결은 실전 61건을 처리했다. 잘못된 시각 한 건이 다음 정상 체결의 저장을 막지 않는 것도 독립 평가에서 확인했다. 실제 운영 지연의 원인 확인과 순차 대기 개선은 남았다.
- 2026-12-29: 트래픽을 받은 두 KIS 세션에서 첫 바이트의 대기를 10ms로 줄인다. 두 세션이 1초간 조용하면 기존 대기로 돌아가고, 단일 세션과 기존 가짜 연결은 기존 대기를 쓴다. 두 세션의 부하를 바꾼 가짜 웹소켓 시험에서 많은 쪽은 67/120건에서 120/120건으로 늘었고, 적은 쪽은 6/6건을 순서대로 받았다.
- 2026-12-29: 완료 절차의 `facts` 절차: 새 사용자 결정 없음
- 2026-12-29: 완료 절차의 정본 병합: Data.md 13.4에 두 세션의 읽기 대기와 한계를 적었다.

### 결정 사항
- 없음

### 변경 파일
- `knowledge/semantic/design/Data.md`, `src/roboframework/collector/realtime.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`

### 결과
- 세션별 계측과 정상 읽기의 순차 대기 완화를 완료했다. 운영 마감 판정과 실제 지연 원인 확인은 M3-T10에서 잇는다.

### 검증
- 가짜 서비스·KIS 연결·수집기·저장·감시 관련 240건 통과. 독립 평가에서 회귀 11건과 웹소켓 대기·프레임 4건을 다시 통과했다.


## I114 Mac에서 XGBoost와 PyTorch를 함께 불러오는 엔진 시험의 작업자 중단 고치기

- 시작일: 2026-12-29
- 완료일: 2026-12-29
- 근거 문서: [XGBoost와 PyTorch를 한 프로세스에서 쓰지 않는다](../semantic/design/Engine.md#13-xgboost와-pytorch를-한-프로세스에서-쓰지-않는다)
- 참고 자료: 없음
- 관련 이슈: I112, I113

### 계획
- Mac의 XGBoost 시험을 PyTorch가 올라간 pytest 작업자와 분리한다. 단독과 병렬 실행에서 시험의 판정이 남는지 확인하고, 실제 Mac의 재현 두 건과 전체 시험에서 재확인한다.

### 진행 기록
- 2026-12-29: 앱 PR #16의 Mac 재현에서 PyTorch를 먼저 불러온 두 XGBoost 시험이 `DMatrix`에서 SIGABRT로 중단됨을 확인했다. 나머지 실패 두 건은 Git 아카이브와 Linux 마운트 목록이 없는 단위 시험(I113)으로 분리했다.
- 2026-12-29: Mac에서 표시된 XGBoost 시험만 정확한 시험 ID로 새 Python 프로세스에서 실행하게 했다. Linux에서 Mac 분기를 켜고 병렬 실행해 매개변수, 실제 건너뜀, 일반 실패와 SIGABRT가 각각 부모 결과에 전달되는 것을 확인했다. 실제 Mac 전체 재시험은 남아 있다.
- 2026-12-29: 앱 `3c5ad4b`의 실제 Mac에서 기존 XGBoost 재현 두 건과 I113 시험이 모두 통과했다. 전체 시험은 11,544건 통과, 1건 실패, 473건 건너뜀으로 끝났다. 남은 실패는 공통 모델 부품 검사의 `boosted_trees` 행이었다. PyTorch를 먼저 가져온 단독 실행에서도 SIGABRT로 재현됐다.
- 2026-12-29: 부품 검사의 `boosted_trees` 매개변수에 기존 격리를 적용했다. Linux에서 Mac 분기를 켜 같은 시험 ID를 PyTorch가 올라간 병렬 작업자에서 실행하고, 인접한 세 선형 모델 시험은 원래 작업자에서 실행되는 것을 확인했다.
- 2026-12-29: Linux의 모델 단위 시험 1,189건 통과, 기존 건너뜀 2건을 확인했다. 실제 `DMatrix`를 만든 시험 19건에 모두 Mac 격리 표시가 있었다. 독립 평가에서는 Mac 분기를 켠 병렬 실행으로 기본 부품 31건을 모두 통과했고 XGBoost 행만 자식에서 돌았다.

- 2026-12-29: 앱 `e4a589e7`에서 실제 Mac 전체 시험이 끝났다. `Engine.md` 1.3에 정해 둔 격리와 구현이 일치함을 확인했고 이 환경의 확인 결과를 인수인계 문서에 반영했다.

### 결정 사항
- 없음

### 변경 파일
- `knowledge/semantic/design/Engine.md`, `tests/unit/roboframework/models/conftest.py`, `test_boosted_trees.py`, `test_calibration.py`, `test_devices.py`, `test_short_horizons.py`
- `tests/unit/roboframework/models/test_part_checks.py`

### 결과
- Mac에서는 XGBoost로 실제 학습하는 모델 시험을 새 Python 프로세스에서 실행한다. 시험 ID와 단언을 유지하고 자식 시험의 결과를 부모 pytest에 전달한다.

### 검증
- 앱 `e4a589e7`의 실제 Mac에서 PyTorch 선행 로드 뒤 기본 부품 XGBoost 시험이 종료 코드 0으로 통과했다. 전체 pytest는 11,545건 통과, 0건 실패, 473건 건너뜀, 종료 코드 0이었다. [Mac 검증 보고](https://github.com/qazcdek/RoboFramework/pull/16#issuecomment-8176258478)
- [앱 커밋 Ubuntu 검사](https://github.com/qazcdek/RoboFramework/actions/runs/52460902883), [엔진 수정 커밋 Ubuntu 검사](https://github.com/qazcdek/RoboFramework/actions/runs/52458580462) 통과.


## I110 텔레그램 모의·실전 보유 종목을 이름으로 보기

- 시작일: 2026-12-29
- 완료일: 2026-12-29
- 근거 문서: [텔레그램 명령](../semantic/design/Deploy.md#144-명령)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 모의와 실전의 저장된 보유에서 종목명과 수량을 표시하고 가짜 계좌로 검증한다.

### 진행 기록
- 2026-12-29: 작업을 시작했다.
- 2026-12-29: 가짜 모의·실전 조회에서 종목명, 코드 대체, 한국 시각, 쪽 나누기와 계좌 경계를 검증했다. 독립 평가에서 종목 마스터가 없을 때 기본 구성이 계속 뜨도록 선택 덧붙임으로 분리했고, 손상된 압축 자료는 종목명 조회에서 건너뛰도록 보완했다.
- 2026-12-29: 실전 봇에는 조회 시각과 보유 코드·수량만 주는 파일 교환을 확인했다. 실전 주문 잠금은 유지한다. 운영 적용 범위는 별도 승인을 받는다.
- 2026-12-29: 완료 절차의 `facts` 절차: 종목명 조회와 실전 파일 교환의 경계를 정본에 기록했다. 새 사실 항목은 추가하지 않았다.
- 2026-12-29: 완료 절차의 정본 병합: Deploy.md 14.1·14.4·14.9 및 Connectors.md 8.3에 명령, 선택 마운트, 두 계좌의 조회 범위를 반영했다.

### 결정 사항
- 없음

### 변경 파일
- 텔레그램 명령 파서, 서비스, 실전 보유 조회 파일, 매매 고리와 종목명 읽기
- 종목 마스터 Compose 덧붙임, 단위·구성 시험, 설계 및 인수인계 문서

### 결과
- 모의·실전 포트폴리오에 저장된 종목명과 수량을 표시하고 이름 미등록 종목은 코드로 표시한다. 운영 적용은 별도 승인 뒤 진행한다.
- 자동 포인터 검토가 가리킨 Connectors.md 8.3과 Deploy.md 13.3·13.5.1·13.15를 구현과 대조했다. 매매 고리의 조회 게시와 손상된 마스터의 대체 동작을 설계에 덧붙였다.

### 검증
- ProjInit 문서·포인터·작업·훅 검사, 전체 Python 및 데스크톱 테스트·타입 검사, 관련 단위 시험 796개와 종목명 Compose 구성 시험 1개 통과. 가짜 실전 장부의 게시·조회와 계좌 간 분리를 독립 평가에서 확인했다.


## I108 실전 텔레그램 정지와 해제를 목업으로 표시하기

- 시작일: 2026-12-28
- 완료일: 2026-12-28
- 근거 문서: [텔레그램 명령](../semantic/design/Deploy.md#144-명령)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 실전 전용 이름에 준비 중이라는 목업 답만 둔다. 가짜 텔레그램과 임시 계좌로 두 상태가 보존되는지 확인하고 실제 동작은 구현하지 않는다.

### 진행 기록
- 2026-12-28: 작업을 시작했다.
- 2026-12-28: 가짜 계좌에서 두 명령이 준비 중이라고 답할 뿐이며 실전·모의 정지 파일을 건드리지 않는 것을 확인했다.
- 2026-12-28: 완료 절차의 `facts` 절차: 목업의 범위를 정본 설계에 적었다. 별도 사실은 추가하지 않았다.
- 2026-12-28: 완료 절차의 정본 병합: Deploy.md 14.4와 Connectors.md 8.3에 목업과 기능의 경계를 적었다.

### 결정 사항
- 없음

### 변경 파일
- `src/roboframework/notify/telegram.py`, `src/roboframework/services/telegram_service.py`, `tests/unit/roboframework/services/test_telegram_live.py`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Connectors.md`

### 결과
- 실전 전용 정지·해제의 안내 목업만 마련했다. 어떤 계좌의 상태도 바꾸지 않으며 실제 동작 구현은 이후로 남겼다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#83-받기 ↔ src/roboframework/notify/telegram.py#Command: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다

### 검증
- 가짜 텔레그램과 임시 모의·실전 정지 파일을 사용한 관련 시험 392개 통과.


## I107 텔레그램에서 모의 계좌만 긴급 정지하거나 풀기

- 시작일: 2026-12-28
- 완료일: 2026-12-28
- 근거 문서: [텔레그램 명령](../semantic/design/Deploy.md#144-명령), [위험 관리 명령](../semantic/design/EngineRisk.md#52-명령)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 모의 전용 명령을 추가하고 기존 전체 긴급 정지를 보존한다. 가짜 텔레그램과 모의·실전 정지 파일을 사용해 계좌 분리와 잘못된 구성의 거절을 확인한다.

### 진행 기록
- 2026-12-28: 작업을 시작했다.
- 2026-12-28: 모의 전용 명령에서 실전 한도 오배선, 외부 정지 경로, 같은 정지 파일을 거절하도록 했다. 같은 수신 묶음에서는 뒤에 온 긴급 정지가 앞선 해제로 풀리지 않는 것을 확인했다.
- 2026-12-28: 완료 절차의 `facts` 절차: 명령의 범위와 분리 조건은 정본 설계에 적었다. 별도 사실은 추가하지 않았다.
- 2026-12-28: 완료 절차의 정본 병합: Deploy.md 14.4·14.6.2·14.10, Connectors.md 8.3, EngineRisk.md 5.2를 갱신했다.

### 결정 사항
- 없음

### 변경 파일
- `src/roboframework/notify/telegram.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/telegram_live.py`, `src/roboframework/services/halt_place.py`, `src/roboframework/risk/cli.py`, `src/roboframework/risk/emergency.py`
- `tests/unit/roboframework/services/test_telegram_live.py`, `tests/unit/roboframework/services/test_telegram_feedback.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/EngineRisk.md`

### 결과
- 모의 계좌만 정지·해제하는 텔레그램 명령을 추가하고, 기존 전체 정지와 계좌 분리 안전장치를 보존했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#83-받기 ↔ src/roboframework/notify/telegram.py#Command: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리 ↔ src/roboframework/services/halt_place.py#halt_file_of: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1467-시험 ↔ tests/unit/roboframework/services/test_telegram_feedback.py#test_halt_runs_before_buttons: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만 ↔ tests/unit/roboframework/services/test_telegram_live.py#World: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineRisk.md#52-명령 ↔ src/roboframework/risk/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- 가짜 모의·실전 계좌 및 정지·해제 순서 회귀를 포함해 관련 시험 639개 통과, 2개 건너뜀. Python 전체와 데스크톱 검증 명령 통과.


## I104 텔레그램에서 모의 계좌 보유 종목을 조회하기

- 시작일: 2026-12-28
- 완료일: 2026-12-28
- 근거 문서: [텔레그램 명령](../semantic/design/Deploy.md#144-명령), [계좌 상태](../semantic/design/EngineApi.md#22-get-v1account)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- `/paper_portfolio`로 최근 모의 계좌 스냅샷의 보유 종목과 수량을 조회한다. 조회 기준 시각을 밝히고 긴 목록은 페이지로 나눈다. `/paper_fills`로 모의 체결을 갱신하며 먼저 안내한 `/fills`도 같은 명령으로 받는다. 가짜 텔레그램과 지어낸 장부로 요청부터 답까지 확인한다.

### 진행 기록
- 2026-12-28: 작업을 시작했다.
- 2026-12-28: 가짜 장부를 읽기 전용으로 사용하는 수집 이미지에서 모의 보유 종목과 한국 시각 기준을 확인했다. 텔레그램 연결과 서비스 단위 시험으로 쪽 이동, 빈 계좌, 실전 계좌 거절 및 체결 명령 별칭을 확인했다.
- 2026-12-28: 완료 절차의 `facts` 절차: 명령의 접두어와 동작을 배포 및 텔레그램 연결 설계에 기록해 사실 목록에는 따로 올리지 않았다.
- 2026-12-28: 완료 절차의 정본 병합: Deploy.md 텔레그램 명령과 Connectors.md 명령 받기에 반영했다.

### 결정 사항
- 없음

### 변경 파일
- `src/roboframework/notify/telegram.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Connectors.md`

### 결과
- 텔레그램 /paper_portfolio에서 마지막 모의 계좌 조회의 종목 코드와 수량을 한국 시각과 함께 20종목씩 보여준다. /paper_fills와 기존 /fills는 같은 체결 갱신으로 연결한다. 가짜 장부로 검증했으며 운영 반영 승인은 별도다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#83-받기 ↔ src/roboframework/notify/telegram.py#Command: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- Claude 작업을 제외한 사본에서 회귀 시험 667개 통과. 네트워크 없는 수집 이미지에서 가짜 장부를 읽고 원본이 보존되는 것을 확인.


## I103 모의 체결을 주문 완료 30분 뒤와 텔레그램 요청에 갱신하기

- 시작일: 2026-12-28
- 완료일: 2026-12-28
- 근거 문서: knowledge/semantic/design/Deploy.md 13.8
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 모의 주문 완료 30분 뒤에 기존 체결 기록 명령을 한 번 부른다. 허락된 텔레그램 대화의 `/fills` 요청은 별도로 받고, 주문 흐름과 장 마감 단계는 보존한다.

### 진행 기록
- 2026-12-28: 작업을 시작했다.
- 2026-12-28: 주문 접수 때 저장한 상태와 개별 체결을 내는 장부가 따로 있고, 체결은 지금 장 마감 뒤에만 장부에 적는 것을 확인했다. 사용자 요청에 따라 주문 완료 30분 뒤의 자동 조회와 텔레그램 수동 조회를 함께 맡겼다. 기존 관련 시험 270개가 통과했다.
- 2026-12-28: 가짜 증권사의 부분 체결 및 전체 체결을 서비스에서 기존 체결 기록기에 넘겼다. 앱이 읽는 체결 수량과 평균가를 확인했다. 같은 응답의 재조회에는 중복 기록이 없고, 재시작 뒤 자동 시도가 중복되지 않았다.
- 2026-12-28: 완료 절차의 `facts` 절차: 이번 동작은 매매 및 텔레그램 설계에 기록해 사실 목록에는 따로 올리지 않았다.
- 2026-12-28: 완료 절차의 정본 병합: Deploy.md의 하루 차례·상태 파일·투자 이력·텔레그램 명령과 Connectors.md의 받기에 반영했다.

### 결정 사항
- 없음

### 변경 파일
- `src/roboframework/notify/telegram.py`, `src/roboframework/services/trading.py`, `src/roboframework/services/telegram_folder.py`, `src/roboframework/services/telegram_service.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Connectors.md`

### 결과
- 모의 주문 완료 30분 뒤 한 번, 또는 텔레그램 /fills 접수 때 증권사가 확인한 새 체결을 기록한다. 주문 접수 원본은 보관하고 앱이 읽는 체결 수량과 평균가를 갱신한다. 가짜 서비스로 검증했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#83-받기 ↔ src/roboframework/notify/telegram.py#Command: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#143-텔레그램-폴더 ↔ src/roboframework/services/telegram_folder.py#TelegramFolder: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#71-단위-테스트 ↔ tests/unit/roboframework/services/test_trading_service.py#FakeCommands: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- 격리된 사본 Python 11,705개 통과·123개 건너뜀. 데스크톱 621개와 타입 검사, ProjInit 스테이징 검사 8개 통과.


## I91 Mac에서 가짜 서버를 닫는 시험 13건이 실패함: `test_gemini.py`와 `test_http.py`의 `DripServer.close`가 듣는 소켓에 `shutdown`을 불러 `OSError: [Errno 57]`가 난다. 두 운영체제에서 기다리는 스레드를 깨우고 끝나게 한다(앱 담당이 PR #9에서 알림)

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-27: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: 없음

### 결정 사항
- 없음

### 변경 파일
- `.env.example`, `deploy/compose.collection.yaml`, `deploy/compose.experiments.yaml`, `deploy/compose.homework.yaml`, `deploy/compose.realtime.yaml`, `deploy/compose.trading.bundle.yaml`, `deploy/compose.trading.feedback.yaml`, `deploy/compose.trading.live-ledger.yaml`, `deploy/compose.trading.policy-pointer.yaml`, `deploy/compose.trading.retrain.yaml`, `deploy/compose.trading.yaml`, `deploy/compose.yaml`, `deploy/sandbox-requirements.txt`, `deploy/sandbox.Dockerfile`, `deploy/sandbox.Dockerfile.dockerignore`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/EngineLive.md`, `knowledge/semantic/design/EngineRetrain.md`, `knowledge/semantic/design/EngineRisk.md`, `knowledge/semantic/design/EngineSecrets.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `knowledge/semantic/design/Models.md`, `src/desktop/main/agentScoreboard.ts`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/modelCandidates.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCandidates.ts`, `src/desktop/main/sampleScoreboard.ts`, `src/desktop/renderer/AgentScoreboardPanel.vue`, `src/desktop/renderer/AgentsPanel.vue`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/CandidateBundleCard.vue`, `src/desktop/renderer/CandidateWatchRow.vue`, `src/desktop/renderer/ModelCandidatesPanel.vue`, `src/desktop/renderer/ModelsPanel.vue`, `src/desktop/renderer/ScoreboardWeeks.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/modelCandidates.ts`, `src/desktop/renderer/models.ts`, `src/roboframework/agents/cli.py`, `src/roboframework/agents/convert.py`, `src/roboframework/agents/env.py`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/files.py`, `src/roboframework/agents/paths.py`, `src/roboframework/agents/proposals.py`, `src/roboframework/agents/retrain.py`, `src/roboframework/agents/retrain_change.py`, `src/roboframework/agents/retrain_check.py`, `src/roboframework/agents/retrain_child.py`, `src/roboframework/agents/retrain_data.py`, `src/roboframework/agents/retrain_judge.py`, `src/roboframework/agents/retrain_pointer.py`, `src/roboframework/agents/retrain_shadow.py`, `src/roboframework/agents/retrain_state.py`, `src/roboframework/agents/schedule.py`, `src/roboframework/agents/scoreboard_view.py`, `src/roboframework/agents/scores.py`, `src/roboframework/agents/settings.py`, `src/roboframework/agents/tool_check.py`, `src/roboframework/agents/tool_code.py`, `src/roboframework/agents/tool_column.py`, `src/roboframework/agents/tool_files.py`, `src/roboframework/agents/tool_judge.py`, `src/roboframework/agents/tool_night.py`, `src/roboframework/agents/tool_runner.py`, `src/roboframework/backtest/alpha_screening.py`, `src/roboframework/backtest/feature_correlation.py`, `src/roboframework/backtest/gate_measure.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/predictions.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/broker/__init__.py`, `src/roboframework/broker/client.py`, `src/roboframework/broker/kis.py`, `src/roboframework/broker/kis_account.py`, `src/roboframework/broker/kis_live.py`, `src/roboframework/broker/kis_orders.py`, `src/roboframework/experiments/allocation.py`, `src/roboframework/experiments/bundle_returns.py`, `src/roboframework/experiments/candidates.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/column_files.py`, `src/roboframework/experiments/confirmation_run.py`, `src/roboframework/experiments/deploy_steps.py`, `src/roboframework/experiments/exploration_run.py`, `src/roboframework/experiments/exploration_slot.py`, `src/roboframework/experiments/full_history.py`, `src/roboframework/experiments/gate1.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/live_pointer.py`, `src/roboframework/experiments/live_pointer_change.py`, `src/roboframework/experiments/policy_pointer.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/portfolio_choice.py`, `src/roboframework/experiments/portfolio_cli.py`, `src/roboframework/experiments/portfolio_confirmation.py`, `src/roboframework/experiments/portfolio_holdout.py`, `src/roboframework/experiments/prediction_cli.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/screening.py`, `src/roboframework/experiments/shadow_targets.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/features/__init__.py`, `src/roboframework/features/history.py`, `src/roboframework/features/market_view.py`, `src/roboframework/features/selected.py`, `src/roboframework/features/tool_columns.py`, `src/roboframework/features/windows.py`, `src/roboframework/isolation/__init__.py`, `src/roboframework/isolation/docker.py`, `src/roboframework/isolation/errors.py`, `src/roboframework/isolation/limits.py`, `src/roboframework/isolation/session.py`, `src/roboframework/isolation/session_helper.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis.py`, `src/roboframework/models/__init__.py`, `src/roboframework/models/experiment.py`, `src/roboframework/models/experiment_model.py`, `src/roboframework/models/fake_market.py`, `src/roboframework/models/part_checks.py`, `src/roboframework/notify/__init__.py`, `src/roboframework/notify/live.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/risk/__init__.py`, `src/roboframework/risk/cli.py`, `src/roboframework/risk/emergency.py`, `src/roboframework/risk/gate.py`, `src/roboframework/risk/limits.py`, `src/roboframework/risk/review.py`, `src/roboframework/secrets/__init__.py`, `src/roboframework/secrets/access.py`, `src/roboframework/secrets/envfile.py`, `src/roboframework/secrets/live_order.py`, `src/roboframework/secrets/store.py`, `src/roboframework/services/agent_failures.py`, `src/roboframework/services/agent_schedule.py`, `src/roboframework/services/bundle_settle.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/engine_api.py`, `src/roboframework/services/live_check.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/retrain_notices.py`, `src/roboframework/services/retrain_ready.py`, `src/roboframework/services/secret_split.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/telegram_folder.py`, `src/roboframework/services/telegram_retrain.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/trading/accounts.py`, `src/roboframework/trading/auto_switch.py`, `src/roboframework/trading/bundle_month.py`, `src/roboframework/trading/bundle_sources.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/compare.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/live_access.py`, `src/roboframework/trading/live_commands.py`, `src/roboframework/trading/live_guard.py`, `src/roboframework/trading/live_ledger.py`, `src/roboframework/trading/live_permit.py`, `src/roboframework/trading/live_release.py`, `src/roboframework/trading/open_broker.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/reconcile.py`, `src/roboframework/trading/results.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/split.py`, `src/roboframework/trading/targets.py`, `src/roboframework/trading/terminal.py`, `tests/conftest.py`, `tests/integration/test_compose.py`, `tests/integration/test_isolation.py`, `tests/unit/desktop/e2e/app.e2e.ts`, `tests/unit/desktop/live/engineApi.live.ts`, `tests/unit/desktop/live/screens.live.ts`, `tests/unit/desktop/main/agents.test.ts`, `tests/unit/desktop/main/engine.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/renderer/AgentScoreboardPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/ModelCandidatesPanel.test.ts`, `tests/unit/desktop/renderer/ModelsPanel.test.ts`, `tests/unit/desktop/renderer/models.test.ts`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_framework.py`, `tests/unit/roboframework/agents/test_prompt_versions.py`, `tests/unit/roboframework/agents/test_retrain.py`, `tests/unit/roboframework/agents/test_retrain_change.py`, `tests/unit/roboframework/agents/test_retrain_shadow.py`, `tests/unit/roboframework/agents/test_scoreboard_view.py`, `tests/unit/roboframework/agents/test_tool_check.py`, `tests/unit/roboframework/agents/test_tool_column.py`, `tests/unit/roboframework/agents/test_tool_night.py`, `tests/unit/roboframework/agents/test_trade_agent.py`, `tests/unit/roboframework/api/test_agents.py`, `tests/unit/roboframework/api/test_app.py`, `tests/unit/roboframework/api/test_keys.py`, `tests/unit/roboframework/broker/kis_guard.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/broker/test_kis_live.py`, `tests/unit/roboframework/broker/test_kis_live_orders.py`, `tests/unit/roboframework/experiments/test_allocation.py`, `tests/unit/roboframework/experiments/test_bundle_returns.py`, `tests/unit/roboframework/experiments/test_candidates.py`, `tests/unit/roboframework/experiments/test_deploy_steps.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/experiments/test_live_targets.py`, `tests/unit/roboframework/experiments/test_policy_pointer.py`, `tests/unit/roboframework/experiments/test_portfolio_holdout.py`, `tests/unit/roboframework/experiments/test_shadow_targets.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/experiments/test_tool_columns.py`, `tests/unit/roboframework/features/test_parts.py`, `tests/unit/roboframework/features/test_tool_columns.py`, `tests/unit/roboframework/isolation/test_docker_args.py`, `tests/unit/roboframework/isolation/test_image.py`, `tests/unit/roboframework/isolation/test_run_once.py`, `tests/unit/roboframework/isolation/test_session.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis.py`, `tests/unit/roboframework/marketdata/test_kis_allowed.py`, `tests/unit/roboframework/models/test_fake_market.py`, `tests/unit/roboframework/models/test_part_checks.py`, `tests/unit/roboframework/models/test_tool_columns_experiment.py`, `tests/unit/roboframework/notify/test_live.py`, `tests/unit/roboframework/risk/test_cli.py`, `tests/unit/roboframework/risk/test_emergency.py`, `tests/unit/roboframework/risk/test_gate.py`, `tests/unit/roboframework/risk/test_limits.py`, `tests/unit/roboframework/secrets/test_access.py`, `tests/unit/roboframework/secrets/test_cli.py`, `tests/unit/roboframework/secrets/test_envfile.py`, `tests/unit/roboframework/services/test_agent_schedule.py`, `tests/unit/roboframework/services/test_bundle_settle.py`, `tests/unit/roboframework/services/test_compose_files.py`, `tests/unit/roboframework/services/test_live_check.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_retrain_night.py`, `tests/unit/roboframework/services/test_secret_split.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_telegram_retrain.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/trading/conftest.py`, `tests/unit/roboframework/trading/test_bundle_month.py`, `tests/unit/roboframework/trading/test_cli.py`, `tests/unit/roboframework/trading/test_history.py`, `tests/unit/roboframework/trading/test_journal.py`, `tests/unit/roboframework/trading/test_live_guard.py`, `tests/unit/roboframework/trading/test_live_ledger.py`, `tests/unit/roboframework/trading/test_live_permit.py`, `tests/unit/roboframework/trading/test_named_account.py`, `tests/unit/roboframework/trading/test_open_broker.py`, `tests/unit/roboframework/trading/test_runner.py`, `tests/unit/roboframework/trading/test_split.py`

### 결과
- 가짜 서버를 닫는 시험이 Mac에서도 통과한다. 앱 담당이 고친 커밋(3c982f6)이 든 PR #13의 브랜치로 Mac에서 전체 시험을 돌려 9,386건이 통과했고, 실패한 두 건은 다른 까닭이라 I98로 나눴다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력 ↔ src/roboframework/backtest/alpha_screening.py#alpha_columns: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행 ↔ src/roboframework/backtest/gate_measure.py#predict_table: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관 ↔ src/roboframework/backtest/feature_correlation.py#CORRELATION_STEP: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관 ↔ src/roboframework/backtest/feature_correlation.py#correlatable_features: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#63-run_walk_forward ↔ src/roboframework/backtest/validation.py#make_live_targets: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#63-run_walk_forward ↔ src/roboframework/backtest/validation.py#predict_forward: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#63-run_walk_forward ↔ src/roboframework/backtest/validation.py#train_final_model: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#64-predictiontable ↔ src/roboframework/backtest/predictions.py#PredictedDay: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#72-잠금-평가 ↔ src/roboframework/backtest/holdout.py#HoldoutEvaluator: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#553-조회 ↔ tests/unit/roboframework/broker/test_kis.py#test_closed_orders_cannot_be_cancelled: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#HttpRequest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#81-만들기 ↔ src/roboframework/notify/telegram.py#TelegramBot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#83-받기 ↔ src/roboframework/notify/telegram.py#TelegramBot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#134-상태-파일 ↔ src/roboframework/services/trading.py#TradingDayState: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 198개

### 검증
- 앱 담당이 Mac에서 돌린 전체 pytest(PR #13 본문): 9,386 통과, 400 건너뜀, 2 실패(I98). test_gemini.py와 test_http.py의 실패 없음


## I94 다시 배운 정책을 모델 화면에 바르게 보이기

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: [데스크톱 모델 관리](../semantic/design/Desktop.md#57-모델-관리-화면), [가리키는 파일의 1층과 정책](../semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책)
- 참고 자료: 없음

### 계획
- 모델 화면에 다시 배운 정책의 예측 선택과 배운 시각 정보를 표시한다.
- 계좌 상태를 만드는 연동 시험 자료에 현재 평가액을 더하고 Mac에서 재검사한다.

### 진행 기록
- 2026-12-27: PR #10과 #11이 병합된 최신 M3의 `e6a7bda`에서 시작했다.
- 2026-12-27: 다시 배운 정책의 선택 이유, 배운 정보, 설정 충돌 문구를 모델 화면에 반영했다. 가짜 계좌 상태에 `equity`를 더한 뒤 이전에 실패하던 계좌 및 체결 비교 시험을 포함해 Mac 연동 시험 20개가 통과했다.
- 2026-12-27: GitHub에서 PR #12가 `m3-accounts-safety`에 병합된 것을 확인했다(`0d0476c`).
- 2026-12-27: 사실·결정 목록에 별도로 옮길 항목은 없다. 동작은 [데스크톱 모델 관리](../semantic/design/Desktop.md#57-모델-관리-화면)에 반영했다.

### 결정 사항
- 없음

### 변경 파일
- 모델 관리의 응답 타입·화면·시험과 [데스크톱 앱 설계](../semantic/design/Desktop.md), 계좌·체결 비교 연동 시험의 가짜 계좌 상태.

### 결과
- 모델 화면에 다시 배운 정책의 예측 선택 이유, 배운 달·자료 끝·변경 시각과 운용 시도 번호를 함께 설정한 경우의 경고를 표시한다. 빈 정보는 “모름”으로 보인다.
- 가짜 계좌 상태에 `equity`를 추가해 Mac에서 계좌와 체결 비교 연동 시험을 다시 통과시켰다.

### 검증
- 병합한 최신 M3에서 `npm test` 581개와 `npm run typecheck` 통과.
- PR #12에서 `npm run test:live` 20개 통과·선택 시험 1개 건너뜀, `npm run test:e2e` 7개 통과.


## I96 에이전트 성적표 화면의 비용을 `costs`로 그리기(앱 담당): 화면이 `arms[].spent_krw`를 읽어 기록 없음과 읽지 못함을 가르지 못한다. `costs[]`의 `state`(`none`, `broken`, `ok`)로 가르고, 칸이 없으면 옛 엔진으로 보아 지금처럼 보인다(EngineApi.md 2.26.1)

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-27: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Desktop.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `knowledge/semantic/design/Models.md`, `src/roboframework/agents/env.py`, `src/roboframework/agents/files.py`, `src/roboframework/agents/tool_check.py`, `src/roboframework/agents/tool_code.py`, `src/roboframework/agents/tool_files.py`, `src/roboframework/agents/tool_judge.py`, `src/roboframework/agents/tool_runner.py`, `src/roboframework/features/__init__.py`, `src/roboframework/features/selected.py`, `src/roboframework/features/tool_columns.py`, `src/roboframework/isolation/docker.py`, `src/roboframework/models/experiment.py`, `src/roboframework/models/experiment_model.py`, `src/roboframework/models/part_checks.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/engine_api.py`, `src/roboframework/services/live_check.py`, `tests/unit/roboframework/agents/test_tool_check.py`, `tests/unit/roboframework/features/test_tool_columns.py`, `tests/unit/roboframework/isolation/test_run_once.py`, `tests/unit/roboframework/models/test_part_checks.py`, `tests/unit/roboframework/models/test_tool_columns_experiment.py`, `tests/unit/roboframework/services/test_live_check.py`

### 결과
- 성적표 화면이 판마다의 비용을 costs로 그려 기록 없음과 읽지 못함을 가른다(PR #11).
- 다시 볼 문서 절: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인 ↔ src/roboframework/services/engine_api.py#read_env_file: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기 ↔ src/roboframework/agents/errors.py#AgentFileError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기 ↔ src/roboframework/agents/files.py#read_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Features.md#118-dailyseries의-새-열 ↔ src/roboframework/models/experiment.py#Experiment: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Features.md#82-종목군 ↔ src/roboframework/features/selected.py#compute_selected_features: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Features.md#84-자동-검사 ↔ tests/unit/roboframework/models/test_part_checks.py#TestPartSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리 ↔ tests/unit/roboframework/isolation/test_run_once.py#FakeHost: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리 ↔ tests/unit/roboframework/isolation/test_run_once.py#FakeProcess: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것 ↔ src/roboframework/models/experiment_model.py#train_experiment: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Models.md#112-실험-파일 ↔ src/roboframework/models/experiment.py#Experiment: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- npm test 578개 통과(병합한 상태)


## I90 새 모델 후보 화면 만들기

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: [엔진 API 2.17.1](../semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기), [데스크톱 모델 후보](../semantic/design/Desktop.md#571-모델-후보-화면)
- 참고 자료: 없음

### 계획
- 모델 후보의 읽기 경로와 화면을 만들고, 응답의 미확인 상태와 엔진의 순서를 보존한다.
- 문서 예 넷과 연결 끊김, Mac의 창 크기와 키보드를 검증한다.

### 진행 기록
- 2026-12-27: 최신 M3의 `ff93675`에서 I90을 시작했다.
- 2026-12-27: 모델 후보 조회와 화면을 붙였다. 문서의 예 넷과 끊김·복구를 1200·560·420px Mac 예시 창에서 확인하고, Tab·Enter·Space로 메뉴와 상세를 조작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Desktop.md

### 결정 사항
- 없음

### 변경 파일
- 모델 후보의 IPC·API 읽기·예시 자료, 모델 후보 화면과 시험, [데스크톱 앱 설계](../semantic/design/Desktop.md).

### 결과
- 앱에 모델 후보 화면을 넣은 PR #10을 병합했다. 최신 코드와 합쳐 앱 시험 578개와 빌드가 통과했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#552-모의만-부르기 ↔ src/roboframework/broker/kis.py#PAPER_CALLS: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#554-주문과-취소 ↔ src/roboframework/broker/kis.py#DuplicateOrderError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#HttpRequest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인 ↔ src/roboframework/services/engine_api.py#read_env_file: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트 ↔ tests/integration/test_compose.py#test_collection_image_runs_without_gpu_or_training_libraries: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트 ↔ tests/integration/test_compose.py#test_experiments_container_reads_data_and_writes_only_the_journal: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트 ↔ tests/integration/test_compose.py#test_feedback_container_sees_only_its_folders_and_no_broker_or_bot_keys: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트 ↔ tests/integration/test_compose.py#test_gpu_check_fails_loudly_without_a_gpu: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트 ↔ tests/integration/test_compose.py#test_images_carry_the_built_rust_extension_without_rust: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#41-창과-앱-수명 ↔ src/desktop/main/app.ts#StartOptions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#410-자동-투자 ↔ src/desktop/main/engine.ts#createEngineSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#411-docker-정리 ↔ src/desktop/main/engine.ts#createEngineSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#412-에이전트 ↔ src/desktop/main/engine.ts#createEngineSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#4121-성적표-읽기 ↔ src/desktop/main/agentScoreboard.ts#parseAgentScoreboard: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#414-체결-견줌 ↔ src/desktop/main/engine.ts#createEngineSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 37개

### 검증
- npm test 통과, npm run build 통과, check_docs와 check_pointers 통과(병합한 상태)


## I88 에이전트 성적표 화면 만들기

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: [엔진 API 성적표](../semantic/design/EngineApi.md#2261-성적표), [데스크톱 성적표](../semantic/design/Desktop.md#5111-에이전트-성적표)
- 참고 자료: 없음

### 계획
- 읽기 전용 성적표를 전략 카드 화면에 넣고 I87 연결 처리에 잇는다.
- 문서의 예 넷과 연결 끊김, Mac의 좁은 창과 키보드를 확인한다.

### 진행 기록
- 2026-12-27: 최신 `m3-accounts-safety`의 `f094dd5`에서 I88을 시작했다.
- 2026-12-27: 전략 카드 화면에 성적표를 붙이고 I87의 연결 복구를 사용했다. 문서 예 네 가지와 끊김·복구를 Mac Electron 창 너비 1200·560·420px에서 열었고, 가로 넘침과 Tab·Enter·Space로 여닫는 조작을 확인했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Desktop.md

### 결정 사항
- 없음

### 변경 파일
- `src/desktop/main/`의 성적표 읽기와 예시 자료, `src/desktop/renderer/`의 성적표, `tests/unit/desktop/`의 시험, [데스크톱 앱 설계](../semantic/design/Desktop.md).

### 결과
- 앱의 전략 카드 화면에 에이전트 성적표를 넣은 PR #9를 병합했다. 최신 브랜치에 합쳐 앱 시험 560개와 빌드가 통과했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#613-접근-토큰 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1311-피드백-반영f6-켤-때만 ↔ src/roboframework/services/trading_feedback.py#TradingFeedback: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#13111-아침 ↔ src/roboframework/services/trading_feedback.py#TradingFeedback.write_context: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#13112-tick마다 ↔ src/roboframework/services/trading_feedback.py#TradingFeedback.tick: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#134-상태-파일 ↔ src/roboframework/services/trading.py#TradingDayState: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ src/roboframework/services/targets.py#TargetsLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#143-텔레그램-폴더 ↔ src/roboframework/services/telegram_folder.py#TelegramFolder: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#146-글-받기피드백-f5-켤-때만 ↔ src/roboframework/services/telegram_feedback.py#FeedbackDesk: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#147-에이전트-창구켤-때만 ↔ src/roboframework/services/telegram_agents.py#AgentsDesk: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길 ↔ src/roboframework/services/telegram_agents.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1472-받기 ↔ src/roboframework/services/telegram_agents.py#AgentsDesk.work_once: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1473-보내기 ↔ src/roboframework/services/telegram_agents.py#AgentsDesk.send_one: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 208개

### 검증
- npm test 560개 통과, npm run build 통과, check_docs와 check_pointers 통과(병합한 상태)


## I95 하루 손실 한도(3%)가 걸리지 않음: 하루 한 번 도는 회차가 하루 시작 평가액을 그 자리에서 세고 바로 견줘 손실이 늘 0이다(`trading/runner.py`의 `_account_state`). 누적 손실 한도(15%)는 걸린다. 앞 거래일의 평가액에서 잰다(EngineLive.md 7.4)

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-27: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: 없음

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/EngineLive.md`, `knowledge/semantic/design/EngineRetrain.md`, `knowledge/semantic/design/EngineRisk.md`, `knowledge/semantic/design/EngineSecrets.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `src/roboframework/agents/retrain.py`, `src/roboframework/agents/retrain_change.py`, `src/roboframework/agents/retrain_judge.py`, `src/roboframework/agents/retrain_shadow.py`, `src/roboframework/agents/retrain_state.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/deploy_steps.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/policy_pointer.py`, `src/roboframework/experiments/shadow_targets.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/retrain_notices.py`, `src/roboframework/services/telegram_retrain.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/results.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/split.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_retrain_change.py`, `tests/unit/roboframework/agents/test_retrain_shadow.py`, `tests/unit/roboframework/experiments/test_deploy_steps.py`, `tests/unit/roboframework/experiments/test_shadow_targets.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_retrain_night.py`, `tests/unit/roboframework/services/test_telegram_retrain.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/trading/test_journal.py`, `tests/unit/roboframework/trading/test_runner.py`, `tests/unit/roboframework/trading/test_split.py`

### 결과
- 하루 손실 한도를 앞 거래일의 평가액부터 재게 고쳤다. 임의 계좌 900개에서 한도에 닿은 매수가 모두 막히고 매도는 모두 나갔다(EngineTrading.md 5.1). 28일 저녁 배포에 든다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#613-접근-토큰 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ src/roboframework/services/targets.py#TargetsLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_calendar_is_wrong_only_when_the_close_is_after_the_previous_trading_day: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_calendar_that_turns_out_wrong_while_waiting_fails_then: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_close_arriving_during_the_run_is_not_missed: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_close_just_before_the_last_time_still_makes_the_targets: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_other_refusals_are_not_retried: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_stale_adjusted_that_never_resolves_names_the_adjusted_prices: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_stale_adjusted_waits_and_is_made_again_when_adjusted_prices_change: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_stale_calendar_that_never_resolves_fails_at_the_last_time: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_stale_calendar_waits_and_is_made_again_when_the_close_arrives: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_waiting_survives_a_restart_and_a_stop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_waiting_written_by_the_old_version_compares_the_close_only: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기 ↔ tests/unit/roboframework/services/test_targets_service.py#test_wrong_calendar_fails_at_once_without_waiting: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 42개

### 검증
- uv run pytest -n auto --maxprocesses 8 --dist worksteal: a69eee5를 커밋할 때 복제본에서 통과


## I89 한 주문의 금액 한도를 넘는 보유가 나눠 팔리지 않아 끝내 팔리지 않음

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-27: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: 없음

### 결정 사항
- 없음

### 변경 파일
- `.env.example`, `deploy/compose.trading.policy-pointer.yaml`, `deploy/compose.trading.retrain.yaml`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/EngineLive.md`, `knowledge/semantic/design/EngineRetrain.md`, `knowledge/semantic/design/EngineRisk.md`, `knowledge/semantic/design/EngineSecrets.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `src/roboframework/agents/env.py`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/retrain.py`, `src/roboframework/agents/retrain_change.py`, `src/roboframework/agents/retrain_check.py`, `src/roboframework/agents/retrain_child.py`, `src/roboframework/agents/retrain_data.py`, `src/roboframework/agents/retrain_judge.py`, `src/roboframework/agents/retrain_pointer.py`, `src/roboframework/agents/retrain_shadow.py`, `src/roboframework/agents/retrain_state.py`, `src/roboframework/agents/schedule.py`, `src/roboframework/experiments/bundle_returns.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/deploy_steps.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/policy_pointer.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/shadow_targets.py`, `src/roboframework/risk/gate.py`, `src/roboframework/services/agent_failures.py`, `src/roboframework/services/agent_schedule.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/retrain_notices.py`, `src/roboframework/services/retrain_ready.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/telegram_folder.py`, `src/roboframework/services/telegram_retrain.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/trading/bundle_sources.py`, `src/roboframework/trading/compare.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/results.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/split.py`, `tests/integration/test_compose.py`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_retrain.py`, `tests/unit/roboframework/agents/test_retrain_change.py`, `tests/unit/roboframework/agents/test_retrain_shadow.py`, `tests/unit/roboframework/agents/test_trade_agent.py`, `tests/unit/roboframework/experiments/test_deploy_steps.py`, `tests/unit/roboframework/experiments/test_shadow_targets.py`, `tests/unit/roboframework/services/test_agent_schedule.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_retrain_night.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_telegram_retrain.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/trading/test_bundle_month.py`, `tests/unit/roboframework/trading/test_journal.py`, `tests/unit/roboframework/trading/test_runner.py`, `tests/unit/roboframework/trading/test_split.py`

### 결과
- 주문 하나의 한도를 넘는 매도를 하루 한도 안에서 나눠 내고, 나눌 수 없는 종목은 표시해 직접 팔라고 알린다(EngineTrading.md 6.4, Deploy.md 13.5.1). 28일 저녁 배포에 든다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#613-접근-토큰 ↔ src/roboframework/marketdata/kis.py#KisSession: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ src/roboframework/services/trading.py#TradingDays.last_auto_off_notice: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_auto_off_after_approval_reports_the_orders_already_placed: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_auto_off_dry_run_ends_the_day_without_asking: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_auto_off_is_told_again_after_it_was_on: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_auto_off_is_told_on_the_first_day_and_then_weekly: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_auto_off_order_round_is_not_a_failure: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_broken_telegram_request_is_removed_and_told: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_late_off_is_applied_before_the_order: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_off_left_after_a_crash_is_applied_next_tick: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_old_on_does_not_undo_an_app_off: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_on_sent_while_the_bot_was_down_or_from_the_future_is_skipped: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_order_goes_on_once_the_off_is_written: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_request_that_cannot_be_taken_blocks_the_tick: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_telegram_cannot_turn_on_a_live_account: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치 ↔ tests/unit/roboframework/services/test_trading_service.py#test_telegram_request_turns_the_switch_off_and_on: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 162개

### 검증
- uv run pytest -n auto --maxprocesses 8 --dist worksteal: a69eee5를 커밋할 때 복제본에서 통과


## I92 성적표 API가 판마다의 비용의 상태를 가르지 않음: 비용 기록이 없음과 읽지 못함이 모두 `null`이고, 성적표나 겨룸 기록이 아직 없으면 쌓인 비용이 응답에 없다. 있던 칸은 그대로 두고 더하기만 한다(EngineApi.md 2.26.1, 앱 담당이 PR #9에서 알림)

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-27: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: EngineApi.md 2.26.1, EngineEvolution.md 2.3

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `src/roboframework/experiments/allocation.py`, `src/roboframework/experiments/candidates.py`, `src/roboframework/experiments/exploration_run.py`, `src/roboframework/experiments/exploration_slot.py`, `src/roboframework/experiments/portfolio_confirmation.py`, `src/roboframework/experiments/portfolio_holdout.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/trading/bundle_month.py`, `src/roboframework/trading/bundle_sources.py`, `src/roboframework/trading/cli.py`, `tests/unit/roboframework/experiments/test_allocation.py`, `tests/unit/roboframework/experiments/test_candidates.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/experiments/test_portfolio_holdout.py`, `tests/unit/roboframework/trading/test_bundle_month.py`, `tests/unit/roboframework/trading/test_cli.py`

### 결과
- 성적표 API에 판마다의 비용과 상태(costs: none, ok, broken)를 더했다. 있던 칸은 그대로다.
- 다시 볼 문서 절: knowledge/semantic/design/EngineApi.md#226-에이전트 ↔ src/roboframework/agents/scoreboard_view.py#scoreboard_view: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#2261-성적표 ↔ src/roboframework/agents/scoreboard_view.py#scoreboard_view: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#Bundle: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#BundleMarks: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#BundleMonthError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#Condition: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#MonthSources: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#TradingDayCalendar: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#read_bundle: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#read_marks: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/bundle_month.py#same_bundle: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달 ↔ src/roboframework/trading/journal.py#RECORD_KINDS: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineTrading.md#93-목표-파일 ↔ tests/unit/roboframework/trading/test_cli.py#test_targets_read_daily_targets_file: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#55-운용-시도 ↔ src/roboframework/experiments/allocation.py#AllocationSetting: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#56-그날의-목표-비중 ↔ src/roboframework/experiments/targets.py#make_daily_targets: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#563-1층이-없음인-날의-현금-목표 ↔ src/roboframework/experiments/targets.py#make_daily_targets: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#58-탐색-자리 ↔ src/roboframework/experiments/exploration_slot.py#ExplorationBook: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#58-탐색-자리 ↔ tests/unit/roboframework/experiments/test_live_allocation.py#test_a_candidate_on_trial_gets_its_share: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#6-명령줄 ↔ src/roboframework/experiments/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- agents·api 시험 689개 통과, 평가자 재확인 238개 통과


## I50 켈리 참고 범위에 100%에서 자르기 전의 값도 적기. 20종목으로 나누면 분산이 작아 위쪽이 거의 늘 100%로 잘린다(E425)

- 시작일: 2026-12-26
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-26: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Backtest.md

### 결정 사항
- 없음

### 변경 파일
- `deploy/compose.trading.agents.yaml`, `deploy/compose.trading.feedback.yaml`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/procedural/CollaborationRule.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Architecture.md`, `knowledge/semantic/design/Allocation.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/EngineRetrain.md`, `knowledge/semantic/design/Evolution.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/ExperimentsHomework.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `knowledge/semantic/design/Models.md`, `knowledge/semantic/design/Portfolio.md`, `package.json`, `projinit.toml`, `pyproject.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/pending.ts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleAgents.ts`, `src/desktop/main/sampleFillCompare.ts`, `src/desktop/main/sampleLauncher.ts`, `src/desktop/renderer/AgentsPanel.vue`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/FillComparePanel.vue`, `src/desktop/renderer/KeysPanel.vue`, `src/desktop/renderer/ModelsPanel.vue`, `src/desktop/renderer/SetupPanel.vue`, `src/desktop/renderer/agents.ts`, `src/desktop/renderer/auth.ts`, `src/desktop/renderer/autoTrading.ts`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/engineConnection.ts`, `src/desktop/renderer/fillCompare.ts`, `src/desktop/renderer/keys.ts`, `src/desktop/renderer/setup.ts`, `src/roboframework/agents/actions.py`, `src/roboframework/agents/allocation_run.py`, `src/roboframework/agents/cli.py`, `src/roboframework/agents/confirm_advice.py`, `src/roboframework/agents/convert.py`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/files.py`, `src/roboframework/agents/journal.py`, `src/roboframework/agents/model.py`, `src/roboframework/agents/model_prompts/1.toml`, `src/roboframework/agents/model_round.py`, `src/roboframework/agents/model_view.py`, `src/roboframework/agents/paths.py`, `src/roboframework/agents/prompts.py`, `src/roboframework/agents/proposals.py`, `src/roboframework/agents/random_model.py`, `src/roboframework/agents/scoreboard.py`, `src/roboframework/agents/scoreboard_view.py`, `src/roboframework/agents/scores.py`, `src/roboframework/agents/settings.py`, `src/roboframework/agents/trade_round.py`, `src/roboframework/agents/weekly.py`, `src/roboframework/api/agents.py`, `src/roboframework/api/agents_worker.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/alpha_screening.py`, `src/roboframework/backtest/external.py`, `src/roboframework/backtest/feature_correlation.py`, `src/roboframework/backtest/gate_measure.py`, `src/roboframework/backtest/history.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/kelly.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/model_strategy.py`, `src/roboframework/backtest/portfolio_report.py`, `src/roboframework/backtest/predictions.py`, `src/roboframework/backtest/references.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/running_stats.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/backtest/strategy_comparison.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/collector/failures.py`, `src/roboframework/collector/financials.py`, `src/roboframework/experiments/acceptance.py`, `src/roboframework/experiments/agent_window.py`, `src/roboframework/experiments/allocation.py`, `src/roboframework/experiments/choosing.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/cli_common.py`, `src/roboframework/experiments/confirmation.py`, `src/roboframework/experiments/confirmation_run.py`, `src/roboframework/experiments/counted_run.py`, `src/roboframework/experiments/exploration.py`, `src/roboframework/experiments/exploration_run.py`, `src/roboframework/experiments/exploration_slot.py`, `src/roboframework/experiments/gate1.py`, `src/roboframework/experiments/grpo.py`, `src/roboframework/experiments/homework.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/leak_ledger.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/portfolio_choice.py`, `src/roboframework/experiments/portfolio_cli.py`, `src/roboframework/experiments/portfolio_confirmation.py`, `src/roboframework/experiments/portfolio_holdout.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/screening.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/experiments/trade_gate.py`, `src/roboframework/features/fundamental_fill.py`, `src/roboframework/isolation/docker.py`, `src/roboframework/isolation/owners.py`, `src/roboframework/isolation/reaper.py`, `src/roboframework/isolation/session.py`, `src/roboframework/marketdata/dart.py`, `src/roboframework/marketdata/dart_financials.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/models/allocation_policy.py`, `src/roboframework/models/part_checks.py`, `src/roboframework/notify/__init__.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/services/agent_schedule.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/collection_flows.py`, `src/roboframework/services/homework.py`, `src/roboframework/services/telegram_agents.py`, `src/roboframework/services/telegram_agents_bot.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/services/trading_feedback.py`, `src/roboframework/storage/disclosures.py`, `src/roboframework/storage/financials.py`, `src/roboframework/storage/realtime_summary.py`, `tests/integration/test_compose.py`, `tests/unit/desktop/e2e/app.e2e.ts`, `tests/unit/desktop/main/agents.test.ts`, `tests/unit/desktop/main/app.test.ts`, `tests/unit/desktop/main/engine.test.ts`, `tests/unit/desktop/main/fillCompare.test.ts`, `tests/unit/desktop/main/pending.test.ts`, `tests/unit/desktop/renderer/AgentsPanel.test.ts`, `tests/unit/desktop/renderer/App.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/FillComparePanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/ModelsPanel.test.ts`, `tests/unit/desktop/renderer/ReadViewsReconnect.test.ts`, `tests/unit/desktop/renderer/SettingsReconnect.test.ts`, `tests/unit/desktop/renderer/SetupPanel.test.ts`, `tests/unit/desktop/renderer/agents.test.ts`, `tests/unit/desktop/renderer/auth.test.ts`, `tests/unit/desktop/renderer/autoTrading.test.ts`, `tests/unit/desktop/renderer/fillCompare.test.ts`, `tests/unit/desktop/renderer/keys.test.ts`, `tests/unit/desktop/renderer/setup.test.ts`, `tests/unit/roboframework/agents/test_allocation_run.py`, `tests/unit/roboframework/agents/test_confirm_advice.py`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_framework.py`, `tests/unit/roboframework/agents/test_model_agent.py`, `tests/unit/roboframework/agents/test_model_view.py`, `tests/unit/roboframework/agents/test_prompt_versions.py`, `tests/unit/roboframework/agents/test_random_model.py`, `tests/unit/roboframework/agents/test_scoreboard.py`, `tests/unit/roboframework/agents/test_scoreboard_view.py`, `tests/unit/roboframework/agents/test_weekly.py`, `tests/unit/roboframework/api/test_agents.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_alpha_screening.py`, `tests/unit/roboframework/backtest/test_external.py`, `tests/unit/roboframework/backtest/test_gate_measure.py`, `tests/unit/roboframework/backtest/test_halted_runs.py`, `tests/unit/roboframework/backtest/test_kelly.py`, `tests/unit/roboframework/backtest/test_portfolio_run.py`, `tests/unit/roboframework/backtest/test_running_stats.py`, `tests/unit/roboframework/backtest/test_stored_columns.py`, `tests/unit/roboframework/backtest/test_validation.py`, `tests/unit/roboframework/collector/test_financial_collector.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/conftest.py`, `tests/unit/roboframework/experiments/test_acceptance.py`, `tests/unit/roboframework/experiments/test_allocation.py`, `tests/unit/roboframework/experiments/test_allocation_diagnosis.py`, `tests/unit/roboframework/experiments/test_combination.py`, `tests/unit/roboframework/experiments/test_confirmation.py`, `tests/unit/roboframework/experiments/test_confirmation_run.py`, `tests/unit/roboframework/experiments/test_exploration.py`, `tests/unit/roboframework/experiments/test_gate1.py`, `tests/unit/roboframework/experiments/test_homework.py`, `tests/unit/roboframework/experiments/test_leak_ledger.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_portfolio_confirmation.py`, `tests/unit/roboframework/experiments/test_portfolio_holdout.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_screening.py`, `tests/unit/roboframework/experiments/test_strategies.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/experiments/test_trade_gate.py`, `tests/unit/roboframework/features/test_fundamental_fill.py`, `tests/unit/roboframework/isolation/test_owners.py`, `tests/unit/roboframework/isolation/test_reaper.py`, `tests/unit/roboframework/isolation/test_run_once.py`, `tests/unit/roboframework/isolation/test_session.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_dart_financials.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/models/allocation_policy_cases.py`, `tests/unit/roboframework/models/test_index_foundation.py`, `tests/unit/roboframework/models/test_part_checks.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_agent_schedule.py`, `tests/unit/roboframework/services/test_collection_flows.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_homework.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_telegram_agents.py`, `tests/unit/roboframework/services/test_trading_feedback.py`, `tests/unit/roboframework/storage/test_disclosures.py`, `tests/unit/roboframework/storage/test_financials.py`, `tests/unit/roboframework/storage/test_realtime_summary.py`, `uv.lock`

### 결과
- 켈리 참고 범위에 100%에서 자르기 전의 값(raw_lower, raw_upper)을 함께 적는다. 참고 값이고 비중과 주문에 닿지 않는다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/history.py#QuoteHistory: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy ↔ src/roboframework/backtest/model_strategy.py#PortfolioModelStrategy: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#610-켈리-참고-범위 ↔ src/roboframework/backtest/kelly.py#measure_kelly: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#612-전략-견주기 ↔ src/roboframework/backtest/strategy_comparison.py#make_portfolio_strategies: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력 ↔ src/roboframework/backtest/alpha_screening.py#run_screening: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#AccountLine: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#decide_allocation_day: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#run_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행 ↔ src/roboframework/backtest/gate_measure.py#GateMeasure: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#64-predictiontable ↔ src/roboframework/backtest/predictions.py#predict_days: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 241개

### 검증
- 커밋 febad9c을 깨끗한 복제본에서 전체 검사로 통과


## I86 강화학습의 한 에피소드가 날수의 제곱으로 느려지는 곳 고치기: `backtest/allocation_run.py`의 `_inputs`가 결정할 때마다 첫날부터의 줄과 지표를 다시 셈해 시간의 절반쯤을 쓴다. 앞의 셈을 이어 쓰되 결과가 바이트까지 같아야 한다. 강화학습을 다시 배우기(S64) 앞에 한다

- 시작일: 2026-12-26
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-26: 작업을 시작했다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Backtest.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/Evolution.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/ExperimentsHomework.md`, `knowledge/semantic/design/Portfolio.md`, `src/desktop/renderer/AgentsPanel.vue`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/FillComparePanel.vue`, `src/desktop/renderer/KeysPanel.vue`, `src/desktop/renderer/ModelsPanel.vue`, `src/desktop/renderer/SetupPanel.vue`, `src/desktop/renderer/autoTrading.ts`, `src/desktop/renderer/engineConnection.ts`, `src/roboframework/agents/actions.py`, `src/roboframework/agents/cli.py`, `src/roboframework/agents/confirm_advice.py`, `src/roboframework/agents/convert.py`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/model.py`, `src/roboframework/agents/model_prompts/1.toml`, `src/roboframework/agents/model_round.py`, `src/roboframework/agents/model_view.py`, `src/roboframework/agents/prompts.py`, `src/roboframework/agents/proposals.py`, `src/roboframework/agents/random_model.py`, `src/roboframework/agents/scoreboard_view.py`, `src/roboframework/agents/scores.py`, `src/roboframework/agents/settings.py`, `src/roboframework/agents/weekly.py`, `src/roboframework/api/agents.py`, `src/roboframework/api/agents_worker.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/kelly.py`, `src/roboframework/backtest/portfolio_report.py`, `src/roboframework/backtest/running_stats.py`, `src/roboframework/experiments/agent_window.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/confirmation.py`, `src/roboframework/experiments/confirmation_run.py`, `src/roboframework/experiments/counted_run.py`, `src/roboframework/experiments/exploration.py`, `src/roboframework/experiments/exploration_run.py`, `src/roboframework/experiments/exploration_slot.py`, `src/roboframework/experiments/grpo.py`, `src/roboframework/experiments/leak_ledger.py`, `src/roboframework/experiments/portfolio_cli.py`, `src/roboframework/experiments/portfolio_confirmation.py`, `src/roboframework/experiments/portfolio_holdout.py`, `src/roboframework/services/telegram_agents.py`, `tests/unit/desktop/renderer/AgentsPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/ModelsPanel.test.ts`, `tests/unit/desktop/renderer/ReadViewsReconnect.test.ts`, `tests/unit/desktop/renderer/SettingsReconnect.test.ts`, `tests/unit/desktop/renderer/SetupPanel.test.ts`, `tests/unit/desktop/renderer/autoTrading.test.ts`, `tests/unit/roboframework/agents/test_confirm_advice.py`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_framework.py`, `tests/unit/roboframework/agents/test_model_agent.py`, `tests/unit/roboframework/agents/test_prompt_versions.py`, `tests/unit/roboframework/agents/test_random_model.py`, `tests/unit/roboframework/agents/test_scoreboard.py`, `tests/unit/roboframework/agents/test_scoreboard_view.py`, `tests/unit/roboframework/agents/test_weekly.py`, `tests/unit/roboframework/api/test_agents.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_kelly.py`, `tests/unit/roboframework/backtest/test_running_stats.py`, `tests/unit/roboframework/backtest/test_stored_columns.py`, `tests/unit/roboframework/backtest/test_validation.py`, `tests/unit/roboframework/experiments/conftest.py`, `tests/unit/roboframework/experiments/test_allocation.py`, `tests/unit/roboframework/experiments/test_allocation_diagnosis.py`, `tests/unit/roboframework/experiments/test_combination.py`, `tests/unit/roboframework/experiments/test_confirmation_run.py`, `tests/unit/roboframework/experiments/test_exploration.py`, `tests/unit/roboframework/experiments/test_gate1.py`, `tests/unit/roboframework/experiments/test_homework.py`, `tests/unit/roboframework/experiments/test_leak_ledger.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_portfolio_confirmation.py`, `tests/unit/roboframework/experiments/test_portfolio_holdout.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_screening.py`, `tests/unit/roboframework/experiments/test_strategies.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/services/test_telegram_agents.py`

### 결과
- 결정마다 첫날부터 다시 셈하던 것을 이어 셈하게 했다. 날마다 결정 480일이 20.5초에서 7.7초다. 실제 자료로 2026-12-28의 목표를 앞뒤 판으로 만들어 만든 시각만 다른 것을 확인했다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ tests/unit/roboframework/backtest/test_validation.py#test_formulas_with_full_bars_run_to_the_end: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#610-켈리-참고-범위 ↔ src/roboframework/backtest/kelly.py#measure_kelly: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpRequest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#HttpResponse: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#open_without_redirects: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위 ↔ src/roboframework/marketdata/datagokr.py#DataGoKrDailyPriceSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#622-요청과-응답 ↔ tests/unit/roboframework/marketdata/test_datagokr.py#test_all_pages_are_read_and_konex_is_dropped: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#644-웹소켓 ↔ src/roboframework/marketdata/kis_realtime.py#open_websocket: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#651-만들기와-키 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#652-공시-목록 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 124개

### 검증
- 커밋 2d7cfd0을 따로 된 깨끗한 복제본에서 전체 검사(문서, 포인터, 엔진 시험, 앱 시험, 타입 검사)로 통과


## I84 엔진 시험의 시간 줄이기: 7,236개가 한 줄로 14분쯤 걸린다. 여러 프로세스에 나눠 돌리고, 시간의 3분의 2를 쓰는 느린 100개를 줄인다

- 시작일: 2026-12-26
- 완료일: 2026-12-27
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-26: 작업을 시작했다.
- 2026-12-26: 2026-12-26: 시험마다 시간을 쟀다. 7,236개가 모두 962초이고, 0.05초 아래인 6,343개는 합쳐 25초, 느린 20개가 393초, 100개가 650초다. experiments의 312개가 520초를 쓴다. 8개 프로세스로 나누니 198초와 176초였다. 나눠 돌리며 드러난 세션 시험의 결함과, 끝과 함께 닿은 답을 버릴 수 있던 코드의 틈을 고쳤다. torch가 없는 CI에서 실패하던 시험 둘은 건너뛴다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Experiments.md

### 결정 사항
- 없음

### 변경 파일
- `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/semantic/Architecture.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/Evolution.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/ExperimentsHomework.md`, `knowledge/semantic/design/Isolation.md`, `knowledge/semantic/design/Portfolio.md`, `projinit.toml`, `pyproject.toml`, `src/desktop/main/app.ts`, `src/desktop/main/pending.ts`, `src/desktop/renderer/AgentsPanel.vue`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/FillComparePanel.vue`, `src/desktop/renderer/KeysPanel.vue`, `src/desktop/renderer/ModelsPanel.vue`, `src/desktop/renderer/SetupPanel.vue`, `src/desktop/renderer/autoTrading.ts`, `src/desktop/renderer/engineConnection.ts`, `src/roboframework/agents/actions.py`, `src/roboframework/agents/cli.py`, `src/roboframework/agents/confirm_advice.py`, `src/roboframework/agents/convert.py`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/files.py`, `src/roboframework/agents/model.py`, `src/roboframework/agents/model_prompts/1.toml`, `src/roboframework/agents/model_round.py`, `src/roboframework/agents/model_view.py`, `src/roboframework/agents/paths.py`, `src/roboframework/agents/prompts.py`, `src/roboframework/agents/proposals.py`, `src/roboframework/agents/random_model.py`, `src/roboframework/agents/scoreboard.py`, `src/roboframework/agents/scoreboard_view.py`, `src/roboframework/agents/scores.py`, `src/roboframework/agents/settings.py`, `src/roboframework/agents/trade_round.py`, `src/roboframework/agents/weekly.py`, `src/roboframework/api/agents.py`, `src/roboframework/api/agents_worker.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/portfolio_report.py`, `src/roboframework/backtest/running_stats.py`, `src/roboframework/experiments/agent_window.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/confirmation.py`, `src/roboframework/experiments/confirmation_run.py`, `src/roboframework/experiments/counted_run.py`, `src/roboframework/experiments/exploration.py`, `src/roboframework/experiments/exploration_run.py`, `src/roboframework/experiments/exploration_slot.py`, `src/roboframework/experiments/grpo.py`, `src/roboframework/experiments/leak_ledger.py`, `src/roboframework/experiments/portfolio_cli.py`, `src/roboframework/experiments/portfolio_confirmation.py`, `src/roboframework/experiments/portfolio_holdout.py`, `src/roboframework/isolation/docker.py`, `src/roboframework/isolation/owners.py`, `src/roboframework/isolation/reaper.py`, `src/roboframework/isolation/session.py`, `src/roboframework/services/agent_schedule.py`, `src/roboframework/services/telegram_agents.py`, `tests/unit/desktop/e2e/app.e2e.ts`, `tests/unit/desktop/renderer/AgentsPanel.test.ts`, `tests/unit/desktop/renderer/App.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/ModelsPanel.test.ts`, `tests/unit/desktop/renderer/ReadViewsReconnect.test.ts`, `tests/unit/desktop/renderer/SettingsReconnect.test.ts`, `tests/unit/desktop/renderer/SetupPanel.test.ts`, `tests/unit/desktop/renderer/autoTrading.test.ts`, `tests/unit/roboframework/agents/test_allocation_run.py`, `tests/unit/roboframework/agents/test_confirm_advice.py`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_framework.py`, `tests/unit/roboframework/agents/test_model_agent.py`, `tests/unit/roboframework/agents/test_model_view.py`, `tests/unit/roboframework/agents/test_prompt_versions.py`, `tests/unit/roboframework/agents/test_random_model.py`, `tests/unit/roboframework/agents/test_scoreboard.py`, `tests/unit/roboframework/agents/test_scoreboard_view.py`, `tests/unit/roboframework/agents/test_weekly.py`, `tests/unit/roboframework/api/test_agents.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_running_stats.py`, `tests/unit/roboframework/backtest/test_stored_columns.py`, `tests/unit/roboframework/backtest/test_validation.py`, `tests/unit/roboframework/experiments/conftest.py`, `tests/unit/roboframework/experiments/test_allocation.py`, `tests/unit/roboframework/experiments/test_allocation_diagnosis.py`, `tests/unit/roboframework/experiments/test_combination.py`, `tests/unit/roboframework/experiments/test_confirmation_run.py`, `tests/unit/roboframework/experiments/test_exploration.py`, `tests/unit/roboframework/experiments/test_gate1.py`, `tests/unit/roboframework/experiments/test_homework.py`, `tests/unit/roboframework/experiments/test_leak_ledger.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_portfolio_confirmation.py`, `tests/unit/roboframework/experiments/test_portfolio_holdout.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_screening.py`, `tests/unit/roboframework/experiments/test_strategies.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/isolation/test_owners.py`, `tests/unit/roboframework/isolation/test_reaper.py`, `tests/unit/roboframework/isolation/test_run_once.py`, `tests/unit/roboframework/isolation/test_session.py`, `tests/unit/roboframework/models/test_index_foundation.py`, `tests/unit/roboframework/services/test_agent_schedule.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_telegram_agents.py`, `uv.lock`

### 결과
- experiments와 backtest의 시험 시간의 합을 555초에서 224초로 줄였다. 지키던 동작은 그대로이고 정책 시험의 비어 있던 구멍 셋을 메웠다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ tests/unit/roboframework/backtest/test_validation.py#test_formulas_with_full_bars_run_to_the_end: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#610-켈리-참고-범위 ↔ src/roboframework/backtest/kelly.py#measure_kelly: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpRequest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#HttpResponse: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#open_without_redirects: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위 ↔ src/roboframework/marketdata/datagokr.py#DataGoKrDailyPriceSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#622-요청과-응답 ↔ tests/unit/roboframework/marketdata/test_datagokr.py#test_all_pages_are_read_and_konex_is_dropped: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#644-웹소켓 ↔ src/roboframework/marketdata/kis_realtime.py#open_websocket: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#651-만들기와-키 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#652-공시-목록 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 174개

### 검증
- 커밋 2d7cfd0을 따로 된 깨끗한 복제본에서 전체 검사(문서, 포인터, 엔진 시험, 앱 시험, 타입 검사)로 통과


## I87 엔진 연결이 끊기고 돌아올 때 앱 화면을 다시 확인하기

- 시작일: 2026-12-27
- 완료일: 2026-12-27
- 근거 문서: [데스크톱 앱 설계](../semantic/design/Desktop.md#513-엔진-연결이-끊기고-돌아올-때)
- 참고 자료: 없음

### 계획
- 공통 연결 상태를 자동 투자와 에이전트에 먼저 잇고, 모델·체결 견줌과 키·Docker 정리를 따로 검증한다.
- Mac에서 예시 앱의 창 크기, 글자와 키보드 탐색을 확인한다.

### 진행 기록
- 2026-12-27: I87이 등록된 `m3-accounts-safety`의 `9a17712`에서 작업을 시작했다.
- 2026-12-27: 자동 투자와 에이전트는 연결 손실 즉시 모름을 표시한다. 복구하면 보고 있던 화면에서 다시 읽고, 처리 중 끊긴 변경의 옛 응답은 화면에 쓰거나 다시 보내지 않는다. Mac 예시 창에서 확인한 좁은 창의 계좌·시작 화면 넘침도 고쳤다.
- 2026-12-27: PR #6 검토에 따라 조회 시간 초과를 해당 화면에만 표시한다. 읽는 중이거나 연결을 기다리는 동안에도 끄기와 모두 멈춤을 시도할 수 있다. 끄기 뒤 다시 읽은 값이 켜짐이면 경고한다.
- 2026-12-27: 완료 절차의 `facts` 절차: 없음
- 2026-12-27: 완료 절차의 정본 병합: knowledge/semantic/design/Desktop.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/semantic/design/Desktop.md`, `src/desktop/renderer/engineConnection.ts`, `src/desktop/renderer/App.vue`
- `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/autoTrading.ts`, `src/desktop/renderer/AgentsPanel.vue`, `src/desktop/renderer/SetupPanel.vue`와 그 화면 시험

### 결과
- 자동 투자, 에이전트, 모델 관리, 체결 견줌, 키 관리, Docker 정리 화면이 엔진이 끊기면 모름을 보이고 살아나면 다시 읽는다. 조회 하나의 시간 초과로 앱 전체가 끊김이 되지 않고, 끄는 단추는 늘 누를 수 있다(PR #6, #7, #8).
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ tests/unit/roboframework/backtest/test_validation.py#test_formulas_with_full_bars_run_to_the_end: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#610-켈리-참고-범위 ↔ src/roboframework/backtest/kelly.py#measure_kelly: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpRequest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#HttpResponse: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#open_without_redirects: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위 ↔ src/roboframework/marketdata/datagokr.py#DataGoKrDailyPriceSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#622-요청과-응답 ↔ tests/unit/roboframework/marketdata/test_datagokr.py#test_all_pages_are_read_and_konex_is_dropped: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#644-웹소켓 ↔ src/roboframework/marketdata/kis_realtime.py#open_websocket: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#651-만들기와-키 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#652-공시-목록 ↔ src/roboframework/marketdata/dart.py#DartDisclosureSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 103개

### 검증
- 커밋 2d7cfd0을 따로 된 깨끗한 복제본에서 전체 검사(문서, 포인터, 엔진 시험, 앱 시험, 타입 검사)로 통과


## I85 Mac에서 떨어지는 엔진 시험 6개를 고치거나, Linux에서만 도는 시험은 까닭을 적고 건너뛰게 하기. 앱 담당이 PR #4에서 재현과 함께 알렸다: `/proc`에 기대는 소유 표시와 자식의 메모리 한도(`test_owners`, `test_run_once`, `test_session`, `test_convert`), 임시 경로의 `private`와 겹치는 검사(`test_collection_settings`), 빠진 사용자 칸(`test_setup_script`)

- 시작일: 2026-12-26
- 완료일: 2026-12-26
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-26: 작업을 시작했다.
- 2026-12-26: 완료 절차의 `facts` 절차: 올리지 않음: 설계 문서에 있다
- 2026-12-26: 완료 절차의 정본 병합: knowledge/semantic/design/Isolation.md

### 결정 사항
- 없음

### 변경 파일
- `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineAgents.md`, `knowledge/semantic/design/EngineEvolution.md`, `knowledge/semantic/design/Evolution.md`, `knowledge/semantic/design/Isolation.md`, `src/desktop/main/app.ts`, `src/desktop/main/pending.ts`, `src/desktop/renderer/App.vue`, `src/roboframework/agents/execute.py`, `src/roboframework/agents/files.py`, `src/roboframework/agents/model.py`, `src/roboframework/agents/model_round.py`, `src/roboframework/agents/model_view.py`, `src/roboframework/agents/paths.py`, `src/roboframework/agents/proposals.py`, `src/roboframework/agents/random_model.py`, `src/roboframework/agents/scoreboard.py`, `src/roboframework/agents/scores.py`, `src/roboframework/agents/settings.py`, `src/roboframework/agents/weekly.py`, `src/roboframework/isolation/docker.py`, `src/roboframework/isolation/owners.py`, `src/roboframework/isolation/reaper.py`, `src/roboframework/isolation/session.py`, `src/roboframework/services/agent_schedule.py`, `tests/unit/desktop/e2e/app.e2e.ts`, `tests/unit/desktop/renderer/App.test.ts`, `tests/unit/desktop/renderer/SetupPanel.test.ts`, `tests/unit/roboframework/agents/test_convert.py`, `tests/unit/roboframework/agents/test_evolution_wall.py`, `tests/unit/roboframework/agents/test_model_agent.py`, `tests/unit/roboframework/agents/test_random_model.py`, `tests/unit/roboframework/agents/test_scoreboard.py`, `tests/unit/roboframework/isolation/test_owners.py`, `tests/unit/roboframework/isolation/test_reaper.py`, `tests/unit/roboframework/isolation/test_run_once.py`, `tests/unit/roboframework/isolation/test_session.py`, `tests/unit/roboframework/services/test_agent_schedule.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_setup_script.py`

### 결과
- Mac에서 떨어지던 엔진 시험 6개를 고쳤다. 앱 담당이 Mac에서 다시 돌려 191개 통과, 59개 건너뜀, 실패 0개였다. 격리 실행은 Linux가 아니면 멈춘다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ tests/unit/roboframework/backtest/test_validation.py#test_formulas_with_full_bars_run_to_the_end: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestDiagnosis: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#184-환경과-키-보관소 ↔ src/roboframework/services/agent_schedule.py#prepare_confirmation_ledger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ tests/unit/roboframework/services/test_collection_settings.py#test_bad_setting_names_the_variable_only: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ tests/unit/roboframework/services/test_collection_settings.py#test_unusable_secret_store_is_a_value_error_without_the_value: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#41-창과-앱-수명 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#41-창과-앱-수명 ↔ src/desktop/main/pending.ts#holdClose: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#410-자동-투자 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#411-docker-정리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#412-에이전트 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#414-체결-견줌 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#46-회원-계정 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#47-키-관리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#48-모델-관리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#49-엔진-띄우기 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 109개

### 검증
- 병합 커밋 c30927d를 따로 된 복제본에서 일괄 검사해 모두 통과(엔진 pytest, 앱 시험과 타입 검사, 문서 검사)


## I83 Mac에서 데스크톱 앱과 엔진 사이의 동작 검증하기

- 시작일: 2026-12-26
- 완료일: 2026-12-26
- 근거 문서: [협업 규칙 6절](../procedural/CollaborationRule.md#6-앱-담당의-시작), [데스크톱 앱 설계](../semantic/design/Desktop.md)
- 참고 자료: 없음

### 계획
- 임시 폴더와 가짜 자료로 엔진 종료·복구, 외부 긴급 정지·해제, 정지 여부 미확인의 화면을 확인한다.
- 앱에서 발견한 문제를 고치고 회귀 시험을 더한다. 엔진에서 발견한 문제는 재현 방법과 기대·실제 결과를 남긴다.

### 진행 기록
- 2026-12-26: `m3-accounts-safety`의 `6e99997`에서 `i83-app-engine-check`를 만들었다.
- 2026-12-26: 실제 Electron과 임시 엔진에서 외부 정지·해제를 확인했다. 앱이 연결을 잃어도 이전 정지를 현재 상태로 표시하는 문제를 재현했다. 현재 상태를 모름으로 표시하고 엔진이 준비되면 바로 다시 읽게 했다.
- 2026-12-26: 전체 종단 시험에서 Mac의 창 닫기와 앱 종료를 구분했다. 요청을 기다리는 동안 앱 종료가 들어오면 대기 뒤 종료를 이어가게 했다.
- 2026-12-26: Mac에서 앱 단위 시험 529개, 실제 엔진 연동 시험 20개(선택 시험 1개 제외), Electron 종단 시험 7개가 통과했다. 임시 위험 관리 설정으로 외부 정지·해제, 엔진 종료 중 정지 여부 모름, 엔진을 다시 띄운 뒤 수동 새로 고침 없이 상태 복구를 확인했다. 이 경로에서 엔진 결함은 재현되지 않았다.
- 2026-12-26: 일괄 검사의 첫 실행에서 기본 SDK 27.0을 쓰는 시스템 링커가 `arm64e.x1-macos`를 읽지 못해 Rust 확장 링크가 실패했다. `SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk`를 이 실행에만 지정하니 확장 빌드가 통과했다.
- 2026-12-26: 엔진이 내려간 사이 외부에서 해제하는 경우도 종단 시험에 넣었다. 시작 화면에서 엔진을 되살리자 수동 새로 고침 없이 정상으로 돌아왔고, Mac 종단 시험 7개가 다시 통과했다.
- 2026-12-26: Mac 일괄 검사에서 문서·포인터·작업 관리·훅·커밋·템플릿·자료 검사와 앱 단위 시험·타입 검사가 통과했다. 엔진 병렬 시험은 실패했다. 아래 여섯 시험은 Mac에서 따로도 실패했고, 앱 브랜치에서 엔진과 그 시험은 고치지 않았다.
  - `test_owners`, `test_run_once`, `test_session`: 살아 있는 현재 프로세스의 소유 표시를 죽은 것으로 판정하고, 두 실행의 합계가 메모리 한도를 넘을 때 `SandboxUnavailable`을 내야 하는 두 시험이 예외를 받지 못한다. 현재 소유 표시 구현은 Linux의 `/proc`에서 부팅 ID와 시작 시각을 읽는다.
  - `test_convert`: 메모리 한도를 넘은 자식을 정리해야 하지만 `/proc`가 없어 `FileNotFoundError`가 난다.
  - `test_collection_settings`: 키 값에 대한 검사가 가짜 키의 일부인 `private`를 전체 오류에서 찾는다. Mac의 임시 경로 `/private/…`에도 같은 문자열이 있어 검사가 실패한다.
  - `test_setup_script`: 가짜 Ubuntu 설정에서 저널 경로와 `ROBOFRAMEWORK_COLLECTION_USER`를 기대하지만 Mac에서 후자가 빠진다.
- Mac에서 재현하는 명령(Python 3.12.15, 위 SDK로 개발 의존성을 설치한 상태):
  ```sh
  uv run pytest -q \
    tests/unit/roboframework/isolation/test_owners.py::test_owner_mark_of_this_process_is_alive \
    tests/unit/roboframework/isolation/test_run_once.py::test_run_reaps_first_and_reserves_memory_with_the_holder \
    tests/unit/roboframework/isolation/test_session.py::test_opening_reaps_first_and_reserves_memory \
    tests/unit/roboframework/agents/test_convert.py::test_run_child_limits_memory_and_time \
    tests/unit/roboframework/services/test_collection_settings.py::test_unusable_secret_store_is_a_value_error_without_the_value \
    tests/unit/roboframework/services/test_setup_script.py::test_other_folders_and_user_are_filled
  ```
- 2026-12-26: 첫 전체 병렬 시험에서는 `test_live_allocation.py::TestChoosePolicy::test_the_last_fold_and_its_fingerprint`를 실행하던 워커의 스택도 나왔다. 이 시험은 단독 실행과 위 여섯 시험에 붙인 직렬 재실행에서 모두 통과했다. 워커 종료는 따로 재현되지 않았다.
- 2026-12-26: PR #4가 합쳐졌다. Mac에서 떨어지던 엔진 시험 6개는 I85로 고쳤다(bbd15ab). 앱 담당이 Mac에서 다시 돌려 확인하면 I83과 I85를 닫는다.
- 2026-12-26: PR #4가 `a9a03a8`로 M3에 병합된 뒤 그 커밋에서 `i83-engine-status-order`를 만들었다. 엔진 종료를 확인하면 계좌 응답 전에도 현재 안전 상태를 모름으로 표시하고, 재시작 뒤 새로 요청한 응답으로만 갱신한다. 옛 계좌 응답이 종료 중, 새 응답 전, 새 응답 뒤에 도착하는 경우와 늦은 재확인이 종료를 덮는 경우를 시험했다.
- 2026-12-26: 후속 변경의 Mac 앱 단위 시험 533개, 실제 엔진 연동 시험 20개(선택 시험 1개 제외), Electron 종단 시험 7개가 통과했다. I85의 기존 실패 여섯 개는 병합된 M3에서 2개 통과, Linux 전용 4개 제외였다.
- 2026-12-26: Mac에서 SDK 26.5를 지정해 ProjInit 일괄 검사를 실행했다. 엔진 병렬 시험과 앱 단위 시험·타입 검사를 포함해 모두 통과했다.
- 2026-12-26: 완료 절차의 `facts` 절차: 올리지 않음: 화면의 규칙은 설계 문서에 있다
- 2026-12-26: 완료 절차의 정본 병합: knowledge/semantic/design/Desktop.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/semantic/design/Desktop.md`
- `src/desktop/renderer/App.vue`, `src/desktop/main/app.ts`, `src/desktop/main/pending.ts`
- `tests/unit/desktop/renderer/App.test.ts`, `tests/unit/desktop/e2e/app.e2e.ts`
- `tests/unit/desktop/renderer/SetupPanel.test.ts`

### 결과
- 엔진이 끊기면 앱이 정지 여부를 모름으로 보이고, 살아나면 바로 다시 읽는다. 앱 밖의 정지와 해제가 화면에 비치는 것을 진짜 엔진으로 시험했다(PR #4, #5).
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ tests/unit/roboframework/backtest/test_validation.py#test_formulas_with_full_bars_run_to_the_end: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_daily_lines: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세 ↔ src/roboframework/backtest/portfolio_report.py#make_report: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#report_history: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestTraining: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단 ↔ tests/unit/roboframework/backtest/allocation_training_cases.py#TestDiagnosis: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#185-명령 ↔ src/roboframework/services/agent_schedule.py#run_cli: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ tests/unit/roboframework/services/test_collection_settings.py#test_bad_setting_names_the_variable_only: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ tests/unit/roboframework/services/test_collection_settings.py#test_unusable_secret_store_is_a_value_error_without_the_value: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#41-창과-앱-수명 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#41-창과-앱-수명 ↔ src/desktop/main/pending.ts#holdClose: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#410-자동-투자 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#411-docker-정리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#412-에이전트 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#414-체결-견줌 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#46-회원-계정 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#47-키-관리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#48-모델-관리 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#49-엔진-띄우기 ↔ src/desktop/main/app.ts#startApp: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 123개

### 검증
- 병합 커밋 c30927d를 따로 된 복제본에서 일괄 검사해 모두 통과(엔진 pytest, 앱 시험과 타입 검사, 문서 검사)


## I79 Gemini 무료 등급 키를 따로 두고, 시험과 중요하지 않은 작업을 무료 모델로 돌리기

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 없음
- 2026-12-25: 완료 절차의 정본 병합: knowledge/semantic/design/Connectors.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineFeedback.md`

### 결과
- Gemini 무료 등급 키(GEMINI_FREE_API_KEY)를 유료와 나눴다. 허락한 작업만 무료로 부르고, 막혀도 유료로 넘어가지 않는다. 실제 무료 키로 연결 시험을 통과했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpRequest: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpResponse: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#KEY_NAME: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/settings.py#require_model_name: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#43-비용-한도 ↔ src/roboframework/llm/budget.py#BudgetedLLM: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#43-비용-한도 ↔ src/roboframework/llm/budget.py#Spent: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#44-설정 ↔ src/roboframework/llm/settings.py#LLMSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#44-설정 ↔ src/roboframework/llm/settings.py#load_settings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#45-비용-기록 ↔ src/roboframework/llm/budget.py#CostLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#changeImpact: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#serviceLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#servicesLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#storedLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#updatedLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#213-get-v1keys ↔ src/roboframework/api/keys.py#KEYS: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#214-put-v1keysname ↔ tests/unit/roboframework/api/test_keys.py#test_put_change_delete_and_file_modes: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#5-패키지-구조 ↔ src/roboframework/api/keys.py#KEYS: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 1개

### 검증
- python -m roboframework.llm check --tier free 성공, llm·api 테스트 통과


## M5-T1 Gemini 연결과 LLM 비용 한도

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 한도의 기본값은 검토 대기 R73에 있다
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 4절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- Gemini를 비용 한도 안에서만 부르는 연결이 실제 호출까지 된다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#build_deploy_policy: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#predict_all_periods: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#prediction_spans: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 4개

### 검증
- 실제 호출 1회 성공(E1463), projinit check 전체 통과(2026-12-25)와 평가자의 수락 권고


## I78 실시간 등록 거부와 세션 끊김의 알림이 빠지거나 겹치는 것 다듬기(뒤늦은 지수 거부, 전날 시세가 섞일 때, 종목마다 겹치는 알림)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Data.md 15절, Deploy.md 15.7절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- 뒤늦은 거부만 다시 알리고, 다른 날의 시세가 그날의 감시를 끄지 않으며, 같은 까닭의 종목별 알림을 내지 않는다. 배포는 I77에 적었다
- 다시 볼 문서 절: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I76 모든 연결이 redirect를 따라가지 않게 하기: 공통 `urllib_http`가 301~303 등을 따라가며 키가 든 머리를 다른 호스트로 보낼 수 있다

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 6.1.2와 6.4.3절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- 어떤 연결도 redirect를 따라가지 않고, 실시간 연결은 거부되면 다른 세션을 막지 않고 늘려 가며 쉰다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#build_deploy_policy: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#predict_all_periods: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#prediction_spans: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 4개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I55 `setup.sh`가 실험 컨테이너의 `ROBOFRAMEWORK_EXPERIMENTS_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, 수집 컨테이너의 `ROBOFRAMEWORK_COLLECTION_USER`도 데이터 폴더처럼 저장소 위치와 `id -u`·`id -g`로 제안해 채우게 하기(E528의 원칙)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: 실험·기록 폴더와 수집 사용자를 제안해 동의를 받고 채운다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh가 실험, 기록 폴더와 수집 사용자를 제안해 채운다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I54 `setup.sh --json`의 `data_dir`에 적을 줄을 문장이 아닌 따로 된 필드로 줄지 정하기. 데스크톱 앱의 첫 실행 화면(M4-T7)이 같은 채우기를 하려면 지금은 할 일 문장을 파싱해야 한다(E532). M4-T7 화면을 설계할 때 정한다

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: `--json`에 채울 줄을 따로 된 필드로 더한다. 앱 화면은 그 뒤에 잇는다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh --json이 채울 줄을 따로 된 필드로 준다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I53 `Deploy.md` 9.4절의 동의 답("`y`나 `yes`만")을 `setup.sh`가 받는 대소문자(`Y`, `Yes`, `YES`도 받음)와 맞추기(E532)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: 문서의 동의 답을 스크립트와 맞춘다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9.4절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh와 문서의 동의 답이 같다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## M3-T1 Supabase 회원 계정과 로그인

- 시작일: 2026-12-24
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/Architecture.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- connectors: accounts/ 패키지의 Supabase 로그인·세션 연결(공개 키만, 서비스 키 없음)
- 이후: supabase/ 마이그레이션과 행 수준 보안(역할 범위 정한 뒤)

### 진행 기록
- 2026-12-24: 작업을 시작했다.
- 2026-12-24: 2026-12-24: connectors의 Supabase 로그인·세션 연결을 받아들였다(E929, E935, E936). 남은 것: 사용자의 Supabase 대시보드 설정과 실제 가입·로그인 확인, 표와 행 수준 보안 마이그레이션(supabase/).
- 2026-12-25: 2026-12-25: 실제 Supabase에서 가입·로그인·세션을 확인했다(E957). 이메일 확인은 끔(S53).
- 2026-12-25: 완료 절차의 `facts` 절차: S53
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 9절에 이미 반영함

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\260\225\355\231\224\355\225\231\354\212\265\354\232\264\354\232\251\352\270\260\354\244\200\352\260\222\354\241\260\354\202\254.md"`, `"reference/research/\354\247\200\354\210\230\354\230\210\354\270\241\353\252\250\353\215\270\352\262\200\355\206\240.md"`, `.env.example`, `deploy/compose.collection.yaml`, `deploy/compose.realtime.secrets.yaml`, `deploy/compose.realtime.yaml`, `deploy/compose.trading.allocation.yaml`, `deploy/compose.trading.yaml`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `projinit.toml`, `src/roboframework/accounts/__init__.py`, `src/roboframework/accounts/supabase.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/broker/__init__.py`, `src/roboframework/broker/client.py`, `src/roboframework/broker/kis.py`, `src/roboframework/collector/__init__.py`, `src/roboframework/collector/disclosures.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/marketdata/files.py`, `src/roboframework/marketdata/kis.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/collection.py`, `src/roboframework/services/collection_jobs.py`, `src/roboframework/services/collection_settings.py`, `src/roboframework/services/collection_status.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/realtime.py`, `src/roboframework/services/runner.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/trading.py`, `src/roboframework/storage/__init__.py`, `src/roboframework/storage/disclosures.py`, `src/roboframework/storage/intraday_alerts.py`, `src/roboframework/trading/accounts.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/history.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/targets.py`, `supabase/README.md`, `supabase/migrations/20261225000000_trading_history.sql`, `tests/integration/test_compose.py`, `tests/integration/test_supabase_schema.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_allocation_run.py`, `tests/unit/roboframework/backtest/test_forward_predictions.py`, `tests/unit/roboframework/broker/test_client.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_disclosure_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/marketdata/test_files.py`, `tests/unit/roboframework/marketdata/test_kis.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/services/test_cli.py`, `tests/unit/roboframework/services/test_collection_jobs.py`, `tests/unit/roboframework/services/test_collection_loop.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_realtime_service.py`, `tests/unit/roboframework/services/test_runner.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/storage/test_disclosures.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`, `tests/unit/roboframework/trading/conftest.py`, `tests/unit/roboframework/trading/test_fills.py`, `tests/unit/roboframework/trading/test_history.py`, `tests/unit/roboframework/trading/test_preview.py`

### 결과
- Supabase 이메일 가입과 로그인, 세션 파일을 만들었고 사용자가 실제 계정으로 로그인했다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#DecisionRecord: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#Snapshot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ tests/unit/roboframework/broker/test_client.py#test_live_account_blocked_by_default: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#552-모의만-부르기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#134-상태-파일 ↔ src/roboframework/services/trading.py#TradingDayState: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#install_stop_handlers: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/runner.py#run_service: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionJob: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionSettings.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#data_dir_from_env: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 20개

### 검증
- 실제 Supabase에서 가입·로그인·세션을 확인함(E957). 사용자의 로그인 뒤 서버가 세션을 받아들임


## M3-T11 종목 분석(M10)에 쓸 DART 공시를 공개 시각과 함께 미리 매일 쌓는 수집기

- 시작일: 2026-12-24
- 완료일: 2026-12-25
- 근거 문서: reference/research/Winnow12B검토.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- connectors: DART 오픈API 공시 목록 연결(시세 키와 따로, DART_API_KEY)
- data: 공시 목록 저장소와 매일 수집(공개 시각 보존)
- infra: 수집 서비스의 저녁 단계에 붙이기

### 진행 기록
- 2026-12-24: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 새 결정은 E941과 기존 항목에 있다
- 2026-12-25: 완료 절차의 정본 병합: Data.md, Connectors.md, Deploy.md에 이미 반영함

### 결정 사항
- 없음

### 변경 파일
- `"reference/api/dart/\352\263\265\354\213\234\352\262\200\354\203\211\352\263\274\352\263\240\354\234\240\353\262\210\355\230\270.md"`, `"reference/research/\352\260\225\355\231\224\355\225\231\354\212\265\354\232\264\354\232\251\352\270\260\354\244\200\352\260\222\354\241\260\354\202\254.md"`, `"reference/research/\354\247\200\354\210\230\354\230\210\354\270\241\353\252\250\353\215\270\352\262\200\355\206\240.md"`, `.env.example`, `deploy/compose.collection.secrets.yaml`, `deploy/compose.collection.telegram.yaml`, `deploy/compose.collection.yaml`, `deploy/compose.realtime.secrets.yaml`, `deploy/compose.realtime.yaml`, `deploy/compose.trading.allocation.yaml`, `deploy/compose.trading.secrets.yaml`, `deploy/compose.trading.yaml`, `deploy/market-days-kr.json`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `projinit.toml`, `src/roboframework/accounts/__init__.py`, `src/roboframework/accounts/supabase.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/broker/__init__.py`, `src/roboframework/broker/client.py`, `src/roboframework/broker/kis.py`, `src/roboframework/collector/__init__.py`, `src/roboframework/collector/disclosures.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/marketdata/dart.py`, `src/roboframework/marketdata/files.py`, `src/roboframework/marketdata/kis.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/collection.py`, `src/roboframework/services/collection_jobs.py`, `src/roboframework/services/collection_settings.py`, `src/roboframework/services/collection_status.py`, `src/roboframework/services/commands.py`, `src/roboframework/services/disk_watch.py`, `src/roboframework/services/market_days.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/realtime.py`, `src/roboframework/services/runner.py`, `src/roboframework/services/secret_split.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/telegram_folder.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/storage/__init__.py`, `src/roboframework/storage/disclosures.py`, `src/roboframework/storage/intraday_alerts.py`, `src/roboframework/trading/accounts.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/history.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/targets.py`, `supabase/README.md`, `supabase/migrations/20261225000000_trading_history.sql`, `tests/integration/test_compose.py`, `tests/integration/test_supabase_schema.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_allocation_run.py`, `tests/unit/roboframework/backtest/test_forward_predictions.py`, `tests/unit/roboframework/broker/test_client.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_disclosure_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_files.py`, `tests/unit/roboframework/marketdata/test_kis.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/services/test_cli.py`, `tests/unit/roboframework/services/test_collection_jobs.py`, `tests/unit/roboframework/services/test_collection_loop.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_commands.py`, `tests/unit/roboframework/services/test_disk_watch.py`, `tests/unit/roboframework/services/test_market_days.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_realtime_service.py`, `tests/unit/roboframework/services/test_runner.py`, `tests/unit/roboframework/services/test_secret_split.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/storage/test_disclosures.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`, `tests/unit/roboframework/trading/conftest.py`, `tests/unit/roboframework/trading/test_fills.py`, `tests/unit/roboframework/trading/test_history.py`, `tests/unit/roboframework/trading/test_preview.py`

### 결과
- DART 공시 목록을 접수일별로 모으는 수집기가 날마다 06:00에 돈다. 2020-01-02부터 2026-12-24까지 2,549일을 모두 받았고 공시 1,677,040건이며 빠진 거래일이 없다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#DecisionRecord: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#Snapshot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ tests/unit/roboframework/broker/test_client.py#test_live_account_blocked_by_default: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#552-모의만-부르기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#install_stop_handlers: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/runner.py#run_service: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionJob: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionSettings.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#data_dir_from_env: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#82-때 ↔ src/roboframework/services/collection.py#latest_slot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#83-수집-하나의-실행 ↔ src/roboframework/services/collection.py#BreakPoint: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#83-수집-하나의-실행 ↔ src/roboframework/services/collection_jobs.py#build_jobs: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#84-순서와-실패 ↔ src/roboframework/services/collection.py#CollectionLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 16개

### 검증
- 리드가 저장된 파일과 날짜 기록을 대조함(빠진 날 0). 각 구현의 테스트와 전체 검사는 받아들일 때 통과함(E942, E946)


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
