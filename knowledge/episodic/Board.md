# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → backtest
- 목표: models가 만든 포트폴리오 전략(`roboframework.models`의 `PortfolioStrategy`와 전략 넷, 공개 인터페이스는 사용자가 확정함 E544)을 자금 배분과 백테스트에 이어, 같은 예측으로 지금 정책과 새 전략을 나란히 돌려 견줄 수 있게 한다. `Portfolio.md` 8절의 3, 4, 7이다.
- 범위: backtest의 쓰는 곳 안에서 `Allocation.md`, `Backtest.md`, `Experiments.md`를 먼저 고치고 `allocation/`, `backtest/`, `experiments/`와 그 테스트를 고친다. 고칠 파일 예: `src/roboframework/allocation/`, `src/roboframework/backtest/`, `knowledge/semantic/design/Backtest.md`. models의 파일은 고치지 않는다. 3층(강화학습)은 하지 않는다.
- 완료 조건: (1) 8절 3: 자금 배분이 결정의 `kept` 종목의 주식 수를 그대로 둔다. (2) 8절 4: 몫마다 지금 비중, 비용(`TradeCosts`), 가장 작은 걸음, 옮기는 중인 종목을 `PortfolioInputs`로 전략에 넘기고, 낸 `moving`을 다음 결정까지 보관한다. 실험 파일에서 전략과 하이퍼파라미터 값(`with_settings`)을 고를 수 있다. 같은 예측으로 지금 정책과 새 전략을 나란히 돌려 비용을 뺀 수익과 한 해 비용으로 견주는 방법(명령이나 함수)이 있다. (3) 8절 7: 포트폴리오의 명세와 날마다의 줄(`Portfolio.md` 6절)을 남기고, 날마다의 하이퍼파라미터 값(`settings`)을 함께 적는다. (4) 지금 정책으로 돌린 옛 실험의 결과가 바뀌지 않는다(옛 실험 파일의 값이 같음을 테스트로). (5) `uv run pytest tests/unit/roboframework/backtest tests/unit/roboframework/experiments tests/unit/roboframework/allocation` 통과. 진짜 `private/`의 시도 기록에 시도를 더하지 않는다.
- 참고: `Portfolio.md` 2, 3, 6, 8절(특히 8절 표와 그 아래 "3과 4가 끝나야 첫 결과를 본다"), E544, E538, S34, S35, E509, E440. 이 칸은 `Portfolio*.md`를 읽을 수 있다.

### M2-T10 → models
- 목표: 알파 검사를 실험 틀에 넣기 위한 models 몫을 만든다. `Models.md` 13.7절의 순서 3과 4다(E400).
- 범위: models의 쓰는 곳 안에서 설계(`Models.md` 13절, `Features.md`)를 먼저 맞추고 `models/`, `features/`와 그 테스트를 고친다. 고칠 파일 예: `src/roboframework/models/screening.py`, `src/roboframework/features/`. backtest의 파일(13.7의 5, 6)은 하지 않는다.
- 완료 조건: (1) 13.7 순서 3: `FittedFeature`와 `pair_deviation`, `fitted_features.json`. (2) 13.7 순서 4: `roboframework.models.screening`에 쌍 만들기와 다섯 검사. 날마다의 통계량과 앞으로의 수익률을 받아 결과 값만 낸다. 기준값은 13절과 E400(겹치는 날을 모두 쓰고 자기상관만큼 깎은 t값, 가짜 알파로 구한 기준)을 따른다. (3) 210거래일 간격의 남은 설명을 고친다(`Models.md` 11절, 13.1절, 14.2절). (4) 공개 인터페이스의 모양은 보고 본문에 따로 적는다. (5) `uv run pytest tests/unit/roboframework/models tests/unit/roboframework/features` 통과.
- 참고: `Models.md` 11, 13, 14.2절, `Features.md` 9절, E400, E308(통계량 창과 예측 기간을 더한 상한 210거래일).

## 공유 요약

