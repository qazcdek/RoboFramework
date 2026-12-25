# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I65 → data
- 목표: 국내 시세를 2016-01-04부터 채울 수 있게 한다. 지수 예측의 추가학습과 강화학습의 재학습에 쓸 자료가 늘어난다.
- 범위: data의 쓰는 곳 안에서 Data.md를 먼저 고친다. (가) 먼저 지수(KOSPI, KOSPI200)와 CD 91일을 2016년부터 채우는 길. 종목 자료 없이도 이것만 따로 돌릴 수 있게 한다. (나) 원주가와 수정주가를 2016년부터 채우는 길. 지금 있는 2020년부터의 자료를 바꾸거나 다시 쓰지 않는다. (다) 2016~2019년 폐지 종목 목록을 사람이 받아 넣는 자리와 모양을 정하고, 없으면 살아남은 종목만 있다는 표시를 자료에 남겨 실험이 모르고 쓰지 않게 한다. (라) 2020년 앞의 상장주식수는 비워 둔다. 비어 있을 때 무엇을 못 쓰는지 적는다. (마) 호출 수와 걸리는 시간을 어림하고, 수집 서비스와 매매가 도는 때를 피하며, 끊기면 이어 받는다. 실전 키는 시세에만 쓴다.
- 완료 조건: (1) Data.md에 흐름, 명령, 시작일 설정이 있다. (2) 테스트: 앞쪽 채우기가 있는 자료를 그대로 둠, 이어 받기, 폐지 목록 없음의 표시, 빈 상장주식수, 지수만 채우기. 외부를 부르지 않는다. (3) collector와 storage 테스트, projinit check 통과(다른 역할의 파일 실패는 이름을 적음). (4) 리드가 실제로 돌릴 명령, 호출 수, 예상 시간과 디스크를 보고에 적는다. 실제로 받지는 않는다.
- 참고: I65, E801, S43, S42, Data.md 6.1·6.3. connectors의 시세 연결을 고쳐야 하면 고치지 말고 보고에 적는다.
- 고칠 점: 앞의 (1)~(8)은 (6)만 빼고 맞다. (1) `merge_backfill`이 수정주가를 쓰는 잠금 안에서 2020년 값을 다시 견주고, 바뀐 종목은 쓰지 않고 `mismatched_symbols`와 `UNCHECKED`로 알린다(견준 뒤 쓰기 전에 수집기의 `replace`가 끼면 틀린 기준이 `DONE`으로 남았다). (2) 그 틈을 흉내 내는 테스트. (3) Data.md 16.12에 수집 이미지를 먼저 바꾼다는 것(옛 이미지는 잠금을 모른다)과 수집 컨테이너와 같은 사용자 번호로 돌린다는 것을 적는다. (4) `--source-dir`에 채운 자료가 없으면 0으로 끝내지 않고 까닭을 알리며 멈춘다. (5) 창의 첫날이 평일 휴장일일 때도 실패 기록의 이름이 바뀌지 않게 하거나, 받은 창의 옛 기록을 지운다.

### M3-T12 → backtest
- 목표: 직전 거래일의 종가가 없으면 그날 목표를 만들지 않아, 묵은 종가로 주문하는 일을 막는다.
- 범위: `M4-T4 → backtest`의 고칠 점을 보고한 뒤, `I65 → backtest`보다 먼저 한다. Experiments.md 5.6과 Backtest.md 4.4를 먼저 고친다. (가) `find_close_day`는 지금 10일 안의 KOSPI 종가면 받아들인다. 주문할 날의 직전 거래일을 거래일 달력(휴장일 목록)으로 구해, 결정하는 날이 그날이 아니면 `TargetsRefused`로 거부하고 어느 날이 빠졌는지 적는다. 달력이 그해를 모르면 짐작하지 않고 까닭을 밝히며 거부한다. 규칙 기반 목표와 강화학습 목표가 모두 이 검사를 지난다. 사람이 `--close`로 날을 정한 때의 동작은 그대로 둔다. (나) `require_stored_indexes`는 하루라도 있으면 통과한다. 기간 안에서 종목 원주가가 있는 모든 거래일의 종가가 있는지 보고, 빠진 날의 수와 첫날을 알린다. (다) 거래일 달력을 얻는 길이 backtest가 쓸 수 없는 곳에 있으면 필요한 것을 보고에 적는다.
- 완료 조건: (1) 두 문서에 규칙이 있다. (2) 테스트: 하루 묵은 종가, 50일 공백 뒤 일부만 채워짐, 연휴 뒤 첫날(정상), 달력이 모르는 해, KOSPI200의 가운데가 빠짐, 모두 있음. (3) 2026-12-24 종가로 12월 28일 목표를 만드는 길이 그대로 통과한다. (4) backtest와 experiments 테스트 통과. 12월 28일 오후에 올릴 판이다.
- 참고: I56, I58, S43, S51, Experiments.md 5.6.
- 고칠 점: 수락되었고 다듬기다. `I65 → backtest`와 함께 보고한다. 마지막 KOSPI 종가가 달력의 직전 거래일보다 뒤이면(휴장일 파일에 쉬는 날로 적힌 날에 장이 열림) 거부 메시지를 "휴장일 파일에서 그날을 고쳐라"로 바꾸고 테스트를 더한다.

