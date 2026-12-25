# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I75 → backtest

- 목표: 목표를 거부하는 까닭이 모자란 자료를 바르게 말하게 한다. 28일 다음 배포에 싣는다. 두 구간 시험의 고칠 점을 보고한 뒤, 폐지 셈보다 먼저 한다.
- 범위: `src/roboframework/backtest/stored_data.py`, `src/roboframework/experiments/targets.py`와 그 테스트, Experiments.md 5.6, Backtest.md 4.4
- 완료 조건: (1) CD 금리가 오래되어 난 `MissingMarketDataError`를 `stale_adjusted`로 바꾸지 않는다. 수정주가가 없을 때만 내는 하위 예외를 두고 그것만 잡는다. 오래된 금리의 테스트를 더한다. (2) `stale_adjusted`의 설명을 5.6.1에서 5.6의 `stale_quotes` 줄 바로 뒤로 옮긴다. (3) 3층 정책 길에서 통째로 빈 날과 일부만 빈 날의 거부를 테스트한다. (4) 결정하는 날과 앞의 날이 함께 비었으면 글에 앞의 날도 적는다. (5) `missing_adjusted`가 없는 시세 묶음에서 검사가 조용히 꺼지지 않게 할지 정해 문서에 적는다. (6) experiments와 backtest의 pytest를 지난다.
- 참고: 앞 판은 커밋되었다. S43, S51, Experiments.md 5.6

### I74 → backtest
- 목표: 백테스트와 정책의 학습에서 상장폐지된 보유 종목을 잠정 결정 R71대로 셈한다.
- 범위: Backtest.md를 먼저 고친다. 지금은 마지막 가격으로 계속 평가하고 `halted`로만 드러낸다. (가) 보유 종목이 저장소의 원주가 줄에서 사라지면(폐지일은 `listed_ranges`의 끝으로 안다) 마지막으로 거래된 날의 종가로 현금이 된 것으로 본다. 현금이 되는 날은 줄이 끝난 다음 거래일이다. (나) 마지막 거래 뒤 40거래일을 넘게 정지된 채 줄이 끝났으면 그날 0으로 본다. (다) 수량과 가격은 지금 백테스트의 권리 처리(수정주가, 상장주식수)와 맞게 한다. 정지 중의 감자나 병합으로 마지막 종가가 크게 뛴 것을 이익으로 세지 않는다. (라) 저장된 자료의 마지막 날에 줄이 끝난 것은 폐지가 아니다. 줄이 다시 나타나는 종목(이전상장, 재상장)도 폐지가 아니다. (마) 폐지되리라는 것과 폐지일은 전략, 정책, 특성에 보이지 않는다. (바) 비용은 매기지 않고, 결과에 폐지로 현금이 된 종목, 날, 값을 적는다. (사) 예측 대상의 지금 규칙(마지막 거래 가격, t+20일까지)은 바꾸지 않는다.
- 완료 조건: (1) 문서가 먼저 맞다. (2) 테스트: 정리매매로 끝남, 짧은 정지 뒤 끝남, 긴 정지 뒤 끝남, 감자 뒤 정리매매, 자료의 끝, 다시 나타남, 앞날을 바꿔도 그날까지의 결정이 같음. (3) 폐지 종목을 들지 않는 백테스트의 결과는 앞과 바이트까지 같다. (4) 달라지는 옛 기록을 어떻게 볼지(실행기 판 번호 등) 문서에 적는다. (5) backtest와 experiments 테스트 통과.
- 참고: I32, R71, `reference/research/상장폐지손실조사.md` 2.1. 앞서 낸 두 구간 시험은 평가 중(`refs/lead/backtest-i74`)이다. 통과 기준은 네 기본값을 R72로 잠정 결정했다.
- 고칠 점: 더할 것. (1) 40거래일은 원주가의 마지막 거래일부터 센다. (2) 폐지된 보유의 마지막 봉이 수정주가가 없어 버려졌으면 앞 가격을 조용히 쓰지 말고 결과에 드러낸다. 테스트를 더한다. (3) 다시 나타나서 폐지로 보지 않은 종목의 수를 결과에 적는다. (4) Features.md 5절의 "백테스트 실행기와 같다"는 글이 낡지 않게, 고칠 글을 보고에 적는다(그 파일은 네 범위 밖이면 리드가 고친다). (5) 실제 자료에서 052670은 긴 정지(620거래일) 중의 병합이 원주가와 수정주가 모두에 빠져 정지 앞보다 +15,285% 높게 끝난다. 이런 것을 이익으로 세지 않게, 40거래일을 넘는 정지를 사이에 두고 다섯 배 넘게 뛴 보유는 정지 앞의 값을 넘지 않게 자르고 결과에 드러낸다.
- 고칠 점: 앞서 낸 두 구간 시험의 고칠 점이며 폐지 셈보다 먼저 한다. (1) `--accept-survivors-only`로 돈 시험의 `policy_test.json`에 `EarlyData` 표시를 남긴다. 그런 시험을 근거로 `deploy-policy`를 부르면 거부한다(건너뛰는 인자는 두지 않는다). 상장폐지 종목까지 채운 자료로 다시 시험하면 된다고 까닭에 적는다. `deploy.json`의 `based_on`에도 앞 시험의 `EarlyData`를 적는다. 테스트를 더한다. (2) 앞 시험을 할 수 없으면(자료가 없거나 `--early-start`가 없음) 장부와 학습 앞에서 까닭과 함께 멈추고 홀드아웃 기회를 쓰지 않는다. 살아남은 종목뿐인 자료의 시험도 통과할 수 없으므로 홀드아웃 구간은 돌리지 않고, 앞 시험만 돌려 보는 인자(`--early-only`)를 둔다. 테스트를 더한다. (3) 문서에 둘을 적는다: 시험이 도중에 죽으면 그 설정은 그 분기에 다시 시험하지 못한다. 시험은 씨앗마다 자기 최선의 바퀴 수로 재고 운용 정책은 가운데 바퀴 수를 모든 씨앗에 쓴다.

