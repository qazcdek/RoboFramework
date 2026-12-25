# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I65 → backtest
- 목표: 2020년 앞의 종목 자료가 살아남은 종목뿐일 때, 모르고 백테스트에 쓰는 일을 막는다.
- 범위: `M4-T4 → backtest`를 마친 뒤에 한다. 지금 `stored_data.py`는 2020-01-02 앞의 날을 주지 않는다. 기본은 그대로 두고, 앞쪽 날을 켜는 설정을 더한다. 켤 때 `read_backfill_status(data_dir, Market.KR)`(Data.md 16.6)를 보고 `survivors_only`가 참이거나 상태 파일이 없으면 멈추며, 알고도 쓰겠다고 정하면 결과와 실험 기록에 그 표시를 남긴다. 지수만 2016년부터 채워졌을 때 지금의 특징값, 목표, 학습 결과가 바뀌지 않는지 테스트로 확인하고, 바뀌는 곳이 있으면 보고한다.
- 완료 조건: (1) Backtest.md에 규칙이 있다. (2) 테스트: 기본에서는 앞쪽 날을 주지 않음, 상태마다 멈춤이나 표시, 지수가 2016년부터 있을 때와 2020년부터 있을 때 특징값과 목표가 같음. (3) backtest와 experiments 테스트, projinit check 통과.
- 참고: I65, I32, Data.md 16절, S42.
- 고칠 점: (1) `load_members`(합치기), `_load_source`(전략·운용), `_numbered_attempt`(`targets --attempt`)가 `early_data` 표시가 있는 시도를 거부하고 까닭을 말한다. 길마다 테스트를 더한다. (2) catalog의 목록, 자세히, 지금 쓰는 모델에 `early_data`를 낸다. (3) 종목까지 채운 폴더에서도 기본 길의 시세, 학습 결과, 목표가 채우기 전과 같다는 테스트를 더한다. (4) `--early-start`의 지수 검사를 그 첫날부터 본다. (5) 숙제의 "이미 해 본 실험"에서 표시된 시도를 뺀다.

### I74 → backtest
- 목표: 강화학습 운용 정책을 학습 구간의 앞(2020년)과 뒤(잠근 최근 구간) 두 곳에서 시험할 수 있게 한다.
- 범위: `I65 → backtest`를 마친 뒤에 한다. Backtest.md와 Experiments.md를 먼저 고친다. (가) 앞 시험 구간은 2020-01-02~2020-12-30이고, 학습은 그 뒤에 간격(예측 기간과 보상 기간을 합친 것 이상)을 두고 시작해 2024-07-08까지다. 정책의 학습, 검증, 고르기는 2020년의 계좌 결과를 보지 않는다. (나) 2020년의 예측은 2019년까지의 자료로만 배운 예측 모델로 낸다. 뒤의 자료로 배운 모델을 쓰면 멈춘다. 2016~2019년 종목 자료가 없으면 앞 시험을 하지 않고 까닭을 적는다. (다) 뒤 시험은 지금의 잠금(홀드아웃, 분기 3번)을 그대로 쓴다. (라) 두 구간의 성적을 합치지 않고 따로 낸다. 견줄 것은 KOSPI200, 현금, 똑같이 나누기이고, 가장 큰 하락과 평온한 때·거친 때를 나눈 성적을 함께 낸다. (마) 알파와 예측 모델은 2020년을 포함한 구간에서 골랐으므로 앞 시험은 손대지 않은 시험이 아니다. 결과에 그렇게 적고, 2020년을 본 횟수를 센다. (바) 체결은 삼각 분포(씨앗 여럿), 시작 금액은 1,000만 원과 1억 원으로 낸다. (사) 운용할 정책을 만드는 명령을 따로 둔다. 두 시험을 통과한 설정(구조, 보상, 기준값, 바퀴 수, 씨앗의 수)을 하나도 바꾸지 않고 2020년부터 가장 최근까지의 모든 구간으로 다시 배운다. 검증 구간이 없으므로 바퀴 수는 방법을 검증할 때 고른 값으로 고정한다. 학습에 넣는 예측은 모든 구간이라도 날마다 그날 앞의 자료로만 배운 것(워크포워드)이어야 한다. 이 정책의 지난 구간 성적은 이미 본 문제의 점수이므로 성능으로 적지 않고, 기록에 어느 검증을 근거로 하는지 남긴다. 씨앗을 달리해 여럿을 배워 결정이 크게 갈리는지 본다.
- 완료 조건: (1) 설계 문서에 구간, 간격, 규칙이 있다. (2) 테스트: 학습이 2020년과 간격 안의 날을 보지 않음, 2020년 뒤로 배운 예측은 거부, 앞쪽 자료가 없을 때의 까닭, 본 횟수, 구간마다 따로 나온 성적, 통과한 설정과 다르면 운용할 정책을 만들지 않음, 모든 구간의 학습에서도 예측이 그날 앞의 자료로만 나옴. (3) backtest와 experiments 테스트, projinit check 통과.
- 참고: I74, I65, S42, S62, S63, E796, E809, Data.md 16절.

