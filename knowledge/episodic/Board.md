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

### M5-T2 → infra

- 목표: 에이전트가 쓴 코드를 파일, 네트워크, 키, 시간, 메모리를 막은 채 실행하는 구성 도구의 설계를 정한다. 이번에는 설계 문서와 작은 확인까지만 하고 제품 코드는 쓰지 않는다.
- 범위: `knowledge/semantic/design/`의 새 문서 하나(Isolation.md)와 `reference/`의 조사 자료, 확인용 스크립트는 `/tmp` 아래
- 완료 조건: (1) 막을 것과 믿는 것을 적는다: 호스트 파일, 저장소와 `private/`, 키 보관소, 네트워크, Docker 소켓, 다른 프로세스, GPU, 시간·메모리·디스크·프로세스 수, 출력 크기. (2) 방법을 셋 이상 견준다(Docker 컨테이너, gVisor나 bubblewrap 같은 샌드박스, 단순 자식 프로세스). 이 컴퓨터(Ubuntu, Docker, RTX 5070 Ti)에서 되는지, 시작에 드는 시간, 새 의존성, root가 필요한지를 1차 자료와 실제 확인으로 적고 하나를 권한다. (3) 공개 인터페이스의 초안(이름, 인자, 돌려주는 값, 실패의 종류)과 자료를 넘기고 받는 형식을 적는다. pickle은 쓰지 않는다. (4) Models.md의 미래 자료 막기(예측은 하루치씩 보내고 답을 받아야 다음 날을 보냄), 잠긴 구간의 파일을 주지 않는 것(Backtest.md 9절)과 맞는다. (5) 구현을 작은 단계로 나누고 단계마다 시험할 방법을 적는다. (6) 되돌리기 어려워 사용자가 정할 것이 있으면 쉬운 말의 선택지와 추천으로 따로 적는다. (7) projinit check를 지난다.
- 참고: Models.md의 "11.5 미래 자료를 막는 방법"과 M5-T2가 나오는 줄, Backtest.md 9절, Experiments.md의 실험 실행 절, Deploy.md의 컨테이너 규칙. 사용자가 고도화는 나중에 하고 틀의 완성에 집중하라고 했다(S64). 지금 도는 컨테이너와 이미지를 건드리지 말고, 시험용 컨테이너는 이름에 `iso-test`를 붙이고 끝나면 자기 것만 지운다.
- 고칠 점: (1) 출력 폴더: 사용자는 65534를 지킨다(호스트 사용자는 `docker` 그룹이라 그 uid로 돌리지 않는다). 폴더를 65534가 쓸 수 있게 여는 법과, 끝난 뒤 65534로 도는 청소 컨테이너로 지우는 단계를 3.2와 7절에 적는다. 작업 폴더의 위 폴더는 0700으로 두어 호스트의 다른 사용자가 닿지 못하게 한다. (2) 부른 프로세스가 죽거나 컴퓨터가 꺼졌다 켜져도 컨테이너가 남지 않게, 라벨과 마감 시각을 달고 격리 도구가 시작할 때와 정해진 때 마감이 지났거나 주인이 없는 것만 지운다. 안의 코드가 풀 수 없는 바깥의 시간 한도를 정하고, 부른 쪽이 죽어도 듣는지 실제로 확인한다. (3) 격리 도구는 호스트 프로세스에서만 부르고, 컨테이너 안이면 `SandboxUnavailable`로 거부하며, `-v`는 호스트 경로라고 적는다. 그래서 M5의 에이전트 실행기는 호스트에서 돌아야 한다는 것도 적는다. (4) 출력은 바로 아래의 일반 파일만 읽는다(`lstat`과 `S_ISREG`, `O_NOFOLLOW`와 `O_NONBLOCK`). 하위 폴더와 그 링크는 따르지 않고, 크기와 함께 파일 수도 세며, 실행하거나 import하지 않는다. (5) 구현 때 볼 것으로 적는다: `NVIDIA_DRIVER_CAPABILITIES=compute`만, 앞 컨테이너의 VRAM이 남는지, `device=0`으로 다시 시험, 1초 재기의 넘침, 학습 입력의 정답이 검증 시작을 넘지 않는 간격, 코드 사본은 실행마다 새것.

### I78 → infra

- 목표: 지수 등록이 거부된 알림이 거부된 지수만 말한다.
- 범위: `src/roboframework/services/`의 장중 알림 글과 그 테스트, Deploy.md 15.7
- 완료 조건: (1) KOSPI200만 거부되면 KOSPI200의 급락 알림만 오지 않는다고 적고, 다른 지수는 계속 본다고 잘못 단정하지 않는다(앞서 거부되었을 수 있다). (2) 뒤늦게 온 두 번째 거부의 글이 자연스럽다. (3) 관련 테스트와 projinit check를 지난다.
- 평가: 간단
- 참고: 같은 날 새로 거부된 이름은 다시 알림이 온다(Data.md 15.2). 텔레그램으로 실제로 보내지 마라.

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
