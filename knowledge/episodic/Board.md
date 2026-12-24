# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T5 → infra
- 목표: 저녁 수집 단계를 수집 서비스에 붙이고, 매일 모의 매매와 텔레그램 봇을 컨테이너 서비스로 돌린다(S48, S49, S50).
- 범위: infra의 쓰는 곳 안에서 `Deploy.md`를 먼저 고치고 `src/roboframework/services/`, `deploy/`, 테스트를 고친다. trading·experiments·notify·collector는 부르기만 한다.
- 완료 조건: (1) 수집 서비스: 새 단계 `daily_raw_kis`(`DailyBarCollector.collect_provisional_raw()`, 하루 한 번 20:30 뒤)와 그 뒤 수정주가 단계를 돌려 다음 날 아침 목표 만들기가 `MissingMarketDataError` 없이 돈다(평가자 지적). `ROBOFRAMEWORK_COLLECT` 기본값과 문서. (2) 매매 서비스(새 역할 또는 새 compose): 거래일마다 07:30 `python -m roboframework.experiments targets --date <오늘>`(실패하면 그날 멈추고 알림), 08:00 텔레그램 확인 요청(주문 목록은 `trading run --dry-run`의 판정으로, 처음 3거래일만, 만료 09:00), 09:01 `trading run --targets <파일>`(승인이 필요한 날은 승인됐을 때만). 휴장일(주말, 연말 휴장 등)에는 돌지 않는다. 결과(`last_result.json`)를 텔레그램으로 알린다(체결·거부·멈춤·오류). 승인이 필요한 거래일 수는 설정값(기본 3)이고 지난 승인 기록으로 센다. (3) 텔레그램 봇: 한 프로세스만 `poll`하고(같은 토큰 둘이면 409), `/status`는 `trading status`와 위험 관리 상태를, `/halt`·`/resume`은 위험 관리 긴급 정지 명령을 부른다. 봇은 한도를 바꾸거나 실전을 켤 수 없다. 등록된 대화만. 승인 버튼 응답을 매매 서비스에 넘기는 방법(파일 등)을 정한다. (4) 계좌 폴더(`ROBOFRAMEWORK_TRADING_DIR`), 위험 관리 설정(읽기 전용), 열쇠·저장소 파일을 컨테이너에 연결한다(수집 overlay와 같은 방식). 실전 주문 경로는 없다(S43). (5) 시각은 모두 한국 시각, 가짜 시계로 테스트, 외부 API 없음. (6) `projinit check`(v0.12.0) 통과. 실제로 띄우는 것과 첫 시험 회차는 리드가 한다.
- 참고: S43, S44, S46, S48, S49, S50, E858, E869, E872, E883, EngineTrading.md 9절, Connectors.md 8절, Data.md 9.6.
- 고칠 점: (E894, R61) (1) 휴장일 파일 형식에 늦게 여는 날을 더한다(예: `{"2027": {"holidays": [...], "late_open": {"2027-01-04": "10:00"}}}`). 그날은 승인 만료를 개장 시각, 주문을 개장 1분 뒤로 옮기고, 09:30 건너뛰기 기준도 개장 시각 + 30분으로 옮긴다. (2) 저장소에 잠정 파일(예: `deploy/market-days-kr.json`)을 둔다: 2026년 남은 휴장일 12-25, 12-31과 2027년 휴장일 01-01, 02-08, 02-09, 03-01, 05-03, 05-05, 05-13, 07-19, 08-16, 09-14, 09-15, 09-16, 10-04, 10-11, 12-27, 12-31, 늦은 개장 2027-01-04 10:00. 파일 안이나 Deploy.md에 '공식 발표 전 잠정, 확실하지 않은 날은 쉬는 쪽'과 출처(https://astro.kasi.re.kr/kor/life/post/calendarData?year=2027, https://biz.sbs.co.kr/amp/article/20000353397)를 적는다. 수능일 늦은 개장은 발표되면 더한다. (3) 위험 관리 설정 연결(`ROBOFRAMEWORK_RISK_DIR`+`ROBOFRAMEWORK_RISK_SETTINGS_NAME`, 긴급 정지 파일은 그 폴더 안)은 EngineTrading.md 7절의 계약과 맞는지 리드가 볼 것이다. 그대로 둔다.
- 고칠 점: (반려 E902, 결정 충돌, 사용자 결정 E901) (1) 07:30 목표 만들기(`experiments targets`)를 위험 관리 폴더와 키 저장소를 붙이지 않은 별도 컨테이너에서 돌린다(예: 매매 서비스가 부르는 한 번 도는 `targets` 컨테이너, 또는 따로 도는 서비스). 그 컨테이너는 시세·연구 설정·실험 폴더를 읽고 `/targets`에만 쓴다. trading 컨테이너에는 주문에 필요한 것(계좌 폴더, 위험 관리 설정 읽기 전용, 목표 폴더 읽기, 모의 키)만 남긴다. 매매 서비스가 다른 컨테이너를 부르려면 Docker 소켓을 붙여야 한다면 그것이 더 큰 권한이므로 피하고, 목표 서비스가 07:30에 스스로 돌아 파일을 쓰고 매매 서비스가 그 파일을 기다리는 모양을 우선 검토한다. (2) 키 저장소를 컨테이너마다 나눈다: 수집은 `KIS_APP_KEY`·`KIS_APP_SECRET`·`DATA_GO_KR_API_KEY`, trading은 `KIS_PAPER_*`, telegram은 `TELEGRAM_BOT_TOKEN`만 든 저장소. `ROBOFRAMEWORK_SECRETS_FILE`(필요하면 열쇠 파일도)로 경로를 고르고, 기존 저장소에서 나눈 저장소를 만드는 명령(리드가 돌림, 값을 화면에 내지 않음)을 Deploy.md에 적고 overlay에 반영한다. (3) 텔레그램 컨테이너가 위험 관리 폴더에 긴급 정지 파일만 쓰는 예외를 Deploy.md에 적는다(EngineTrading.md 7절은 리드가 고친다). (4) 남은 디스크(데이터 폴더가 있는 곳)가 30GB 아래로 떨어지면 하루 한 번 텔레그램으로 알린다(E898). 수집 서비스에서 재고 텔레그램 폴더 `outbox/`로 보내면 된다.
- 고칠 점: (반려 E907, 완료 조건 미달) (1) 이미 `secrets.json` 덧붙임으로 돌던 수집 서비스를 다시 띄우는 차례를 Deploy.md 4.1.1이나 4.1.2에 적는다: 다시 띄우기 전에 `split-secrets`로 `secrets-collection.json`을 만든다 → 출력에서 `copied` 이름들을 확인한다 → `compose up` → 실패하면 `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`로 옛 `secrets.json`을 가리켜 되돌린다. 수집용 이름에 `DART_API_KEY`도 넣는다(공시 수집을 M3에서 시작하기로 함, 저장소에 없으면 not stored로 넘어가면 된다). (2) `setup.sh`가 `secrets.json`은 있는데 `secrets-collection.json`이 없으면 이 차례를 알린다. (3) trading이 targets 결과 기록의 `file` 값을 경로 구분자나 `..` 없는 파일 이름만 받게 검사하고 테스트를 더한다. (4) `split-secrets`가 원본에 없는(not stored) 이름이 대상 파일에 남아 있으면 지워 옛 값이 남지 않게 한다.

### M3-T11 → connectors
- 목표: DART 오픈API(금융감독원 전자공시)에서 공시 목록을 받는 연결을 `marketdata/`에 만든다. 종목 분석 모델(M10)에 쓸 글 자료를 지금부터 공개 시각과 함께 쌓기 위한 첫 단계다(사용자 결정 E910, 자료는 미리 쌓는다 E862).
- 범위: 공시검색 API(`list.json`)로 날짜 구간과 시장(유가·코스닥)별 공시 목록을 페이지를 넘기며 받는 클라이언트. 필드는 회사 고유번호, 종목코드, 회사명, 보고서명, 접수번호, 제출인, 접수일자, 비고(유·코·정 등)를 담는 불변 값 타입으로. 회사 고유번호 목록(`corpCode.xml`, zip) 받기와 종목코드 대응. 원문 본문(`document.xml`)은 이번 범위가 아니다. 다만 나중에 붙일 수 있게 접수번호를 꼭 보존한다. 키는 `get_secret("DART_API_KEY")`로만 읽는다. 값을 로그·예외 메시지·repr에 내지 않는다(요청 URL에 키가 들어가므로 URL을 로그에 남기지 않는다). 호출 한도: DART 공식 한도(하루 20,000회로 알려짐, 확인해서 적는다)와 오류 코드(예: 020 한도 초과, 013 자료 없음)를 다룬다. 013은 빈 결과로, 한도 초과와 키 오류는 멈춤으로. 공개 시각: 목록에는 접수일자만 있고 시각이 없다. 이것을 어떻게 다룰지(예: 접수일 장 마감 뒤 공개로 보수적으로 본다) 설계 문서에 적고 보고에 올릴 결정으로 남긴다.
- 완료 조건: 1. Connectors.md에 DART 연결 절이 있고 타입·메서드·오류·한도·공개 시각 처리가 적혀 있다. 2. 단위 테스트는 외부 API를 부르지 않는다(가짜 응답). 페이지 넘김, 013 빈 결과, 한도 초과, 키 오류, 키가 로그에 나오지 않음을 시험한다. 3. `uv run pytest -q tests/unit/roboframework/marketdata` 통과, `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.12.0 projinit check` 통과. 4. 리드 허락 범위 안에서 실제 키로 최근 하루의 공시 목록 한 번과 고유번호 목록 한 번을 받아, 건수와 필드 모양만 보고한다(값 일부도 키는 내지 않는다). 5. 보고에 DART API 명세 요약(엔드포인트, 요청 필드, 응답 필드, 오류 코드, 한도, 출처 URL)을 따로 적는다. 리드가 `reference/api/dart/`에 넣는다.
- 참고: S43(주문·계좌 API 금지와 무관, DART는 공시 조회만), Connectors.md의 기존 시세 연결(data-go-kr, KIS) 모양, `reference/research/Winnow12B검토.md` 4절.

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