### 테마·업종 원본의 약속
- 근거: 사건 E436, E437(사용자 결정).
- connectors가 만들고 data가 쓴다. `roboframework.marketdata.kis`의 열거형 `KisMasterFile`: `THEME`(`theme_code.mst`), `SECTOR`(`idxcode.mst`), `KOSPI`(`kospi_code.mst`), `KOSDAQ`(`kosdaq_code.mst`). 값은 파일 이름이다.
- `KisMarketDataSource.download_master(file: KisMasterFile) -> bytes`: 서버가 준 압축 파일(`<값>.zip`)의 바이트 그대로다. 키와 토큰이 필요 없고, 실패는 `MarketDataError`다.

### ETF 구성의 약속
- 근거: 사건 E469(사용자 결정). connectors가 만들고 data가 쓴다.
- `KisMarketDataSource.get_etf_components(instrument: Instrument) -> EtfComponents`. `EtfComponents`는 `component_count: int`(공급원이 말한 구성 종목 수)와 `components: tuple[EtfComponent, ...]`(비중이 큰 순서, 많아야 30개)이고, `EtfComponent`는 `symbol: str`, `name: str`, `weight: Decimal`(0~1)이다. 지금 값만 주고 날짜를 고를 수 없다. 해외 주식 ETF는 `components`가 비고 `component_count`만 있다.

### 짧은 예측 기간의 약속
- 근거: 사건 E439(사용자 결정). models가 만들고 backtest가 쓴다.
- `Experiment.horizon_days`: 들고 있는 거래일 수 H(지금과 같은 이름과 뜻). 매매 주기와 무위험 수익률에 쓴다.
- `Experiment.answer_days`: 정답을 알기까지 t일 뒤로 필요한 거래일 수. 지금 있는 예측 대상은 H, 다음 날 시가에서 재는 것은 H+1이다. 학습과 검증의 간격, 정답이 있는 마지막 날에 쓴다.
- 새 예측 대상의 이름은 `forward_open_return`, 매개변수는 `horizon_days`다.

### 무위험 수익률의 약속
- 근거: 사건 E261, E267(사용자 결정), 검토 대기 목록 R17(잠정 결정).
- 값은 CD 91일 금리의 연이율(%)이고 `Decimal`이다. 예: 3.42.
- connectors가 만들고 data가 쓴다: `KisMarketDataSource.get_cd91_rates(start: date, end: date) -> dict[date, Decimal]`. 양 끝을 포함하고 날짜 순서이며, 값이 있는 날만 있다.
- data가 만들고 backtest가 쓴다: `IndexCloseStore.read(market, "CD91", start, end)`.
- backtest가 만들고 전략과 학습이 쓴다: `DailyMarketData.risk_free_rate(day: date) -> Decimal`. 그날까지 나온 가장 최근 값이다.
- models의 함수는 금리를 거래일별 매핑 `rates: Mapping[date, Decimal]`(모든 거래일에 값이 있음)로 받는다.
- 예측 기간의 무위험 수익률은 연이율 ÷ 100 × 28 ÷ 365다.

### 실패 처리 결정
- 근거: 사건 E190(사용자 결정). 같은 이유로 연속 3번 실패하면 멈추고, 성공하면 횟수를 0으로 되돌린다.

| 경우 | 종류 | 처리 |
| --- | --- | --- |
| 인증키가 틀림, 만료, 이용 신청 안 됨, IP 차단 | `AUTH` | 3번을 채우지 않고 바로 멈추고 알림 |
| 초당 호출 한도 초과 | `RATE_LIMIT` | 잠시 기다렸다 다시 시도. 연속 3번이면 멈추고 알림 |
| 하루 호출 한도 초과 | `DAILY_LIMIT` | 그날은 멈추고, 한도가 초기화된 뒤 멈춘 곳부터 이어서 함. 알림은 한 번 |
| 연결 끊김, 시간 초과, 서버 오류 | `TRANSIENT` | 간격을 늘려 가며 다시 시도. 연속 3번이면 멈추고 알림, 다음 예정 시각에 이어서 함 |
| 자료가 아직 안 올라옴 | 빈 결과, 또는 `NOT_READY`(일부만 올라옴) | 실패로 세지 않고 다음 예정 시각에 다시 받음 |
| 특정 종목만 실패 | `INSTRUMENT` | 실패로 적고 다음 종목으로 감. 나중에 그 종목만 다시 받음. 여러 종목이 같은 이유로 연속 3번이면 전체 문제로 보고 멈춤 |
| 응답 형식이 예상과 다름 | `MALFORMED` | 저장하지 않고 바로 멈추고 알림 |
| 디스크에 저장 실패 | `STORAGE`, 저장소의 `StorageError`와 `OSError` | 바로 멈추고 알림 |
| 표에 없는 에러 | `UNKNOWN` | 연속 3번이면 멈추고 알림 |