### M4-T6 → engine
- 목표: 사용자가 자동 투자를 끄고 켜는 스위치를 만든다. 긴급 정지와는 다른 것이다. 긴급 정지는 모든 주문을 바로 막는 비상 장치이고, 이 스위치는 "앞으로 매일의 새 매매를 하지 않는다"는 평소의 설정이다.
- 범위: 문서(EngineTrading.md, EngineApi.md, 필요하면 EngineRisk.md)를 먼저 고친다. (가) 스위치의 저장: 켜짐·꺼짐, 바꾼 시각, 바꾼 곳(app, telegram, command), 까닭. 매매 컨테이너와 엔진 API가 함께 보는 폴더에 원자적으로 쓴다. 파일이 없으면 켜짐(지금의 동작 그대로), 읽지 못하거나 모양이 틀리면 꺼짐으로 보고 까닭을 낸다. (나) 매매 단계의 확인: 그날의 회차를 시작할 때(승인을 묻기 전)와 주문을 내기 바로 앞에서 본다. 꺼져 있으면 새 주문을 내지 않고 그날을 "자동 투자가 꺼져 있어 주문하지 않았다"로 남긴다. 이미 낸 주문의 체결 확인, 기록, 올리기는 그대로 한다. 도중에 꺼지면 남은 주문을 내지 않는다. (다) 명령: `python -m roboframework.trading auto on|off|status`. (라) API: 스위치를 읽는 GET과 바꾸는 PUT. 켜기는 긴급 정지를 풀지 않고 승인과 한도 규칙도 바꾸지 않는다. 실계좌에서 켜는 요청은 거부한다(S43). 토큰 없이는 바꾸지 못한다. 서비스(`services/`)와 텔레그램은 고치지 말고, infra가 이을 함수와 결과 값을 보고에 적는다. 리드가 정한 계약(EngineApi.md 2.19에 engine이 그대로 적는다): `GET /v1/auto-trading` → 200 `{"enabled": true|false, "changed_at": "<ISO 시각>"|null, "changed_by": "app"|"telegram"|"command"|null, "reason": "<글>"|null, "problem": "<글>"|null}`. 파일이 없으면 `enabled: true`이고 나머지는 `null`이다. 파일이 망가졌으면 `enabled: false`와 `problem`이다. `PUT /v1/auto-trading` `{"enabled": bool, "reason": "<200자 이하>"|없음}` → 바뀐 상태를 같은 모양으로 준다. 이미 그 상태여도 200이고 `changed_at`은 그대로다. 오류: 400 `bad_request`, 401, 409 `live_account`(실계좌에서 켜기), 500 `auto_trading_unwritable`, 503 `not_configured`.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 파일 없음, 망가짐, 꺼짐에서 승인도 묻지 않고 주문도 없음, 승인 뒤 주문 전에 꺼짐, 주문 도중에 꺼짐, 켜도 긴급 정지가 남음, 체결 확인은 됨, 실계좌에서 켜기 거부, API의 인증과 오류. 외부 API는 부르지 않는다. (3) api, trading, risk 테스트 통과.
- 참고: S43, S44, S49, S51, R70(잠정 결정), EngineApi.md 2.6·2.7. 전체 projinit check는 돌리지 않아도 된다.
- 고칠 점: (1) `sync`가 `auto_off` 회차 때문에 다른 회차, 주문, 평가, 체결까지 막지 않게 한다. 표가 아직 `auto_off`를 받지 않으면 그 회차와 딸린 것만 미루고 경고하며, SQL을 실행한 뒤의 올리기에서 채운다. 다른 상태로 바꿔 올리지 않는다. 미룬 것은 지금의 `not migrated yet`처럼 매매 서비스가 고장으로 되풀이해 알리지 않게 한다. (2) 테스트: 가짜 PostgREST에 SQL의 상태 제약을 넣고, 꺼진 날과 주문 도중 꺼진 날 뒤의 올리기, SQL 실행 앞뒤를 본다. `RunStatus`의 값이 모두 SQL 파일들의 목록에 있는지도 본다. (3) 스위치 파일이 망가져 멈춘 회차의 메시지에 `problem`을 넣는다. (4) `trading_interrupted`의 글에, 옛 키가 만료되어 `adopt`를 못 하면 `python -m roboframework.secrets`로 키를 먼저 바꾸는 길을 적는다.

