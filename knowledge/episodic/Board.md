# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I74 → backtest
- 목표: 강화학습 운용 정책을 학습 구간의 앞(2020년)과 뒤(잠근 최근 구간) 두 곳에서 시험할 수 있게 한다.
- 범위: `I65 → backtest`를 마친 뒤에 한다. Backtest.md와 Experiments.md를 먼저 고친다. (가) 앞 시험 구간은 2020-01-02~2020-12-30이고, 학습은 그 뒤에 간격(예측 기간과 보상 기간을 합친 것 이상)을 두고 시작해 2024-07-08까지다. 정책의 학습, 검증, 고르기는 2020년의 계좌 결과를 보지 않는다. (나) 2020년의 예측은 2019년까지의 자료로만 배운 예측 모델로 낸다. 뒤의 자료로 배운 모델을 쓰면 멈춘다. 2016~2019년 종목 자료가 없으면 앞 시험을 하지 않고 까닭을 적는다. (다) 뒤 시험은 지금의 잠금(홀드아웃, 분기 3번)을 그대로 쓴다. (라) 두 구간의 성적을 합치지 않고 따로 낸다. 견줄 것은 KOSPI200, 현금, 똑같이 나누기이고, 가장 큰 하락과 평온한 때·거친 때를 나눈 성적을 함께 낸다. (마) 알파와 예측 모델은 2020년을 포함한 구간에서 골랐으므로 앞 시험은 손대지 않은 시험이 아니다. 결과에 그렇게 적고, 2020년을 본 횟수를 센다. (바) 체결은 삼각 분포(씨앗 여럿), 시작 금액은 1,000만 원과 1억 원으로 낸다. (사) 운용할 정책을 만드는 명령을 따로 둔다. 두 시험을 통과한 설정(구조, 보상, 기준값, 바퀴 수, 씨앗의 수)을 하나도 바꾸지 않고 2020년부터 가장 최근까지의 모든 구간으로 다시 배운다. 검증 구간이 없으므로 바퀴 수는 방법을 검증할 때 고른 값으로 고정한다. 학습에 넣는 예측은 모든 구간이라도 날마다 그날 앞의 자료로만 배운 것(워크포워드)이어야 한다. 이 정책의 지난 구간 성적은 이미 본 문제의 점수이므로 성능으로 적지 않고, 기록에 어느 검증을 근거로 하는지 남긴다. 씨앗을 달리해 여럿을 배워 결정이 크게 갈리는지 본다.
- 완료 조건: (1) 설계 문서에 구간, 간격, 규칙이 있다. (2) 테스트: 학습이 2020년과 간격 안의 날을 보지 않음, 2020년 뒤로 배운 예측은 거부, 앞쪽 자료가 없을 때의 까닭, 본 횟수, 구간마다 따로 나온 성적, 통과한 설정과 다르면 운용할 정책을 만들지 않음, 모든 구간의 학습에서도 예측이 그날 앞의 자료로만 나옴. (3) backtest와 experiments 테스트, projinit check 통과.
- 참고: I74, I65, S42, S62, S63, E796, E809, Data.md 16절.
- 고칠 점: I65에서 넘어온 다듬기를 함께 한다. (1) `catalog`의 `multiple_testing`에서 `early_data`가 있는 시도의 성적을 빼고(시도 횟수에는 둠) 순위의 기준과 같은지 시험한다. (2) 앞쪽 날을 쓴다는 표시를 시도를 시작할 때도 적어, 실패하거나 끊긴 시도에도 남게 하고 숙제에서 뺀다.

