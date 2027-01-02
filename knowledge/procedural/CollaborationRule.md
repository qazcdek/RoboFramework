# 협업 규칙

이 문서는 두 사람이 이 저장소를 함께 개발할 때의 규칙을 정한다. 누가 무엇을 맡는지, 브랜치와 PR을 어떻게 나누는지, 번호와 기록이 부딪치지 않게 하는 방법, 나누지 않는 것을 다룬다. 여기에 없는 것은 [작업 관리 규칙](TaskRule.md), [커밋 규칙](CommitRule.md), [PR 규칙](PullRequestRule.md)을 그대로 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 1. 맡는 사람

사람의 이름은 적지 않고 구실로 부른다.

| 구실 | 누구 | 환경 |
| --- | --- | --- |
| 운영 담당 | 저장소의 주인과 그의 Claude Code(리드) | Ubuntu, NVIDIA GPU. 실제 키와 모의투자 계좌가 있다 |
| 앱 담당 | 함께 개발하는 사람과 그의 Codex | Mac. GPU를 쓰지 않는 개발을 맡는다. 실제 키와 계좌가 없다. 저장소에 push할 권한이 없어 포크에서 PR을 보낸다 |

## 2. 업무 분담

| 때 | 앱 담당 | 운영 담당 |
| --- | --- | --- |
| 지금 | 앱과 엔진 사이의 동작 검증(I83) | 모의투자 운영(M3), 예측·포트폴리오·강화학습(M10) |
| 다음 | 관리 화면의 남은 일(M4) | 전략 에이전트(M5), 평가와 진화(M6) |
| 그 뒤 | 설치 패키지와 배포(M7-T5), 미국 주식 자료와 환전(M7-T1, M7-T2) | 모델 고도화(M10), 실전 투자를 켜는 절차(M7-T4) |

- 코인(M9)을 누가 맡을지는 아직 정하지 않았다.
- 분담을 바꾸면 두 사람이 정한 뒤 이 표를 먼저 고친다.

### 2.1 고치는 곳

| 곳 | 고치는 사람 |
| --- | --- |
| `src/desktop/`, `tests/unit/desktop/`, [데스크톱 앱 설계](../semantic/design/Desktop.md), `package.json`, `package-lock.json` | 앱 담당. 운영 담당은 고치지 않는다 |
| `src/roboframework/`, `tests/unit/roboframework/`, 그 밖의 설계 문서, `deploy/`, `supabase/` | 운영 담당. 앱 담당은 고치지 않는다 |
| 이 문서와 `knowledge/procedural/`, `projinit.toml`, `.github/` | 두 사람이 정한 뒤 한 사람이 |

- 앱과 엔진의 약속은 [엔진 API 설계](../semantic/design/EngineApi.md)다. 바꿔야 하면 코드보다 먼저 상대에게 알리고 문서를 고친다. 문서와 엔진은 운영 담당이, 화면은 앱 담당이 고친다.
- 상대의 곳에서 문제를 찾으면 직접 고치지 않는다. 다시 일으키는 방법, 바란 결과, 실제 결과를 GitHub 이슈나 PR 본문에 적어 알린다.
- 앱 담당이 M7의 일을 시작할 때는 그 일이 고칠 엔진 폴더를 이 표에 먼저 더한다.

## 3. 브랜치와 PR

