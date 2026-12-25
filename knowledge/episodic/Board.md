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

### M4-T8 → connectors

- 목표: 데스크톱 앱에서 Docker 정리를 보고, 켜고 끄고, 주기를 바꾸고, 지금 정리하는 화면.
- 범위: `src/desktop/**`와 그 테스트, Desktop.md
- 완료 조건: (1) Desktop.md에 화면의 모습과 규칙을 먼저 적는다. (2) 상태: 켜짐과 꺼짐, 주기와 시각, 마지막 정리의 때와 결과(되찾은 크기, 실패의 까닭). 정리한 적이 없으면 그렇게 말한다. (3) 미리 보기는 지울 이미지의 수와 어림 크기를 보이고, 쓰는 이미지와 다른 프로젝트의 이미지는 지우지 않는다고 말한다. (4) 빌드 캐시는 다른 프로젝트의 것도 지워진다고 알리고 따로 확인을 받아 켠다. 기본은 꺼짐이다. (5) 지금 정리하기는 확인을 받고, 도는 동안과 끝난 결과를 보인다. 꺼져 있으면 누를 수 없고 까닭을 말한다. (6) 설정 바꾸기가 실패하면 글이 아니라 `error.state.enabled`를 보고 지금 켜짐과 꺼짐을 보인다. 켜져 있던 정리가 꺼졌으면 눈에 띄게 알린다. 요청의 시간 제한은 6분을 견디고, 끊기면 상태를 다시 읽는다. (7) docker가 없거나 멈춤, 설정이 깨짐, 정리 중(409), 엔진이 꺼짐의 모습. (8) 예시 자료로 모든 모습을 볼 수 있고, 그림을 `/tmp/w3`에 남긴다. (9) npm test, typecheck, build를 지난다. 진짜 docker와 엔진은 부르지 않는다.
- 참고: EngineApi.md 2.21~2.25, Deploy.md 16.1, Desktop.md 4.10·5.2·5.3·5.9
- 고칠 점: (1) 기록의 `status`는 `done`(실패 없음), `partial`(일부 실패), `failed`(docker가 없거나 목록을 못 받음, 또는 겹침의 `lock`), `disabled`(꺼져 있어 하지 않음) 넷이다(Deploy.md 16.4). 지금은 `partial`과 `disabled`가 "결과: partial"처럼 영어로 보인다. `partial`은 "일부 실패", `disabled`는 "꺼져 있어 정리하지 않았다"로 보이고, 예시의 일부 실패 장면은 `partial`로 고친다. `failures`의 모양은 `{"what": "image <ID>"|"build cache"|"docker"|"lock", "detail": <글>}`이고 다른 칸은 없다. `build_cache.reclaimed`는 `"12.3GB"` 같은 글이다. (2) 꺼진 상태의 "지금 정리하기" 단추가 켜진 때와 똑같은 파란색이라 누를 수 있어 보인다. "저장"처럼 흐리게 한다. 확인할 것: 도는 중, 깨짐, 모름에서도. (3) 실패가 있는 마지막 정리(`failed` 장면)의 실패 줄이 다른 줄과 같은 회색이라 눈에 띄지 않는다. 주황이나 붉은 글로 보인다(`lock`은 회색 그대로).
- 고칠 점: (1) 설정 바꾸기의 요청이 실제로 400초를 견디게 한다. Node `fetch`는 응답 머리를 300초까지만 기다려 302초에 끊긴다. 300초 넘게 늦는 진짜 로컬 서버로 한 번 확인해 보고에 적는다. (2) 설정을 바꾸는 중에 메뉴를 옮겨도 결과와 붉은 띠가 남고, 돌아온 화면이 실제 상태를 보인다(키 화면처럼 숨기기만 하기 등). App에서 메뉴를 옮겼다 오는 테스트를 더한다. (3) 정리 시작의 답을 잃은 때, 도는 것도 새 기록도 보지 못했으면 "정리가 끝났다"고 하지 않는다. (4) `state.enabled`가 참이면 "예약 파일이 남아 있다"를 붙이지 않는다. (5) 함께 할 작은 것: 도는 동안 상태 읽기가 한 번 실패해도 다시 읽기를 멈추지 않는다. `lock`이나 `failed`로 끝났으면 결과 줄도 그렇게 말한다. `state` 없는 `internal` 답은 상태를 모른다고 보인다(4.11대로). 확인할 것: 다른 화면(자동 투자, 긴급 정지, 모델)도 요청 중에 메뉴를 옮기면 같은 문제가 있는가. 있으면 알린다.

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