### M4-T6 → connectors
- 목표: 계좌 화면에서 자동 투자를 끄고 켠다.
- 범위: `M4-T4 → connectors`의 고칠 점을 보고한 뒤에 한다. Desktop.md를 먼저 고친다. (가) 계좌 화면의 안전 칸에 "자동 투자: 켜짐/꺼짐"과 바꾼 시각, 바꾼 곳, 까닭. (나) 끄기는 한 번 확인한다. 가진 주식은 그대로이고 새 주문만 쉰다고 알린다. 이미 낸 주문은 취소되지 않는다고도 적는다. (다) 켜기도 확인한다. 긴급 정지가 켜져 있으면 켜도 주문이 나가지 않는다고 알리고, 푸는 방법(텔레그램 `/resume`)과 풀어도 그날 주문은 다시 나가지 않는다는 것을 적는다. (라) 긴급 정지와 헷갈리지 않게 색과 자리를 나눈다. (마) 읽지 못했으면 켜짐이나 꺼짐으로 보이지 않고 "모름"이다. 바꾸는 요청의 답을 받지 못하면 다시 읽어 확인한다. (바) 예시 자료로도 보인다. 리드가 정한 계약(EngineApi.md 2.19에 engine이 그대로 적는다): `GET /v1/auto-trading` → 200 `{"enabled": true|false, "changed_at": "<ISO 시각>"|null, "changed_by": "app"|"telegram"|"command"|null, "reason": "<글>"|null, "problem": "<글>"|null}`. 파일이 없으면 `enabled: true`이고 나머지는 `null`이다. 파일이 망가졌으면 `enabled: false`와 `problem`이다. `PUT /v1/auto-trading` `{"enabled": bool, "reason": "<200자 이하>"|없음}` → 바뀐 상태를 같은 모양으로 준다. 이미 그 상태여도 200이고 `changed_at`은 그대로다. 오류: 400 `bad_request`, 401, 409 `live_account`(실계좌에서 켜기), 500 `auto_trading_unwritable`, 503 `not_configured`.
- 완료 조건: (1) Desktop.md가 먼저 맞다. (2) 테스트: 상태마다, 확인 뒤에만 바꿈, 요청 실패와 시간 초과, 긴급 정지와 함께 켜진 때, 실계좌에서 거부된 때. (3) npm test, typecheck, build 통과. (4) 화면 그림.
- 참고: S43, R70(잠정 결정), Desktop.md 5.1, `M4-T6 → engine`.
- 고칠 점: (6) `early_data` 경고는 평가 중이다. (10) `src/roboframework/notify/telegram.py`의 `CommandName`에 `AUTO = "auto"`를, `_COMMANDS`에 `"auto"`를 더해 `/auto`, `/auto off [까닭]`, `/auto on`이 뒤의 글까지 그대로 서비스에 닿게 한다. 봇의 명령 목록을 텔레그램에 올리는 곳이 있으면 거기에도 더한다. Connectors.md 8을 먼저 고친다. 동작의 뜻은 Deploy.md 14.4에 있고 그 절만 읽어도 된다. 허락하지 않은 대화의 `/auto`를 듣지 않는 테스트를 더한다.

### I74 → data
- 목표: 상장폐지 목록과 채운 자료를 진짜 데이터 폴더에 합치기 전의 다듬기와 점검 도구를 마친다.
- 범위: Data.md를 먼저 고친다. (1) 새 키(`delisted_partial` 등)가 없는 옛 `status.json`에서 `survivors_only`가 거짓이면 참으로 읽는다. (2) 채우기가 끝난 폴더를 점검하는 읽기 전용 명령 `backfill check --source-dir <채운 폴더> --data-dir <진짜 폴더>`를 만든다. 볼 것: 해마다 종목 수와 거래일 수(휴장일과 견줌), 봉이 빈 날이 많은 종목, 원주가와 수정주가의 날이 다른 종목, 하루 변화가 ±30%를 넘는 원주가 봉(액면분할이나 정리매매로 설명되는지 수정주가와 견줌), 2020-01-02를 잇는 곳의 수정주가 비율, 확인하지 못한(unchecked) 종목, 2020년 뒤 파일이 진짜 폴더와 같은지. 한 줄 JSON 요약과 문제 종목 목록(각각 최대 50개)을 내고, 합쳐서는 안 될 문제가 있으면 종료 코드 1이다. 어떤 문제가 합치기를 막는지는 문서에 정한다. 바깥 API를 부르지 않는다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 만든 자료로 문제마다 하나씩 테스트. (3) 종목 2,800개, 1,000거래일에서 몇 분 안에 끝난다. (4) collector와 storage 테스트 통과.
- 참고: S62, S63, E1226, Data.md 16. 채우기는 2,800개 가운데 2,200개쯤 받았고 곧 끝난다. 리드가 이 명령으로 진짜 폴더를 본다.

