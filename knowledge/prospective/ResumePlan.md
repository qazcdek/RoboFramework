# 다시 시작할 때 볼 것

2026-12-27 밤에 사용량 때문에 개발을 멈췄다. 사용자가 2027-01-02 이후에 "다시 시작하자"고 하면 리드는 이 문서를 위에서부터 따른다. 끝난 줄은 지우고, 모두 끝나면 이 문서와 [문서 인덱스](../index.md)의 링크를 지운다. 할 일 전체는 [로드맵](Roadmap.md)과 [이슈](Issue.md)에 있고, 여기에는 이어 가는 데 필요한 것만 둔다.

## 1. 멈춘 동안의 상태

| 것 | 상태 |
| --- | --- |
| 모의투자(목표, 매매, 봇)와 자료 수집 | 그대로 돈다. 12월 28~30일은 08:00 승인에 09:00까지 답해야 주문한다. 31일과 1월 1일은 휴장, 1월 4일은 10시에 연다 |
| 1월 4일부터의 승인 | 처음 3거래일의 승인이 끝나면 승인 없이 주문한다(S50, `ROBOFRAMEWORK_APPROVAL_DAYS=3`). 막으려면 텔레그램 `/halt` |
| 주말 학습(숙제) 컨테이너 | **일부러 멈춤.** 1월 2일 새벽의 실험이 1월 4일의 모델을 확인 없이 바꾸기 때문이다. 2의 1을 마친 뒤에만 `docker start roboframework-homework-homework-1` |
| 실전 매매 | 꺼져 있다. `LIVE_ORDERS_RELEASED = False`이고 사용자가 따로 동의하기 앞에는 바꾸지 않는다(S79) |
| 하지 않은 배포 | 12월 28일 저녁에 하려던 실시간과 매매의 배포. 하루 손실 한도의 고침(I95), 매도 나누기(I89), 승인 글과 다시 묻기, 정지 답의 고침이 아직 도는 서비스에 없다 |

- 지금 매매 서비스의 휴장일 파일은 리드의 작업 폴더(`~/.claude/jobs/26706e1d/tmp/deploy-4eaec47`)에 있다. **이 세션의 작업을 지우면 서비스가 다시 뜰 때 깨진다.** 다음 배포에서 저장소의 파일로 옮긴다.
- 리드의 도구는 `private/handoff/`에 복사해 두었다(커밋하지 않음). 안의 경로는 위의 작업 폴더를 가리킨다.

## 2. 먼저 할 것(차례대로)

1. **1월 4일 07:30 앞에 1층을 시도 33으로 굳힌다**([Deploy.md 13.7.3](../semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기)). 새 이미지는 커밋된 사본에서 만들고, I100의 고침이 든 커밋(`f7006b4f` 이후)이어야 한다. `10acd953`과 그 사이의 커밋으로는 만들지 않는다. 늦으면 숙제를 멈춘 채 두면 된다.
2. 12월 28~30일의 결과를 본다: 승인, 주문, 체결의 모양, 저녁의 `python -m roboframework.trading compare --date …`, 올리기. 사용자에게 보고한다(약속).
3. 실시간 첫 수집을 본다: `python -m roboframework.storage.realtime_summary --data-dir private/data --day 2026-12-28`의 마지막 줄이 `deploy: OK`면 `:rt1229`를 배포한다(Data.md 13.9).
4. 매매를 배포한다. 준비했던 `:1228b`는 12월 25일의 것이라 약속한 고침이 모두 들었는지 보고, 아니면 최신 커밋으로 새로 만든다. 옛 배포 폴더로 띄울 때는 `--pull never`. 보안 저장소 나누기(`split-secrets`)와 `sync` 한 번이 들어 있다. 배포한 뒤 사용자에게 알린다.
5. `deploy/market-days-kr.json`의 2026년 휴장일을 채운다(I93, `private/handoff/market-days-full.json`).
6. DART 재무 채우기의 끝을 본다. 3의 "재무" 줄.

## 3. 하던 일

| 일 | 어디까지 | 다음 |
| --- | --- | --- |
| 실전 연습(M7-T4, 엔진 설계 EngineLive.md 11단계) | 67줄 가운데 사람 명령이 없는 58줄을 돌렸고 주문은 0건. 결과는 Deploy.md 13.16.2 | 4의 "멈춘 때의 코드"를 보고 평가를 마친다. 토큰을 고친 뒤 `free_halt`, `free_look`, `trial_days`와 `token_stuck`을 다시 돌린다 |
| 엔진 API의 실전 계좌(10단계) | 설계 끝(EngineApi.md 2.31). 앱 담당이 검토했고 물음에 정한 것은 2.31.9에 있다 | 엔진 코드를 만든다: 계좌별 주소, 실전의 오늘 상태, 두 계좌를 함께 멈추는 정지. `halt_app` 줄이 이것을 기다린다. 앱 담당은 지어낸 답으로 화면을 먼저 만든다. 그 PR은 `infra`의 일로 평가한다 |
| 재무(M10-T3) | 주요계정은 모두 받음. 재무제표 원본(XBRL)은 `private/handoff/finwait2.sh`로 받는 중. 끊겨도 이어진다 | 끝나면 `odd_periods`, `behind`, `quarters_mismatched`를 본다. 저장소를 입력에 잇고 `FUNDAMENTALS_BLOCKED`를 푼 뒤 매일 재무를 켠다. 켜기 앞에 Board의 `M10-T3 → infra`를 끝낸다 |
| 새 자료의 알파 11개(M10-T3) | 빈 비율 2% 아래, 메모리 약 6GB와 45분. 준비 끝 | 1월의 첫 시험에서 함께 검사한다. 실험 계획의 `screening.families`에 `new_data` |
| AI가 도구를 만드는 길(M5-T2) | 코드 끝(꺼짐) | 리드가 진짜 자료로 확인하고, 켜기 앞에 사용자에게 묻는다 |
| 1월의 첫 시험 | - | 12월 30일 뒤 수집 이미지를 바꾸고 채우기를 합친다(`002380` 제외). 옛 시도의 `gate1-common`, 시도 33의 `save-model`, 그다음 1층의 시험과 확인 |