- 알림은 M3-T8에서 텔레그램으로 만든다. 지금은 알릴 내용(에러 종류, 멈춘 곳, 사용자가 할 일)을 로그와 상태 기록에 남긴다.

### 에러 종류의 약속
- connectors가 만들고 data가 쓴다. `roboframework.marketdata`의 열거형 `FailureKind`: `AUTH`, `RATE_LIMIT`, `DAILY_LIMIT`, `TRANSIENT`, `INSTRUMENT`, `MALFORMED`, `STORAGE`, `NOT_READY`, `UNKNOWN`.
- `MarketDataError`에 읽기 속성 `kind: FailureKind`(주지 않으면 `UNKNOWN`)와 `code: str | None`(공급원의 응답 코드, 없으면 `None`)이 있다. 지금 있는 하위 예외와 그 속성은 그대로 두고, `InstrumentNotFoundError`는 `INSTRUMENT`다.

### connectors가 data에 알리는 것
- 근거: 사건 E204, E205. 설계는 외부 연결 설계 6.3절(코드표).
- `EGW00133`(접근 토큰 발급 횟수)은 `RATE_LIMIT`이지만 1분이 지나야 풀린다. `code`가 이것이면 60초 넘게 기다린다. 몇 초 간격으로 세 번 부르면 그대로 멈춘다.
- `get_kospi_closes`는 장이 끝난 날까지만 부른다. 장이 열려 있는 날을 넣으면 그때의 지수가 종가로 올 수 있다.
- 공공데이터포털에서 주식과 ETF 가운데 하나만 0건이면 아직 덜 올라온 날로 보고 `NOT_READY`가 온다(connectors가 `TRANSIENT`에서 바꾸는 중). 저장하지 않고, 실패로 세지 않고, 멈추지 않으며, 다음 예정 시각에 다시 받는다.

### 새 시세 조회의 약속
- connectors가 만들고 data가 쓴다. 둘 다 `KisMarketDataSource`의 메서드이고 실전 환경만 된다.
- `get_security_group(instrument: Instrument) -> str`: 증권그룹 두 글자 코드(`ST` 주권, `RT` 리츠, `IF` 인프라펀드, `MF` 투자회사 등). 상장폐지된 종목도 된다.
- `get_kospi_closes(start: date, end: date) -> dict[date, Decimal]`: 양 끝을 포함한 기간의 KOSPI 일별 종가. 거래일만 있고 날짜 순서다.

### 새 저장소의 약속
- data가 만들고 backtest가 쓴다. 둘 다 `roboframework.storage`에 있고 생성자는 `(data_dir)`이다. 파일 형식은 data가 정해 설계에 적으며, 확정은 리드가 사용자에게 묻는다.
- `SecurityGroupStore`: `read(market: Market) -> dict[str, str]`(종목 코드별 증권그룹), `update(market, groups: Mapping[str, str]) -> None`(준 종목만 바꿈).
- `IndexCloseStore`: `read(market: Market, index: str, start: date, end: date) -> dict[date, Decimal]`(양 끝 포함, 날짜 순서), `update(market, index, closes: Mapping[date, Decimal]) -> None`. KOSPI의 `index`는 `"KOSPI"`다.