### I65 → backtest
- 목표: 2020년 앞의 종목 자료가 살아남은 종목뿐일 때, 모르고 백테스트에 쓰는 일을 막는다.
- 범위: `M4-T4 → backtest`를 마친 뒤에 한다. 지금 `stored_data.py`는 2020-01-02 앞의 날을 주지 않는다. 기본은 그대로 두고, 앞쪽 날을 켜는 설정을 더한다. 켤 때 `read_backfill_status(data_dir, Market.KR)`(Data.md 16.6)를 보고 `survivors_only`가 참이거나 상태 파일이 없으면 멈추며, 알고도 쓰겠다고 정하면 결과와 실험 기록에 그 표시를 남긴다. 지수만 2016년부터 채워졌을 때 지금의 특징값, 목표, 학습 결과가 바뀌지 않는지 테스트로 확인하고, 바뀌는 곳이 있으면 보고한다.
- 완료 조건: (1) Backtest.md에 규칙이 있다. (2) 테스트: 기본에서는 앞쪽 날을 주지 않음, 상태마다 멈춤이나 표시, 지수가 2016년부터 있을 때와 2020년부터 있을 때 특징값과 목표가 같음. (3) backtest와 experiments 테스트, projinit check 통과.
- 참고: I65, I32, Data.md 16절, S42.

### I74 → backtest
- 목표: 강화학습 운용 정책을 학습 구간의 앞(2020년)과 뒤(잠근 최근 구간) 두 곳에서 시험할 수 있게 한다.
- 범위: `I65 → backtest`를 마친 뒤에 한다. Backtest.md와 Experiments.md를 먼저 고친다. (가) 앞 시험 구간은 2020-01-02~2020-12-30이고, 학습은 그 뒤에 간격(예측 기간과 보상 기간을 합친 것 이상)을 두고 시작해 2024-07-08까지다. 정책의 학습, 검증, 고르기는 2020년의 계좌 결과를 보지 않는다. (나) 2020년의 예측은 2019년까지의 자료로만 배운 예측 모델로 낸다. 뒤의 자료로 배운 모델을 쓰면 멈춘다. 2016~2019년 종목 자료가 없으면 앞 시험을 하지 않고 까닭을 적는다. (다) 뒤 시험은 지금의 잠금(홀드아웃, 분기 3번)을 그대로 쓴다. (라) 두 구간의 성적을 합치지 않고 따로 낸다. 견줄 것은 KOSPI200, 현금, 똑같이 나누기이고, 가장 큰 하락과 평온한 때·거친 때를 나눈 성적을 함께 낸다. (마) 알파와 예측 모델은 2020년을 포함한 구간에서 골랐으므로 앞 시험은 손대지 않은 시험이 아니다. 결과에 그렇게 적고, 2020년을 본 횟수를 센다. (바) 체결은 삼각 분포(씨앗 여럿), 시작 금액은 1,000만 원과 1억 원으로 낸다. (사) 운용할 정책을 만드는 명령을 따로 둔다. 두 시험을 통과한 설정(구조, 보상, 기준값, 바퀴 수, 씨앗의 수)을 하나도 바꾸지 않고 2020년부터 가장 최근까지의 모든 구간으로 다시 배운다. 검증 구간이 없으므로 바퀴 수는 방법을 검증할 때 고른 값으로 고정한다. 학습에 넣는 예측은 모든 구간이라도 날마다 그날 앞의 자료로만 배운 것(워크포워드)이어야 한다. 이 정책의 지난 구간 성적은 이미 본 문제의 점수이므로 성능으로 적지 않고, 기록에 어느 검증을 근거로 하는지 남긴다. 씨앗을 달리해 여럿을 배워 결정이 크게 갈리는지 본다.
- 완료 조건: (1) 설계 문서에 구간, 간격, 규칙이 있다. (2) 테스트: 학습이 2020년과 간격 안의 날을 보지 않음, 2020년 뒤로 배운 예측은 거부, 앞쪽 자료가 없을 때의 까닭, 본 횟수, 구간마다 따로 나온 성적, 통과한 설정과 다르면 운용할 정책을 만들지 않음, 모든 구간의 학습에서도 예측이 그날 앞의 자료로만 나옴. (3) backtest와 experiments 테스트, projinit check 통과.
- 참고: I74, I65, S42, S62, S63, E796, E809, Data.md 16절.

