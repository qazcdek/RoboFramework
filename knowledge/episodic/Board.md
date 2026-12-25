# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I74 → backtest
- 목표: 백테스트와 정책의 학습에서 상장폐지된 보유 종목을 잠정 결정 R71대로 셈한다.
- 범위: Backtest.md를 먼저 고친다. 지금은 마지막 가격으로 계속 평가하고 `halted`로만 드러낸다. (가) 보유 종목이 저장소의 원주가 줄에서 사라지면(폐지일은 `listed_ranges`의 끝으로 안다) 마지막으로 거래된 날의 종가로 현금이 된 것으로 본다. 현금이 되는 날은 줄이 끝난 다음 거래일이다. (나) 마지막 거래 뒤 40거래일을 넘게 정지된 채 줄이 끝났으면 그날 0으로 본다. (다) 수량과 가격은 지금 백테스트의 권리 처리(수정주가, 상장주식수)와 맞게 한다. 정지 중의 감자나 병합으로 마지막 종가가 크게 뛴 것을 이익으로 세지 않는다. (라) 저장된 자료의 마지막 날에 줄이 끝난 것은 폐지가 아니다. 줄이 다시 나타나는 종목(이전상장, 재상장)도 폐지가 아니다. (마) 폐지되리라는 것과 폐지일은 전략, 정책, 특성에 보이지 않는다. (바) 비용은 매기지 않고, 결과에 폐지로 현금이 된 종목, 날, 값을 적는다. (사) 예측 대상의 지금 규칙(마지막 거래 가격, t+20일까지)은 바꾸지 않는다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 정리매매로 끝남, 짧은 정지 뒤 끝남, 긴 정지 뒤 끝남, 감자 뒤 정리매매, 자료의 끝, 다시 나타남, 앞날을 바꿔도 그날까지의 결정이 같음. (3) 폐지 종목을 들지 않는 백테스트의 결과는 앞과 바이트까지 같다. (4) 달라지는 옛 기록을 어떻게 볼지(실행기 판 번호 등) 문서에 적는다. (5) backtest와 experiments 테스트 통과.
- 참고: I32, R71, `reference/research/상장폐지손실조사.md` 2.1. 앞서 낸 두 구간 시험은 평가 중(`refs/lead/backtest-i74`)이다. 통과 기준은 네 기본값을 R72로 잠정 결정했다.
- 고칠 점: 두 구간 시험의 결함(리드가 실제 자료에서 찾음). 폐지 셈보다 먼저 한다. `run_policy_command`가 `run_benchmark(data, trading[0], trading[-1])`을 불러 자료의 첫날이 첫 결정일이 되므로, 앞 거래일이 없어 `policy-test`와 `deploy-policy`가 늘 "a trading day before … is required"로 멈춘다. 첫 결정일을 둘째 거래일로 하고, 바구니가 필요한 가장 앞 날보다 늦어지지 않는지 본다. 명령의 몸통을 가짜 시세로 처음부터 끝까지 도는 테스트를 `policy-test`, `--early-only`, `deploy-policy` 셋 모두에 더한다(지금 테스트는 이 줄을 지나지 않는다). 예측 앞에서 멈출 것은 시세를 다 읽기 전에 알 수 있으면 먼저 본다. / 폐지 셈에 더할 것. (1) 40거래일은 원주가의 마지막 거래일부터 센다. (2) 폐지된 보유의 마지막 봉이 수정주가가 없어 버려졌으면 앞 가격을 조용히 쓰지 말고 결과에 드러낸다. 테스트를 더한다. (3) 다시 나타나서 폐지로 보지 않은 종목의 수를 결과에 적는다. (4) Features.md 5절의 "백테스트 실행기와 같다"는 글이 낡지 않게, 고칠 글을 보고에 적는다(그 파일은 네 범위 밖이면 리드가 고친다). (5) 실제 자료에서 052670은 긴 정지(620거래일) 중의 병합이 원주가와 수정주가 모두에 빠져 정지 앞보다 +15,285% 높게 끝난다. 이런 것을 이익으로 세지 않게, 40거래일을 넘는 정지를 사이에 두고 다섯 배 넘게 뛴 보유는 정지 앞의 값을 넘지 않게 자르고 결과에 드러낸다.

### I74 → data

- 목표: 상장폐지 목록을 넣고 두 번째로 합칠 때도 표시와 자료가 늘 맞게 한다. 목록을 받아 두 번째로 합치기 전에 끝나야 한다.
- 범위: `src/roboframework/storage/backfill.py`, `storage/backfill_check.py`, `collector/backfill.py`와 그 테스트, Data.md 16절
- 완료 조건: (1) 합치기는 먼저 `survivors_only: true`로 쓰고, 원주가·수정주가·지수·진행을 모두 쓴 뒤 마지막에 사본의 표시로 바꾼다. 파일을 바꿔 넣는 자리마다 끊어, 폐지 종목이 없거나 일부인데 표시가 "다 있음"인 때가 없음을 테스트한다. 이미 "다 있음"인 폴더에 다시 합치는 때도 본다. (2) 합치기가 폐지 목록과 덮은 기간도 옮겨, 그 뒤 진짜 폴더에서 `stocks`를 돌려도 표시가 되돌아가지 않게 한다. (3) 이음매가 1%를 넘게 어긋나면 합치기도 쓰기 전에 멈춘다. 점검과 같은 상수를 쓴다. (4) 점검이 진짜 폴더에서 수정 기준이 바뀐 종목의 수를 미리 낸다. (5) 자료가 없는 `--source-dir`은 점검도 실패로 끝낸다. (6) 이미 옮긴 종목이 `EXCLUDED`가 되면 앞서 옮긴 2020년 앞의 자료도 지우거나 결과에 드러낸다. 하나로 정해 문서에 적는다. (7) 16.13의 "읽지도 옮기지도 않는다"를 "옮기지 않는다"로 고친다. (8) collector와 storage의 pytest를 지난다.
- 참고: 앞 판(점검 명령)은 커밋되었다. Data.md 16.6, 16.12, 16.13, Backtest.md 4.4.1(`check_early_days`는 표시만 본다)