### M4-T6 → infra
- 목표: 자동 투자를 끈 날, 매매 서비스가 승인을 묻지 않고 까닭을 바르게 알리게 한다. 텔레그램으로도 끄고 켤 수 있게 한다.
- 범위: `I75 → infra`를 보고한 뒤에 한다. Deploy.md를 먼저 고친다. (가) 시험 회차의 종료 코드 4(`AUTO_OFF`)를 보면 승인을 묻지 않고 그날을 "자동 투자가 꺼져 있어 주문하지 않았다"로 상태 파일에 남기고 한 번만 알린다. 승인 뒤 진짜 회차에서 4가 나와도 고장으로 알리지 않는다. 시험 회차가 4였던 날은 도중에 다시 켜도 승인 없이 진짜 회차를 부르지 않는다. (나) 목표 만들기는 꺼져 있어도 그대로 한다. 장 마감 뒤의 체결 확인과 올리기도 그대로다. (다) 텔레그램 명령 `/auto`(상태), `/auto off [까닭]`, `/auto on`을 더한다. `python -m roboframework.trading auto …`를 부르거나 `roboframework.trading.auto_switch`의 `set_auto_switch(…, by="telegram")`를 쓴다. 텔레그램 컨테이너는 계좌 폴더를 읽기 전용으로 붙이므로, 스위치 파일 하나만 쓰게 하는 가장 좁은 길을 찾는다. 원자적으로 바꿔 쓰려면 폴더에 써야 하니, 넓히지 않고는 안 되면 `/auto`는 상태만 보이게 하고 까닭을 보고한다. (라) `/help`와 문서에 긴급 정지와의 차이를 한 줄로 적는다. (마) 꺼진 채로 며칠이 지나면 날마다 알리지 않고, 끈 첫날과 그 뒤 주마다 한 번만 알린다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 시험 회차 4, 진짜 회차 4, 도중에 켬, 다시 켜짐, 알림 횟수, 텔레그램 명령, 허락하지 않은 대화의 명령은 듣지 않음. (3) services와 notify 테스트 통과.
- 참고: S43, S49, S51, R70, EngineTrading.md 6.3·9.4·9.5. 28일 배포에는 싣지 않는다.
- 고칠 점: I75의 다듬기를 함께 한다. (1) 휴장일 목록이 틀렸다는 꼴의 `stale_calendar`(휴장이라는 날에 종가가 있음)는 기다려도 낫지 않으니 곧바로 실패로 끝낸다. (2) 아침의 다시 하기는 목표에 필요한 원주가나 지수 종가가 빠졌을 때만 앞당기고, CD 금리나 수정주가만 실패한 것은 앞당기지 않는다.

### I74 → models
- 목표: 다음 시도의 고정한 명령을 그대로 돌릴 수 있게 하고 바꿀 여지를 없앤다.
- 범위: Models.md 16.7만 고친다. (1) 빠진 필수 인자 `--models-dir`과 `--work-dir`을 더한다. (2) `--start 2021-01-08 --skip 252 --every 1`을 그대로 적는다. (3) 종목 파일을 고정한다: KOSPI와 KOSDAQ의 수정주가, 2016-01-04부터 각 구간의 학습 끝까지(2020년 뒤도 넣되 도구가 그 구간의 학습 끝에서 자른다. 정말 그렇게 자르는지 코드로 확인한다), 종목의 범위는 지금 원주가 자료와 같게, 폐지 종목은 마지막 봉까지 넣고 손실은 16.9의 규칙이 정해진 대로 한 번 더한다. 파일의 SHA-256을 돌리기 전에 적는다고 쓴다. (4) 통과한 뒤 새 날의 확인은 지금 도구가 거부하므로 그때 따로 정한다고 쓴다. (5) 넘어야 할 선을 적는다: 앞의 p값을 넣으면 다음 시도의 p가 0.002보다 작아야 한다.
- 완료 조건: (1) 명령을 가짜 자료로 `--help`나 짧은 길로 돌려 인자가 모두 맞음을 보았다. (2) check_docs 통과.
- 참고: I32, I74, S60, E1191, E1261.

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
