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
- 고칠 점: 폐지 셈은 수락되어 커밋되었다. 남은 문서 둘: (가) Backtest.md 5.2.2의 판을 올리지 않는 까닭에 견주는 기준인 바구니(`run_benchmark`)도 바뀐다는 것을 더한다. 실제 자료(2020-01-03~2024-07-08)에서 바구니의 폐지는 041140, 000060, 091990 셋이고, 누적 수익률 −23.07% → −23.18%, 연 Sharpe −0.1126 → −0.1125, 하루 수익률의 상관 0.99998이라 옛 결과와 그대로 견준다. (나) 잘린 자료의 끝에 걸쳐 행이 비었다가 끝 뒤에 다시 나오는 종목은 학습에서 폐지로 보일 수 있다고 적는다.

### I76 → connectors

- 목표: 어떤 연결도 redirect를 따라가며 키를 다른 서버로 보내지 않는다.
- 범위: `src/roboframework/marketdata/http.py`와 그것을 쓰는 네 범위의 연결, 그 테스트, Connectors.md의 그 절
- 완료 조건: (1) 공통 `urllib_http`가 redirect를 따라가지 않고 3xx를 응답으로 돌려준다. (2) 그 응답을 받은 연결마다(한국투자증권 시세와 주문, 공공데이터, DART, 텔레그램, Supabase, 투자 이력 올리기) 무엇으로 다루는지 본다. 3xx를 성공으로 보거나, 주문을 다시 보내거나, 끝없이 다시 부르는 곳이 없어야 한다. 주문은 3xx면 결과를 모르는 것으로 다룬다. (3) 오류 글과 로그에 `Location`의 주소(키가 들어 있을 수 있음)를 적지 않는다. (4) 진짜 로컬 서버 둘로 다섯 코드를 GET과 POST로 시험한다. (5) `llm/gemini.py`의 같은 처리기와 겹치면 한 곳으로 모은다(llm이 marketdata를 가져와도 되는지는 문서의 규칙을 따른다. 안 되면 그대로 둔다). (6) 관련 테스트와 projinit check를 지난다.
- 참고: 지금 쓰는 자료원이 정상 동작에서 redirect를 쓰는지는 리드가 실제 시세 조회로 확인한다. 외부를 부르지 마라. `llm`은 평가 중이니 (5)는 평가가 끝난 뒤에 한다. 12-28의 배포에는 넣지 않는다.
- 고칠 점: Gemini 연결은 수락되어 `llm`을 바꿔도 된다. I76과 함께 할 작은 것 셋: (가) Connectors.md 4.7에 `create_llm`의 `environ`, `lookup`, `http`, `clock`은 테스트만 쓴다고 적는다. (나) `llm` 밖에서 그 인자를 주거나 `BudgetedLLM`, `CostLedger`를 가져오면 시험이 잡게 한다. (다) 글도 생각도 없고 사용량이 `{}`인 200도 잡아 둔 만큼 센다.
- 고칠 점: (1) `KisRealtimeClient`의 접속키 발급이나 접속이 어떤 까닭으로든(3xx, 4xx, 모양이 틀린 200) 실패하면 다음 시도 전에 `reconnect_wait`만큼 기다린다. 지금은 `_open`이 실패해도 `_dropped`를 켜지 않아 기다림을 건너뛰고, 장이 끝날 때까지 쉬지 않고 부른다. 거부가 이어지면 기다림을 늘려(위 한계를 둠) 한국투자증권을 두드리지 않게 한다. 되풀이 실패의 호출 수를 세는 테스트를 더한다. (2) Connectors.md 6.1.2의 "다시 부르지 않는 실패"를 사실대로 고친다: 연결은 한 번만 부르고, 수집기는 정한 횟수만큼, 실시간은 기다린 뒤 다시 부른다.

### I77 → data

- 목표: 실시간 접속이 거부되거나 답의 모양이 틀려 시세를 받지 못한 동안이 빈 구간으로 남고, 쉬지 않고 다시 부르지 않는다.
- 범위: `src/roboframework/collector/realtime.py`와 그 테스트, Data.md의 실시간 절
- 완료 조건: (1) `UNKNOWN`, `MALFORMED`, `REJECTED` 등 어떤 실패가 이어져도 받지 못한 동안이 빈 구간 기록에 남는다. 처음 접속부터 한 번도 되지 않은 날도 그렇다. (2) 실패가 이어질 때 수집기 쪽에서도 다음 시도까지 쉰다(연결 쪽의 기다림과 겹쳐도 늦어지기만 하고, 연결이 돌아오면 곧 다시 받는다). (3) 되풀이 실패가 정한 횟수나 시간을 넘으면 지금 있는 멈춤·알림의 길로 사람이 알 수 있다. 길이 없으면 무엇이 필요한지 보고한다. (4) 급락 알림을 놓치지 않는 결정(S58)을 해치지 않는다. (5) 관련 테스트와 projinit check를 지난다.
- 참고: 평가자가 가짜 HTTP로 3초 돌린 결과는 302와 307에서 접속키 요청 4번, 기다림 없음, 빈 구간 없음이고, 500에서는 1번, 5초, 빈 구간 있음이다. 첫 실시간 수집은 2026-12-28 08:30이다. 연결 쪽(`marketdata/kis_realtime.py`)은 connectors가 I76에서 고친다. 외부를 부르지 마라.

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