### 첫 전략의 결정
- 근거: 사건 E191(사용자 결정), 검토 대기 목록 R13(잠정 결정).
- 최근 한 달을 뺀 지난 6개월 동안 많이 오른 종목이 앞으로도 더 오르는지 본다. 일봉과 정규장 종가만 쓴다. 목적은 돈을 버는 것보다 처음부터 끝까지 제대로 도는지 확인하는 것이라 단순하게 둔다.
- 종목군: 날마다 그날까지의 평균 거래대금 상위 200개 주식. 상장폐지된 종목도 그 당시에 있었으면 넣는다. ETF와 리츠는 시세를 주는 쪽이 이미 뺀다.
- 통계량: 6개월 수익률(최근 1개월 제외: 126거래일 전 종가에서 21거래일 전 종가까지), 최근 1개월 수익률(21거래일), 변동성(최근 60거래일 일수익률의 표준편차), 평균 거래대금(최근 60거래일, 원주가 종가 × 거래량으로 어림).
- 예측 대상: 앞으로 20거래일 수익률에서 그날 종목군 200개의 20거래일 수익률 단순 평균을 뺀 값.
- 기간 길이는 상수 한 곳에 모아 바꾸기 쉽게 둔다.

### 실제 응답으로 확인한 것
- 근거: 사실·결정 S21, S22, 사건 E172. 원문은 `reference/api/kis/실제응답확인.md`, `reference/api/data-go-kr/금융위원회_시세정보.md`.
- 한국투자증권 1분봉의 시각은 봉의 시작이다. 2026-09-14부터 16:00~19:59의 봉(애프터마켓)이 더 온다. 18시 커서는 18:01 뒤의 봉을 빠뜨리고, 커서 20시와 23시 59분은 같은 결과다.
- 카카오 5:1 액면분할(2021-04-15) 앞뒤로 락 구분은 `00`, 분할 비율은 `0.00`이었다. 원주가 종가 558,000(2021-04-09)과 수정주가 종가 112,000, 재개일 종가는 둘 다 120,500이다. 비율로 추정하면 4.982배지만 상장주식수는 88,761,861에서 443,809,305로 정확히 5배다.
- 공공데이터포털은 2020-01-02부터이고 상장폐지 종목이 있다. 거래가 없던 종목은 시가·고가·저가·거래량이 0이고 종가는 앞 종가다. 값은 모두 문자열이고 `item`은 늘 배열이다.

### 홀드아웃 결정(R9)
- 근거: 검토 대기 목록 R9.
- 쓸 수 있는 데이터 기간의 마지막 20%를 잠그고, 학습 구간과의 사이에 통계량 창 길이와 예측 기간을 합한 만큼 간격을 둔다. 경계는 분기마다 다시 계산하고, 평가 기록마다 쓴 경계를 남긴다.
- 진화와 에이전트는 잠근 구간의 시세를 읽을 수 없고(코드로 막는다) 잠금 평가에서 합격 여부와 요약 지표만 받는다. 잠금 평가는 모델 버전마다 한 번이고 전체 시도 횟수를 센다.
- 앞 80% 안에서는 워크포워드로 검증한다. 사용자는 모든 결과를 자세히 본다.

### 분봉 저장소와 성과 지표(M2-T2, M2-T4)
- 근거: 사건 E158~E161. 설계는 `Data.md`, `Backtest.md`.
- `roboframework.storage`: `MinuteBarStore`(날짜별 파일에 쓰기, 하루 읽기, 종목 하나의 기간 읽기), `CollectionLog`(received/empty/failed), `write_atomically`, `StorageError`. `roboframework.collector.MinuteBarCollector`가 하루·여러 날을 받는다.
- `roboframework.backtest.metrics`: `DailyRecord`를 받아 `compute_metrics`, `compute_yearly_metrics`, `excess_returns`, `excess_correlation`을 계산한다. 계산할 수 없는 값은 `None`이다.
- `roboframework.backtest`의 실행기(M2-T4, E184, E185, 설계 `Backtest.md` 4~8절): `run_backtest(Strategy, DailyMarketData)`가 전날 종가까지 보고 당일 시가로 전량 체결한다. `estimate_share_factor`가 가격 비율과 상장주식수로 배율을 정한다. `split_holdout`, `walk_forward`, `HoldoutEvaluator`(버전마다 한 번, `report` 필수), `HoldoutLedger`, `check_universe`가 있다. 처음에는 2020-01-02부터의 시세만 쓴다.