### M4-T6 → connectors
- 목표: 계좌 화면에서 자동 투자를 끄고 켠다.
- 범위: `M4-T4 → connectors`의 고칠 점을 보고한 뒤에 한다. Desktop.md를 먼저 고친다. (가) 계좌 화면의 안전 칸에 "자동 투자: 켜짐/꺼짐"과 바꾼 시각, 바꾼 곳, 까닭. (나) 끄기는 한 번 확인한다. 가진 주식은 그대로이고 새 주문만 쉰다고 알린다. 이미 낸 주문은 취소되지 않는다고도 적는다. (다) 켜기도 확인한다. 긴급 정지가 켜져 있으면 켜도 주문이 나가지 않는다고 알리고, 푸는 방법(텔레그램 `/resume`)과 풀어도 그날 주문은 다시 나가지 않는다는 것을 적는다. (라) 긴급 정지와 헷갈리지 않게 색과 자리를 나눈다. (마) 읽지 못했으면 켜짐이나 꺼짐으로 보이지 않고 "모름"이다. 바꾸는 요청의 답을 받지 못하면 다시 읽어 확인한다. (바) 예시 자료로도 보인다. 리드가 정한 계약(EngineApi.md 2.19에 engine이 그대로 적는다): `GET /v1/auto-trading` → 200 `{"enabled": true|false, "changed_at": "<ISO 시각>"|null, "changed_by": "app"|"telegram"|"command"|null, "reason": "<글>"|null, "problem": "<글>"|null}`. 파일이 없으면 `enabled: true`이고 나머지는 `null`이다. 파일이 망가졌으면 `enabled: false`와 `problem`이다. `PUT /v1/auto-trading` `{"enabled": bool, "reason": "<200자 이하>"|없음}` → 바뀐 상태를 같은 모양으로 준다. 이미 그 상태여도 200이고 `changed_at`은 그대로다. 오류: 400 `bad_request`, 401, 409 `live_account`(실계좌에서 켜기), 500 `auto_trading_unwritable`, 503 `not_configured`.
- 완료 조건: (1) Desktop.md가 먼저 맞다. (2) 테스트: 상태마다, 확인 뒤에만 바꿈, 요청 실패와 시간 초과, 긴급 정지와 함께 켜진 때, 실계좌에서 거부된 때. (3) npm test, typecheck, build 통과. (4) 화면 그림.
- 참고: S43, R70(잠정 결정), Desktop.md 5.1, `M4-T6 → engine`.
- 고칠 점: (1)~(4)는 받아들였다. (5) 자동 투자의 두 번째 읽기를 기다리는 동안 새 요청이 있었으면 늦은 답이 결과 글을 덮지 않게 한다. (6) 모델 화면의 목록과 자세히, 지금 쓰는 모델에 `early_data` 표시가 있으면 "상장폐지 종목이 빠진 옛 자료를 써 실제보다 좋게 보일 수 있다"를 보인다. 모양은 backtest가 고치는 `experiments/catalog.py`를 따른다. (7) `test:live`에 긴급 정지가 실제로 걸리는 길을 더한다. 이 일에 한해 EngineRisk.md 3.1과 `src/roboframework/risk/`를 읽어도 되며 고치지는 않는다. (8) 먼저 할 일: 새 SQL의 반복문을 없애고 이름이 `trading_runs_status_check`인 검사만 지운다(`drop constraint if exists`). 주석도 맞춘다. 스키마 시험에 status와 다른 열을 함께 보는 검사는 지워지지 않는 것을 더한다. (9) `trading_interrupted`의 글에, 옛 키가 만료되어 계좌를 다시 받아들이지 못하면 먼저 명령줄에서 `python -m roboframework.secrets set KIS_PAPER_APP_KEY`로 키를 바꾸는 길을 더한다(EngineApi.md 2.16).