### M4-T8 → engine

- 목표: 데스크톱 앱이 Docker 정리 도구의 설정과 기록을 보고 바꿀 수 있는 엔진 API. 화면(connectors)은 이것을 받아들인 뒤에 한다.
- 범위: `src/roboframework/api/**`와 그 테스트, EngineApi.md. 정리 도구(`services/docker_cleanup.py`)는 읽기만 하고 명령(`python -m roboframework.services docker-cleanup … --json`)으로 부른다. 도구를 고쳐야 하면 보고에 적는다(infra의 몫).
- 완료 조건: (1) EngineApi.md에 응답의 예시를 먼저 적는다: 상태(설정, 예약이 걸렸는지, 마지막 기록), 미리 보기(지울 이미지의 수와 어림 크기, 쓰는 중이라 뺀 수, 빌드 캐시의 크기), 설정 바꾸기(켜기·끄기, 주기, 요일, 시각, 빌드 캐시와 날수), 지금 정리하기. (2) 읽기는 docker가 없거나 멈춰 있어도 오류 모양대로 까닭을 준다. (3) 설정 바꾸기는 모르는 키와 틀린 값을 거부하고, 예약을 걸지 못하면 켜졌다고 답하지 않는다. 설정이 깨져 있어도 끄기는 된다. (4) 지금 정리하기는 도구가 지울 수 있는 것(RoboFramework 라벨이 있고 이름이 없고 쓰지 않는 이미지, 켰을 때만 빌드 캐시)만 지우며, 요청이 겹치면 하나만 돌고 다른 하나는 까닭을 받는다. 오래 걸리는 동안 다른 API가 막히지 않는다. (5) 토큰 확인과 오류 모양은 다른 경로와 같다. (6) 테스트는 진짜 docker와 systemctl을 부르지 않고, 진짜 설정 폴더(`~/.config`, `~/.local/state`)를 읽거나 쓰지 않는다. (7) api의 pytest를 지난다.
- 참고: Deploy.md 16(특히 16.1, 16.2, 16.5), EngineApi.md 2.19·2.20(자동 투자의 모양), 3절, 5절. 매매 중에 정리해도 쓰는 이미지는 지우지 않는다.
- 고칠 점: (1) 켜는 요청이 `schedule_failed`뿐 아니라 `cleanup_timeout`, `cleanup_failed` 등 어떤 까닭으로 실패해도 같은 뒷정리를 하고, 답에 정리가 지금 켜져 있는지 꺼져 있는지를 말한다. 켜져 있던 것을 바꾸다 실패했으면 앞 설정과 예약으로 되돌리기를 한 번 해 보고, 안 되면 "켜져 있던 정리가 꺼졌다"고 말한다. 뒷정리까지 실패해 예약 파일이 남으면 그것도 말한다. (2) EngineApi.md 2.23과 2.25에 실패마다 무엇이 남는지와, 바꾸는 도중 엔진이 꺼진 때를 적는다. (3) 켜져 있던 설정을 바꾸다 예약 실패, 시간 넘김, 답 없이 죽음의 세 경우를 테스트한다.

### M4-T8 → infra

- 목표: Docker 정리 도구가 실패하거나 겹칠 때도 설정, 예약, 기록이 맞게 한다. 엔진 API를 만들며 engine이 찾은 것이다.
- 범위: `src/roboframework/services/docker_cleanup.py`와 그 테스트, Deploy.md 16
- 완료 조건: (1) `enable`과 `apply`에서 예약을 거는 도중에 실패하면 이번에 쓴 단위 파일을 치운다(전에 걸려 있던 예약을 바꾸다 실패한 때 무엇이 남는지도 문서에 적는다). 문서(16.3)와 코드가 맞는다. (2) `run`이 겹치면(timer와 앱) 하나만 돌고, 다른 하나는 아무것도 지우지 않고 까닭을 기록하거나 알린 뒤 정한 종료 코드로 끝난다. 잠근 프로세스가 죽으면 다음 정리가 막히지 않는다. (3) 테스트는 진짜 docker와 systemctl, 사용자의 설정 폴더를 건드리지 않는다. (4) JSON의 있는 필드와 종료 코드의 뜻은 그대로 둔다(엔진 API가 쓴다). (5) 시각은 ASCII 숫자 0~9만 받는다(`０５:３０`이 지금 통과해 systemd가 읽지 못한다). (6) services의 pytest를 지난다.
- 참고: Deploy.md 16.2~16.5, EngineApi.md 2.21~2.25(engine이 만든 판, 평가 중)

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