### M4-T4 → engine
- 목표: 모델 관리 화면이 부를 읽기 전용 API를 둔다.
- 범위: `M4-T3 → engine`을 마친 뒤에 한다. EngineApi.md를 먼저 고친다. `GET /v1/models/attempts?kind=prediction|allocation`, `GET /v1/models/attempts/{kind}/{number}`, `GET /v1/models/current`가 backtest의 `experiments.catalog`(`list_attempts`, `show_attempt`, `current_models`, Experiments.md 5.7)의 JSON을 그대로 돌려준다. 실험 기록 폴더의 환경 변수가 없으면 `not_configured`다. 모델이나 매매 설정을 바꾸는 길은 만들지 않는다. 기록이 많아도 계좌와 긴급 정지의 응답을 막지 않게 따로 도는 일로 한다. API가 PyTorch 같은 무거운 라이브러리를 올리지 않게 한다.
- 완료 조건: (1) EngineApi.md에 모양이 있다. (2) 테스트: 목록, 상세, 지금 쓰는 모델, 없는 번호, 깨진 기록, 설정 없음, 긴급 정지를 막지 않음, 무거운 라이브러리를 올리지 않음. (3) api 테스트와 projinit check 통과.
- 참고: S42, S43, Experiments.md 5.7, EngineApi.md.
- 고칠 점: (1) 연결이 끊기면 도는 자식을 끝내고, 자리를 기다리던 요청은 자식을 띄우지 않는다. API가 `SIGTERM`을 받으면 도는 자식을 바로 끝내 엔진이 곧 꺼진다. 진짜 uvicorn 서버와 느린 자식으로 두 경우를 테스트한다(지금은 끊긴 지 2초 뒤에도 자식 둘이 돌고, `SIGTERM` 뒤 47초가 걸렸다). (2) 기록 폴더가 없으면 빈 목록 200이 아니라 EngineApi.md 2.18대로 500 `models_unreadable`을 내고 테스트를 더한다. (3) 자식에게 필요한 환경 변수만 넘긴다. (4) 있는 시도의 내용이 틀려 난 오류를 404 `attempt_not_found`로 답하지 않는다.

### M4-T4 → connectors
- 목표: 데스크톱에 모델 관리 화면을 만든다.
- 범위: `I65 → connectors`의 고칠 점(키 화면의 다듬기)을 마친 뒤에 한다. Desktop.md를 먼저 고친다. 계약은 `M4-T4 → engine`에 적힌 세 경로이고, JSON의 모양은 `python -m roboframework.experiments catalog list|show|current`가 내는 것 그대로다(Experiments.md 5.7을 이 일 동안 읽어도 된다). (가) 메뉴에 `모델`을 더한다. (나) 맨 위에 지금 매매에 쓰는 예측 모델과 운용 모델, 고른 까닭. 설정과 목표 파일이 다르면 눈에 띄게 알린다. (다) 시도 목록: 번호, 종류, 모델, 날짜, 상태, 성적. 수익률은 늘 기간, 비용을 뺐는지, 같은 기간의 비교 지수와 한 줄에 보인다. (라) 상세: 구간마다의 성적, 견줄 기준, 시도 횟수와 우연의 기준, 씨앗 사이의 퍼짐. "여러 번 시도한 뒤 고른 성적이라 실제보다 좋게 나올 수 있다"를 적는다. (마) 최종 시험 구간을 본 적 있음, 없음, 모름. (바) 깨진 기록과 실패한 시도. (사) 모델을 바꾸는 단추는 만들지 않고, 바꾸는 방법을 글로 적는다. (아) 예시 자료로도 보인다.
- 완료 조건: (1) Desktop.md에 화면과 상태가 있다. (2) 테스트: 상태마다, 수익률이 기간과 지수 없이 나오지 않음, 깨진 기록, 설정 없음, 메뉴를 옮겨도 긴급 정지가 됨. (3) npm test, typecheck, build와 projinit check 통과. (4) 화면 그림을 남긴다.
- 참고: S42, S43, Experiments.md 5.7, Desktop.md 5.6.