- 저장소는 공개되어 있다. 앱 담당은 저장소를 자기 GitHub 계정으로 포크하고, 자기 포크의 브랜치에 push한 뒤 이 저장소로 PR을 보낸다. 운영 담당은 이 저장소의 브랜치에 push한다.
- 한 브랜치에는 한 사람만 push한다.
- **M3의 PR이 `main`에 병합되기 전까지**: `main`이 많이 뒤처져 있다. 앱 담당은 이 저장소의 `m3-accounts-safety`에서 브랜치를 만들고, PR의 대상(base)도 `m3-accounts-safety`로 한다. [PR 규칙](PullRequestRule.md#3-pr)의 "대상은 항상 `main`"의 예외다.
- **병합된 뒤**: 최신 `main`에서 브랜치를 만들고 대상도 `main`으로 한다. 두 사람의 브랜치는 서로의 위에 쌓지 않는다. 상대의 PR이 먼저 병합되면 대상 브랜치를 자기 브랜치에 병합(`git merge`)해 맞춘다. rebase로 이력을 바꾸지 않는다.
- 브랜치 이름은 [PR 규칙](PullRequestRule.md#1-브랜치)대로 작업 ID로 시작한다(예: `i83-app-engine-check`).
- PR은 작게 자주 연다. 상대가 한 번 읽고, CI가 통과한 뒤에 병합한다. 병합은 저장소의 주인이 한다.
- 처음 보내는 포크의 PR은 저장소의 주인이 승인해야 CI가 돈다.
- CI가 저장소 쪽 까닭으로 돌지 못하면 PR을 연 사람이 자기 컴퓨터에서 [일괄 검사](VerificationTools.md#1-실행-방법)를 돌리고 결과를 PR 본문의 "검증"에 적는다. 이때는 그 결과가 CI를 대신한다.
- 진행 중인 커밋은 본문에 `[skip ci]`를 적어 CI를 건너뛸 수 있다. 검토를 부탁하거나 병합하기 앞의 마지막 커밋에는 적지 않는다.

## 4. 번호와 기록

이슈(`I`), 사건(`E`), 결정(`S`), 검토 항목(`R`)의 번호는 빠짐없이 차례로 늘어나야 한다. 두 사람이 따로 붙이면 같은 번호가 생기므로 **새 번호는 운영 담당만 붙인다.**

| 기록 | 앱 담당이 하는 일 |
| --- | --- |
| [이슈](../prospective/Issue.md), [로드맵](../prospective/Roadmap.md) | 자기가 맡은 줄의 상태만 바꾼다. 새 이슈가 필요하면 GitHub 이슈나 PR 본문으로 알려 번호를 받는다 |
| [진행 중](../episodic/Ongoing.md), [완료](../episodic/Done.md) | 자기 작업의 기록만 쓴다. 부딪치면 두 기록을 모두 남긴다 |
| 사건 기록, [사실·결정 목록](../semantic/Facts.md), [검토 대기 목록](../prospective/ReviewQueue.md) | 쓰지 않는다. 남길 결정은 PR 본문의 "확인 필요"에 적고, 운영 담당이 옮긴다 |
| [blackboard](../episodic/Board.md) | 쓰지 않는다. 운영 담당의 작업자 팀이 쓰는 문서다 |

## 5. 나누지 않는 것

저장소가 공개되어 있으므로 아래의 것은 커밋, PR, GitHub 이슈, 화면 그림에도 넣지 않는다.

- **키와 계좌**: `.env`, 키 보관소와 그 열쇠 파일, 증권사 계좌, Supabase의 비밀번호와 비밀 키를 주고받지 않는다. 필요하면 각자 자기 것을 만든다.
- **텔레그램 봇**: 같은 봇의 토큰을 두 컴퓨터에서 쓰지 않는다. 한쪽이 승인이나 긴급 정지의 답을 먼저 가져가면 다른 쪽이 받지 못한다.
- **받은 자료**: `private/` 폴더를 주고받지 않는다. KRX의 자료는 이용약관이 제3자 제공을 금지한다([참고 자료 목록](../semantic/Reference.md)).
- **실제 계좌를 부르는 시험**: 앱 담당은 가짜 자료로 띄운 엔진만 쓴다. 시험은 외부 API를 부르지 않는다.

## 6. 앱 담당의 시작

1. GitHub에서 이 저장소를 포크한다. 그 뒤 받아서 브랜치를 만든다.

    ```sh
    git clone https://github.com/<자기 계정>/RoboFramework.git
    cd RoboFramework
    git remote add upstream https://github.com/qazcdek/RoboFramework.git
    git fetch upstream
    git switch -c i83-app-engine-check --no-track upstream/m3-accounts-safety
    ```

2. `AGENTS.md`, [문서 인덱스](../index.md), 이 문서, [데스크톱 앱 설계](../semantic/design/Desktop.md)를 읽는다. Codex는 저장소 맨 위의 `AGENTS.md`를 스스로 읽는다.
3. `bash deploy/setup.sh`로 빠진 것을 본다. 아무것도 설치하지 않고 필요한 명령만 알려 준다. 앱만 다룰 때는 증권사 키와 GPU가 없다는 줄을 넘겨도 된다.
4. `git config core.hooksPath .githooks`로 커밋 앞의 검사를 켠다.
5. `npm install` 뒤 아래를 돌린다.

| 명령 | 보는 것 |
| --- | --- |
| `npm test` | 화면과 주 프로세스의 단위 시험 |
| `npm run test:live` | 가짜 자료로 띄운 진짜 엔진에 자료층을 잇는 시험 |
| `npm run test:e2e` | 진짜 Electron을 띄워 끝에서 끝까지 보는 시험 |
| `npm run build && npm run start:sample` | 엔진 없이 예시 자료로 보는 앱 |

- 이 시험들은 Ubuntu에서만 돌려 보았다. Mac에서 처음부터 실패하는 것이 있으면 그것을 먼저 알린다.
- Codex에는 처음에 "이 저장소의 앱 담당으로 일한다. `knowledge/procedural/CollaborationRule.md`를 따른다"고 알린다.
- 저장소의 [팀 규칙](TeamRule.md)과 blackboard는 운영 담당의 Claude Code만 쓴다. 앱 담당은 맡길 작업자 없이 자기 브랜치에서 바로 고친다.
- 일이 끝나면 `git push -u origin <브랜치>` 뒤 `qazcdek/RoboFramework`의 `m3-accounts-safety`로 PR을 연다. 상대의 새 커밋은 `git fetch upstream`과 `git merge upstream/m3-accounts-safety`로 받는다.

### 6.1 첫 일: I83

앱과 엔진 사이에서 아래 셋을 본다. 지금 시험은 엔진이 죽는 때와 앱에서 켠 정지만 진짜 엔진으로 본다.

1. 엔진이 죽었다 다시 살아나면 화면이 바른 상태로 돌아오는가.
2. 앱 밖에서 건 긴급 정지와 해제가 화면에 비치는가. **앱에는 해제 버튼이 일부러 없다.** 해제는 텔레그램이나 명령(`python -m roboframework.risk resume`)으로만 한다.
3. 상태를 모를 때 화면이 "정상"이나 "정지됨"으로 단정하지 않는가.

화면의 문제는 고치고 시험을 더한다. 엔진의 문제는 2.1대로 알린다.