### I74 → data
- 목표: 사용자가 사이트에서 내려받은 상장폐지 목록 파일을 손대지 않고 그대로 넣을 수 있게 한다.
- 범위: Data.md 16.5를 먼저 고친다. `python -m roboframework.collector.backfill import-delisted <받은 파일> --data-dir <폴더>`가 받은 파일을 읽어 `marketdata/delisted/KR/delisted.csv`를 만든다. (가) KRX 정보데이터시스템의 상장폐지현황 CSV(EUC-KR 또는 UTF-8)와 KIND의 엑셀 이름을 한 HTML 표(`.xls`)를 받는다. 열은 한글 이름의 뜻으로 찾고(종목코드·단축코드, 종목명·회사명, 폐지일·폐지일자, 시장구분, 폐지사유), 필요한 열을 못 찾으면 본 열 이름을 적고 멈춘다. 진짜 `.xlsx`면 CSV로 받으라고 알린다. 새 패키지는 더하지 않는다. (나) 종목코드의 앞자리 0이 엑셀에서 사라진 것을 되살리고, 날짜의 여러 모양을 읽는다. (다) KOSPI와 KOSDAQ의 보통주만 남긴다. 코넥스, 우선주, 스팩, 리츠·펀드류를 어떻게 다루는지는 지금 데이터의 종목 범위와 같게 한다. 시장을 옮겨 상장한 것(이전상장)은 폐지가 아니므로 뺀다. 같은 종목코드가 두 번 나오면 까닭과 함께 알린다. (라) 기간은 2016-01-01부터 받은 것을 모두 두고, 몇 줄을 읽어 몇 줄을 남겼는지, 뺀 까닭마다 몇 줄인지, 해마다 몇 종목인지를 낸다. 기존 목록이 있으면 `--replace`가 있을 때만 바꾸고 앞의 것을 남긴다. (마) `--dry-run`은 쓰지 않고 요약만 낸다. (바) 사용자가 따라 할 순서를 Data.md에 쉬운 글로 적는다: 사이트 주소, 메뉴, 고를 기간, 받을 버튼, 돌릴 명령. 사이트를 자동으로 긁지 않는다(약관). 메뉴 이름을 확인하지 못한 것은 확인하지 못했다고 적는다.
- 완료 조건: (1) Data.md가 먼저 맞다. (2) 테스트: 두 파일의 모양, 인코딩, 사라진 0, 날짜, 이전상장, 겹친 코드, 열 없음, `--replace`, `--dry-run`. (3) collector와 storage 테스트 통과. 전체 projinit check는 돌리지 않아도 된다.
- 참고: I65, S62, Data.md 16.4·16.5, reference/research/과거시세출처.md.
- 고칠 점: (1) 2016-01-01~2019-12-31을 다 덮지 못한 목록은 살아남은 종목만이라는 표시(`survivors_only`)를 지우지 못하게 한다. 2016~2019년 가운데 폐지가 한 건도 없는 해가 있거나, 남긴 시장이 KOSPI와 KOSDAQ 둘 다가 아니거나, 파일 하나가 정확히 3,000줄이면(KIND의 상한) 멈추고, `--partial`을 주면 넣되 표시를 남긴다. 목록과 상태에 덮은 기간(`first_delisted_on`, `last_delisted_on`)과 부분인지를 적는다. (2) 시장 열이 없는 파일은 `--no-market-column`을 줄 때만 받는다. 이때 코넥스를 가리지 못하므로 표시도 남긴다. (3) `csv.Error`를 잡아 까닭을 말하고 멈춘다. (4) 모르는 시장 이름은 요약의 `warnings`에도 낸다. 하나마다 테스트를 더한다.

