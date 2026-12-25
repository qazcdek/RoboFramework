# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I74 → backtest
- 목표: 백테스트와 정책의 학습에서 상장폐지된 보유 종목을 잠정 결정 R71대로 셈한다.
- 범위: Backtest.md를 먼저 고친다. 지금은 마지막 가격으로 계속 평가하고 `halted`로만 드러낸다. (가) 보유 종목이 저장소의 원주가 줄에서 사라지면(폐지일은 `listed_ranges`의 끝으로 안다) 마지막으로 거래된 날의 종가로 현금이 된 것으로 본다. 현금이 되는 날은 줄이 끝난 다음 거래일이다. (나) 마지막 거래 뒤 40거래일을 넘게 정지된 채 줄이 끝났으면 그날 0으로 본다. (다) 수량과 가격은 지금 백테스트의 권리 처리(수정주가, 상장주식수)와 맞게 한다. 정지 중의 감자나 병합으로 마지막 종가가 크게 뛴 것을 이익으로 세지 않는다. (라) 저장된 자료의 마지막 날에 줄이 끝난 것은 폐지가 아니다. 줄이 다시 나타나는 종목(이전상장, 재상장)도 폐지가 아니다. (마) 폐지되리라는 것과 폐지일은 전략, 정책, 특성에 보이지 않는다. (바) 비용은 매기지 않고, 결과에 폐지로 현금이 된 종목, 날, 값을 적는다. (사) 예측 대상의 지금 규칙(마지막 거래 가격, t+20일까지)은 바꾸지 않는다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 정리매매로 끝남, 짧은 정지 뒤 끝남, 긴 정지 뒤 끝남, 감자 뒤 정리매매, 자료의 끝, 다시 나타남, 앞날을 바꿔도 그날까지의 결정이 같음. (3) 폐지 종목을 들지 않는 백테스트의 결과는 앞과 바이트까지 같다. (4) 달라지는 옛 기록을 어떻게 볼지(실행기 판 번호 등) 문서에 적는다. (5) backtest와 experiments 테스트 통과.
- 참고: I32, R71, `reference/research/상장폐지손실조사.md` 2.1. 앞서 낸 두 구간 시험은 평가 중(`refs/lead/backtest-i74`)이다. 통과 기준은 네 기본값을 R72로 잠정 결정했다.
- 고칠 점: 두 구간 시험의 결함(리드가 실제 자료에서 찾음). 폐지 셈보다 먼저 한다. `run_policy_command`가 `run_benchmark(data, trading[0], trading[-1])`을 불러 자료의 첫날이 첫 결정일이 되므로, 앞 거래일이 없어 `policy-test`와 `deploy-policy`가 늘 "a trading day before … is required"로 멈춘다. 첫 결정일을 둘째 거래일로 하고, 바구니가 필요한 가장 앞 날보다 늦어지지 않는지 본다. 명령의 몸통을 가짜 시세로 처음부터 끝까지 도는 테스트를 `policy-test`, `--early-only`, `deploy-policy` 셋 모두에 더한다(지금 테스트는 이 줄을 지나지 않는다). 예측 앞에서 멈출 것은 시세를 다 읽기 전에 알 수 있으면 먼저 본다. / 폐지 셈에 더할 것. (1) 40거래일은 원주가의 마지막 거래일부터 센다. (2) 폐지된 보유의 마지막 봉이 수정주가가 없어 버려졌으면 앞 가격을 조용히 쓰지 말고 결과에 드러낸다. 테스트를 더한다. (3) 다시 나타나서 폐지로 보지 않은 종목의 수를 결과에 적는다. (4) Features.md 5절의 "백테스트 실행기와 같다"는 글이 낡지 않게, 고칠 글을 보고에 적는다(그 파일은 네 범위 밖이면 리드가 고친다). (5) 실제 자료에서 052670은 긴 정지(620거래일) 중의 병합이 원주가와 수정주가 모두에 빠져 정지 앞보다 +15,285% 높게 끝난다. 이런 것을 이익으로 세지 않게, 40거래일을 넘는 정지를 사이에 두고 다섯 배 넘게 뛴 보유는 정지 앞의 값을 넘지 않게 자르고 결과에 드러낸다.
- 고칠 점: 두 구간 시험의 결함(첫 결정일, 고르는 날의 예측)은 수락되어 커밋되었다. 폐지 셈을 보고한 뒤에 할 작은 것: 앞당긴 `horizon_days` 예측일도 `require_walk_forward`와 `require_learned_before`의 검사에 넣는다.