### 키를 두는 곳(S18)
- 근거: 사실·결정 S18, 사건 E157.
- 로컬 개발은 `.env`, 내려받은 앱은 그 컴퓨터에 암호화, 서버는 서버의 비밀 값 저장 기능이다. 코드는 키를 생성자 값으로 받고 스스로 환경 변수나 파일에서 읽지 않는다.

### 한국투자증권 시세 구현(M2-T2)
- 근거: 사실·결정 S16, 사건 E129~E132. 설계는 외부 연결 설계 6.1절.
- `roboframework.marketdata.kis.KisMarketDataSource`가 국내 1분봉(실전만), 수정주가 일봉, 종목 목록(주식·ETF), 코스피200·코스닥150 구성(`list_index_members`)을 준다.
- 키는 생성자 값으로 받고, 토큰은 부르는 쪽이 준 파일에 보관한다. 호출 간격 기본은 실전 0.06초, 모의 1.1초다(S17).
- 분봉은 주말·휴장일에도 하루 한 번씩 부르므로, 수집기는 거래일만 요청하는 편이 호출을 줄인다.
- 분봉 시각을 봉의 시작으로 본 판단 등 셋은 실제 응답으로 확인하지 못했다(I24).

### 시세 출처 결정(R10)
- 근거: 사실·결정 S19, S24, 사건 E109, E164, E189. 원문 요약은 시스템 구조 4.1(리드 범위).
- 국내 분봉은 한국투자증권 일별 분봉(FHKST03010230)을 실전 키로 받는다. 모의투자는 이 API를 지원하지 않는다. 서버가 최근 1년치만 보관하므로 처음에는 코스피200·코스닥150의 최근 1년을 받고, 그 뒤로 매일 장 마감 뒤 쌓는다. 하루를 빠뜨리면 1년 뒤에는 되살릴 수 없다.
- 국내 일봉의 원주가는 공공데이터포털의 금융위원회 시세정보에서 날짜별 전종목으로(다음 영업일 오후 1시 이후, 2020-01-02부터), 수정주가는 한국투자증권 기간별 시세(FHKST03010100)로 받는다(M2-T3).
- 시세는 사용자 본인 키로 받아 사용자 컴퓨터에만 둔다. 한국투자증권 포털은 해외 IP를 막는다(S9).
- 호출 추산(실전 0.06초 간격): 1분봉 매일 쌓기 약 2,700종목 × 6회 ≈ 16,200회(약 16분, 애프터마켓이 있는 날), 처음 1년 받기는 350종목이면 약 35만 회(약 5.8시간). 새 실전 앱키는 처음 3영업일 동안 3건(초당으로 본다)이라 부르는 쪽이 간격을 0.4초로 늘린다.

### 시세 저장 결정(R12)
- 근거: 사실·결정 S15, 사건 E122.
- 사용자 데이터 폴더 아래 `marketdata/`에 Parquet로 둔다. 데이터 폴더 위치는 부르는 쪽이 준다.
- 일봉은 원주가(공공데이터포털)와 수정주가(한국투자증권)를 따로 두고 시장·연도별 파일로 나눈다. 수정주가는 액면분할 등이 생기면 그 종목만 다시 받아 덮어쓰며, 락 구분과 분할 비율을 함께 둔다(M2-T3).
- 분봉은 하루치 전종목을 파일 하나로 둔다. 실패한 날은 그날 파일만 다시 쓴다.
- 가격은 Parquet decimal(소수 넷째 자리), 거래량은 정수다. 시각은 UTC로 저장하고 읽을 때 시장 시간대로 바꾼다.
- 날짜·종목별 수집 기록을 따로 두어 빠진 날을 찾아 다시 받는다.