### M4-T4 → infra
- 목표: 앱이 띄운 엔진 API에서 모델 관리 화면이 실험 기록을 읽고, 매매 컨테이너가 저장된 이메일과 비밀번호로 다시 로그인할 수 있게 한다.
- 범위: `M4-T7 → infra`를 보고한 뒤에 한다. (가) `engine-api run`이 넘기는 이름에 `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`, `ROBOFRAMEWORK_TARGETS_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR`, `ROBOFRAMEWORK_ALLOCATION_TRIAL`(EngineApi.md 2.17과 4절의 이름)을 더한다. 없으면 넘기지 않고 멈추지도 않는다. 비밀 값은 여전히 넘기지 않는다. (나) Deploy.md 4.1.2의 매매 키 파일 나누기 명령에 `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`를 더하고, 둘이 없으면 `check-session`이 `needs_password`를 낸다고 적는다. (다) `check-session --json`의 실제 모양은 `{"status", "detail"}` 한 줄이고 종료 코드는 0(`ok`, `renewed`, `signed_in_again`), 1(그 밖, `not_configured` 포함), 2(인자 틀림)다(EngineTrading.md 9.7.8). 지금의 `session_check.py`가 이 모양을 그대로 읽는지 진짜 명령(가짜 서버)으로 이어 보고, 맞으면 고치지 않는다.
- 완료 조건: (1) Deploy.md가 맞다. (2) 테스트: 이름을 넘김, 없을 때, 진짜 `check-session`의 상태마다 읽기. (3) services 테스트 통과.
- 참고: S43, S61, EngineTrading.md 9.7.8, Experiments.md 5.7, EngineApi.md 4절.
- 고칠 점: (M4-T7에서 넘어온 다듬기) Deploy.md 17.1의 `pkill -TERM -f` 글은 그 글이 든 셸까지 끈다. `pgrep -af`로 번호를 보고 `kill -TERM <번호>`를 하도록 바꾼다.