### M5-T1 → connectors

- 목표: `LLMClient`의 Gemini 구현과, 하루와 한 달의 비용 한도를 넘기기 전에 멈추는 겉싸개를 만든다. M5의 에이전트가 모두 이것으로만 LLM을 부른다.
- 범위: `src/roboframework/llm/**`, 그 테스트, Connectors.md의 LLM 절
- 완료 조건: (1) 문서를 먼저 쓴다. Gemini의 공식 문서에서 요청과 응답의 모양, 사용량 칸(생각 토큰, 캐시 토큰 포함), 오류, 모델 이름과 100만 토큰당 값을 확인하고 출처와 본 날짜를 적는다. 확인하지 못한 것은 추정이라고 적는다. (2) 구현은 추상 클래스의 `_complete`만 채우고, 새 의존성 없이 할 수 있으면 그렇게 한다. 키는 `get_secret`으로만 읽고 주소, 오류 글, 로그, 기록에 남지 않는다(키는 URL이 아닌 머리로 보낸다). (3) 막히거나 잘린 응답(안전 차단, 길이 끝, 빈 응답)은 성공으로 돌려주지 않고, 쓴 토큰은 `LLMError.usage`로 센다. 다시 부르는 것은 429와 5xx에만 정한 횟수만 하고, 다시 부른 것도 비용에 넣는다. (4) 비용 한도: 부르기 전에 최악의 비용(입력 어림 + 최대 출력)을 잡아 두고, 넘으면 부르지 않고 한도 오류를 낸다. 부른 뒤 실제 사용량으로 바꾼다. 답을 잃어 사용량을 모르면 잡아 둔 만큼 쓴 것으로 센다. 날과 달은 KST다. (5) 비용 기록은 여러 프로세스가 함께 써도 한도를 넘지 않고(잠금), 도중에 꺼져도 깨지지 않는다. 기록을 읽을 수 없으면 부르지 않는다. 기록에는 때, 모델, 토큰, 비용, 부른 쪽의 이름만 두고 글은 두지 않는다. (6) 한도와 모델과 값 표는 설정이다. 값 표에 없는 모델은 부르지 않는다. 기본 한도는 하루 1,000원, 한 달 20,000원이고(R73) 원·달러 환율은 설정의 고정값으로 넉넉히 잡는다. (7) 테스트는 가짜 HTTP로만 하고 외부를 부르지 않는다. 동시 호출, 달과 날이 바뀌는 때, 끊긴 답을 넣는다. (8) 이 모듈은 증권사와 주문 코드를 가져오지 않는다.
- 참고: ProductVision(LLM 비용에 한도를 둔다. 하루와 한 달 한도를 넘으면 에이전트를 멈춘다), Connectors.md 4절. 키 이름은 `GEMINI_API_KEY`이고 보관소에 이미 있다. 실제 Gemini를 부르지 마라. 공식 문서를 웹에서 읽는 것은 된다. 실제로 한 번 불러 보는 일은 사용자에게 물은 뒤 리드가 한다.
- 고칠 점: (1) redirect를 따라가지 않고 3xx를 다시 부르지 않는 오류로 낸다. 진짜 로컬 서버 둘로 301, 302, 303, 307, 308에서 둘째 서버가 요청을 하나도 받지 않는지 시험한다. 지금은 301~303에서 다른 호스트로 키가 그대로 간다. (2) 200인데 사용량이 없으면 까닭과 상관없이 잡아 둔 만큼 쓴 것으로 센다(`lost=True`). 글이 있는데 입력이나 출력 토큰이 0이거나 칸이 없으면 `malformed`이고 역시 잡아 둔 만큼 센다. `BudgetedLLM`까지 이은 시험을 둔다. (3) 기록과 설정의 경로를 한 곳에서 정하고 `caller`만 받는 만드는 함수를 두고, `GeminiClient`를 `llm` 밖에서 가져오면 실패하는 시험을 둔다. 경로가 정해지지 않았으면 부르지 않는다. (4) 마지막 줄이 온전한 JSON이면 줄바꿈이 없어도 지우지 않고 줄바꿈을 더한다. (5) 리드가 공식 문서에서 확인한 것: `max_output_tokens`는 생각 토큰을 포함한다(https://aistudio.google.com/docs/thinking.md?generate-content=true, "sets the maximum number of tokens a response can generate, including thought tokens"). 그러므로 생각 여유 8,192는 기본 0으로 하고 추정에서 뺀다. 값 표는 공식 값과 모두 맞는다. Connectors.md 4.2~4.5를 맞춘다.
- 고칠 점: (1) 글이 있는 200에서 입력이나 출력 토큰이 0이거나 칸이 없으면 잡아 둔 만큼 센다. 정상으로 끝난 글이면 성공이 아니라 `malformed`다. 잘리거나 막힌 답에 글이 있어도 같다. 글이 없고 생각만 한 답, 입력이 막힌 답의 셈은 지금대로 둔다. `BudgetedLLM`까지 이은 시험을 두고 4.2의 "빠진 칸은 0"도 맞춘다. (2) `src`를 훑어 `GeminiClient`를 `llm` 밖에서 가져오면(패키지에서든 `llm.gemini`에서든) 실패하는 시험을 둔다. 한 줄을 일부러 넣어 실패하는지 본다. (3) 4.7에 "폴더가 다른 프로세스는 한도를 따로 센다. 모든 서비스와 컨테이너에 같은 폴더를 준다"를 적고, 폴더가 없으면 만들지 않고 부르지 않는다. (4) 보고에는 고칠 점마다 다 했는지, 남긴 것이 무엇인지 적는다.

### I74 → models

- 목표: 예측 대상의 문서가 새 폐지 셈과 맞는다.
- 범위: Features.md의 상장폐지 종목을 적은 줄(157번째 줄 부근)
- 완료 조건: (1) 그 줄을 이렇게 바꾼다: "- **20거래일 안에 거래가 끊기거나 상장폐지된 종목도 빼지 않는다.** 마지막으로 거래된 가격에 남은 기간 동안 들고 있던 것으로 계산하고, 평균에도 넣는다. 빼면 살아남은 종목만 배우게 된다. 정리매매가 있었으면 그 하락이 값에 들어간다. 백테스트 실행기(Backtest.md 5.2.2 링크)도 폐지된 보유를 마지막 가격으로 현금으로 바꾸므로 값은 같다. 다만 실행기는 마지막 거래 뒤 40거래일을 넘게 정지된 채 폐지되면 0으로 두고, 긴 정지 뒤 다섯 배 넘게 뛴 가격을 자른다. 예측 대상은 둘 다 하지 않는다(R71)." (2) 코드의 예측 대상이 정말 그런지 확인한다.
- 참고: Backtest.md 5.2.2
- 평가: 간단

### I76 → connectors

- 목표: 어떤 연결도 redirect를 따라가며 키를 다른 서버로 보내지 않는다.
- 범위: `src/roboframework/marketdata/http.py`와 그것을 쓰는 네 범위의 연결, 그 테스트, Connectors.md의 그 절
- 완료 조건: (1) 공통 `urllib_http`가 redirect를 따라가지 않고 3xx를 응답으로 돌려준다. (2) 그 응답을 받은 연결마다(한국투자증권 시세와 주문, 공공데이터, DART, 텔레그램, Supabase, 투자 이력 올리기) 무엇으로 다루는지 본다. 3xx를 성공으로 보거나, 주문을 다시 보내거나, 끝없이 다시 부르는 곳이 없어야 한다. 주문은 3xx면 결과를 모르는 것으로 다룬다. (3) 오류 글과 로그에 `Location`의 주소(키가 들어 있을 수 있음)를 적지 않는다. (4) 진짜 로컬 서버 둘로 다섯 코드를 GET과 POST로 시험한다. (5) `llm/gemini.py`의 같은 처리기와 겹치면 한 곳으로 모은다(llm이 marketdata를 가져와도 되는지는 문서의 규칙을 따른다. 안 되면 그대로 둔다). (6) 관련 테스트와 projinit check를 지난다.
- 참고: 지금 쓰는 자료원이 정상 동작에서 redirect를 쓰는지는 리드가 실제 시세 조회로 확인한다. 외부를 부르지 마라. `llm`은 평가 중이니 (5)는 평가가 끝난 뒤에 한다. 12-28의 배포에는 넣지 않는다.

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
