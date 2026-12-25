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

- 목표: 격리 실행의 구현 1~4단계: 한도와 경로 검사, 작업 폴더와 청소, docker 인자 만들기, 한 번 돌리기와 출력 읽기.
- 범위: `src/roboframework/isolation/`(새 패키지), `tests/unit/roboframework/isolation/`, `tests/integration/`의 격리 시험, `knowledge/semantic/design/Isolation.md`
- 완료 조건: (1) Isolation.md 7절의 1~4단계가 적힌 시험과 함께 된다. (2) 단위 테스트는 docker를 부르지 않는다. 진짜 docker를 쓰는 통합 시험은 docker가 없으면 건너뛰고, 자기 컨테이너만 지운다. (3) 3.5의 라벨, 바깥 타이머, 7.1의 이름과 ID 규칙은 4단계에서 함께 지킨다(남은 것 치우기 6단계와 정리 단위의 설치는 다음에 한다). (4) 컨테이너 안에서 부르면 거부한다. (5) 어떤 입력에서도 `--privileged`, `docker.sock`, 호스트 네트워크, 저장소와 `private/`의 붙임이 나오지 않는 속성 시험이 있다. (6) 공개 심볼마다 `@doc`이 있고 문서의 이름이 실제 코드와 같다. (7) projinit check를 지난다.
- 참고: `knowledge/semantic/design/Isolation.md`(리드가 3.2의 검사 대상과 7.1을 고침), `services/docker_cleanup`의 docker 부르는 방식, 검토 대기 R74. 샌드박스 전용 이미지는 7단계라 아직 없다. 시험은 이미 있는 이미지를 진입점만 바꿔 쓴다. 돌고 있는 컨테이너와 이미지를 바꾸지 않는다.
- 고칠 점: (1) 출력 폴더의 크기를 1초마다 재는 대신 커널이 막게 하는 방법을 먼저 시험한다: Docker의 `local` 드라이버로 크기(`size`)와 파일 수(`nr_inodes`)를 정한 tmpfs 볼륨을 만들어 `out`에 붙인다(관리자 권한이 들지 않는지 확인). 끝난 뒤에는 우리가 믿는 도우미 컨테이너가 같은 볼륨을 읽기 전용으로 붙잡고 있다가 정한 일반 파일만 꺼낸다. 그러면 `fallocate`, 빈 폴더, 읽지 못하는 하위 폴더, 다른 프로그램의 쓰기가 모두 문제가 되지 않는다. 메모리를 쓰므로 한도와 호스트의 여유를 함께 본다. 되지 않으면 까닭을 적고, 폴더를 포함한 `st_blocks`로 세고 `fallocate`를 seccomp로 막는 길로 간다. 남은 디스크로 재는 방식은 없앤다. (2) 어떤 실패도 `SandboxError`로 나간다. 재거나 읽다가 난 `OSError`(긴 이름 등)와 사라진 항목을 항목마다 다룬다. (3) `work_root`는 도구가 만든 폴더만 받는다(표시 파일). 이미 있는 남의 폴더의 권한을 바꾸지 않는다. (4) `stderr`의 끝은 제어 문자를 지운 뒤 내놓는다. (5) 평가자가 쓴 적대 코드(`fallocate(KEEP_SIZE)`, 빈 폴더, 깊고 긴 경로, 숨긴 폴더와 호스트의 쓰기, 많은 파일)를 통합 시험에 넣는다. Isolation.md도 고친다.

### M5-T7 → infra

- 목표: 승인받는 날이 지난 뒤에도 매일 아침 그날의 주문 목록을 텔레그램으로 보낸다(F0). 2027-01-04 앞에 배포할 수 있게 한다.
- 범위: `src/roboframework/services/`, `tests/unit/roboframework/services/`, `deploy/`, Deploy.md 13~14절
- 완료 조건: (1) 승인이 필요 없는 거래일에도 08:00에 목록(매수와 매도, 금액, 현금)이 버튼 없이 가고, 답이 없으면 지금처럼 주문한다. (2) EngineFeedback.md 9절의 F0과 9.1의 F0 항목을 모두 지킨다. (3) 승인받는 날의 흐름과 메시지는 바뀌지 않는다. (4) 목록을 만들거나 보내지 못해도 주문은 나가고 그 사실이 결과 알림에 적힌다. (5) 같은 날 다시 켜도 목록이 두 번 가지 않는다. (6) 늦게 여는 날(2027-01-04, 10시)에도 맞는 시각에 간다. (7) 텔레그램을 실제로 부르지 않는 테스트와 projinit check를 지난다.
- 참고: S65, EngineFeedback.md, R75. 글로 바꾸는 기능(F1~F8)은 아직 하지 않는다. 메시지 글을 만드는 코드가 `notify`의 것이면 막힘으로 보고한다. 격리 실행(M5-T2)의 고침을 마친 뒤 한다.

### M5-T7 → engine

- 목표: 피드백 설계의 F1. 주문 명령이 그날의 조정 파일을 받아 매수를 줄이기만 한다.
- 범위: `src/roboframework/trading/`과 그 테스트, EngineTrading.md, EngineFeedback.md
- 완료 조건: (1) EngineFeedback.md 5절과 9절의 F1대로 `--adjust`가 돈다. (2) 속성 시험에서 조정 뒤 산 금액과 수량이 종목마다, 합으로도 원래 통과한 매수를 넘지 않는다. 평가자의 두 경우가 시험에 있다. (3) 원래 안에서 막힌 매수, 목록에 없던 매수, 새로 나타난 매수는 0이고 매도는 그대로다. (4) 조정 파일이 없거나 `--adjust`를 주지 않으면 지금과 결과가 같다. (5) 틀린 파일, 다른 날의 파일, 다른 미리 보기의 파일은 주문하지 않고 정한 종료 코드로 끝난다. (6) 긴급 정지와 모든 한도가 그대로 먼저 걸린다. (7) 외부를 부르지 않는 테스트와 포인터 검사를 지난다.
- 참고: S65, R75, EngineFeedback.md. 서비스가 `--adjust`를 부르는 것은 F6(infra)이다. 12-28의 배포 이미지(`1228b`)는 이미 만들었으므로 이 변경은 그 뒤 배포에 든다.

### M5-T7 → connectors

- 목표: 피드백 설계의 F3. LLM 연결에 부를 때의 시간 한도, JSON 답 형식, `caller`마다 하루 부르는 수의 한도를 더한다.
- 범위: `src/roboframework/llm/`과 그 테스트, Connectors.md 4절
- 완료 조건: (1) EngineFeedback.md 9절의 F3을 지킨다. (2) 시간 한도는 다시 부르기까지 합친 전체 시간으로도 걸 수 있고, 넘으면 `network`로 끝나며 비용은 잡아 둔 만큼 남는다. (3) JSON 답 형식(스키마)의 요청 모양을 공식 문서로 확인해 출처와 함께 적는다. 받은 답이 스키마에 맞는지는 부르는 쪽이 다시 본다고 적는다. (4) `caller`마다 하루 부르는 수의 한도를 설정으로 두고, 차면 공급자를 부르지 않는다. (5) 인자를 주지 않으면 지금과 요청과 결과가 같다. (6) 무료와 유료의 구분(I79)이 그대로다. 4.8절에 "`http` 함수 안에서 맥락을 떠 두지 않는다"를 더한다. (7) 실제 Gemini를 부르지 않는 테스트와 포인터 검사를 지난다.
- 참고: EngineFeedback.md 4절과 9절, Connectors.md 4절. 피드백은 유료 등급만 쓴다.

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