### 백테스트 지표 결정(S14)
- 근거: 사실·결정 S13, S14, 사건 E118, E120, E121.
- 백테스트 엔진은 직접 만들고 지표는 WorldQuant BRAIN식 정의를 매수만 하는 정책에 맞춰 다시 구현한다. BRAIN 문서는 옮기지 않고 정의를 우리 말로 쓴다.
- Returns: 전날 총자산(현금 포함) 기준 일수익률 평균의 연환산과 CAGR. Sharpe: 일수익률 평균 ÷ 표준편차 × √연환산 계수. KOSPI 대비 초과수익의 정보비율. Turnover: 한쪽 거래 금액 ÷ 총자산, 거래가 많을수록 높고 높을수록 나쁘다. Fitness = Sharpe × √(|Returns| ÷ max(Turnover, 0.125)). Drawdown: 총자산 최고점 대비 최대 하락률. Margin: 손익 ÷ 거래 금액(bps). 보유 종목 수, 현금 비중, 한 종목 최대 비중. 지수 몫을 뺀 일별 수익률로 잰 채택 전략과의 상관. 작은 종목군(KOSPI200 등) 검사. 연도별 표. 학습·워크포워드·홀드아웃 구간 구분.
- 연환산 계수는 설정값(기본 252). 합격선은 정하지 않는다(M6). 표준 지표는 테스트에서 empyrical-reloaded로 검산한다.

### 자금 배분 추가 결정(E110, E111)
- 근거: 사건 E110, E111, 사실·결정 S10, S12. R8과 어긋나면 이 절이 앞선다.
- M7 전까지는 원화 자산만 다룬다. 원화가 아닌 종목(미국 주식 등)과 원화가 아닌 현금은 보유해도 건드리지 않고 오류도 내지 않는다. 평가 금액, 목표 주식 수, 매매 수량에 넣지 않고 팔지도 않는다. 원화가 아닌 현금은 지금처럼 매매 뒤 현금에 그대로 옮기고, 음수여도 오류를 내지 않는다.
- M8 전까지 옵션·선물도 같다. 보유는 그대로 두고 오류를 내지 않는다. 정책이 옵션·선물 비중을 늘 0으로 내므로, 목표 비중이 0보다 크면 지금처럼 `ValueError`다. 원화가 아닌 종목의 목표 비중이 0보다 크면 R8대로 `ValueError`다.
- R8의 "목표 비중이 0인 보유 종목은 모두 판다"는 원화 주식에만 적용한다.
- 원화 현금이 음수(미수금)이면 오류를 내지 않는다. 매수와 매도를 모두 하지 않는다: 매매 수량은 비고, 목표 주식 수는 지금 보유와 같고, 예상 비용은 0, 매매 뒤 현금은 지금 현금과 같다. 결과에 미수 금액(음수 원화 현금의 절댓값, 없으면 0인 `Decimal`)을 담는다. 사용자에게 텔레그램 경고를 보내는 것은 부르는 쪽의 일(M3-T8)이고 자금 배분은 알림을 보내지 않는다.
- 현금 음수 외의 입력 검사(가격 누락, 0 이하 가격, 음수 보유, 비용 모델의 음수 비용 등)는 지금대로 둔다.

### 자금 배분 결정(R8)
- 근거: 검토 대기 목록 R8, 사건 E101.
- 주식 수는 목표 금액을 원주가로 나눠 내린다. 남는 돈은 그 통화의 현금으로 둔다.
- 수수료와 세금은 비용 모델이 주문 하나(매수·매도, 종목, 수량, 가격)의 예상 비용을 그 종목 통화의 `Decimal`로 낸다. 자금 배분은 그만큼을 매수 예산에서 미리 떼어, 매매 뒤 현금이 음수가 되지 않게 매수 수량을 줄인다. 정확한 한국투자증권 기준은 나중(M3-T7)에 이 비용 모델의 구현으로 넣는다. 그래서 M2는 추상 비용 모델과, 비용 0 구현, 매수·매도 수수료율과 매도 세율을 만들 때 받는 비율 구현만 둔다. 비율 구현의 비율에는 기본값을 두지 않는다.
- 목표 비중과 지금 비중의 차이가 0.005(0.5%p) 미만인 종목은 매매하지 않고 지금 수량을 둔다. 기준값은 인자로 받고 기본값이 0.005다. 단, 목표 비중이 0인 보유 종목은 차이와 관계없이 모두 판다. 작은 잔량이 남아 정책이 뺀 종목을 계속 들고 있지 않게 하기 위해서다.
- M2는 국내만 다룬다. 달러 종목 비중이나 달러 현금 비중이 0보다 크면 오류로 거부한다. 환전은 M7에서 정한다.
- 공개 인터페이스: 입력은 `TargetWeights`, 지금 보유(종목별 `int` 주식 수, 0 이상), 통화별 현금(`Decimal`), 종목별 가격(`Decimal`, 원주가, 0보다 큼), 비용 모델, 건너뛰기 기준이다. 평가 금액은 원화 현금과 보유 종목 평가액의 합이다. 출력은 종목별 목표 주식 수, 종목별 매매 수량(양수 매수, 음수 매도, 0은 넣지 않음), 예상 비용의 합, 매매 뒤 통화별 현금을 담은 바꿀 수 없는 값이다. 목표 비중이나 보유가 있는데 가격이 없는 종목은 오류다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다(외부 연결 설계의 관례).