### M4-T6 → infra
- 목표: 자동 투자를 끈 날, 매매 서비스가 승인을 묻지 않고 까닭을 바르게 알리게 한다. 텔레그램으로도 끄고 켤 수 있게 한다.
- 범위: `I75 → infra`를 보고한 뒤에 한다. Deploy.md를 먼저 고친다. (가) 시험 회차의 종료 코드 4(`AUTO_OFF`)를 보면 승인을 묻지 않고 그날을 "자동 투자가 꺼져 있어 주문하지 않았다"로 상태 파일에 남기고 한 번만 알린다. 승인 뒤 진짜 회차에서 4가 나와도 고장으로 알리지 않는다. 시험 회차가 4였던 날은 도중에 다시 켜도 승인 없이 진짜 회차를 부르지 않는다. (나) 목표 만들기는 꺼져 있어도 그대로 한다. 장 마감 뒤의 체결 확인과 올리기도 그대로다. (다) 텔레그램 명령 `/auto`(상태), `/auto off [까닭]`, `/auto on`을 더한다. `python -m roboframework.trading auto …`를 부르거나 `roboframework.trading.auto_switch`의 `set_auto_switch(…, by="telegram")`를 쓴다. 텔레그램 컨테이너는 계좌 폴더를 읽기 전용으로 붙이므로, 스위치 파일 하나만 쓰게 하는 가장 좁은 길을 찾는다. 원자적으로 바꿔 쓰려면 폴더에 써야 하니, 넓히지 않고는 안 되면 `/auto`는 상태만 보이게 하고 까닭을 보고한다. (라) `/help`와 문서에 긴급 정지와의 차이를 한 줄로 적는다. (마) 꺼진 채로 며칠이 지나면 날마다 알리지 않고, 끈 첫날과 그 뒤 주마다 한 번만 알린다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 시험 회차 4, 진짜 회차 4, 도중에 켬, 다시 켜짐, 알림 횟수, 텔레그램 명령, 허락하지 않은 대화의 명령은 듣지 않음. (3) services와 notify 테스트 통과.
- 참고: S43, S49, S51, R70, EngineTrading.md 6.3·9.4·9.5. 28일 배포에는 싣지 않는다.
- 고칠 점: I75의 다듬기를 함께 한다. (1) 휴장일 목록이 틀렸다는 꼴의 `stale_calendar`(휴장이라는 날에 종가가 있음)는 기다려도 낫지 않으니 곧바로 실패로 끝낸다. (2) 아침의 다시 하기는 목표에 필요한 원주가나 지수 종가가 빠졌을 때만 앞당기고, CD 금리나 수정주가만 실패한 것은 앞당기지 않는다.