### M4-T6 → engine
- 목표: 사용자가 자동 투자를 끄고 켜는 스위치를 만든다. 긴급 정지와는 다른 것이다. 긴급 정지는 모든 주문을 바로 막는 비상 장치이고, 이 스위치는 "앞으로 매일의 새 매매를 하지 않는다"는 평소의 설정이다.
- 범위: 문서(EngineTrading.md, EngineApi.md, 필요하면 EngineRisk.md)를 먼저 고친다. (가) 스위치의 저장: 켜짐·꺼짐, 바꾼 시각, 바꾼 곳(app, telegram, command), 까닭. 매매 컨테이너와 엔진 API가 함께 보는 폴더에 원자적으로 쓴다. 파일이 없으면 켜짐(지금의 동작 그대로), 읽지 못하거나 모양이 틀리면 꺼짐으로 보고 까닭을 낸다. (나) 매매 단계의 확인: 그날의 회차를 시작할 때(승인을 묻기 전)와 주문을 내기 바로 앞에서 본다. 꺼져 있으면 새 주문을 내지 않고 그날을 "자동 투자가 꺼져 있어 주문하지 않았다"로 남긴다. 이미 낸 주문의 체결 확인, 기록, 올리기는 그대로 한다. 도중에 꺼지면 남은 주문을 내지 않는다. (다) 명령: `python -m roboframework.trading auto on|off|status`. (라) API: 스위치를 읽는 GET과 바꾸는 PUT. 켜기는 긴급 정지를 풀지 않고 승인과 한도 규칙도 바꾸지 않는다. 실계좌에서 켜는 요청은 거부한다(S43). 토큰 없이는 바꾸지 못한다. 서비스(`services/`)와 텔레그램은 고치지 말고, infra가 이을 함수와 결과 값을 보고에 적는다. 리드가 정한 계약(EngineApi.md 2.19에 engine이 그대로 적는다): `GET /v1/auto-trading` → 200 `{"enabled": true|false, "changed_at": "<ISO 시각>"|null, "changed_by": "app"|"telegram"|"command"|null, "reason": "<글>"|null, "problem": "<글>"|null}`. 파일이 없으면 `enabled: true`이고 나머지는 `null`이다. 파일이 망가졌으면 `enabled: false`와 `problem`이다. `PUT /v1/auto-trading` `{"enabled": bool, "reason": "<200자 이하>"|없음}` → 바뀐 상태를 같은 모양으로 준다. 이미 그 상태여도 200이고 `changed_at`은 그대로다. 오류: 400 `bad_request`, 401, 409 `live_account`(실계좌에서 켜기), 500 `auto_trading_unwritable`, 503 `not_configured`.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 파일 없음, 망가짐, 꺼짐에서 승인도 묻지 않고 주문도 없음, 승인 뒤 주문 전에 꺼짐, 주문 도중에 꺼짐, 켜도 긴급 정지가 남음, 체결 확인은 됨, 실계좌에서 켜기 거부, API의 인증과 오류. 외부 API는 부르지 않는다. (3) api, trading, risk 테스트 통과.
- 참고: S43, S44, S49, S51, R70(잠정 결정), EngineApi.md 2.6·2.7. 전체 projinit check는 돌리지 않아도 된다.
- 고칠 점: (M4-T3 키 API에서 넘어온 일. (가)와 (나)는 스위치보다 먼저 하고 따로 보고한다) (가) 보관소나 나눈 파일의 위치를 환경 변수로 바꿔 쓰면 돌려주는 `split-secrets` 명령이 기본 보관소를 읽어 서비스의 키를 지운다. 기본 위치가 아니면 명령에 경로를 셸에 안전하게 넣거나, 명령 대신 까닭을 알린다. (나) 보관소를 쓴 뒤 `.changes.json`을 쓰지 못하면 500이 아니라 성공으로 답하고 `updated_at`을 `null`로 한다(지우기도 같다). (다) 짝 없는 유니코드 글자, 너무 깊은 JSON, 아주 긴 숫자는 400 `bad_value`로, 제어 문자가 든 값은 거절한다. (라) `SecretStore`의 쓰기에 파일 잠금을 두어 명령줄과 API가 겹쳐도 한쪽이 사라지지 않게 한다. (마) 회차 도중 프로세스가 죽어 남은 `trading_running`은 푸는 방법을 따로 알린다.

### M4-T6 → connectors
- 목표: 계좌 화면에서 자동 투자를 끄고 켠다.
- 범위: `M4-T4 → connectors`의 고칠 점을 보고한 뒤에 한다. Desktop.md를 먼저 고친다. (가) 계좌 화면의 안전 칸에 "자동 투자: 켜짐/꺼짐"과 바꾼 시각, 바꾼 곳, 까닭. (나) 끄기는 한 번 확인한다. 가진 주식은 그대로이고 새 주문만 쉰다고 알린다. 이미 낸 주문은 취소되지 않는다고도 적는다. (다) 켜기도 확인한다. 긴급 정지가 켜져 있으면 켜도 주문이 나가지 않는다고 알리고, 푸는 방법(텔레그램 `/resume`)과 풀어도 그날 주문은 다시 나가지 않는다는 것을 적는다. (라) 긴급 정지와 헷갈리지 않게 색과 자리를 나눈다. (마) 읽지 못했으면 켜짐이나 꺼짐으로 보이지 않고 "모름"이다. 바꾸는 요청의 답을 받지 못하면 다시 읽어 확인한다. (바) 예시 자료로도 보인다. 리드가 정한 계약(EngineApi.md 2.19에 engine이 그대로 적는다): `GET /v1/auto-trading` → 200 `{"enabled": true|false, "changed_at": "<ISO 시각>"|null, "changed_by": "app"|"telegram"|"command"|null, "reason": "<글>"|null, "problem": "<글>"|null}`. 파일이 없으면 `enabled: true`이고 나머지는 `null`이다. 파일이 망가졌으면 `enabled: false`와 `problem`이다. `PUT /v1/auto-trading` `{"enabled": bool, "reason": "<200자 이하>"|없음}` → 바뀐 상태를 같은 모양으로 준다. 이미 그 상태여도 200이고 `changed_at`은 그대로다. 오류: 400 `bad_request`, 401, 409 `live_account`(실계좌에서 켜기), 500 `auto_trading_unwritable`, 503 `not_configured`.
- 완료 조건: (1) Desktop.md가 먼저 맞다. (2) 테스트: 상태마다, 확인 뒤에만 바꿈, 요청 실패와 시간 초과, 긴급 정지와 함께 켜진 때, 실계좌에서 거부된 때. (3) npm test, typecheck, build 통과. (4) 화면 그림.
- 참고: S43, R70(잠정 결정), Desktop.md 5.1, `M4-T6 → engine`.