### 시스템 구조 요약
- 근거: `knowledge/semantic/Architecture.md` 1~8절(리드 범위라 작업자는 읽지 못한다).
- 화면(데스크톱 앱)과 엔진(역할별 컨테이너)을 나눈다. 화면을 닫아도 엔진은 계속 돈다. 엔진은 사용자 컴퓨터에서 시작하고 나중에 서버로 옮길 수 있다.
- 엔진 구성 요소: API, 데이터 수집, 학습, 추론, 백테스트, 에이전트, 격리 실행, 위험 관리, 주문. 증권사 키는 주문 구성 요소만 쓴다(데이터 수집은 시세 조회에 필요하면 읽기용으로만). 학습·추론·백테스트·에이전트는 키가 없다.
- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 엔진이 다시 켜지면 새 주문을 내기 전에 증권사의 실제 잔고와 미체결 주문을 먼저 맞춰 본다.
- 엔진 패키지 모듈: `roboframework.market`(공통 시장 타입), `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`, `roboframework.models`, `roboframework.services`(컨테이너 서비스 실행기). M2에서 `roboframework.storage`(Parquet 저장소), `roboframework.collector`(수집기), `roboframework.features`(통계량), `roboframework.backtest`, `roboframework.allocation`(자금 배분)을 더한다.
- 갈아 끼우는 추상 클래스와 첫 구현: `LLMClient`(Gemini), `BrokerClient`(한국투자증권), `MarketDataSource`(국내 공공데이터포털·한국투자증권, 미국 FMP — S4), `PredictionModel`·`TradingPolicy`(`knowledge/semantic/design/Models.md`).
- 데이터: 시세와 학습 데이터는 사용자 컴퓨터의 Parquet, 계정·이력은 Supabase, 키는 사용자 컴퓨터에 암호화해 둔다.
- 기술: Python 3.12 이상, uv. 컨테이너는 Docker Compose(여러 대로 넓힐 때 k8s). 테스트는 pytest.
- 테스트: 단위는 `tests/unit/roboframework/` 아래에 `src/roboframework/` 구조를 따라 두고, 통합은 `tests/integration/`. 테스트는 외부 API와 실전 계좌를 부르지 않는다. 컨테이너 통합 테스트는 `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.
- 스타일: 함수·변수 `snake_case`, 클래스 `PascalCase`, 공개 함수에 타입. 금액과 수량 계산에 부동소수점을 쓰지 않는다(`decimal.Decimal`). 모델의 학습과 추론은 예외다.

### 설계 원칙
- 근거: `knowledge/semantic/ProductVision.md` 2~5절.
- 투자 범위: 처음은 국내 주식, 미국 주식, ETF. 나중에 옵션(콜·풋), 선물. 증권사는 한국투자증권으로 시작해 다른 증권사로 넓힌다. 보유 주기는 단타부터 몇 달까지 섞는다(일봉과 분봉이 모두 필요하다).
- 모의투자가 기본이다. 실전 투자는 사용자가 직접 켜야 한다.
- 손실 한도, 주문 한도, 긴급 정지는 에이전트와 모델 밖에 두고 클라우드 연결이 끊겨도 동작한다.
- LLM은 실시간 주문을 정하지 않는다. 전략과 모델을 만드는 데만 쓴다.
- LLM 비용에 하루·한 달 한도를 둔다. 넘으면 에이전트를 멈춘다.
- 에이전트와 모델의 코드는 격리해 실행하고, 키와 회원 정보와 허락하지 않은 네트워크에 접근할 수 없다.