켜기를 기다리는 것(모두 사용자에게 먼저 알린다): 매일 수급(`ROBOFRAMEWORK_DAILY_FLOWS`, 멈춘 동안의 날을 따라잡아야 함), 에이전트, 피드백, 월간 알림, 다시 학습, 자동 투자 스위치와 `/auto`.

## 4. 멈춘 때의 코드

평가를 받지 않아 커밋하지 않은 고침이 이 컴퓨터의 작업 폴더에 그대로 있다. 같은 것이 `refs/lead/wip1227`과 `private/handoff/wip1227.patch`에도 있다. **평가를 거친 뒤에만 커밋한다.** 도는 서비스와는 상관없다.

| 고침 | 만든 역할 | 상태 | 이을 것 |
| --- | --- | --- | --- |
| 연습의 58줄을 돌리는 도구와 결과(`deploy/practice/**`, Deploy.md 13.16.2, `refs/lead/rowsrun`) | infra | **반려.** 까닭은 아래 | 아래의 셋을 고치고, 평가자가 보지 못한 줄을 이어서 본다 |
| 실전이 남의 폴더에 쓰지 않기, 아침 글의 까닭(`explain`), 승인 글의 현금 차이(`trading/cash_check.py`), 여섯 줄의 요청 0건 | engine | 끝남. 리드가 trading과 `tests/rehearsal` 1,073개를 돌려 통과. 평가 전 | infra가 텔레그램에 잇는다: `_dry_run_failure`가 `explain: ` 뒤를 쓰고, 승인 글에 `cash_check.text`를 한 줄, 연습의 여섯 줄에 `fault_from`과 `fault_until`을 적고, `paper_folder`를 다시 돌린다 |
| 재무 알림이 늦거나 빠지지 않기(`services/collection_financials.py`) | infra | 끝남. 고친 파일과 매매 서비스의 시험 통과. 평가 전 | 평가. 영영 거절되는 묶음을 나눠 묻는 기능은 data의 일로 남음 |

**연습의 도구를 고치기 앞에는 `deploy/practice/tour.py`를 쓰지 않는다.** `--work`로 준 폴더 안의 `paper` 같은 폴더를 보지도 않고 지운다. 모의의 계좌 폴더가 든 곳을 주면 진짜 기록을 잃는다.

1. `tour.py`와 `seed.py`: 비어 있지 않은 폴더(옆의 `<뿌리>-source`도)면 지우지 않고 거절한다.
2. `unknown_filled`: 모르는 주문이 아니라 보유 수의 다름(`position_mismatch`)으로 지났다. 13.16.2에 그 까닭을 적고, 엔진이 모르는 체결을 따로 말할지는 engine이 본다.
3. `approval_late`: 단추를 누르지 않아도 지난다. 누른 것을 장부에서 확인한다.

평가자가 고장을 확인한 줄: `killed_after_look`, `full_disk_before`, `look_token_once`, `direct_late`, `direct_holiday`, `no_permit`, `ended_permit`, `other_release`, `stop_file_link`, `approval_paper_button`, `approval_rejected`, `person_3_keys`, 막 4~7과 모의·실전을 섞은 셋. 아직 보지 못한 줄: `other_account_keys`, `direct_twice`, `halt_one_unwritable`, `fills_recover`, `second_page_cut`, `lock_not_removed`, `unknown_canceled`, `unknown_amended`, `stop_file_broken`, `stop_file_writable`, `free_…` 전부, `locked_…` 셋, 답이 끊김, 토큰을 늘 거부함, 다른 계좌의 답.

## 5. 사용자의 답을 기다리는 것

1. 한 달 시험 동안 모의투자의 비중을 강화학습 대신 고정된 규칙으로 정해도 되는지(R79). 추천: 그렇게 한다. 답이 없으면 연습의 3줄(`enter` 등)을 지나지 못한다.
2. 실전에서 날마다 승인할 거래일의 수. 추천: 20일.
3. 연습에서 가짜 증권사에만 주문 스위치를 켜도 되는지. 추천: 그렇게 한다.
4. 연습의 사람 명령을 누가 칠지. 추천: 고장 연습은 리드, 마지막 한 바퀴는 사용자.
5. 새 설치 파일(`out/install/`)을 설치하고 창이 뜨는지. 뜬 채로 두면 리드가 보안 설정을 본다.
6. M3의 끝: [검토 대기 목록](ReviewQueue.md)의 R54~R80을 함께 보고 PR #3을 병합한다.

## 6. 잊지 말 것

- 앱 PR이 병합을 기다리면 병합될 때까지 `m3-accounts-safety`에 올리지 않는다.
- 새 작업자와 평가자는 Opus로 띄운다.
- ProjInit이 업데이트되면(이슈 #71, #72) 토큰과 로그인 세션 파일을 그 규칙대로 옮긴다(I97).
- 마지막에 받아들인 것은 [사건 기록 M3](../episodic/Events-M3.md)의 끝, 남은 맡긴 일은 [blackboard](../episodic/Board.md)에 있다.