### I74 → data
- 목표: 사용자가 사이트에서 내려받은 상장폐지 목록 파일을 손대지 않고 그대로 넣을 수 있게 한다.
- 범위: Data.md 16.5를 먼저 고친다. `python -m roboframework.collector.backfill import-delisted <받은 파일> --data-dir <폴더>`가 받은 파일을 읽어 `marketdata/delisted/KR/delisted.csv`를 만든다. (가) KRX 정보데이터시스템의 상장폐지현황 CSV(EUC-KR 또는 UTF-8)와 KIND의 엑셀 이름을 한 HTML 표(`.xls`)를 받는다. 열은 한글 이름의 뜻으로 찾고(종목코드·단축코드, 종목명·회사명, 폐지일·폐지일자, 시장구분, 폐지사유), 필요한 열을 못 찾으면 본 열 이름을 적고 멈춘다. 진짜 `.xlsx`면 CSV로 받으라고 알린다. 새 패키지는 더하지 않는다. (나) 종목코드의 앞자리 0이 엑셀에서 사라진 것을 되살리고, 날짜의 여러 모양을 읽는다. (다) KOSPI와 KOSDAQ의 보통주만 남긴다. 코넥스, 우선주, 스팩, 리츠·펀드류를 어떻게 다루는지는 지금 데이터의 종목 범위와 같게 한다. 시장을 옮겨 상장한 것(이전상장)은 폐지가 아니므로 뺀다. 같은 종목코드가 두 번 나오면 까닭과 함께 알린다. (라) 기간은 2016-01-01부터 받은 것을 모두 두고, 몇 줄을 읽어 몇 줄을 남겼는지, 뺀 까닭마다 몇 줄인지, 해마다 몇 종목인지를 낸다. 기존 목록이 있으면 `--replace`가 있을 때만 바꾸고 앞의 것을 남긴다. (마) `--dry-run`은 쓰지 않고 요약만 낸다. (바) 사용자가 따라 할 순서를 Data.md에 쉬운 글로 적는다: 사이트 주소, 메뉴, 고를 기간, 받을 버튼, 돌릴 명령. 사이트를 자동으로 긁지 않는다(약관). 메뉴 이름을 확인하지 못한 것은 확인하지 못했다고 적는다.
- 완료 조건: (1) Data.md가 먼저 맞다. (2) 테스트: 두 파일의 모양, 인코딩, 사라진 0, 날짜, 이전상장, 겹친 코드, 열 없음, `--replace`, `--dry-run`. (3) collector와 storage 테스트 통과. 전체 projinit check는 돌리지 않아도 된다.
- 참고: I65, S62, Data.md 16.4·16.5, reference/research/과거시세출처.md.

## 공유 요약

### 실험 시간 재기(3차)
- 근거: M2-T12, E643. 2단계 뒤 같은 실험: 시세 읽기 130초, 워크포워드 818초(1차 1,756초, 2차 1,027초).
- 누적: `features/selected.py:31` 299초, `backtest/history.py:45 series` 287초, `features/series.py:123 _from_aligned` 198초, `formula_values.py:31 value` 166초, `backtest/stored_data.py:107 quotes` 155초.
- 자기 시간: `formula_values.py:35 _at` 52초, `features/series.py:141 <genexpr>` 43초(6.6억 번), `features/series.py:81 _from_window` 38초, `features/series.py:114 <genexpr>` 34초(3억 번), `features/series.py:140 pick` 32초(2,000만 번), `features/series.py:111 <genexpr>` 24초(3억 번).

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