### I74 → data

- 목표: 상장폐지 목록을 넣고 두 번째로 합칠 때도 표시와 자료가 늘 맞게 한다. 목록을 받아 두 번째로 합치기 전에 끝나야 한다.
- 범위: `src/roboframework/storage/backfill.py`, `storage/backfill_check.py`, `collector/backfill.py`와 그 테스트, Data.md 16절
- 완료 조건: (1) 합치기는 먼저 `survivors_only: true`로 쓰고, 원주가·수정주가·지수·진행을 모두 쓴 뒤 마지막에 사본의 표시로 바꾼다. 파일을 바꿔 넣는 자리마다 끊어, 폐지 종목이 없거나 일부인데 표시가 "다 있음"인 때가 없음을 테스트한다. 이미 "다 있음"인 폴더에 다시 합치는 때도 본다. (2) 합치기가 폐지 목록과 덮은 기간도 옮겨, 그 뒤 진짜 폴더에서 `stocks`를 돌려도 표시가 되돌아가지 않게 한다. (3) 이음매가 1%를 넘게 어긋나면 합치기도 쓰기 전에 멈춘다. 점검과 같은 상수를 쓴다. (4) 점검이 진짜 폴더에서 수정 기준이 바뀐 종목의 수를 미리 낸다. (5) 자료가 없는 `--source-dir`은 점검도 실패로 끝낸다. (6) 이미 옮긴 종목이 `EXCLUDED`가 되면 앞서 옮긴 2020년 앞의 자료도 지우거나 결과에 드러낸다. 하나로 정해 문서에 적는다. (7) 16.13의 "읽지도 옮기지도 않는다"를 "옮기지 않는다"로 고친다. (8) collector와 storage의 pytest를 지난다.
- 참고: 앞 판(점검 명령)은 커밋되었다. Data.md 16.6, 16.12, 16.13, Backtest.md 4.4.1(`check_early_days`는 표시만 본다)

### I55 → infra

- 목표: `setup.sh`가 비어 있는 설정 줄을 데이터 폴더처럼 제안하고 동의를 받아 채운다. 앱의 설치 화면이 같은 제안을 읽을 수 있게 한다. I53, I54를 함께 한다.
- 범위: `deploy/setup.sh`, 그 테스트, Deploy.md 9절
- 완료 조건: (1) I55: `ROBOFRAMEWORK_EXPERIMENTS_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`(저장소의 `private/experiments` 아래 지금 쓰는 자리), `ROBOFRAMEWORK_COLLECTION_USER`(`id -u`:`id -g`)가 비었으면 제안하고, 동의한 때만 `.env`에 더한다. 이미 있는 줄은 바꾸지 않고, 까닭 없이 줄의 차례나 다른 내용을 바꾸지 않으며, 권한 600을 지킨다. (2) I54: `--json`의 항목에 채울 줄을 문장이 아닌 필드(변수 이름, 값, 폴더를 만들어야 하는지)로 더한다. 있는 필드의 이름과 뜻은 그대로 두어 지금 앱이 깨지지 않는다. `.env`의 다른 값(키)은 내보내지 않는다. (3) I53: 9.4절의 동의 답을 스크립트가 받는 것과 맞춘다. (4) 경우마다 테스트를 더하고 services의 pytest와 `bash -n`을 지난다. (5) 진짜 `.env`와 `private/`는 읽거나 바꾸지 않고 임시 폴더로 시험한다.
- 참고: Deploy.md 9, 9.4, 10.2. 자리를 찾는 원칙은 E528(저장소의 위치에서 절대 경로를 제안하고 동의를 받아 적음)이다.
- 고칠 점: (1) 채울 이름의 줄이 둘 이상이거나 `NAME =`, `NAME:`처럼 스크립트가 읽지 못하는 모양으로 있으면 그 이름은 제안하지 않고, 사람이 줄을 하나로 고치라고 알린다(값은 보이지 않는다). 데이터 폴더에도 같이 쓴다. (2) Deploy.md 9.4의 "읽을 때 쓰는 마지막 줄" 문장을 이 규칙과 `uv`(첫 줄)·Compose(마지막 줄)의 차이로 고친다. (3) 평가자가 찾은 네 모양(`NAME = 값`, `NAME: 값`, 값이 있는 줄 뒤의 빈 줄, 빈 줄 둘)을 테스트한다. (4) `.env`가 심볼릭 링크면 제안하지 않고 까닭을 알린다.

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
