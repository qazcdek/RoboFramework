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

### I77 → data

- 목표: 빈 구간이 실제로 받지 못한 시간을 뜻하고, 한 세션만 오래 거부되어도 사람이 안다.
- 범위: `src/roboframework/collector/realtime.py`, `src/roboframework/collector/intraday_watch.py`와 그 테스트, Data.md 13.4와 15.2
- 완료 조건: (1) 연결이 살아 있는데 메시지 하나의 형식이 틀린 것은 빈 구간을 만들지 않고 오류 수로만 센다(또는 받지 못한 때가 몇 초를 넘을 때만 연다). 곧바로 이어진 구간은 하나로 합친다. 1초 20건 가운데 3분의 1이 틀려도 기록이 부풀지 않는다. (2) 붙었다 곧 끊기는 되풀이에서도 10분의 ERROR 로그가 남는다. (3) 정규장에 한 세션만 10분 넘게 받지 못하면 장중 감시의 알림으로 한 번 알리고, 돌아오면 알린다. 두 세션이 모두 조용한 때의 `FEED_STALE`과 겹쳐 두 번 보내지 않는다. (4) 급락 알림(S58)을 늦추지 않는다. (5) 관련 테스트와 projinit check를 지난다.
- 참고: 앞 판은 수락되어 커밋되었고 12-28 08:30 전에 실시간 컨테이너에 배포한다. 이 고침은 그 뒤의 배포에 들어간다. 급하지 않다.
- 고칠 점: (1) 등록 거부를 형식 오류와 갈라 늘 `WARNING`(종류와 코드, 키 값은 없이)으로 남긴다. 지수나 보유 종목의 등록이 거부되면 장중 감시의 새 사건 하나로 사람이 알게 한다: 지수와 보유 종목으로 나눠 하루에 한 번씩, 거부된 종목들을 한 사건에 모은다. 08:30~09:00에 거부되어도 정규장이 시작되면 알린다. 사건의 이름과 값을 Data.md 15.2에 먼저 적는다(글은 이어서 infra가 쓴다). (2) 형식 오류는 처음 한 번과 1분마다 수를 모아 `WARNING`으로 남기고, 한 채널(호가, 체결, 지수)이 모두 틀린 때도 드러난다. (3) 5초 규칙은 `PINGPONG`이나 빈 `receive`로 되돌리지 않는다. 마지막 정상 시세 뒤 형식 오류만 이어진 시간으로 잰다. 아무 메시지도 없는 조용한 세션은 열지 않는다. (4) 이어진 구간은 다시 붙는 데 드는 짧은 틈(몇 초)을 두고 합친다. 등록을 보낼 때 시계가 흐르는 시험과 `PINGPONG`이 섞인 시험을 더하고 Data.md 13.4를 고친다.

### I77 → infra

- 목표: 장중 감시의 새 사건 둘(한 세션만 받지 못함, 다시 받음)이 쉬운 말의 텔레그램 글로 간다.
- 범위: `src/roboframework/services/`의 장중 알림 글과 그 테스트(`tests/unit/roboframework/services/test_intraday_alerts.py`), Deploy.md 15.7
- 완료 조건: (1) `WatchKind.SESSION_STALE`과 `SESSION_RESUMED`에 글이 있다. 앱키 이름이나 영어 상수를 그대로 보이지 않고, 무엇을 못 받고 있고 급락 알림이 어떤 종목에서 늦거나 빠질 수 있는지, 사용자가 할 일이 있는지 없는지를 쉬운 말로 적는다. (2) 마지막 수신 시각이 없는 때(그날 한 번도 못 받음)도 맞는 글이 간다. (3) 모든 사건에 글이 있는지 보는 시험이 새 둘을 포함해 지난다. (4) 급락 알림의 차례와 다시 보내기(S58)를 바꾸지 않는다. (5) 관련 테스트와 projinit check를 지난다.
- 참고: 사건의 뜻은 Data.md 15.2(작업 폴더에 커밋 전으로 있다). `key`는 `LIVE`나 `PAPER`, `since`는 그 세션의 마지막 수신 시각이나 `None`이다. 정규장에 10분 넘게 한쪽만 조용할 때 한 번 난다. 텔레그램으로 실제로 보내지 마라.
- 고칠 점: (data가 새 사건을 정한 뒤 한다) (1) `since`가 없을 때의 "오늘 아직 시세를 한 번도 받지 못했다"를 장중에 다시 켠 뒤에도 맞는 말(감시를 켠 뒤로 아직 받지 못했다)로 고친다. (2) data가 더하는 등록 거부 사건의 글을 더한다.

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