### I74 → models
- 목표: 2016~2019년의 상장폐지 종목을 학습과 시험에 넣기 전에, 폐지될 때의 손실을 어떻게 셈할지 고를 수 있게 조사하고 추천한다(I32의 준비).
- 범위: (가) Models.md 16.8의 한 줄을 바로잡는다. 0.05%, 0.28%, 1.28%는 RMSE가 아니라 오차 제곱(MSE)이 늘 0%보다 큰 정도다(R²의 음수). RMSE는 1일 1.182%와 1.181%, 5일 2.498%와 2.495%, 20일 4.551%와 4.523%다. (나) 한국의 정리매매(기간, 가격제한폭 없음, 개별경쟁 방식), 거래정지 뒤 폐지, 합병·자진 상장폐지(공개매수가), 이전상장의 차례와 실제 수익률을 공식 자료와 논문에서 조사한다. 미국 자료의 관행(CRSP의 폐지 수익률, Shumway의 −30%와 −55%)과 견준다. (다) 우리 자료로 할 수 있는 규칙을 둘에서 넷 견준다: 정리매매의 마지막 종가로 팔림, 정지 앞의 종가에 정한 손실을 매김, 모두 잃음, 까닭마다 다르게. 하나마다 필요한 자료, 치우치는 쪽, 미래를 보는 위험(폐지될 줄 미리 아는 것)을 적는다. (라) 예측 대상(20거래일 수익률)과 매매 양쪽에서 어떻게 넣을지 적는다. 코드는 고치지 않는다. 백테스트의 지금 동작은 Backtest.md에서 읽어도 된다.
- 완료 조건: (1) `reference/`에 조사 결과를 두고 Reference.md에 올렸다(출처와 날짜). (2) Models.md에 추천과 까닭을 한 절로 적었다. 확정은 리드가 사용자에게 묻거나 잠정으로 정한다. (3) 확인하지 못한 것은 그렇다고 적었다. (4) check_docs 통과.
- 참고: I32, I74, S60, S62, S63, Data.md 16.5. 폐지 목록의 까닭 칸은 KRX·KIND 파일의 "폐지사유"다.
- 고칠 점: 앞서 낸 지수 예측 결과의 고칠 점이며 조사보다 먼저 한다. (1) 16.7의 보정 수를 25로 고친다: Kronos 두 방식 6, Chronos-2와 추가학습 6, Chronos-3-base 3, Chronos-2의 앞 측정 3, `history_mean_shrunk` 3, 가짜 봉의 Kronos(E1078) 3으로 이미 24이고 다음 시도가 1이다. E1078도 결과를 보았으므로 넣는다. 도구는 한 번의 재기 안에서만 보정하므로, 다음 시도의 p값을 앞의 p값들과 합쳐 보정하는 방법도 적는다. (2) 16.6에 Chronos-3-base와 Chronos-2의 앞 측정을 더하고 출처(`reference/research/지수예측모델검토.md` 7절)를 적는다. (3) `index_baseline`은 `--cutoff`가 홀드아웃에 닿거나 재는 첫날보다 늦으면 종료 코드 2로 거부하고, `--end` 뒤의 종가를 `choose_shrink`에 넘기지 않는다. `--start`를 주지 않으면 기본을 `--cutoff`로 한다. 테스트를 더한다. (4) "3.6% 나았고"를 "제곱 오차가 3.6%(RMSE로는 1.8%) 작았고"로 고치고, 같은 구간에서 지수가 오른 비율(1·5·20일 49.9%, 52.7%, 47.7%)과 늘 0%도 최근 5일 평균을 크게 이긴다는 것을 표 곁에 적는다. (5) 표의 p가 두 검정 가운데 큰 값임을 적는다. (6) Kronos의 학습 뒤 215일에도 졌다는 E1173의 값을 적는다. (7) "16.3의 판정은 그래서 `hold`"를 "이겨도 `hold`"로 고친다. (8) 다음 시도의 명령(구간, 입력의 첫날, 씨앗, 후보)을 결과를 보기 전에 고정한다고 적는다.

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
