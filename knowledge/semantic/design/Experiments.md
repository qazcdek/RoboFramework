# 실험 실행기 설계

이 문서는 모델 실험을 돌리고 기록하는 `roboframework.experiments`의 상세 설계다. 실험 파일의 모양과 실험 틀 전체의 이유는 [투자 모델 설계 11절](Models.md#11-실험과-자기-개선)에, 학습·백테스트·채점과 연구 설정은 [백테스트 설계](Backtest.md#63-run_walk_forward)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 이 패키지는 실행과 기록만 한다. 학습과 채점은 `roboframework.backtest`가, 실험과 모델은 `roboframework.models`가 맡는다. 다른 패키지는 이 패키지를 가져오지 않는다.
- 시도는 모두 남긴다. 학습하기 **전에** 적고, 지우는 기능을 두지 않는다. 실패했거나 중간에 멈춘 시도도 횟수에 든다.
- 실험마다 새 프로세스에서 돈다. 앞 실험의 부품이 메모리에 남긴 값이 다음 실험에 쓰이지 않게 하기 위해서다. 파일과 네트워크를 막는 격리는 M5-T2가 맡는다.
- 홀드아웃은 다루지 않는다. 열린 구간의 결과만 적고, 홀드아웃 평가를 시작하는 길도 없다([백테스트 설계](Backtest.md#7-홀드아웃-잠금)). 홀드아웃 평가도 실험처럼 모델마다 새 프로세스에서 할 수 있다([백테스트 설계 7.3](Backtest.md#73-새-프로세스에서-평가하기)).

## 2. 패키지 구조

패키지 루트는 [roboframework.experiments](../../../src/roboframework/experiments/__init__.py)다.

```text
src/roboframework/experiments/
├── __init__.py   # 공개 심볼을 다시 내보냄
├── __main__.py   # python -m roboframework.experiments 진입점
├── summary.py    # 워크포워드 결과를 JSON으로 적을 값으로 줄이기
├── journal.py    # 시도 기록
├── prediction_file.py  # 예측 표 파일의 쓰기와 읽기
├── combination.py      # 예측을 합칠 시도를 고르고 검사하기
├── portfolio_choice.py # 전략 파일과 전략 시도의 이름
├── screening.py        # 알파 검사의 요청 파일과 검사 기록
├── input_gaps.py       # 새 자료의 입력이 빈 비율을 재는 명령
├── allocation.py       # 운용 설정 파일과 운용 시도의 이름, 깎은 평균
├── targets.py          # 모의 매매에 줄 그날의 목표 비중
├── live_allocation.py  # 그날 목표를 3층 운용 정책으로 정하는 계산
├── counted_run.py      # 확인과 2층의 잠근 시험이 함께 쓰는 것: 새 프로세스, 먼저 적고 재기, 쓰기 확인
├── locked_run.py       # 두 층의 잠근 시험이 함께 쓰는 것: 거절, 먼저 적고 재기, 관문 5, 장부의 칸
├── portfolio_holdout.py # 2층의 잠근 시험(관문 4)과 비용 견딤(관문 5)
├── prediction_holdout.py # 1층의 잠근 시험과 비용 견딤, 시도 33을 바꾸는 조건
├── portfolio_confirmation.py # 2층의 확인(관문 2·3)
├── exploration_run.py  # 탐색 자리에 세우고, 들이고, 정하고, 거두기
├── portfolio_cli.py    # confirm-portfolio, holdout-portfolio, exploration 명령과 표시를 새로 하기
├── prediction_cli.py   # save-model, holdout-prediction 명령
├── full_history.py     # 합격한 1층을 모든 날로 다시 배울 때의 자격, 두 길이의 견줌과 기록
├── cli_common.py       # 명령줄이 함께 쓰는 출력과 환경 변수
├── leak_ledger.py      # 확인이 새어 나간 횟수의 장부와 요약
├── agent_window.py     # 확인 명령을 모델 에이전트의 계산 창에 시작하지 않기
├── trade_gate.py       # 강화학습을 시작해도 되는지의 표시
├── gate1.py            # 에이전트가 읽는 1단계의 값과 휴장일에 다시 재는 셋
├── exploration.py      # 운용 설정의 탐색 자리와, 들어온 날부터만 맡기는 규칙
├── exploration_slot.py # 탐색 자리의 장부: 줄, 들어오고 나가기, 두 계좌의 차이
├── allocation_diagnosis.py # GRPO 기준값 진단을 나눠 돌리고 이어 가기
├── catalog.py          # 모델 관리 화면이 읽을 자료(읽기만 함)
├── candidates.py       # 세 층의 후보와 할 일, 남은 자리를 한눈에 보는 자료(읽기만 함)
├── bundle_returns.py   # 두 묶음의 같은 날 순수익을 견주고 답을 남기기
├── shadow_targets.py   # 쓰는 모델과 다시 배운 모델들을 같은 날에 굴려 비중만 적기
├── runner.py     # 새 프로세스에서 실험 하나 돌리기
└── cli.py        # 명령줄
```

## 3. 시도 기록

[roboframework.experiments.journal](../../../src/roboframework/experiments/journal.py)에 있다.

- [Proposal](../../../src/roboframework/experiments/journal.py#Proposal)`(*, experiment: Experiment | Combination | PortfolioTrial | AllocationTrial, reason: str, proposed_by: str, parent: str | None = None)`: 제안 하나. `experiment`는 실험이나 [예측을 합친 것](#52-예측-합치기), [전략 시도](#53-전략-견주기), [운용 시도](#55-운용-시도)(운용 시도 기록에만 적음)다. `reason`은 해 보는 이유, `parent`는 바탕이 된 실험 ID다. 이유와 제안한 쪽이 비었거나 `parent`가 64자 16진수가 아니면 `ValueError`다.
- [ExperimentJournal](../../../src/roboframework/experiments/journal.py#ExperimentJournal)`(directory)`는 시도마다 `<폴더>/<여섯 자리 번호>/`를 만든다. 번호는 1부터이고, 폴더를 "없을 때만 만들기"로 만들어 두 프로세스가 같은 번호를 쓰지 않는다.

| 파일 | 내용 |
| --- | --- |
| `proposal.json` | `format_version`, 실험과 실험 ID, `reason`, `parent`, `proposed_by`, `started_at`, 연구 설정과 그 `id`, `quarter`(홀드아웃 경계를 정하는 [분기](../../../src/roboframework/experiments/journal.py#quarter_at). 예: `2026Q4`). 학습 전에 쓴다. |
| `result.json` | `format_version`, `status`(`succeeded`, `failed`), `finished_at`, `seconds`(걸린 시간), `result`([4](#4-결과의-요약), 실패하면 `null`), `error`(오류 종류와 메시지, 성공하면 `null`) |

| `predictions.parquet` | 날마다의 예측과 실제([3.1](#31-예측-파일)). 성공한 시도에만 있다. `result.json`보다 먼저 쓴다. 이 파일이 생기기 전의 시도에는 없다. 전략 시도에는 없다. |
| `lines.jsonl` | 성공한 [전략 시도](#53-전략-견주기)의 [날마다의 줄](Backtest.md#613-포트폴리오의-날마다의-줄과-명세). 한 줄에 하루씩 JSON(키 순서를 맞춤)이다. `result.json`보다 먼저 쓴다. |

- `begin(proposal, settings, started_at) -> int`: 시도를 적고 번호를 준다.
- `add_file(number, name, document) -> bool`, `read_file(number, name) -> dict | None`: 시작한 시도의 폴더에 JSON 파일을 새로 더하고 읽는다([9.15](#915-에이전트가-읽는-1단계의-값)). 이미 있는 이름이면 고치지 않고 거짓을 돌려준다. 시도 폴더 밖이거나 시작하지 않은 시도면 `ValueError`, 깨진 파일이면 `StorageError`다. 더한 파일은 `Attempt`, 시도 횟수, 순위에 들지 않는다.
- `finish(number, *, finished_at, seconds, result=None, error=None) -> None`: 결과를 적는다. `result`와 `error` 가운데 하나만 준다. 시작하지 않았거나 이미 끝났으면 `ValueError`다.
- `save_predictions(number, predictions: PredictionTable, returns) -> None`: 시작했고 끝나지 않은 시도에 예측을 적는다. 아니면 `ValueError`다.
- `save_lines(number, lines) -> None`, `read_lines(number) -> tuple[dict, ...]`: 전략 시도의 날마다의 줄을 적고 읽는다. 적기는 `save_predictions`와 같이 시작했고 끝나지 않은 시도에만 한다. 읽기는 성공하지 않았거나 파일이 없으면 `ValueError`, 읽을 수 없으면 경로를 담은 `StorageError`다.
- `read_predictions(number) -> `[SavedPredictions](../../../src/roboframework/experiments/prediction_file.py#SavedPredictions): 성공한 시도의 예측. 성공하지 않았거나 파일이 없는 옛 시도면 `ValueError`다. 읽은 표의 지문이 `result.json`의 `prediction_fingerprint`와 다르거나 실제 수익률의 지문이 `return_fingerprint`와 다르면 바뀐 것이라 `StorageError`다. `return_fingerprint`를 적기 전의 시도는 실제를 확인할 수 없어 예측만 본다.
- `attempts() -> tuple[Attempt, ...]`: 번호 순서의 모든 시도. [Attempt](../../../src/roboframework/experiments/journal.py#Attempt)는 `number`, 위 두 파일의 값, `status`([AttemptStatus](../../../src/roboframework/experiments/journal.py#AttemptStatus). `unfinished`가 더 있다. 도는 중이거나 멈춘 것이다)를 가진다. `is_calibrated`는 [예측의 크기 맞추기](Models.md#14-예측의-크기-맞추기)를 켠 실험인지이고 합친 것이나 전략 시도면 `None`이다. `is_portfolio_trial`은 전략 시도이면, `is_allocation_trial`은 운용 시도이면 참이다(둘 다 `is_calibrated`가 `None`). `members`는 합친 시도들의 번호이고 실험이면 비어 있다. `predictions.parquet`은 여기서 읽지 않으므로, 그 파일이 없는 옛 시도도 그대로 읽는다. 읽을 수 없는 파일이 있으면 그 파일의 경로를 담은 `StorageError`다.
- `read(number) -> Attempt`: 번호의 시도.
- `count() -> int`: 시도 횟수. 제안을 적다가 멈춘 빈 폴더와 읽을 수 없는 것도 센다.
- `find_result(experiment_id, settings_id, quarter) -> Attempt | None`: 같은 실험을 같은 조건으로 이미 성공한 시도.

**서로 견줄 수 있는 결과.** 연구 설정의 `id`와 분기가 같은 것끼리만 견준다. 분기가 바뀌면 비교 기간의 날짜가 달라지기 때문이다.

- `ranking(settings_id, quarter) -> Ranking`: 견줄 수 있고 매매할 수 있는 성공한 시도(전략 시도는 `comparison`이 비어 서지 않는다)를 `adjusted_sharpe`가 큰 순서로 세운다. [Ranking](../../../src/roboframework/experiments/journal.py#Ranking)은 `attempts`, `trial_count`, `chance_threshold`와 속성 `devices_differ`다.
- 연구 설정의 판이 오르면 `id`가 달라져 순위는 새로 시작하지만, 시도 횟수는 폴더의 수라서 이어서 센다.
- 비용 모델의 종류(`"rate"`나 `"kis"`, E830)도 연구 설정에 든다([ResearchSettings](Backtest.md#65-researchsettings)). 실험, 전략 견주기, 운용 시도, 홀드아웃이 모두 연구 설정의 비용 모델을 쓰고, `"kis"`로 바꾸면 판이 4로 올라 순위를 새로 시작한다.
- 우연의 기준에 넣는 횟수 `trial_count`는 조건이 다른 것까지 **모든** 시도다. 앞 분기의 결과를 보고 고른 실험도 여러 번 해 본 것의 하나이고, 많이 셀수록 기준이 엄격해진다. 표준편차에는 견줄 수 있는 시도의 값만 쓴다.
- **장치.** 같은 실험도 학습한 장치가 다르면 모델이 조금 다를 수 있다([투자 모델 설계](Models.md#128-장치-선택)). 그래서 순위에서 빼지는 않고 보이게 한다. `Attempt.training_devices`와 `inference_devices`는 구간들이 쓴 장치의 이름을 겹치지 않게 모은 것이고, 순위에 든 시도들의 학습 장치나 예측 장치가 둘 이상이면 `devices_differ`가 참이다. 합친 시도는 합친 것들의 장치를 모두 모은다. 장치를 적기 전의 결과에는 이 값이 없고, 그때의 구조는 모두 CPU로만 돌았으므로 `cpu`로 읽는다.
- 기준은 시도가 늘면 올라가므로 파일에 적지 않고 볼 때마다 다시 계산한다.
- **2020년 앞의 날을 쓴 시도.** 결과에 `early_data`([EarlyData](Backtest.md#441-2020년-앞의-날)의 JSON)가 있는 시도는 기본 시세와 자료가 달라 서로 견줄 수 없다. 그래서 `ranking`과 `find_result`에 들지 않는다(매매의 목표도 고르지 않는다). 시도 횟수에는 든다. 기본 시세로 돈 결과에는 이 키가 없다. 표시가 다른 시도로 옮겨 가 사라지지 않도록, 표시된 시도는 [예측 합치기](#52-예측-합치기)의 구성원, [전략 시도](#53-전략-견주기)와 [운용 시도](#55-운용-시도)가 빌려 올 예측(합친 시도면 그 구성원도), `targets --attempt`([5.6](#56-그날의-목표-비중))로 쓰지 않는다. 1층에 합격한 시도를 [모든 날로 다시 배울 때](#562-모든-날로-다시-배운-모델)만 예외다. [refuse_early_data](../../../src/roboframework/experiments/journal.py#refuse_early_data)`(attempt, use)`가 까닭(표시가 있어 기본 자료와 다르므로 `--early-start` 없이 다시 돌리라는 것)을 적은 `ValueError`를 내고(시도로 세지 않음), `targets`는 같은 글([early_data_message](../../../src/roboframework/experiments/journal.py#early_data_message))로 `no_attempt` 거부를 한다. 표시는 시도를 시작할 때도 `proposal.json`의 `early_data`(`Proposal.early_data`)에 적어, 실패하거나 끊긴 시도에도 남는다(표시가 없는 시도의 파일에는 이 키가 없어 전과 같다). `Attempt.early_data`가 시작할 때나 결과에 적은 표시(없으면 `None`)다. 숙제의 "이미 해 본 실험"에서도 뺀다. 모델 관리 자료([5.7](#57-모델-관리-화면이-읽을-자료))는 항목마다 `early_data`를 낸다. `run --early-start`의 지수 검사는 그 첫날부터 본다.

### 3.1 예측 파일

`predictions.parquet`은 시도 하나의 [예측 표](Backtest.md#64-predictiontable)다. 예측을 합치거나 모델끼리 견줄 때 다시 학습하지 않으려고 남긴다(E439). [roboframework.experiments.prediction_file](../../../src/roboframework/experiments/prediction_file.py)의 [write_predictions](../../../src/roboframework/experiments/prediction_file.py#write_predictions)와 [read_predictions](../../../src/roboframework/experiments/prediction_file.py#read_predictions)가 쓰고 읽는다.

| 열 | 타입 | 뜻 |
| --- | --- | --- |
| `day` | date32 | 예측한 날 |
| `market`, `asset_class`, `symbol` | string | 종목 |
| `prediction` | float64 | 예측. 시도의 순위와 매매에 쓴 값 그대로다(무위험 수익률을 이미 뺐고, 크기를 맞추는 실험이면 맞춘 뒤의 값). |
| `actual_return` | float64, 없을 수 있음 | 그 실험의 예측 대상이 재는 방법으로 잰 실제 수익률. 열린 구간 안에서 정답이 나오지 않는 마지막 날들과, 첫 검증일 앞에 미리 고른 날은 그날의 모든 종목이 비어 있다. |
| `order_score` | float64 | [합친 예측](#52-예측-합치기)의 파일에만 있는 열. 고르는 [순서 점수](Backtest.md#64-predictiontable) |

- 검증 구간의 모든 날과, 검증 첫날에 [물려받을 고르는 날](Backtest.md#56-몫으로-나눈-매매)이 든다. 홀드아웃과 그 앞의 간격의 날은 없다.
- 스키마의 메타데이터 `roboframework`에 JSON으로 `format_version`(1), `prediction_name`, `empty_days`(종목군이 없던 날. 행이 없어 따로 적는다)를 둔다.
- 다 쓴 뒤 바꿔 넣는다. 읽을 수 없으면 경로를 담은 `StorageError`다. 한 날의 일부 종목만 실제가 비었거나 유한하지 않은 실제가 있어도 그렇다. 하루가 통째로 빈 것은 정답이 없는 날과 파일만으로는 구별되지 않아 [read_predictions](#3-시도-기록)가 지문으로 알아낸다.
- 크기는 200종목 × 900일(18만 행)에 약 3MB로 어림한다(재지 않았다).

## 4. 결과의 요약

[summarize](../../../src/roboframework/experiments/summary.py#summarize)`(result: WalkForwardResult) -> dict`는 [워크포워드 결과](Backtest.md#63-run_walk_forward)를 JSON에 적을 값으로 줄인다. 모듈은 [roboframework.experiments.summary](../../../src/roboframework/experiments/summary.py)다.

| 키 | 내용 |
| --- | --- |
| `split` | 홀드아웃 경계의 날짜와 간격 |
| `prediction_fingerprint` | 예측 표의 지문. 예측이 같은 두 실험을 알아보는 데 쓴다. |
| `return_fingerprint` | 예측 파일에 든 실제 수익률의 지문([fingerprint_returns](../../../src/roboframework/backtest/predictions.py#fingerprint_returns)). 날, 종목, 값의 SHA-256이고 종목이 없는 날은 넣지 않는다. |
| `comparison`, `whole` | 비교 기간과 검증 구간 전체: `start`, `end`, `adjusted_sharpe`, `choice_count`, `total_return`(비용을 뺀 수익), `gross_return`(빼기 전 수익), `annual_cost`([한 해 비용](Backtest.md#37-비용의-크기)), `blocked_buy_count`와 `blocked_sell_count`([상한가·하한가로 잠겨](Backtest.md#52-run_backtest) 못 사고 못 판 횟수. 몫마다 센다), `index_return`, `metrics`([성과 지표](Backtest.md#33-지표-정의) 전부. Sharpe, 정보비율, 최대 하락률, 회전율, 현금 비중 평균이 든다), `references`([견줄 기준](Backtest.md#68-견줄-기준) 셋의 같은 지표, 초과수익 상관, 막힌 횟수), `fills`(아래). 매매할 수 없으면 `null` |
| `folds` | 구간마다 네 날짜, `training_day_count`, `training`과 `validation`(순위 상관 평균 `rank_correlation`, 오차의 비 `error_ratio`, 치우침 `bias`, 고른 종목의 예상과 실제 평균과 그 차이 `selection`), `total_return`, `index_return`, `training_device`와 `inference_device`(학습하고 예측한 [장치](Models.md#128-장치-선택): 쓴 장치 `device`, 고른 값 `requested`, 까닭 `note`), `calibration`(예측의 크기를 맞춘 [값](Models.md#147-만드는-순서와-테스트) `market`과 `stock`, 검증 구간에서 잰 기울기 `slope`. 두 배율이 모두 0이면 `slope`만 `null`이고, 맞추지 않는 실험이면 전체가 `null`), `base_universe_share`와 `is_universe_changed`([기본 종목군과 겹치는 비율](Backtest.md#69-기본-종목군과-겹치는-비율)과, 2%를 넘게 바뀌었는지), `kelly`(고르는 날마다의 실제 주식 비중과 [켈리 참고 범위](Backtest.md#610-켈리-참고-범위)의 목록. 100%에서 자르기 전의 값은 `raw_lower`와 `raw_upper`이고 잴 수 없으면 `null`이며, I50 앞의 기록에는 이 두 칸이 없다. 크기를 맞추지 않는 실험이면 `null`) |

**체결 씨앗**(E799, [체결 모델](Backtest.md#521-체결-모델)). 연구 설정의 `fill_model`이 `open`이 아니면 백테스트를 체결 씨앗마다(`fill_seeds`, 기본 5) 돌린다. `comparison`과 `whole`의 `fills`는 `{"kind", "seeds", "adjusted_sharpe": {"values", "mean", "spread"}, "total_return": {…}}`(`values`는 씨앗 순, `spread`는 표본 표준편차)이고, `open`이면 `null`이다. **`adjusted_sharpe`는 씨앗마다의 값의 평균이고, 순위와 우연의 기준(`ranking`, `chance_threshold`)이 이 값을 쓴다.** 나머지 값은 첫 씨앗(0)의 실행의 것이다([PeriodResult](Backtest.md#63-run_walk_forward)). 체결 모델을 바꾸면 연구 설정의 `id`가 달라지므로 다른 기록의 순위이고, 모든 시도를 새로 센다.

**상장폐지된 보유**([Backtest 5.2.2](Backtest.md#522-상장폐지된-보유)). `comparison`과 `whole`(전략 시도의 `policy`와 `strategy`도)에는 그 기간의 백테스트에 있을 때만 `delisted`(현금이나 0이 된 보유마다 `instrument`, `day`, `last_traded`, `halted_days`, `quantity`, `price`, `value`, `is_zeroed`, `unpriced_day`), `capped`(긴 정지 뒤 가격을 자른 보유), `reappeared_count`(행이 다시 나와 폐지로 보지 않은 종목 수)가 더 든다. 없으면 키가 없어 그 전의 기록과 바이트까지 같다.

날마다의 예측은 [따로 파일](#31-예측-파일)로 둔다. 날마다의 매매는 적지 않는다. 예측과 시세로 다시 만들 수 있다.

[예측을 합친 것](#52-예측-합치기)의 결과는 [summarize_predictions](../../../src/roboframework/experiments/summary.py#summarize_predictions)`(run, predictions, returns)`가 같은 키로 줄이되 `folds`를 비우고, [실행기](#52-예측-합치기)가 아래 두 키를 더한다. `agreement`의 견준 값은 [summarize_agreement](../../../src/roboframework/experiments/summary.py#summarize_agreement)가 시도 번호를 붙여 옮기고, 합친 예측의 순위 상관은 실행기가 잰다.

| 키 | 내용 |
| --- | --- |
| `members` | 합친 시도마다 `number`, `experiment_id`, `training_devices`, `inference_devices` |
| `agreement` | 합치기 전에 [견준 값](Backtest.md#611-예측-합치기): `day_count`, `shared_universe`, `members`(시도마다 `number`와 맞춘 날의 `rank_correlation`), `pairs`(두 시도의 번호 `numbers`, `prediction_correlation`, `co_movement`), 그리고 합친 예측의 순서 점수로 잰 순위 상관 `combined_rank_correlation` |

[전략 시도](#53-전략-견주기)의 결과는 [summarize_strategies](../../../src/roboframework/experiments/summary.py#summarize_strategies)`(comparison, name)`가 줄인다. 순위에 서지 않으므로 `comparison`과 `whole`은 `null`, `folds`는 비어 있고, `split`과 아래 키를 둔다.

| 키 | 내용 |
| --- | --- |
| `strategies` | `comparison`과 `whole`(비교 기간과 검증 구간 전체)마다 `start`, `end`, 그리고 `policy`(지금 정책)와 `strategy`(그 전략)의 `adjusted_sharpe`, `total_return`(비용을 뺀 수익), `gross_return`, `annual_cost`([한 해 비용](Backtest.md#37-비용의-크기)), 막힌 횟수, `index_return`, `metrics`, `fills`(위와 같은 모양. `adjusted_sharpe`는 씨앗의 평균이고 나머지는 첫 씨앗의 것). 둘을 나란히 두어 비용을 뺀 수익과 한 해 비용으로 견준다. |
| `report`, `policy_report` | 검증 구간 전체의 마지막 날로 낸 그 전략과 지금 정책의 [명세](Backtest.md#613-포트폴리오의-날마다의-줄과-명세) |

## 5. 실행기

### 5.1 실험 하나 돌리기

[ExperimentRunner](../../../src/roboframework/experiments/runner.py#ExperimentRunner)`(*, journal, settings, load_data, clock=None, …)`은 실험을 하나씩 돌린다. 모듈은 [roboframework.experiments.runner](../../../src/roboframework/experiments/runner.py)다.

- `load_data: Callable[[], DailyMarketData]`는 새 프로세스 안에서 시세를 연다. 프로세스로 넘길 수 있어야 하므로 모듈의 함수나 `functools.partial`을 쓴다.
- `run(proposal) -> Attempt`:
  1. 예측의 크기를 맞추는지가 [연구 설정이 구조마다 정한 것](Backtest.md#65-researchsettings)과 다르면 `ValueError`다. 시도로 세지 않는다.
  2. 같은 실험을 같은 연구 설정과 분기에서 이미 성공했으면 돌리지 않고 그 시도를 준다. 실패했거나 끝나지 않은 것은 다시 돌린다.
  3. 실험이 지수 종가를 쓰면(`experiment.indexes`) 실행기를 만들 때 받은 `require_indexes`(지수 이름들을 받아 없으면 [MissingIndexError](Backtest.md#41-dailymarketdata)를 냄)로 저장소에 그 종가가 있는지 본다. 없으면 시도로 세지 않는다. 명령은 [require_stored_indexes](Backtest.md#44-storeddailymarketdata)를 넘긴다. `require_indexes`가 없으면 보지 않고, 없는 지수는 실험 프로세스 안에서 오류가 되어 실패한 시도로 남는다. `compare_calibration`과 [알파 검사](#54-알파-검사)도 시도나 검사를 적기 전에 같은 것을 본다.
  4. 실험의 구조가 쓸 [장치](Models.md#128-장치-선택)를 고를 수 있는지 본다. 사람이 고른 장치가 없거나, 환경 변수의 값이 틀렸거나, 장치를 물을 라이브러리를 열 수 없으면 `DeviceError`다. 실험이 아니라 설정이 틀린 것이라 시도로 세지 않는다. 세면 우연의 기준만 올라간다.
  5. 시도를 적는다.
  6. 새 프로세스(`spawn`)에서 시세를 열고 [run_walk_forward](Backtest.md#63-run_walk_forward)를 부른다. 경계를 정하는 날은 시도를 시작한 한국 날짜다.
  7. 성공하면 [예측](#31-예측-파일)을 먼저 적고, [1단계의 값](#915-에이전트가-읽는-1단계의-값)이 있으면 더한 뒤 결과를 적는다. 실패하면 오류를 적는다. 오류를 낸 실험은 `failed`이고, 예외를 내지 않고 시도를 돌려준다. 프로세스가 말없이 죽어도(메모리 부족 등) 종료 코드를 적고 `failed`다.
- `compare_calibration(proposal) -> `[CalibrationComparison](../../../src/roboframework/experiments/runner.py#CalibrationComparison): 실험 하나를 예측의 크기를 [맞춘 것과 맞추지 않은 것](Models.md#145-어디에-두고-어떻게-켜나)으로 돌려 견준다. 제안의 실험은 어느 쪽이어도 되고 나머지 하나를 만든다. 만들 수 없는 실험(매매할 수 없거나 학습 길이가 모자람)은 시도를 적기 전에 `ValueError`다. 연구 설정이 구조마다 켜고 끈 것은 여기서만 보지 않는다. 켤지를 정하려고 견주는 일이기 때문이다.
  1. 맞추지 않은 것, 맞춘 것의 순서로 저마다 새 프로세스에서 돌리고 시도를 적는다. 맞춘 것의 `parent`는 맞추지 않은 것의 실험 ID다. 앞의 것이 실패하면 뒤의 것은 돌리지 않는다.
  2. 같은 조건으로 이미 성공한 시도가 있으면 새 시도로 세지 않는다. 다만 지금의 시세와 코드로도 같은 예측이 나오는지 함께 보려고 다시 돌려 표를 얻는다. 다시 얻은 예측의 지문이 기록과 같은지 `plain_matches_record`와 `calibrated_matches_record`에 담는다. 거짓이면 그 사이에 시세, 씨앗, 장치 같은 것이 달라진 것이라, t값은 기록된 결과가 아니라 지금 얻은 예측의 것이다. 다시 돌리다 실패하거나, 두 번 여는 사이에 시세가 바뀌어 종목군이 다르면 `RuntimeError`다. 다시 부르면 된다.
  3. 두 예측 표와 실제로 t값(`t_value`)을 낸다. 1 이하이면 `passes`가 참이다. 맞춘 쪽이 뚜렷이 더 틀리지 않았다는 뜻이다. 한쪽이 실패하면 둘 다 `None`이다.
- 결과 파일은 부른 쪽 프로세스만 쓴다. 실험을 돌리는 프로세스는 요약한 값과 예측 표, 실제 수익률을 돌려준다.
- 사용자가 멈추면(`KeyboardInterrupt`) 실험의 프로세스를 끝내고 다시 올린다. 시도는 `unfinished`로 남는다.
- 부른 쪽 프로세스가 다른 까닭으로 끝나면(SIGTERM, SIGKILL) 실험의 프로세스가 그것을 알고 스스로 끝난다. 시도는 `unfinished`로 남는다. 다만 이 확인은 실험 프로세스 안의 스레드가 하므로, 부품이 Python의 잠금(GIL)을 놓지 않는 계산을 하는 동안에는 계속 돌 수 있다. XGBoost(CPU)는 계산하는 동안 잠금을 놓아 해당하지 않는다. 6초쯤 걸리는 학습 호출 하나의 도중에 부른 쪽을 SIGKILL로 끝내자 0.1초 안에 끝났다. GPU에서는 확인하지 못했다. 특히 SIGKILL은 부른 쪽이 정리할 틈이 없으니, 그 뒤에는 남은 프로세스가 없는지 본다. 모델을 두던 임시 폴더(`roboframework-models-…`)도 남을 수 있다.

### 5.2 예측 합치기

이미 성공한 시도 둘 이상의 예측을 [순위로 같은 무게로 합쳐](Backtest.md#611-예측-합치기) 시도 하나로 평가한다(E435). 학습하지 않고 모델을 읽지도 않는다. 예측 파일만 읽으므로 한 프로세스에 XGBoost와 PyTorch를 함께 올리는 일이 없다. 시도를 고르고 검사하는 일은 [roboframework.experiments.combination](../../../src/roboframework/experiments/combination.py)에 있다.

- [Combination](../../../src/roboframework/experiments/combination.py#Combination)`(*, members: Mapping[int, str])`은 합칠 시도의 번호와 실험 ID다. `id`는 합치는 방법과 그 판, 멤버의 실험 ID로 계산한 64자 16진수이고, 번호와 순서에는 달려 있지 않다. 둘보다 적거나 같은 실험이 겹치면 `ValueError`다. `proposal.json`의 `experiment`에는 `{"format": "roboframework.combination", "format_version": 1, "method": "mean_rank", "members": [{"number", "experiment_id"}, …]}`로 적는다.
- [load_members](../../../src/roboframework/experiments/combination.py#load_members)`(journal, numbers, settings, quarter) -> `[Members](../../../src/roboframework/experiments/combination.py#Members)가 시도를 읽고 검사한다. 다음 가운데 하나라도 어기면 `ValueError`이고 시도로 세지 않는다.
  - 성공한 시도이고, 연구 설정의 `id`와 분기가 지금과 같다.
  - 합친 것이나 전략 시도가 아니라 실험이다. 합친 것을 다시 합치면 무게가 같지 않게 된다.
  - 예측 대상(이름과 매개변수)이 모두 같고 매매할 수 있다. 들고 있는 기간이 다르면 하나의 매매로 평가할 수 없다.
  - 예측의 크기를 맞추는지가 연구 설정과 맞는다. `compare-calibration`이 남긴 다른 쪽은 합칠 수 없다.
- 합치기 전에 모델끼리 견주는 일은 `load_members`가 준 표와 실제를 [compare_predictions](Backtest.md#611-예측-합치기)에 넘긴다. 기록만 읽고 시세를 열지 않으며 시도로 세지 않는다.
- `combine(numbers, *, reason, proposed_by) -> Attempt`(실행기의 메서드): 합친 것을 시도 하나로 적고 새 프로세스에서 [run_predictions](Backtest.md#63-run_walk_forward)로 평가한다. 같은 실험들을 같은 조건으로 이미 합쳤으면 그 시도를 준다. 검증 구간의 첫날은 멤버들의 첫날 가운데 가장 늦은 날이다. 합친 예측도 파일로 남긴다.
- **시도로 센다.** 어느 모델을 합칠지 고르는 것도 여러 번 해 보는 것이기 때문이다. 순위에도 함께 선다.
- 홀드아웃에 닿지 않는다. 예측 파일에 홀드아웃의 날이 없고, 평가하는 쪽도 열린 구간의 시세만 본다. 합친 것을 홀드아웃에서 평가하는 길은 아직 없다.

### 5.3 전략 견주기

이미 성공한 시도 하나의 예측으로 지금 정책과 [포트폴리오 전략](Portfolio.md)들을 나란히 돌려 비용을 뺀 수익과 한 해 비용으로 견준다(`Portfolio.md` [8절](Portfolio.md#8-만드는-순서와-함께-고칠-곳)의 4). 학습하지 않고 모델을 읽지 않는다. 예측을 고정하므로 차이는 전략에서만 온다. 계산은 [compare_strategies](Backtest.md#612-전략-견주기)가 한다.

**전략 파일.** 실험 파일([투자 모델 설계](Models.md#112-실험-파일))은 모델의 것이라 키를 더하지 않고, 견줄 전략은 따로 적는다. [PortfolioChoice](../../../src/roboframework/experiments/portfolio_choice.py#PortfolioChoice)`(*, strategy, parameters={}, settings={})`이고 [read_choice](../../../src/roboframework/experiments/portfolio_choice.py#read_choice)`(path)`가 읽는다.

```json
{
  "format": "roboframework.portfolio-choice",
  "format_version": 1,
  "strategy": "cost_aware_top_equal",
  "parameters": {"slots": 20},
  "settings": {"rebalance": "band", "band_upper": 2.0}
}
```

| 키 | 내용 |
| --- | --- |
| `strategy` | `cost_aware_top_equal`([예측 상위 같은 비중](Portfolio.md#51-예측-상위-같은-비중)), `low_volatility`, `market_wide`, `forecast_size`, `top_inverse_volatility`([A. 예측 상위의 역변동성 비중](Portfolio.md#132-a-예측-상위의-역변동성-비중)), `low_beta`([G. 낮은 베타](Portfolio.md#133-g-낮은-베타)), `slow_trade`([C. 느린 옮김](Portfolio.md#131-c-느린-옮김)), `min_variance`([D. 최소분산](Portfolio.md#137-d-최소분산)) 가운데 하나. `slow_trade`는 연구 설정의 몫의 수와 관계없이 몫 하나로 날마다 고른다([Backtest.md 6.12](Backtest.md#612-전략-견주기)). |
| `parameters` | 만들 때 정하는 값. `slots`(정수, `market_wide`는 없음)와 `forecast_size`, `top_inverse_volatility`, `slow_trade`의 `cap`(소수의 문자열. 예: `"0.1"`). `min_variance`는 `slots`가 없고 `floor`와 `cap`(소수의 문자열, 기본 `"0.105"`와 `"0.25"`)이다. 주지 않으면 전략의 기본값이다. 예측 기간은 예측을 낸 실험에서 정한다. |
| `settings` | [하이퍼파라미터](Portfolio.md#25-하이퍼파라미터)의 값(`with_settings`). 주지 않은 것은 기본값이다. |

- 모르는 키, 빠진 키, 다른 판, 모르는 전략, 밝히지 않은 하이퍼파라미터, 틀린 값은 `ValueError`다. 만들 때 전략을 한 번 만들어 본다.
- `id`는 파일 내용(키 순서를 맞춘 JSON)의 SHA-256이다.
- `low_volatility`, `forecast_size`, `top_inverse_volatility`, `slow_trade`가 쓰는 통계량 `volatility_60d`와 `low_beta`가 쓰는 `beta_kospi200_252d`, `min_variance`가 쓰는 `return_path_252d`(252일의 일수익률 흐름)는 백테스트가 고르는 날까지의 시세(베타는 KOSPI200 종가도)로 계산해 넣는다([PortfolioModelStrategy](Backtest.md#57-portfoliomodelstrategy)). `forecast_size`는 크기를 맞춘 예측이 필요하다.
- 베타의 창은 253거래일, 일수익률 흐름의 창은 273거래일이다. 예측 실험의 통계량 창 한도(210일)는 받지 않는다(리드의 정함). 견주기의 시작일 앞에 그만큼의 거래일이 없으면 앞쪽 날이 모두 현금이 되므로 [compare_strategies](Backtest.md#612-전략-견주기)가 돌리기 전에 `ValueError`로 거부한다. 지금 운용 중인 전략 넷과 A, C는 기본 지표만 써서 이 검사를 받지 않고 이름과 결과, 시도의 ID가 그대로다.

**전략 시도.** [PortfolioTrial](../../../src/roboframework/experiments/portfolio_choice.py#PortfolioTrial)`(*, number, experiment_id, choice, rules_version=PORTFOLIO_RULES_VERSION)`는 예측을 빌려 온 시도의 번호와 실험 ID, 전략 파일, [2층 규칙의 판](Portfolio.md#36-2층-규칙의-판)이다. `id`는 실험 ID와 전략 파일의 `id`, 규칙의 판으로 계산하고 번호는 보지 않는다(E783). `proposal.json`의 `experiment`에는 `{"format": "roboframework.portfolio-trial", "format_version": 1, "predictions": {"number", "experiment_id"}, "choice": <전략 파일>, "rules_version": <판>}`로 적는다.

- **규칙의 판**(E783). 시도를 만들 때 models의 `PORTFOLIO_RULES_VERSION`(지금 2)을 넣는다. 규칙이 바뀌면 같은 예측과 전략 파일도 새 시도가 되고, 바뀌기 전의 시도는 다시 세지 않고 그대로 남는다. 판 1이면 ID를 이 칸이 생기기 전과 같은 식으로 계산하므로(판을 넣지 않음), 판이 없는 옛 기록은 판 1의 시도와 같은 ID다. 판 2부터는 `{"format", "predictions", "choice", "rules_version"}`의 SHA-256이다. ID에 넣을 내용은 [with_rules_version](../../../src/roboframework/experiments/portfolio_choice.py#with_rules_version)`(content, version)`이 만들고, 판은 1 이상의 정수여야 한다([require_rules_version](../../../src/roboframework/experiments/portfolio_choice.py#require_rules_version), 아니면 `ValueError`).
- 판이 없는 옛 기록은 [rules_version_of](../../../src/roboframework/experiments/portfolio_choice.py#rules_version_of)`(document)`가 1로 읽는다. 옛 기록을 지금(판 2) 같은 설정으로 다시 부르면 ID가 달라 새 시도가 생긴다. `ranking`은 전략 시도마다 `rules_version`을 보인다(실험과 합친 시도는 `null`). 시도 기록의 실험 칸이 전략 시도인지는 [is_trial_document](../../../src/roboframework/experiments/portfolio_choice.py#is_trial_document)가 가린다(`Attempt.is_portfolio_trial`).

**시도로 세는 규칙**

- **전략 파일 하나가 시도 하나다.** 전략과 하이퍼파라미터의 값을 검증 구간의 결과를 보고 고르면 그것도 여러 번 해 본 것이기 때문이다(`Portfolio.md` 8절). 값만 바꾼 파일도 따로 센다.
- 지금 정책은 세지 않는다. 고정된 기준으로 늘 함께 돌린다.
- 같은 예측(실험 ID)과 같은 전략 파일을 같은 연구 설정과 분기에서 이미 성공했으면 다시 세지 않고 그 시도를 준다.
- 모델의 실험과 같은 기록에 적어 순위의 `trial_count`(우연의 기준)에도 든다. 순위에는 서지 않는다.
- 아래는 시도를 적기 전에 `ValueError`이고 세지 않는다: 없는 번호, 성공하지 않은 시도, 연구 설정이나 분기가 다른 시도, 전략 시도, 매매할 수 없는 예측, 예측 파일이 없는 옛 시도, 전략 파일이 없거나 겹침, 크기를 맞춘 예측이 필요한데 맞추지 않은 예측, 백테스트가 계산할 수 없는 통계량을 밝힌 전략.

**실행** [compare_strategies](../../../src/roboframework/experiments/runner.py#ExperimentRunner.compare_strategies)`(number, choices, *, reason, proposed_by) -> tuple[Attempt, ...]`(실행기의 메서드)

1. 시도를 읽고 위대로 검사한다. 예측은 `read_predictions`로 읽는다. 예측 기간은 실험(합친 것이면 멤버의 실험)에서, 크기를 맞췄는지는 실험이 맞췄는지(합친 것이면 [멤버가 모두 맞췄는지](Portfolio.md#55-크기를-맞추지-않은-예측))로, 검증 구간의 첫날은 결과의 `whole.start`로 정한다. 예측한 날마다의 학습 마지막 날은 결과의 구간들에서 찾는다. 첫 검증일 앞의 날은 첫 구간의 것이고, 합친 것이면 멤버들 가운데 가장 늦은 것이다.
2. 새로 셀 전략마다 시도를 적는다. `parent`는 예측을 낸 실험 ID다.
3. 새 전략들을 한 번에 새 프로세스에서 돌린다. 경계를 정하는 날은 시작한 한국 날짜다. 명세의 `trial_count`는 시도를 적은 뒤의 전체 시도 수다. 예측 파일의 실제 수익률과 실험의 정답까지의 날 A를 함께 넘겨 명세의 예측 쪽 값을 잰다.
   - **고른 날(`chosen_on`).** 같은 만드는 법(포트폴리오 ID: 전략, 예측을 낸 실험, 예측 기간, 크기를 맞췄는지, 만들 때 정한 값, 밝힌 하이퍼파라미터. 하이퍼파라미터의 값은 들지 않음)의 전략 시도를 **처음 성공한 한국 날짜**다. 아직 없으면 이번 시도를 시작한 날이다. 그래서 처음 견준 때의 검증 구간은 모두 고르기 전이고, 뒤 분기에 다시 견줄 때 그 뒤의 날이 `after_choice`로 나뉜다. 사람이 따로 고르는 길이 생기면 그 날로 바꾼다(잠정).
4. 성공하면 시도마다 날마다의 줄을 적고 [결과](#4-결과의-요약)를 적는다. 실패하면 모두 같은 오류를 적는다.
5. 전략 파일의 순서대로 시도를 돌려준다(이미 있던 것 포함).

- 홀드아웃에 닿지 않는다. 예측 파일에 홀드아웃의 날이 없고 열린 구간의 시세만 본다.

### 5.4 알파 검사

알파를 실험에 넣기 전에 [검사](Models.md#13-알파의-검사와-알파-쌍)하고 기록한다(`Models.md` 13.5절, 13.7절의 순서 6). 계산은 [run_screening](Backtest.md#614-알파-검사의-기간과-입력)이 하고, 이 패키지는 요청과 기록, 서로 다른 후보의 수 M을 맡는다. [roboframework.experiments.screening](../../../src/roboframework/experiments/screening.py)에 있다.

**검사 파일** [ScreeningRequest](../../../src/roboframework/experiments/screening.py#ScreeningRequest)`(*, alphas: tuple[PartChoice, ...], target: PartChoice, make_pairs: bool = True)`, [read_request](../../../src/roboframework/experiments/screening.py#read_request)`(path)`.

```json
{
  "format": "roboframework.screening",
  "format_version": 1,
  "alphas": [{"name": "formula", "params": {"text": "rank(close / delay(close, 5))"}}],
  "target": {"name": "forward_return", "params": {"horizon_days": 20}},
  "make_pairs": true
}
```

- `alphas`는 실험 파일의 `features`와 같은 모양이고 [6.14의 조건](Backtest.md#614-알파-검사의-기간과-입력)을 지켜야 한다. 부품의 설정값은 실험과 같이 하나로 맞추고 정렬한다. `target`은 매매할 수 있는 예측 대상이다. 기본 지표 넷은 적지 않아도 늘 함께 검사한다. 가짜 알파 50개, 가짜 정답 40개, 씨앗 0은 정해 둔 값이다.
- 모르는 키, 빠진 키, 다른 판, 틀린 부품이나 값은 `ValueError`다.
- `id`는 요청과 검사의 판(`_REVISION`)의 SHA-256이다.
- `candidates()`는 검사가 시험할 모든 [ScreeningCandidate](../../../src/roboframework/experiments/screening.py#ScreeningCandidate)(`name`: 열 이름, `key`: 열쇠, `is_base`)다. 알파와 기본 지표, `make_pairs`가 참이면 그 모든 두 열(열 이름 순)마다 세 쌍 후보를 검사 도구와 같은 이름으로 낸다.

**후보의 열쇠.** 서로 다른 후보를 가른다. 알파는 맞춘 식(부품 이름과 설정값)과 예측 기간([feature_key](../../../src/roboframework/experiments/screening.py#feature_key)), 쌍은 부모 둘의 식(열 이름 순)과 모양, 예측 기간([pair_key](../../../src/roboframework/experiments/screening.py#pair_key))을 키 순서를 맞춘 JSON으로 적은 글이다.

**검사 기록** [ScreeningJournal](../../../src/roboframework/experiments/screening.py#ScreeningJournal)`(directory)`. 검사 하나가 `<폴더>/<여섯 자리 번호>/`이고, 번호를 정하는 방법은 [시도 기록](#3-시도-기록)과 같다. 지우는 기능은 없다.

| 파일 | 내용 |
| --- | --- |
| `proposal.json` | `format_version`, `request_id`, `request`(검사 파일), `candidates`(만든 쌍까지 모든 후보의 `name`, `key`, `is_base`), `references`(아래의 비교용 알파. 이 키가 생기기 전의 기록에는 없고 빈 목록으로 읽는다), `reason`, `proposed_by`, `started_at`, `settings_id`, `quarter`. **재기 전에** 쓴다. |
| `result.json` | `format_version`, `status`(`succeeded`, `failed`), `finished_at`, `seconds`, `result`(아래), `error` |

- `result`([summarize_screening](../../../src/roboframework/experiments/screening.py#summarize_screening)): `period`(`first_day`, `last_day`, `data_end`, `comparison_start`, `split`), 실제로 잰 `first_day`, `last_day`, `day_count`, `answer_days`, `candidates`(후보마다 `name`, `is_base`, `pair`(`first`, `second`, `form`, 두 기울기, `is_unstable`), `power`, `null_scale`, `persistence`, `adjusted_power`, `in_parents`), `comparisons`(짝마다 `first`, `second`, `value_correlation`, `power_correlation`, `twisted`, `overlaps`, `is_same`), `references`(비교용 알파마다 `name`, `columns`, `form`, `day_count`, `correlations`(후보 이름 → 값의 순위 상관, 계산할 수 없었으면 `null`), `is_computed`, `errors`(그 비교용 알파의 열 가운데 계산하지 못한 것의 열 이름 → 오류의 글, E764. 없으면 빈 사전). 이 키가 생기기 전의 결과에는 없고 빈 목록으로 읽는다). t값의 묶음은 `mean`, `t`, `day_count`, `effective_count`다. **M에 달린 기준은 적지 않는다.**
- 검사 기간은 `result`에 적는다. 기간을 정하려면 시세의 거래일이 필요한데 시세는 검사 프로세스에서만 연다. 재기 전에는 `quarter`와 `settings_id`가 기간을 정한다.
- `begin(request, settings, started_at, *, reason, proposed_by) -> int`, `finish(number, *, finished_at, seconds, result=None, error=None)`, `read(number) -> ScreeningAttempt`, `attempts()`, `count()`.
- [ScreeningAttempt](../../../src/roboframework/experiments/screening.py#ScreeningAttempt): 위 두 파일의 값과 `number`, `status`(끝나지 않았으면 `unfinished`).
- `tested_count()`가 **M**이다. 지금까지 적은 모든 검사(멈추거나 실패한 것 포함)의 후보 열쇠의 서로 다른 수다. 분기가 바뀌어도 0으로 돌리지 않는다.
- `screened_keys()`: 성공한 검사가 잰 후보의 열쇠.
- `find_result(request_id, settings_id, quarter)`: 같은 요청을 같은 연구 설정과 분기에서 이미 성공한 검사. 같은 후보를 같은 기간에 다시 검사하면 이것을 준다.
- 실험의 시도 수에는 더하지 않는다.

**실행** [screen](../../../src/roboframework/experiments/runner.py#ExperimentRunner.screen)`(request, *, reason, proposed_by, references=()) -> ScreeningAttempt`(실행기의 메서드). 실행기를 만들 때 `screenings: ScreeningJournal | None`을 받고, 없으면 `ValueError`다. `references`는 부르는 쪽이 주는 알파(`PartChoice`의 모음)이고 아래 3의 "준 비교용 알파"가 된다.

1. 같은 요청을 같은 조건에서 이미 성공했으면 그것을 준다.
2. 알파가 쓰는 지수의 종가가 저장소에 있는지 [5.1](#51-실험-하나-돌리기)의 `require_indexes`로 본다. 없으면 검사로 세지 않는다. 알파가 [시세 밖의 입력](Backtest.md#43-pastmarketdata)을 읽으면(Features.md 11.4의 새 자료 알파) 실행기를 만들 때 받은 `require_external`(입력 이름들을 받아 자료가 없으면 `ValueError`를 냄)로 그 자료가 있는지 본다. 없으면 검사로 세지 않는다. 명령은 [require_stored_external](Backtest.md#43-pastmarketdata)을 넘긴다. `require_external`이 없으면 보지 않고, 없는 자료는 검사 프로세스 안에서 오류가 되어 실패한 검사로 남는다(M에 든다). 준 비교용 알파가 읽는 입력은 여기서 보지 않는다(없으면 그 알파만 계산할 수 없는 것으로 남는다).
3. **비교용 알파**를 정한다(E744, E752). 지금의 약한 알파 풀(`pool()`)의 알파마다 [reference_definitions](../../../src/roboframework/experiments/screening.py#ScreeningJournal.reference_definitions)`()`가 그 알파를 처음 넣은 검사의 기록에서 정의를 찾는다: 알파 하나면 그 열과 식(검사 파일의 알파나 기본 지표), 쌍이면 부모 두 열과 그 식, 모양이다. 정의는 `name`(풀의 이름), `key`, `screening`(넣은 검사의 번호), `columns`, `form`, `features`(계산할 식의 목록)이고 검사 기록의 `references`에 적는다. 이름이 겹치면(예측 기간이 다른 같은 열 이름) 풀에 먼저 든 것을 둔다. 새 프로세스는 [reference_inputs](../../../src/roboframework/experiments/screening.py#reference_inputs)`(definitions)`로 정의를 models의 `ReferenceAlpha`와 계산할 식(`PartChoice`, 겹치지 않게)으로 바꾼다.
   - **준 비교용 알파**(Features.md [11.5](Features.md#115-시험의-차례)의 3, [12.5](Features.md#125-시험의-차례)). 종목군이 달라 요청을 나눈 검사들(새 자료와 분기 재무, 빈 비율이 커서 따로 재는 알파와 나머지)이 서로의 알파와 지금 모델의 통계량(기본11)과의 겹침을 재려면, 풀에 들지 않은 알파도 비교용 알파로 줄 수 있어야 한다. `screen`의 `references`로 준 알파를 [given_references](../../../src/roboframework/experiments/screening.py#given_references)`(choices, horizon_days)`가 풀의 것과 같은 모양의 정의로 바꾼다: `name`과 `columns`는 그 알파의 열 이름, `key`는 후보 열쇠, `form`은 `null`, `screening`은 `null`, 그리고 `given: true`다. 종목마다의 숫자가 아닌 통계량이면 `ValueError`, `PartChoice`가 아니면 `TypeError`이고, 열 이름이 겹치면 앞의 것을 둔다. [merge_references](../../../src/roboframework/experiments/screening.py#merge_references)`(pool, given, request)`가 풀의 정의 뒤에 준 것을 더하되, 풀의 것과 이름이 같거나 이 요청의 후보(알파, 기본 지표)인 것은 더하지 않는다(후보끼리는 검사 2가 잰다).
   - 준 비교용 알파는 **겹침만 잰다.** 풀에 든 알파가 아니므로 풀의 판정(`explore`)에서 "이미 받은 것"으로 치지 않는다. 그렇게 치면 서로를 준 두 요청의 겹치는 알파가 둘 다 빠진다. 잰 상관은 `result.references`에 풀의 것과 같이 남고, 읽는 쪽(사람, 다음 분기의 계획)이 본다. 두 요청의 알파가 둘 다 풀에 들고 서로 겹치면, 뒤에 판정한 검사가 앞 검사의 풀 알파를 비교용 알파로 받지 않았으므로(같은 때 돌렸다) 둘 다 풀에 남는다. 그 겹침은 `result.references`의 상관으로만 보인다. 이 한계를 결과를 읽을 때 적는다.
4. 검사를 적는다.
5. 새 프로세스에서 시세를 열고 `run_screening`을 부른다. 경계를 정하는 날은 시작한 한국 날짜다. 비교용 알파는 [run_screening](Backtest.md#614-알파-검사의-기간과-입력)의 `references`로 넘긴다.
6. 결과나 오류를 적는다. 사용자가 멈추면 검사는 `unfinished`로 남고 M에 든다.

- 비교용 알파는 **후보가 아니다.** 풀에서 온 것도 준 것도 `candidates`에 들지 않으므로 M(`tested_count`), 판정(강한 알파, FDR), 탐색에 들지 않는다. 같은 요청을 다시 검사하면(1) 앞 결과를 주므로, 비교용 알파는 처음 잰 때의 풀로 정해진다.

**기준과 표시.** 볼 때마다 지금의 M으로 다시 계산한다.

- **두 단계 판정**(E730, [투자 모델 설계 13.12](Models.md#1312-두-단계-판정)). **강한 알파**는 판정의 t값(기본 지표가 아니면 기본 지표를 뺀 예측력, 기본 지표는 참고로 예측력)이 `null_scale × z(M)`을 넘은 것이다. **약한 알파 풀**은 기본 지표를 뺀 예측력으로 BH FDR q ≤ 0.2를 통과하고, 이미 풀에 있는 알파와 값의 순위 상관 |ρ| < 0.7이며, 검사 기간의 앞뒤 두 쪽의 방향이 같은 알파다(models의 `weak_pool`). 약한 알파 하나만으로는 근거가 아니고, 쓸모는 모델 실험(시도로 셈)과 홀드아웃이 판정한다.
- [judge](../../../src/roboframework/experiments/screening.py#judge)`(result, tested)`: 후보마다 `t`(판정의 t값, 없으면 `null`), `power_t`(예측력의 t값), `p_value`, `required_t`(`null_scale × z(M)`), `strong`(강한 알파인지), `passes`(`strong`과 같음, 예전 이름). 넘지 못해도 "우연으로도 설명된다"는 표시일 뿐이다.
- [rebuild_screening](../../../src/roboframework/experiments/screening.py#rebuild_screening)`(result) -> Screening`: 기록한 결과에서 판정에 쓰는 값(예측력, 기본 지표를 뺀 예측력과 그 앞뒤 두 쪽 `adjusted_halves`, 배율, 쌍의 모양, 값의 순위 상관, 비교용 알파와의 상관 `references`)으로 검사 결과를 다시 세운다. `references`가 없는 옛 결과는 비교용 알파 없이 세운다. 두 쪽을 적기 전의 결과는 그 값이 없어 풀에 들지 못한다. 그래서 검사 결과(`result.json`)의 후보마다 `adjusted_halves`(두 수의 목록이나 `null`)를 함께 적는다.
- **실험 결과의 "검사하지 않음".** [experiment_keys](../../../src/roboframework/experiments/screening.py#experiment_keys)`(experiment)`가 실험의 통계량마다 열쇠를 내고(맞추는 쌍은 부모의 식으로), `screened_keys()`에 없는 열 이름이 검사하지 않은 것이다. 기본 지표도 같다. 명령의 `run`과 `ranking`이 시도마다 `unscreened`와 M을 함께 보인다. 합친 시도와 전략 시도는 `unscreened`가 `null`이다.

**탐색(E684).** 문턱을 넘은 후보만 실험하면 문턱 근처의 알파를 영영 시험하지 않는다. 그래서 넘지 못한 알파 후보도 작은 확률로 골라 실험해 볼 목록을 낸다. 고르는 일은 models의 [explore_candidates](Models.md#139-탐색)`(screening, M, *, rate, seed)`가 하고(문턱을 넘은 후보와 기본 지표는 고르지 않음), 이 패키지는 씨앗을 정하고 고른 것을 기록한다.

- [exploration_seed](../../../src/roboframework/experiments/screening.py#exploration_seed)`(request_id, number)`: 씨앗은 요청 ID와 검사 번호의 SHA-256 앞 16자리(16진수)다. 같은 검사는 다시 보아도 같은 씨앗이다.
- [explore](../../../src/roboframework/experiments/screening.py#explore)`(result, tested, *, rate, seed, pool=None)`: 기록한 검사 결과를 다시 세워 `explore_candidates`를 부른다. 탐색은 **강한 알파도 풀도 아닌** 후보(기본 지표와 부모에 든 쌍도 뺌)에서 고른다. `pool`은 풀에 든 후보의 이름이다.
- `ScreeningJournal.explore(number, rate, chosen_at) -> dict`: 성공한 검사를 판정하고 확률 `rate`(0 이상 1 이하, 아니면 `ValueError`)로 탐색해 `explorations.json`에 더한다. 기록 하나는 `rate`, `seed`, `tested_count`(판정한 때의 M), `strong`(강한 알파의 이름, 기본 지표는 뺌), `pool`(이 검사가 풀에 더한 이름, 판정의 t값이 큰 순서), `uncomputed_references`(계산할 수 없던 비교용 알파의 이름. 이 키가 생기기 전의 기록에는 없음), `explored`(고른 후보의 이름, 검사 결과의 후보 순서), `chosen_at`이다. **판정(`tested_count`, `strong`, `pool`)은 그 검사를 처음 판정할 때 한 번 정하고**, 다른 확률로 다시 부르면 그 판정을 그대로 쓰며 탐색만 새로 고른다. 같은 확률로 이미 골랐으면 그 기록을 준다. M은 볼 때마다 늘어 판정이 바뀔 수 있으므로 처음 판정한 때의 것을 그대로 쓴다. 풀에 더하는 것은 번호가 앞선 검사들이 쌓은 풀의 알파를 이미 풀에 있는 것으로 넘겨 겹침을 보고(같은 검사에 함께 있는 짝은 검사 2의 상관으로, 다른 검사에서 풀에 든 알파는 이 검사의 비교용 알파의 상관으로 본다), 이미 풀에 있는 알파(같은 열쇠)는 다시 넣지 않는다. **계산할 수 없던 비교용 알파**(`is_computed`가 거짓: 자료가 모자라거나 식을 계산할 수 없음)와의 겹침은 모르므로 후보를 풀에 넣고(사용자 결정 E752), 그 이름을 기록의 `uncomputed_references`에 남긴다. 비교용 알파가 없는 옛 검사의 기록에서는 같은 검사의 짝만 본다. 성공하지 않은 검사면 `ValueError`다.
- `pool() -> tuple[dict, ...]`: **약한 알파 풀.** 검사 번호 순서로 각 검사의 첫 기록의 `pool`을 쌓은 것이다. 하나는 `name`(열 이름), `key`(후보 열쇠), `screening`(검사 번호), `t`(기본 지표를 뺀 예측력의 t값), `tested_count`이고, 같은 열쇠는 처음 들어온 것 하나만 둔다. 따로 파일을 두지 않고 검사 기록의 `explorations.json`에서 다시 만든다.
- `explorations(number)`: 그 검사의 탐색 기록들(고른 순서). `explored_keys()`: 모든 검사, 모든 확률의 탐색 기록에서 고른 후보의 열쇠.
- 탐색으로 고른 것도 M과 시도 수에서 빼지 않는다. 고른 알파로 실험하면 보통의 시도로 센다.
- **실험 결과의 "탐색".** 실험의 통계량 가운데 열쇠가 `explored_keys()`에 있는 열 이름을 `run`과 `ranking`이 시도마다 `explored`로 보인다(합친 시도와 전략 시도는 `null`). 탐색으로 고른 알파를 쓴 시도를 알아보기 위해서다.

| 파일 | 내용 |
| --- | --- |
| `explorations.json` | `format_version`, `explorations`(위의 기록들). 검사가 성공한 뒤 처음 탐색할 때 생긴다. 고칠 때는 목록 전체를 바꿔 쓴다. |

#### 5.4.1 새 자료의 입력이 빈 비율

시세 밖의 자료로 만든 알파를 검사에 올리기 앞에 부른다([Features.md 11.5](Features.md#115-시험의-차례)의 3). 재는 것은 [backtest](Backtest.md#620-시세-밖의-입력이-빈-비율)가 하고, 여기는 명령과 알파의 이름이다. [roboframework.experiments.input_gaps](../../../src/roboframework/experiments/input_gaps.py)([main](../../../src/roboframework/experiments/input_gaps.py#main))에 있다.

```text
python -m roboframework.experiments.input_gaps --data-dir <시세 폴더> --start <YYYY-MM-DD> --end <YYYY-MM-DD> [--accept-survivors-only] [--daily]
```

- 검사 번호를 받지 않고 시험한 수 M에 들지 않는다. 앞으로의 수익률을 보지 않으며, 기록과 장부를 만들지 않는다. 그래서 검사 기록 폴더를 받지 않는 따로 부르는 명령이다.
- 결과는 표준 출력의 JSON 하나([gap_document](../../../src/roboframework/experiments/input_gaps.py#gap_document))이고 진행은 표준 오류에 적는다. 되면 0, 잴 수 없으면 까닭을 적고 2다.
- `inputs`는 입력마다 `share`(기간의 평균), `reasons`(까닭마다의 몫), `is_over_limit`, `delay_days`, `stocks_without_any_row`(줄이 한 번도 없던 종목의 수), `years`(해마다의 `share`와 `reasons`)다. `--daily`면 `days`(날마다의 비율)도 낸다.
- `stocks_without_security_group`은 증권그룹을 몰라 시세에서 빠진 주식의 수다. 0이 아니면 종목군이 진짜와 다를 수 있다.
- `inputs_over_limit`은 기간의 평균이 [MAX_GAP_SHARE](../../../src/roboframework/experiments/input_gaps.py#MAX_GAP_SHARE)(2%)보다 큰 입력이고, `alphas_to_measure_separately`는 그 입력을 하나라도 읽는 알파([new_data_catalog](Models.md#1310-숙제의-알파-후보)의 이름)와 까닭이 된 입력이다. 나머지는 `alphas_to_measure_together`다. 막은 알파(공매도 둘)는 어느 쪽에도 없다.
- **2%는 검사 기간의 평균으로 본다.** 그래서 판정에 쓸 때는 검사할 기간을 `--start`와 `--end`로 준다. 더 긴 기간으로 재면 판정이 달라질 수 있다.
- **입력이 빈 비율이지 알파가 빈 비율이 아니다.** 기간 연산자는 창의 3분의 2가 있으면 셈하므로, 하루 빈 입력으로 알파가 비지는 않는다.

### 5.5 운용 시도

[운용 층](Portfolio.md#11-운용-층)의 만드는 순서 3(`Portfolio.md` 11.9)이다. 이미 성공한 시도 하나의 예측으로 포트폴리오 여럿(예: 예측 상위, 저변동성, 시장 전체)을 한 계좌에서 [함께 굴리고](Backtest.md#615-여러-포트폴리오를-함께-굴리기), 운용 규칙의 결과를 **운용 시도 기록**(`allocations/`)에 남긴다(E726). 단순한 규칙 둘(`EqualWeightRule`, `InverseVolatilityRule`)과 순서 4의 강화학습(`grpo`, 아래 **GRPO 운용 시도**)을 같은 기록에 남긴다. 홀드아웃은 열지 않는다(E310. 운용 층의 홀드아웃 평가는 사용자가 고른 판 하나만 나중에, 순서 6). [roboframework.experiments.allocation](../../../src/roboframework/experiments/allocation.py)에 있다.

**운용 설정 파일.** [AllocationSetting](../../../src/roboframework/experiments/allocation.py#AllocationSetting)`(*, rule, values={}, portfolios, rebalance_days=5, settings_days=20, risk_aversion=2.0, seed=None)`이고 [read_setting](../../../src/roboframework/experiments/allocation.py#read_setting)`(path)`가 읽는다.

```json
{
  "format": "roboframework.allocation-setting",
  "format_version": 1,
  "rule": "inverse_volatility",
  "values": {"cash_share": "0"},
  "portfolios": {
    "top": {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": "cost_aware_top_equal", "parameters": {"slots": 20}, "settings": {}},
    "low_volatility": {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": "low_volatility", "parameters": {"slots": 20}, "settings": {}},
    "market_wide": {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": "market_wide", "parameters": {}, "settings": {}}
  },
  "rebalance_days": 5,
  "settings_days": 20,
  "risk_aversion": 2.0,
  "seed": null
}
```

| 키 | 내용 |
| --- | --- |
| `rule` | `equal_weight`([EqualWeightRule](Portfolio.md#113-단순한-규칙-둘)), `inverse_volatility`([InverseVolatilityRule](Portfolio.md#113-단순한-규칙-둘)), `grpo`([GRPO 정책](Portfolio.md#1111-숫자-묶음과-정책의-코드)) 가운데 하나 |
| `values` | 규칙의 설정값(모두 문자열). 단순한 규칙 둘은 `cash_share`(소수, 0 이상 1 미만, 주지 않으면 `"0"`)만 받는다. `grpo`는 아래 표의 값을 받는다(11.6). |
| `portfolios` | 이름마다 [전략 파일](#53-전략-견주기)의 내용. 하나 이상. 이름은 결정을 돌려줄 때만 쓰고 규칙은 이름으로 판단하지 않는다. |
| `rebalance_days`, `settings_days`, `risk_aversion` | [run_allocation](Backtest.md#615-여러-포트폴리오를-함께-굴리기)의 비중을 다시 정하는 주기, 하이퍼파라미터를 바꿀 수 있는 주기, 보상의 γ |
| `seed` | 난수 씨앗(정수나 `null`). 단순한 규칙은 쓰지 않는다. **ID에 들지 않는다.** |

- 모르는 키, 빠진 키, 다른 판, 모르는 규칙, 규칙이 받지 않는 값, 틀린 전략 파일, 양의 정수가 아닌 주기는 `ValueError`다.
- `id`는 `seed`를 뺀 내용(키 순서를 맞춘 JSON)의 SHA-256이다(E726). `cash_share`는 `Decimal`의 정규형(`"0.10"`과 `"0.1"`은 같음)으로 적어 계산한다. 그래서 씨앗만 바꾼 설정은 같은 시도이고, 그룹의 크기나 안정화 값을 바꾸면 새 시도다.
- `build_rule()`이 단순한 규칙을 만든다. `grpo`는 학습해야 규칙이 되므로 `ValueError`이고, [grpo_settings](../../../src/roboframework/experiments/allocation.py#AllocationSetting.grpo_settings)`()`가 models의 `GrpoSettings`를, `rounds`가 바퀴 수를, `training_counts()`가 학습 고리와 워크포워드의 수(`rounds`, `episode_days`, `validation_days`, `validation_starts`, `patience`, `folds`)를 낸다.

`grpo`의 `values`(`Portfolio.md` 11.5의 권장 값이 기본값):

| 키 | 기본값 | 뜻 |
| --- | --- | --- |
| `group_size` | `"16"` | 그룹의 크기 G(2 이상의 정수) |
| `clip` | `"0.2"` | 잘라 내는 폭 ε(0과 1 사이) |
| `kl` | `"0.02"` | KL 계수 β |
| `entropy` | `"0.01"` | 엔트로피 계수 |
| `steps` | `"4"` | 그룹 하나의 경사 단계 수 |
| `learning_rate` | `"0.0003"` | Adam의 학습률 |
| `hidden` | `"32"` | 망의 너비 |
| `rounds` | `"50"` | 바퀴 수의 상한(일찍 멈출 수 있음) |
| `choose_settings` | `"false"` | 하이퍼파라미터 머리를 켤지(`"true"`, `"false"`) |
| `episode_days` | `"120"` | 바퀴마다 학습 구간에서 뽑는 에피소드의 거래일 수(E796) |
| `validation_days` | `"60"` | 학습 구간 끝에서 떼는 검증 구간의 거래일 수 |
| `validation_starts` | `"5"` | 검증 구간을 굴리는 시작 날의 수 |
| `patience` | `"10"` | 최선이 이만큼의 바퀴 동안 바뀌지 않으면 멈춤 |
| `folds` | `"3"` | 워크포워드 시험 구간의 수 |

- 수는 `Decimal`의 정규형으로 적고, 정수여야 하는 값(`group_size`, `steps`, `hidden`, `rounds`, `episode_days`, `validation_days`, `validation_starts`, `patience`, `folds`, 뒤의 다섯은 1 이상)이 정수가 아니거나 models의 검사를 어기면 `ValueError`다. 모두 ID에 든다. 씨앗(`seed`, `null`이면 0)은 들지 않는다.

**장기 보상과 학습 자료 늘리기**(I74, [Backtest.md 6.15.3](Backtest.md#6153-장기-보상-기준값-후보와-진단)). `grpo`는 다음 값도 받는다. **기본값과 같으면 `values`에 적지 않는다.** 그래서 이 값을 쓰지 않는 옛 설정(운용 시도 3 등)의 내용과 `id`는 그대로이고, 기본값으로는 지금 학습과 똑같다.

| 키 | 기본값 | 뜻 |
| --- | --- | --- |
| `reward_days` | `"0"` | 보상 기간 H(거래일, 0 이상의 정수). 0이면 다음 결정 시점까지(지금 방식). 1 이상이면 조합마다 정한 뒤 그때의 정책으로 결정 시점마다 정하며 H거래일 이어 굴린다(학습 구간 끝을 넘지 않음). 날마다 정하려면 `rebalance_days`를 1로 둔다. |
| `discount` | `"1"` | 날마다의 할인 γ(0 초과 1 이하) |
| `baseline` | `"B0"` | 기준값 후보([TRAINING_BASELINES](Backtest.md#6153-장기-보상-기준값-후보와-진단): `B0`, `B3`, `B4_0.5`, `B4_1`, `B6`) |
| `premium_per_day` | `"0.0002"` | B3의 μ̂(하루) |
| `cash_low`, `cash_high` | `"0"`, `"0"` | 둘 다 0이 아니면 바퀴마다 시작 금액을 그 사이에서 로그 균등으로 뽑는다(0 < 낮은 값 ≤ 높은 값, 원) |
| `reward_scale` | `"1"` | 그룹의 모든 보상에 곱하는 수(0보다 큼). B1·B2(`advantage`가 `group_mean`, `leave_one_out`)는 어드밴티지가 보상 단위라 작으므로 이 값으로 키운다. 시도 설정에 적혀 남는다. |
| `advantage` | `"group_std"` | 어드밴티지의 방식(`group_std` B0, `group_mean` B1, `leave_one_out` B2). models의 `GrpoSettings.advantage`로 넘긴다. |
| `state_version` | `"1"` | 정책 입력의 상태 판(1, 2). models의 `GrpoSettings.state_version`으로 넘긴다. 2면 계좌가 계좌 금액, 실제 현금 비중, 못 산 비중을 채운다([Backtest.md 6.15.3](Backtest.md#6153-장기-보상-기준값-후보와-진단)). |
| `equity_low`, `equity_high` | `"0"`, `"0"` | 둘 다 0이 아니면 models의 `GrpoSettings.starting_equity`로 넘겨, 바퀴마다 계좌의 시작 금액을 그 사이에서 로그로 고르게 뽑아 만 원 단위로 내린다([Backtest.md 6.15.3](Backtest.md#6153-장기-보상-기준값-후보와-진단), I73). 원 단위의 정수이고 0 < 낮은 값 ≤ 높은 값이며, `state_version`이 2여야 한다. `cash_low`, `cash_high`와 함께 주면 `ValueError`다. |

- [run_grpo_trial](../../../src/roboframework/experiments/grpo.py#run_grpo_trial)이 `reward_scale`부터 `cash_high`까지를 [train_allocation](Backtest.md#6152-grpo-학습-고리)의 `reward_scale`, `reward_days`, `discount`, `baseline`, `premium_per_day`, `cash_range`로 넘긴다. `training_counts()`와 따로 [AllocationSetting.long_reward](../../../src/roboframework/experiments/allocation.py#AllocationSetting.long_reward)`()`가 이 여섯을 파이썬 값(`dict`)으로 낸다. `advantage`, `state_version`과 `equity_low`·`equity_high`(`starting_equity`)는 `grpo_settings()`가 `GrpoSettings`에 넣으므로 정책 파일에도 남고, 정책을 읽을 때(`load_policy`) 설정과 같은지 견준다. 기본값이면 `GrpoSettings`도 전과 같아 운용 시도 3의 정책과 결정이 그대로다.
- 학습은 오래 걸리므로 리드가 커밋된 코드의 사본으로 뒤에서 돌린다. 학습의 씨앗을 여러 개 돌리려면 씨앗만 다른 설정으로 운용 시도를 따로 돌리되(씨앗은 ID에 들지 않으므로 다른 기록 폴더에), 프로세스마다 하나씩 띄운다. 한 시도 안의 바퀴는 정책을 차례로 갱신하므로 나누지 않는다.

**기준값 진단**(I74). [run_diagnosis](../../../src/roboframework/experiments/allocation_diagnosis.py#run_diagnosis)`(*, allocations, journal, settings, load_data, request, folder, workers=1, clock=None) -> dict`는 GRPO 운용 시도의 정책을 얼려 두고 [진단](Backtest.md#6153-장기-보상-기준값-후보와-진단)을 돈다. **운용 시도로 세지 않고**(운용 시도 기록에 적지 않음) 돌린 사실은 진단 폴더에 남긴다.

- [DiagnosisRequest](../../../src/roboframework/experiments/allocation_diagnosis.py#DiagnosisRequest)`(*, trial, episodes=8, horizons=(5, 20, 60), discount=1.0, premium_per_day=0.0002, cash_low=None, cash_high=None, episode_days=120, seed=0, rebalance_days=None)`. `rebalance_days`는 진단의 결정 주기이고 없으면 운용 설정의 값이다(1이면 날마다 정하는 학습의 신호를 잰다). `id`는 내용과 [에피소드 기록의 판](Backtest.md#6153-장기-보상-기준값-후보와-진단)의 SHA-256이라, 판이 바뀌면 다른 폴더에 쓴다.
- 정책은 [choose_policy](#561-3층-운용-정책으로-정하기)로 고른다(마지막 구간). 예측은 그 운용 시도가 빌려 온 예측 시도의 저장된 예측과 학습 마지막 날이고, 포트폴리오는 운용 설정의 것이다([make_allocation_specs](#55-운용-시도)). `settings`는 **그 운용 시도를 돌린 연구 설정**이어야 한다(`id`가 시도의 `settings_id`와 다르면 `ValueError`). 기간은 정책을 고른 구간의 학습 구간(결과의 `folds[…].training`)이고 시세는 그 끝까지만 본다. 홀드아웃과 검증·시험 구간은 보지 않는다(E310).
- **폴더** `<folder>/<요청 id 앞 12자>/`: `run.json`(요청, 운용 시도 번호, 정책의 구간과 지문, 시작 시각, 끝나면 끝난 시각), `episodes/<k>.json`(에피소드마다 [diagnose_episode](Backtest.md#6153-장기-보상-기준값-후보와-진단)의 값, 다 쓴 뒤 바꿔 넣음), `summary.json`([summarize_diagnosis](Backtest.md#6153-장기-보상-기준값-후보와-진단)의 값). 기본 `folder`는 `<기록 폴더>/../diagnoses`다.
- **나누기와 이어 가기.** 아직 파일이 없는 에피소드를 번호 순서로 `workers`개의 새 프로세스(`spawn`)에 돌려 가며(번호를 프로세스 수로 나눈 나머지) 나눈다. 프로세스마다 시세를 열고 정책을 읽는다. 에피소드는 서로 따로이고 씨앗이 번호로 정해지므로 결과는 프로세스 수와 관계없이 같다. 끊기면 같은 요청으로 다시 부르면 파일이 있는 에피소드는 건너뛴다. 요약은 모든 에피소드 파일을 번호 순서로 읽어 만든다. 프로세스가 실패하면 그 오류를 담은 `ValueError`이고 이미 쓴 에피소드는 남는다.
- **요약만 다시.** [summarize_folder](../../../src/roboframework/experiments/allocation_diagnosis.py#summarize_folder)`(folder, *, premium_per_day=None) -> dict`가 진단 폴더 하나(`<folder>/<요청 id 앞 12자>/`)의 에피소드 파일만 읽어 지금의 요약을 다시 계산한다(시세와 정책은 읽지 않고, 파일도 쓰지 않음). μ̂는 없으면 `run.json`의 값이다. 판 1의 폴더도 읽지만 그때의 `w_t`는 장 마감 비중이고, 요약의 `episode_version`이 1로 나온다.


**운용 시도.** [AllocationTrial](../../../src/roboframework/experiments/allocation.py#AllocationTrial)`(*, number, experiment_id, setting, rules_version=PORTFOLIO_RULES_VERSION, is_table=False)`은 예측을 빌려 온 시도의 번호와 실험 ID, 운용 설정, 2층 규칙의 판이다. `id`는 실험 ID와 설정의 `id`, 규칙의 판으로 계산하고 번호는 보지 않는다. 낸 쪽(`proposed_by`)이 [TABLE_PROPOSER](../../../src/roboframework/experiments/allocation.py#TABLE_PROPOSER)(`table`, 첫 분기의 숨긴 표)이면 `is_table`이 참이고, ID를 계산할 내용과 기록에 `"proposed_by": "table"`이 하나 더 든다. 그래서 에이전트가 숨긴 표와 같은 값을 내도 표의 결과를 바로 받지 않고 새로 돈다(거꾸로도 같음). 다른 쪽이 낸 시도는 아무것도 더하지 않아 앞의 모든 ID가 그대로다. 판을 넣는 법과 옛 기록(판 1)은 [5.3](#53-전략-견주기)의 전략 시도와 같다. 기록의 `experiment` 칸에는 `{"format": "roboframework.allocation-trial", "format_version": 1, "predictions": {"number", "experiment_id"}, "setting": <운용 설정>, "rules_version": <판>}`로 적는다. `allocations`는 시도마다 `rules_version`을 보인다(옛 기록은 1). 끝나지 않은 GRPO 시도는 ID가 같을 때만 찾으므로 **같은 판일 때만** 이어 간다. `Attempt.is_allocation_trial`이 이것을 가린다.

**기록과 세는 법**

- 운용 시도 기록은 [시도 기록](#3-시도-기록)과 같은 모양(`ExperimentJournal`)의 **다른 폴더**다(기본 `<기록 폴더>/../allocations`). 시도마다 `<폴더>/<여섯 자리 번호>/`에 `proposal.json`(돌리기 전에 씀), `lines.jsonl`(계좌의 날마다의 줄), `result.json`이 있다. GRPO 운용 시도에는 구간마다 `folds/<번호>/`의 `rounds.jsonl`(바퀴마다의 진행), `policy/`(최선 정책), `latest/`(이어 가기 위한 마지막 정책)가 더 있다. 실패하거나 멈춘 것도 남고 지우지 않는다.
- **운용 설정 하나가 시도 하나다**(11.6). 운용 시도 수 N은 이 폴더의 시도 수이고, **실험의 시도와 따로 센다**(실험의 `trial_count`와 우연의 기준에 들지 않는다).
- 같은 예측(실험 ID)과 같은 설정(ID)을 같은 연구 설정과 분기에서 이미 성공했으면 다시 세지 않고 그 시도를 준다.
- 아래는 시도를 적기 전에 `ValueError`이고 세지 않는다: [5.3](#53-전략-견주기)의 예측을 빌려 올 수 없는 시도(없는 번호, 성공하지 않음, 연구 설정이나 분기가 다름, 전략 시도, 매매할 수 없는 예측, 예측 파일이 없음), 크기를 맞춘 예측이 필요한데 맞추지 않은 예측, 백테스트가 계산할 수 없는 통계량을 밝힌 전략, 운용 시도 기록 폴더가 없는 실행기.

**실행** [allocate](../../../src/roboframework/experiments/runner.py#ExperimentRunner.allocate)`(number, setting, *, reason, proposed_by) -> Attempt`(실행기의 메서드)

1. 예측을 낸 시도를 [5.3](#53-전략-견주기)의 1과 같이 읽고 검사한다.
2. 운용 시도를 적는다. `parent`는 예측을 낸 실험 ID다.
3. 새 프로세스에서 [run_allocation](Backtest.md#615-여러-포트폴리오를-함께-굴리기)으로 검증 구간 전체(결과의 `whole.start`부터 열린 구간의 끝까지)를 돌린다. 시세는 [open_prediction_period](Backtest.md#63-run_walk_forward)로 열린 구간까지만 본다. 포트폴리오마다 [make_portfolio_strategies](Backtest.md#612-전략-견주기)로 몫을 나누고, 예측을 쓰는 전략에만 예측을 넘겨 전망과 놀람을 잰다. 명세의 만드는 법은 [make_recipe](Backtest.md#613-포트폴리오의-날마다의-줄과-명세), `trial_count`는 실험 기록의 시도 수, 날마다의 줄은 배우지 않은 날의 것만 쓴다(예측한 날마다의 학습 마지막 날과 A). 비용은 연구 설정의 것이고, 시장 상태의 지수는 KOSPI200이다(없으면 `None`). 포트폴리오의 명세는 [make_allocation_specs](../../../src/roboframework/experiments/runner.py#make_allocation_specs)`(setting, *, predictions, horizon_days, research, is_calibrated, experiment_id, trial_count, model_days, answer_days) -> list[PortfolioSpec]`이 만들고, [그날의 목표](#561-3층-운용-정책으로-정하기)도 같은 함수를 쓴다.
4. 성공하면 계좌의 날마다의 줄을 적고 결과를 적는다. 실패하면 오류를 적는다.

**GRPO 운용 시도**(`rule`이 `grpo`, `Portfolio.md` 11.4·11.5, [6.15.2](Backtest.md#6152-grpo-학습-고리)). 3을 다음으로 바꾼다. 홀드아웃은 열지 않는다(E310). 새 프로세스에서 [roboframework.experiments.grpo](../../../src/roboframework/experiments/grpo.py)의 [run_grpo_trial](../../../src/roboframework/experiments/grpo.py#run_grpo_trial)이 하고, [read_rounds](../../../src/roboframework/experiments/grpo.py#read_rounds)`(folder)`가 한 구간의 `rounds.jsonl`을 `TrainingRound`들로 읽는다.

**워크포워드 시험**(E796). `rounds.jsonl`과 정책은 구간마다 `folds/<구간 번호>/`에 둔다.

1. **기간을 나눈다.** 3층이 쓸 수 있는 기간은 검증 구간(결과의 `whole.start`부터 열린 구간의 끝까지, 배우지 않은 예측이 있는 날)이다. 그 마지막 `comparison_days`(연구 설정)일을 시간순으로 `folds`개의 **시험 구간**으로 나눈다(이어 붙고, 길이는 많아야 하루 다름). 간격 `g = max(20, 예측 기간)`거래일이다(`Portfolio.md` 11.4).
2. **구간 i.** 시험 구간의 첫날 앞에 `g`일을 띄우고, 그 앞의 `validation_days`일이 **검증 구간**, 다시 `g`일을 띄우고 그 앞의 `whole.start`부터가 **학습 구간**이다. 그래서 구간 i는 그 시험 구간 앞의 날만으로 배우고 고른다. 첫 구간의 학습 구간이 `2 × rebalance_days`일보다 짧거나 시험 구간이 하루보다 짧으면, 무엇이 모자란지 적은 `ValueError`로 실패한다.
3. **학습.** 구간마다 정책 `AllocationPolicy(grpo_settings(), seed=씨앗)`(씨앗은 설정의 것, `null`이면 0. 구간마다 같음)을 새로 만들고 [train_allocation](Backtest.md#6152-grpo-학습-고리)으로 학습·검증한다(시세는 검증 구간 끝까지만 보임).
4. **바퀴마다** `folds/<i>/rounds.jsonl`을 바꿔 쓰고, 그 바퀴의 정책을 `folds/<i>/latest/`에, 최선이면 `folds/<i>/policy/`에도 쓴다(`policy.json`, `weights.safetensors`). 정책을 먼저 쓰고 바퀴를 쓴다.
5. **시험.** 최선 정책의 `GrpoRule`, 처음 정책(같은 씨앗으로 새로 만든 것), `equal_weight`, `inverse_volatility`로 `whole.start`부터 시험 구간 끝까지 굴리고(시세도 거기까지만 봄), 시험 구간의 계좌의 줄만으로 보상을 잰다. 시험 구간의 상태도 그 앞의 날들로 만든 명세를 보므로 처음부터 이어 굴린다.
6. **이은 값.** 모든 시험 구간의 줄을 이어 [estimate_rewards](Backtest.md#615-여러-포트폴리오를-함께-굴리기)로 `reward`와 `net_return`의 평균과 오차를 잰다. √(2 ln N) 깎기(`deflate`)는 이 이은 값에 한다. `lines.jsonl`에는 GRPO의 이은 줄을 적는다.

- **결과의 `allocation`**: `rule`, `start`(첫 시험 구간의 첫날), `end`, `day_count`, `decision_count`(시험 구간 안의 결정 수의 합), `reward`, `net_return`(이은 값), `cost`, `cost_before_netting`, `saved_cost`(합), 마지막 날의 `weights`, `cash_weight`, 마지막 결정의 `market`. 계좌가 구간마다 따로라 이은 `metrics`와 `portfolios`는 `null`이고 구간마다 있다. 여기에 다음이 더 있다.
  - `training`: `seed`, `gap_days`, `fold_count`, `episode_days`, `validation_days`, `validation_starts`, `patience`.
  - `folds`: 구간마다 `number`, `seed`, `training`·`validation`·`test`(`start`, `end`), `round_count`, `best_round`(최선 바퀴의 값), `stopped_early`, `resumed_at`(이어 간 첫 바퀴, 없으면 `null`), `optimizer_restarted_at`(Adam의 상태 없이 이은 바퀴, 없으면 `null`), `rewards`(`grpo`, `initial_policy`, `equal_weight`, `inverse_volatility`마다 시험 구간의 `reward`, `net_return`), `metrics`(GRPO의 시험 구간 성과 지표), `portfolios`.
  - `baselines`: `initial_policy`, `equal_weight`, `inverse_volatility`마다 이은 `reward`, `net_return`.
  - **에이전트의 보기가 읽는 칸**(EngineAgents.md 18.11). 차이는 시험 구간의 날마다 보상의 차이이고 체결 씨앗이 여럿이면 날마다 씨앗으로 평균한다.
    - `excess_rule`: 단순한 규칙 둘 가운데 이은 차이의 t값(평균 ÷ 묶음 오차)이 작은 쪽. `mean_excess`, `excess_error`: 그 규칙과의 이은 차이의 평균과 `rebalance_days`일 묶음 오차.
    - `walk_forward`: 시험 구간마다 `start`, `end`, `excess_vs_rules`(`excess_rule`과의 차이의 평균), `excess_vs_equal`(`equal_weight`와의 차이의 평균).
    - `exploration`: `entropy_end`(마지막 시험 구간의 평균 배분의 엔트로피 ÷ ln(포트폴리오 수 + 1), 현금 포함), `width_ratio`(마지막 바퀴의 뽑는 폭 σ ÷ 처음 σ, 구간 가운데 가장 작은 것), `closed`(`width_ratio`가 0.1 아래). 새 포트폴리오에 맡긴 비율은 아직 재지 않아 `closed`에 들지 않는다.
    - `rounds_done`(구간마다 돈 바퀴의 합), `stopped_early`(한 구간이라도 일찍 멈췄으면 참), `proposed_by`(처음 낸 쪽).
    - `seed_spread`: 지금은 늘 `null`이다. 시도 하나가 씨앗 하나로 배우기 때문이다. 씨앗 셋을 함께 배우는 일(EngineAgents.md 18.8의 1)이 생기면 씨앗 사이의 표준편차를 적는다.
- **이어 가기.** 같은 예측과 설정, 같은 연구 설정과 분기의 **끝나지 않은** GRPO 운용 시도가 있으면 새로 적지 않고 그 시도에서 이어 간다(번호와 이유는 처음 것 그대로, 다시 세지 않음). 구간마다 `rounds.jsonl`과 `latest/`가 있으면 그 바퀴들과 마지막 정책으로 다음 바퀴부터 돈다(멈춤 조건을 이미 채운 구간은 더 돌지 않고 시험만 다시 한다). 최선은 바퀴의 `is_best`와 `policy/`로 이어진다. Adam의 상태도 잇는다(아래). 씨앗은 ID에 들지 않으므로 씨앗만 다른 설정도 같은 시도로 찾아지는데, **기록한 바퀴의 `seed`가 설정의 씨앗(`null`이면 0)과 다르면 이어 가지 않는다**: 새 프로세스를 띄우기 전에 [check_resumable](../../../src/roboframework/experiments/grpo.py#check_resumable)`(folder, seed)`가([fold_folder](../../../src/roboframework/experiments/grpo.py#fold_folder)`(folder, i)`의 구간마다 [require_same_seed](../../../src/roboframework/experiments/grpo.py#require_same_seed)`(rounds, seed)`로) `ValueError`로 멈추고 기록은 그대로 둔다(E769). [ExperimentJournal](../../../src/roboframework/experiments/journal.py#ExperimentJournal)의 `find_unfinished(experiment_id, settings_id, quarter)`와 `work_folder(number)`(끝나지 않은 시도의 폴더)를 쓴다. 끝난 시도의 폴더는 `finished_folder(number)`(끝나지 않았으면 `ValueError`)로 읽는다([5.6.1](#561-3층-운용-정책으로-정하기)).
- 정책을 만들고 배우는 일은 PyTorch가 있어야 한다(없으면 실패로 적는다). 프로세스 하나로 돌고, 그룹을 나누지 않는다.
- **시각에 멈추기**(`allocate --stop-at`). 걸음은 바퀴 하나나 시험 하나(체결 씨앗과 규칙마다)다. 걸음 앞마다, 어림한 시간만큼 뒤가 그 시각을 넘으면 [TrainingPaused](../../../src/roboframework/experiments/grpo.py#TrainingPaused)로 멈춘다. 바퀴의 어림은 마지막 세 바퀴 가운데 가장 긴 것, 시험의 어림은 이 실행에서 잰 가장 긴 시험(아직 없으면 바퀴의 어림)이다. 부른 뒤 첫 걸음은 시각이 이미 지났을 때만 시작하지 않으므로, 부를 때마다 적어도 한 걸음은 나아간다. 결과를 적지 않아 끝나지 않은 시도로 남고, 같은 명령이 위의 이어 가기로 잇는다. 단순한 규칙은 바퀴가 없어 이 값을 쓰지 않는다.
- **끝난 시험은 다시 굴리지 않는다.** 시험마다 `folds/<i>/`[TESTS_FOLDER](../../../src/roboframework/experiments/grpo.py#TESTS_FOLDER)`/<체결 씨앗의 차례>-<규칙>.json`에 시험 구간의 줄과 걸린 시간(첫 씨앗의 `grpo`는 구간의 결과도)을 적는다. 바퀴 수, 고른 정책의 SHA-256, 씨앗, 기간이 같을 때만 다시 쓴다.
- **끊어도 같은 학습.** 바퀴마다 `latest/`[STATE_FILE](../../../src/roboframework/experiments/grpo.py#STATE_FILE)(`training.safetensors`)에 가중치, Adam의 상태, 그 바퀴의 기록을 파일 하나로 **먼저** 쓴다. 그래서 몇 번을 끊었다 이어도 한 번에 돌린 것과 정책이 바이트까지 같다. 이 파일을 쓴 뒤 나머지(`latest/`, `policy/`, `rounds.jsonl`)를 쓰다가 죽었으면, 이을 때 그 바퀴를 다시 배우지 않고 나머지를 마저 쓴다. 이 파일이 없는 옛 시도는 정책만 잇고 Adam을 새로 시작하며, 그 바퀴 번호를 구간의 `optimizer_restarted_at`에 적는다.
- `Portfolio.md` 11.4와 다른 점: 11.4는 `T`를 옮겨 가며 여러 번 하고 비교 기간의 결과로 순위를 매긴다고 했다. 여기서는 비교 기간을 `folds`개의 시험 구간으로 나눠 구간마다 앞의 날로 배우고, 이은 값으로 잰다. 학습 구간 끝에 검증 구간을 따로 둔다.

**결과**([summarize_allocation](../../../src/roboframework/experiments/allocation.py#summarize_allocation)`(result, *, split, rule, block_days, since=None, annualization=252)`. `since`를 주면 그날부터의 줄과 결정만 쓰고, 성과 지표도 그 전날의 총자산과 지수를 처음 값으로 그날부터 다시 잰다). 순위에 서지 않으므로 `comparison`과 `whole`은 `null`, `folds`는 비고, `split`과 `allocation`이 있다.

| `allocation`의 키 | 값 |
| --- | --- |
| `rule`, `start`, `end`, `day_count`, `decision_count` | 규칙의 이름, 기간, 날 수, 결정 시점의 수 |
| `reward`, `net_return` | 계좌의 날마다의 보상(11.5)과 `수익률 − 무위험`의 `mean`과 `error`([estimate_rewards](Backtest.md#615-여러-포트폴리오를-함께-굴리기). `rebalance_days`일 묶음 오차) |
| `index_excess` | 계좌의 날마다 수익률 − 지수(배당을 뺀 코스피)의 그날 수익률의 `mean`과 `error`(`rebalance_days`일 묶음 오차. EngineAgents.md 18.3의 "지수보다"). [measure_index_excess](../../../src/roboframework/experiments/allocation.py#measure_index_excess)`(line_sets, data, *, block_days)`가 잰다. 지수의 하루 수익률은 바로 앞 거래일의 종가에서 그날 종가까지다. 체결 씨앗이 여럿이면 날마다 씨앗으로 평균한 차이로 잰다. GRPO는 이은 시험 구간의 줄로 잰다. 이 칸이 생기기 전의 시도에는 없고 채우지 않는다. 시도의 ID에 들지 않는다 |
| `metrics` | 계좌의 [성과 지표](Backtest.md#3-성과-지표) |
| `cost`, `cost_before_netting`, `saved_cost` | 기간 전체의 계좌의 실제 비용, 지우기 전의 비용, 아낀 비용(`Decimal`의 문자열) |
| `weights`, `cash_weight` | 마지막 날의 맡긴 비중과 현금 비중 |
| `market` | 마지막 결정 시점의 시장 상태 셋 |
| `portfolios` | 포트폴리오마다 모의 계좌의 성과 지표(`metrics`) |
| `fills` | 체결 씨앗이 여럿이면 `{"kind", "seeds", "reward": {"values", "mean", "spread"}, "net_return": {…}}`(씨앗마다의 평균값들), `open`이면 `null` |

- **체결 씨앗**(E799). 연구 설정의 체결 모델이 `open`이 아니면 운용 시도를 씨앗마다 굴린다(`run_allocation`의 `fill`). `reward`와 `net_return`의 `mean`은 씨앗마다의 평균의 평균이고, `error`와 나머지 값(`metrics`, 비용, 비중, 줄)은 첫 씨앗의 것이다. 깎은 평균은 이 `mean`과 `error`로 잰다. GRPO 운용 시도는 학습과 검증을 첫 씨앗으로 하고(학습의 바퀴마다 씨앗은 [6.15.2](Backtest.md#6152-grpo-학습-고리)대로 바뀐다), 시험만 씨앗마다 굴린다. 이은 값과 `baselines`는 씨앗의 평균, 구간마다의 `rewards`와 `metrics`는 첫 씨앗의 것이다.

계좌의 줄(`lines.jsonl`)은 [AccountLine](Backtest.md#615-여러-포트폴리오를-함께-굴리기)의 필드이고 금액과 비중은 `Decimal`의 문자열이다.

**깎은 평균**(11.3, 11.6). 운용 시도를 볼 때마다 지금의 N으로 [deflate](../../../src/roboframework/experiments/allocation.py#deflate)`(mean, error, count)`를 계산해 함께 보인다. 파일에는 적지 않는다(N이 늘면 바뀌므로). 세 경우는 [11.5](Portfolio.md#115-강화학습)의 학습 자료 1과 같다: 평균이 0 이하면 그대로, `평균 − 오차 × √(2 ln N)`이 양수면 그 값, 평균은 양수인데 그 값이 0 이하면 0이다. N이 1이면 깎지 않는다. 오차를 모르면 `null`이다. 보상과 `net_return`에 함께 적용한다.

#### 5.5.1 두 구간 시험과 운용할 정책

GRPO 운용 정책 하나를 학습 구간의 **앞**(2020년)과 **뒤**(잠근 최근 구간, 홀드아웃) 두 곳에서 따로 시험하고(I74), 두 시험을 통과한 설정 그대로 모든 구간으로 다시 배워 운용할 정책을 만든다. 기간과 검사, 구간의 성적은 [Backtest.md 6.15.4](Backtest.md#6154-두-구간-시험의-기간과-성적)다. [roboframework.experiments.policy_test](../../../src/roboframework/experiments/policy_test.py)에 있다. 운용 시도로 세지 않는다(운용 시도 기록에 적지 않음). 뒤 시험은 [홀드아웃 장부](Backtest.md#71-시도-장부)의 한 번으로 센다.

**요청.** [PolicyTestRequest](../../../src/roboframework/experiments/policy_test.py#PolicyTestRequest)`(*, setting, seed_count=DEFAULT_SEED_COUNT)`. `setting`은 `grpo` 운용 설정이어야 하고(아니면 `ValueError`), [DEFAULT_SEED_COUNT](../../../src/roboframework/experiments/policy_test.py#DEFAULT_SEED_COUNT)는 3이다. `seeds`는 설정의 씨앗(`null`이면 0)부터 `seed_count`개, `id(experiment_id, settings_id)`는 설정의 `id`, 씨앗들, 예측을 낸 실험, 연구 설정의 SHA-256이다.

**두 구간 시험** [run_policy_test](../../../src/roboframework/experiments/policy_test.py#run_policy_test)`(*, data, periods, split, early_predictions, predictions, answer_days, request, research, make_specs, benchmark, folder, ledger, test_id, selection_trials, early_data, horizon_days, early_only=False, train=train_policy, clock=None) -> dict`

0. **앞 시험을 할 수 있어야 한다.** 앞 시험이 없으면(`periods.early_reason`: 2020년 앞의 자료가 없거나, `--early-start`가 없거나, 워밍업 날이 모자람) [EarlyTestUnavailable](../../../src/roboframework/experiments/policy_test.py#EarlyTestUnavailable)(`ValueError`)로 그 까닭과 함께 **장부와 학습 앞에서** 멈춘다. 앞 시험이 없는 시험은 통과할 수 없으므로 홀드아웃 기회를 쓰지 않기 위해서다. `early_data`는 그 시세의 [EarlyData](Backtest.md#441-2020년-앞의-날) 표시(`to_document()`의 값)이고, 앞 시험이 있는데 없으면 `ValueError`다. 표시가 **살아남은 종목뿐**(`survivors_only`)이면 상장폐지 종목이 빠져 앞 시험의 성적이 부풀므로 그 시험도 통과할 수 없다. 그래서 `early_only`가 아니면 같은 `EarlyTestUnavailable`로 멈추고, 상장폐지 종목까지 채운 자료로 다시 시험하거나 앞 시험만 돌려 보라고 적는다.
1. **예측 검사.** 검사하는 날은 굴리는 날만이 아니라 **앞당긴 예측일도** 넣는다. 첫 결정이 그 앞의 고르는 날의 예측을 쓰기 때문이다. 날은 [prediction_spans](../../../src/roboframework/experiments/policy_test.py#prediction_spans)`(trading, periods, horizon_days, last)`가 정한다(예측을 낸 기간과 같다). 학습 구간 첫날의 `horizon_days`거래일 앞부터 홀드아웃 끝(`early_only`이면 검증 구간 끝)까지의 예측(`predictions`)은 [require_walk_forward](Backtest.md#6154-두-구간-시험의-기간과-성적)를, 앞 시험을 굴리는 첫날의 `horizon_days`거래일 앞부터 그 끝까지의 예측(`early_predictions`)은 [require_learned_before](Backtest.md#6154-두-구간-시험의-기간과-성적)(`early_cutoff`, 2019년의 마지막 거래일)와 워크포워드 검사를 지나야 한다. 2019년 뒤의 자료로 배운 모델의 예측이면 `LearnedTooLate`로 멈추고 아무것도 배우거나 쓰지 않는다.
2. **장부를 먼저 본다.** (`early_only`이면 장부를 보지도 적지도 않는다.) 배우기 전에 [HoldoutLedger.require_open](Backtest.md#71-시도-장부)으로, 이 시험이 이미 장부에 있거나 분기의 상한(3번)을 다 썼으면 `HoldoutAlreadyUsedError`나 `HoldoutLimitError`로 멈춘다. 오래 배운 뒤에 거부되지 않게 하기 위해서다.
3. **학습.** 씨앗마다 `train`(기본 [train_policy](../../../src/roboframework/experiments/policy_test.py#train_policy))으로 정책을 배운다. 시세는 검증 구간 끝까지만 보이고, 학습 구간과 검증 구간은 `periods`의 것이다. 학습에 넣는 포트폴리오 명세(`make_specs`)는 검증 구간 끝까지의 예측만 받는다. 바퀴 수의 상한은 설정의 `rounds`이고, 검증의 최선 바퀴가 그 씨앗의 정책이다. 2020년의 계좌는 굴리지 않으므로 학습, 검증, 고르기가 2020년의 결과를 보지 않는다. 씨앗마다 `<folder>/seeds/<씨앗>/policy/`(정책 파일)와 `rounds.jsonl`을 쓴다. **고른 바퀴 수**는 씨앗마다의 최선 바퀴 번호의 가운데값(작은 쪽)이다.
4. **장부에 적기.** 배운 뒤, 2020년이나 홀드아웃을 굴리기 전에 [HoldoutAttempt](Backtest.md#71-시도-장부)(`experiment_id`는 시험의 ID, `model_name`은 `allocation-policy`, `model_version`은 설정 ID의 앞 12자)를 장부에 **먼저** 적는다(이때도 거부되면 굴리지 않는다). 그 뒤 앞 시험이나 뒤 시험이 실패하면 장부에 오류를 적고 다시 내며, 한 번으로 센다. **시험이 도중에 죽으면** 장부에 이 시험의 ID가 남으므로 같은 설정(같은 시험 ID)은 그 분기에 다시 시험하지 못하고(`HoldoutAlreadyUsedError`), 다음 분기에 할 수 있다. `policy_test.json`은 쓰이지 않는다.
5. **앞 시험.** 먼저 [LOOKS_FILE](../../../src/roboframework/experiments/policy_test.py#LOOKS_FILE)(`<folder>/../early_looks.jsonl`)에 한 줄을 더하고, 2020년의 시세를 `early_run`부터 2020-12-30까지 굴린다(아래 굴리기). 결과에 `untouched: false`와 [UNTOUCHED_NOTE](../../../src/roboframework/experiments/policy_test.py#UNTOUCHED_NOTE)(알파와 예측 모델을 2020년을 포함한 구간에서 골랐으므로 손대지 않은 시험이 아니라는 글), `looks`(이 폴더들에서 2020년의 계좌를 본 횟수, 이번 것 포함), `selection_trials`(그 알파와 예측 모델을 고를 때 2020년을 포함해 본 실험의 시도 수)를 적는다.
6. **뒤 시험.** `late_run`부터 홀드아웃 끝까지 굴리고, 장부에 통과 여부와 성과 지표(첫 시작 금액, 첫 씨앗, 첫 체결 씨앗의 계좌를 홀드아웃 첫날부터 잰 것)를 적는다. 결과에 `holdout_attempt_count`(장부의 전체 횟수)를 적는다.
7. **굴리기와 성적.** 시작 금액([CASH_AMOUNTS](../../../src/roboframework/experiments/policy_test.py#CASH_AMOUNTS): 1,000만 원과 1억 원)마다, 체결 씨앗([policy_fills](../../../src/roboframework/experiments/policy_test.py#policy_fills): 삼각 분포, 씨앗 0부터 연구 설정의 `fill_seeds`개)마다 씨앗마다의 GRPO 정책과 `EqualWeightRule`(똑같이 나누기)을 [run_allocation](Backtest.md#615-여러-포트폴리오를-함께-굴리기)으로 굴리고, 시험 구간의 줄만으로 [period_performance](Backtest.md#6154-두-구간-시험의-기간과-성적)를 잰다. 시작 금액마다 `grpo`(씨앗과 체결 씨앗의 평균), `equal_weight`(체결 씨앗의 평균)의 `total_return`, `mean_daily_return`, `max_drawdown`, `by_seed`(씨앗마다 체결 씨앗의 평균), `detail`(첫 씨앗과 첫 체결 씨앗의 줄로 잰 `period_performance`: GRPO, 똑같이 나누기, KOSPI200, 현금, 가장 큰 하락, 평온한 때·거친 때), `passed`가 있다. **두 구간의 성적은 합치지 않는다**(`early`와 `late`가 따로다).
8. **통과.** 시작 금액마다 GRPO의 하루 평균 수익률(씨앗과 체결 씨앗의 평균)이 똑같이 나누기의 것보다 크면 그 금액에서 통과이고, 두 금액 모두 통과하면 그 구간의 `passed`가 참이다. 시험 전체의 `passed`는 앞과 뒤가 모두 통과했을 때만 참이고, 아니면 `why`에 까닭을 적는다. 이 기준은 처음 정한 기본값이며 사람이 바꿀 수 있다.
9. `<folder>/policy_test.json`([TEST_FILE](../../../src/roboframework/experiments/policy_test.py#TEST_FILE))에 `id`, `setting`, `setting_id`, `seeds`, `seed_count`, `settings_id`, `periods`, `rounds`(`limit`, 씨앗마다의 `best`, `chosen`), `fills`, `cash_amounts`, `early_data`(위 표시), `early`, `late`, `passed`, `why`, `finished_at`을 쓴다. 파일이 이미 있으면 다시 배우거나 굴리지 않고 그것을 낸다(장부가 같은 시험을 두 번 받지 않는다).
10. **바퀴 수.** 시험은 씨앗마다 **자기 최선의 바퀴**의 정책으로 잰다. 운용할 정책은 고른 바퀴 수(`chosen`, 가운데값)를 **모든 씨앗에** 쓰므로, 운용할 정책의 씨앗은 시험한 그 씨앗의 정책과 바퀴 수가 다를 수 있다.

**앞 시험만 돌려 보기** (`early_only=True`, 명령의 `--early-only`). 홀드아웃 구간을 돌리지 않으므로 살아남은 종목뿐인 자료로도 할 수 있다. 0, 1(학습 구간 첫날부터 검증 구간 끝까지의 예측만 검사한다), 3, 5, 7을 하고, 장부를 보지도 적지도 않으며 뒤 시험을 하지 않는다. `<folder>/early_only.json`([EARLY_ONLY_FILE](../../../src/roboframework/experiments/policy_test.py#EARLY_ONLY_FILE))에 `early_only: true`, `id`, `setting`, `setting_id`, `seeds`, `seed_count`, `settings_id`, `periods`, `rounds`, `fills`, `cash_amounts`, `early_data`, `early`, `passed: null`, `why`, `finished_at`을 쓴다. 통과로 치지 않으며 `deploy-policy`는 이 파일을 읽지 않는다. 파일이 이미 있으면 그것을 낸다. 2020년을 보므로 `early_looks.jsonl`에는 한 줄을 더한다.

**운용할 정책** [build_deploy_policy](../../../src/roboframework/experiments/policy_test.py#build_deploy_policy)`(*, data, test_folder, request, rounds, predictions, answer_days, horizon_days, research, make_specs, benchmark, folder, train=train_policy, clock=None, source=None) -> dict`

- **통과한 설정과 같아야 한다.** 시험 파일이 없거나, 시험이 통과하지 않았거나, 시험의 `early_data`가 없거나 살아남은 종목뿐인 자료였거나(상장폐지 종목까지 채운 자료로 다시 시험하라고 적는다. 건너뛰는 인자는 없다), 설정의 `id`(구조, 보상, 기준값, 바퀴 수의 상한 등 모든 값), 씨앗들(씨앗의 수), `rounds`(시험이 고른 바퀴 수), 연구 설정이 하나라도 다르면 [PolicyMismatch](../../../src/roboframework/experiments/policy_test.py#PolicyMismatch)(`ValueError`)이고 다른 것을 모두 적는다. 아무것도 배우거나 쓰지 않는다.
- **기간.** 2020-01-02(예측의 첫날에서 `horizon_days`거래일 뒤가 그보다 늦으면 그날)부터 시세의 마지막 날까지다. 포트폴리오의 몫은 거래일 번호로 정한 고르는 날의 예측을 쓰므로, 굴리기의 첫날에는 그 앞 `horizon_days`거래일 안의 고르는 날의 예측이 있어야 한다. 검증 구간이 없으므로 [train_allocation](Backtest.md#6152-grpo-학습-고리)의 검증 없이 `rounds`바퀴를 그대로 돈다.
- **예측.** 굴리는 날과 그 앞의 `horizon_days`거래일(앞당긴 예측일)의 예측이 모두 `require_walk_forward`를 지나야 한다. 명령은 [predict_all_periods](../../../src/roboframework/experiments/policy_test.py#predict_all_periods)로 20거래일마다 그날 앞의 자료로 다시 배운 모델의 예측을 낸다.
- 씨앗마다 배워 `<folder>/seeds/<씨앗>/`에 쓰고, 첫 씨앗의 정책(`seeds/<첫 씨앗>/policy`)이 운용할 정책이다. **결정이 갈리는지**: 마지막 [DIVERGENCE_DAYS](../../../src/roboframework/experiments/policy_test.py#DIVERGENCE_DAYS)(60)거래일을 씨앗마다의 정책으로 굴려, 같은 결정 시점에서 포트폴리오(와 현금)마다 씨앗들의 비중의 최대와 최소의 차를 재고 그 가장 큰 값의 최대(`max_weight_gap`)와 평균(`mean_weight_gap`)을 낸다.
- `<folder>/deploy.json`([DEPLOY_FILE](../../../src/roboframework/experiments/policy_test.py#DEPLOY_FILE))에 `based_on`(시험의 ID와 폴더, 앞과 뒤의 통과, 홀드아웃 장부의 횟수, 시험의 `early_data`), `setting`, `setting_id`, `seeds`, `rounds`, `training`, `policy`, `divergence`를 쓴다. `source`를 주면 그것도 쓴다. 명령은 늘 준다: `allocation_trial`(운용 시도의 번호), `prediction`(1층의 `attempt`와 `experiment_id`), `settings_id`(연구 설정의 ID), `trial_count`(정책의 입력에 쓴 시도 수). 지난 구간의 성적은 이미 본 문제의 점수이므로 `performance`는 `null`이고 `note`에 [PAST_NOTE](../../../src/roboframework/experiments/policy_test.py#PAST_NOTE)를 적는다.

**밤에 나눠 배우기**(M6-T4의 단계 1, [EngineRetrain.md 9절](EngineRetrain.md#9-만드는-단계와-맡을-곳)). 믿는 코드가 밤마다 같은 `deploy-policy`를 부르면 앞 밤에 멈춘 데부터 잇는다. 선택은 [DeployPlan](../../../src/roboframework/experiments/deploy_steps.py#DeployPlan)`(*, output_dir=None, data_end=None, trial_count=None, stop_at=None, parallel_seeds=1)`에 모이고, 하나도 주지 않으면 하던 대로 한 번에 배우며 `deploy/`에 남는 파일도 같다. 잇는 데 쓰는 파일과 프로세스는 [roboframework.experiments.deploy_steps](../../../src/roboframework/experiments/deploy_steps.py)에 있다.

- **나갈 폴더**(`--output-dir`). 시험 폴더의 `deploy/` 대신 이 폴더에 쓴다. 시험의 통과는 그대로 시험 폴더에서 읽는다.
- **자료의 끝**(`--data-end`). 그 날까지의 시세만 보인다([PastMarketData](Backtest.md#43-pastmarketdata)). 예측, 바구니, 학습, 씨앗이 갈리는 정도가 모두 그 날에 끝난다. 그 날이 시세의 거래일이 아니면(아직 오지 않은 날도) `ValueError`다. 나중의 분할로 이미 지난 날의 수정주가가 다시 쓰이는 것은 막지 못하므로, 밤을 나눌 때는 부르는 쪽이 자료의 사본을 뜬다.
- **시도 수**(`--trial-count`). 정책의 입력에 드는 시도 수를 지금 센 것 대신 이 값으로 한다.
- **시각에 멈추기**(`--stop-at`, 종료 코드 3). 걸음은 예측 묶음 하나(20거래일), 씨앗마다의 바퀴 하나, 씨앗이 갈리는 정도 재기다. 어림하는 법과 부른 뒤 첫 걸음의 규칙은 [운용 시도의 `--stop-at`](#55-운용-시도)과 같다(갈리는 정도의 어림은 바퀴의 어림이다). 첫 걸음은 예측과 씨앗마다 따로 센다. 밤을 넘기며 달라지면 안 되므로 `--data-end`와 `--trial-count`를 함께 주어야 하고, 아니면 `ValueError`다.
- **남기는 것.** `--stop-at`을 준 폴더에는 [progress.json](../../../src/roboframework/experiments/deploy_steps.py#PROGRESS_FILE)(시험의 ID, 운용 시도와 1층, 바퀴 수, 자료의 끝, 시도 수, 코드의 지문과 장치, 자료의 지문, 다 배운 뒤에는 `deploy.json`과 씨앗마다의 정책 파일의 지문), `predictions/`(묶음마다 예측 파일 하나. 모델을 다시 배우지도 다시 예측하지도 않는다), `seeds/<씨앗>/latest/`(가중치와 Adam의 상태)가 더 남는다. 배운 모델까지 남기려면 지금처럼 `--models-dir`를 준다. **`--models-dir`는 달마다 새 폴더를 준다.** 모델의 이름은 실험과 배운 날로만 정해져, 사본의 값이나 코드가 바뀐 달에도 앞 달의 모델을 그대로 쓰기 때문이다. 파일은 모두 다 쓴 뒤 이름을 바꾸므로 걸음 가운데에서 죽어도 마친 걸음부터 잇는다. 다 배운 뒤에도 지우지 않는다. 지우는 것은 부른 쪽이다.
- **이어도 되는지.** `progress.json`이 있는 폴더는 `--stop-at`이 없어도 잇는다. 적힌 것이 하나라도 다르거나 읽을 수 없으면 아무것도 바꾸지 않고 `ValueError`(종료 2)다. 처음의 `progress.json`은 자료를 연 뒤에 쓰므로, 없는 날을 `--data-end`로 준 부름은 아무것도 남기지 않는다. 이을 수 없는 것을 조용히 잇거나 처음부터 다시 배우지 않는다. 사람이나 부르는 쪽이 폴더를 치우고 다시 시작한다.
  - **자료의 지문.** 거래일, 바구니 수익률, 날마다의 비교 지수의 종가와 금리, 계좌와 실험이 쓰는 지수(KOSPI200과 실험의 `indexes`)의 종가로 셈한다. 사본이 바뀐 것을 알아채는 데 쓰지만 **모든 값을 덮지는 않는다**: 거래대금 상위 200종목 밖의 시세와 시세 밖의 자료(투자자별 매매 등)는 보지 않는다. 사본의 파일마다의 확인은 부르는 쪽이 한다.
  - **코드의 지문**([code_mark](../../../src/roboframework/experiments/deploy_steps.py#code_mark)). 결과를 바꾸는 모듈(`backtest`, `models`, `features`, `allocation`, `storage` 전부, `market.py`, `_native*.py`와, 실험 패키지에서 배우기와 예측과 명세를 만드는 모듈)의 내용과 라이브러리(PyTorch, XGBoost, NumPy, safetensors, pyarrow, Rust 확장)의 판으로 셈한다. 주석만 바뀌어도 다르다고 본다. 배우는 이틀 밤 사이에 코드를 바꾸지 않는다. 장치(`ROBOFRAMEWORK_DEVICE`)가 달라도 잇지 않는다.
  - **씨앗의 기록.** `rounds.jsonl`과 `latest/training.safetensors`와 `policy/`가 서로 맞아야 한다. 상태 파일이 없거나 마지막 바퀴가 다르거나 정책 파일이 상태의 가중치와 다르면 거절한다. 운용 시도(`allocate`)가 상태 없는 옛 기록을 Adam만 새로 시작해 잇는 동작은 그대로이고, 운용할 정책에서만 쓰지 않는다. 걸음 가운데에서 죽어 한 바퀴만 앞선 상태는 지금처럼 마저 쓰고 잇는다. Adam의 상태와 예측 파일의 값이 바뀐 것(모양은 맞음)은 알아채지 못한다.
  - **다른 부름의 폴더.** `progress.json`이 없는데 `predictions/`나 `seeds/<씨앗>/latest/`가 있으면 `--stop-at`이 없어도 거절한다. `deploy.json`이나 `seeds/`만 있으면 한 번에 만든 정책이므로 `--stop-at`을 준 때만 거절한다(주지 않으면 하던 대로 다시 배워 덮는다).
  - **다 배운 폴더**를 다시 부르면 배우지 않고 `deploy.json`을 낸다. 인자가 같고, `deploy.json`과 씨앗마다의 정책 파일이 다 배운 때 적은 지문과 같을 때만이고, 다르면 거절한다. 이미 끝난 것이라 코드의 지문과 장치는 보지 않는다. 다 배웠다는 지문이 없는 `deploy.json`은 끝난 것으로 치지 않고, 갈리는 정도를 다시 재어 새로 쓴다.
  - 한 폴더에 두 부름을 겹치지 않는 것은 부르는 쪽의 잠금이 맡는다.
- **씨앗마다 다른 프로세스**(`--parallel-seeds N`). 씨앗마다 새 프로세스에서 많아야 N개를 함께 배운다. 부모는 시세를 들지 않는다. 거래일과 바구니, 씨앗이 갈리는 정도도 저마다 새 프로세스에서 재어, 시세를 든 프로세스가 N개를 넘지 않는다. 한 씨앗이 멈추면 다른 씨앗은 자기 걸음을 저마다 보고 멈춘다. 한 씨앗이 거절하거나 죽으면 남은 씨앗도 SIGKILL로 끝내고(정지된 것도 끝난다) 나온다. **얼어붙은 자식은 이 명령이 끊지 않는다.** 답이 올 때까지 기다리므로, 넘긴 시간을 보는 부르는 쪽이 프로세스 묶음째(`killpg`) 끊는다. **이 명령이 죽으면**(SIGKILL도) 자식은 커널이 함께 끝낸다(Linux의 `PR_SET_PDEATHSIG`. 정지됐거나 긴 계산 가운데여도 끝난다). 예외가 하나 있다: 막 떠서 이 약속을 하기 앞에(모듈을 가져오는 몇 초) 정지된 자식은 남는다. 아직 일을 시작하지 않아 폴더에 쓰지 않으며, 다시 깨어나면 부모가 없음을 보고 끝난다. 다른 운영체제에서는 부모의 끝을 기다리는 스레드가 끝내므로 정지된 자식은 남는다. 이 명령을 부른 쪽만 죽으면 이 명령은 계속 돌고, 그것을 끝내는 것은 부르는 쪽의 일이다. 마친 바퀴는 `--stop-at`을 준 때만 남는다.
- **`deploy-policy`의 종료 값.** 부르는 쪽이 다시 불러도 되는지를 가른다.

  | 값 | 뜻 | 다시 부르면 |
  |---|---|---|
  | 0 | 다 배웠다(이미 다 배운 폴더도) | 배우지 않고 같은 기록을 낸다 |
  | 1 | 죽음이나 뜻밖의 실패: 자식이 신호로 죽음, 메모리나 디스크 부족, 시세의 저장소나 남긴 예측을 읽다가 난 I/O·권한 오류, 그 밖의 예외 | 까닭이 없어졌으면 마친 걸음부터 이어 같은 정책을 낸다 |
  | 2 | 거절: 인자가 틀림, 이을 수 없는 폴더, 통과하지 않은 시험, 막는 표시, 읽을 수 없는 시도 기록, 깨진 예측 파일, 사람이 고쳐야 하는 설정과 자료(고른 장치를 쓸 수 없음, 사본에 지수·금리·수정주가가 없음), 배우는 계산이 낸 `ValueError` | 고치기 앞에는 또 거절한다 |
  | 3 | `--stop-at`에 멈췄다 | 잇는다 |

  자식의 예외는 [REFUSALS](../../../src/roboframework/experiments/deploy_steps.py#REFUSALS)(`ValueError`, `DeviceError`, `MissingIndexError`, `MissingMarketDataError`, `EarlyDataError`)만 거절이고 나머지는 [StepFailed](../../../src/roboframework/experiments/deploy_steps.py#StepFailed)(1)다. 씨앗을 차례로 배울 때도 같다. 메모리 부족은 예외의 종류가 거절이어도 1이다([is_out_of_memory](../../../src/roboframework/experiments/deploy_steps.py#is_out_of_memory)): PyTorch는 `RuntimeError`로, XGBoost는 `ValueError`의 하나인 `XGBoostError`(`std::bad_alloc`)로 내므로, 까닭이 된 예외까지 따라가며 종류와 글로 가른다. 명령 자신이 신호로 죽으면 값은 그 신호다. `policy-test`도 자식이 죽거나 거절이 아닌 예외를 내면 1이다.
- **같은 결과.** 끊었다 이은 것과 한 번에 배운 것, 함께 배운 것과 차례로 배운 것의 정책 파일은 바이트까지 같다. 조건은 같은 기계, 같은 코드와 라이브러리, CPU, 바뀌지 않은 자료의 사본, 같은 `--trial-count`다. 잰 것은 가짜 시세(종목 여덟, 2019년 8월~2021년 3월)와 작은 GRPO(그룹 2, 바퀴 3, 씨앗 둘)다. 실제 크기의 자료와 정책, GPU로는 재지 않았다.
- **멈춘 뒤.** 명령은 `{"paused": <까닭>, "progress": {"predicted_to", "rounds_done"}}`를 출력하고 3으로 끝난다. `predicted_to`는 예측을 남긴 마지막 날, `rounds_done`은 씨앗마다 마친 바퀴 수다. 보상은 넣지 않는다.
- **앞에서 멈추기.** S64의 표시는 [9.16](#916-강화학습을-시작해도-되는지의-표시)대로 부를 때마다 시세를 읽기 앞에서 본다. 다 배운 폴더를 다시 부를 때도 본다. 시험이 통과했는지와 설정이 같은지도 시세를 읽기 앞에서 한 번 더 본다(예측이 1~2시간이라).

**명령의 몸통** [run_policy_command](../../../src/roboframework/experiments/policy_test.py#run_policy_command)`(*, allocations, journal, settings, load_data, trial, seed_count, holdout_dir, folder, early_reason, early_data=None, early_only=False, models_dir=None, deploy=False, rounds=None, plan=DeployPlan(), clock=None, train=train_policy, run_in_process=<새 프로세스>) -> dict`

- 끝난 GRPO 운용 시도 `trial`의 설정과, 그 시도가 빌려 온 예측 시도([5.3](#53-전략-견주기)의 검사, 표시된 시도와 합친 예측은 거부)의 실험을 쓴다. 연구 설정이 그 운용 시도의 것과 다르면 `ValueError`다.
- 경계는 지금의 한국 날짜로 [split_holdout](Backtest.md#61-홀드아웃-경계)을 다시 계산하고, 기간은 `plan_policy_periods`(보상 기간은 설정의 `reward_days`, 검증 구간의 길이는 `validation_days`)다. 폴더는 `<folder>/<시험 ID 앞 12자>/`이고 운용할 정책은 그 안의 `deploy/`다.
- 예측은 [make_policy_predictions](../../../src/roboframework/experiments/policy_test.py#make_policy_predictions)(앞 시험은 굴리는 날 모두를 2019년에 끝난 학습의 모델 하나로, 학습과 뒤 시험은 20거래일마다 다시 배운 모델로. 둘 다 [predict_forward](Backtest.md#63-run_walk_forward))나 `predict_all_periods`(2020-01-02의 `horizon_days`거래일 앞부터, 배울 날이 모자라면 처음 가능한 날부터)로 **새 프로세스에서** 낸다. **예측은 굴리기의 첫날보다 실험의 `horizon_days`거래일 앞에서 시작한다**(앞 시험은 `early_run`의 처음, 학습은 학습 구간 첫날의 앞). 몫마다 고르는 날이 거래일 번호로 정해져 있어, 굴리기의 첫 결정이 그 앞의 고르는 날의 예측을 쓰기 때문이다. 앞 시험의 앞날은 2019년의 날이고 같은 모델 하나로 내며, 학습 앞의 날은 간격 안의 날이다. 예측 검사(위 1)는 굴리는 날에만 한다. 예측 모델과 PyTorch를 한 프로세스에 함께 들지 않게 하기 위해서다(E425).
- 포트폴리오 명세는 [make_allocation_specs](#55-운용-시도)다.
- **바구니**([run_benchmark](Backtest.md#67-시장-영향을-뺀-성과))는 굴리는 가장 앞 날부터 잰다. 첫 결정에는 앞 거래일이 있어야 하므로 그 날은 시세의 **둘째 거래일**보다 이를 수 없다. 시험은 앞 시험을 굴리는 첫날(`early_run`의 처음)부터 뒤 시험의 끝까지(`early_only`이면 검증 구간 끝까지), 운용할 정책은 2020-01-02 뒤의 첫 거래일(시세의 둘째 거래일보다 이르면 둘째 거래일)부터 마지막 날까지다. 시험이 굴려야 할 첫날이 둘째 거래일보다 이르면 `ValueError`로 그 날 앞의 거래일이 하루 더 있어야 한다고 적는다. 예전에는 시세의 첫날부터 재어 앞 거래일이 없어 늘 멈췄다.
- **예측 앞에서 멈춘다.** 예측은 오래 걸리므로 멈출 것을 먼저 본다. 시세를 읽기 전에, 시험이면 `early_reason`이 있을 때(앞 시험을 할 수 없음)와 `early_data`가 살아남은 종목뿐인데 `early_only`가 아닐 때 위 0의 `EarlyTestUnavailable`로 멈춘다. 시세를 읽고 기간을 정한 뒤에는 0의 검사(워밍업 날이 모자람 등), 이미 끝난 결과 파일(있으면 예측하지 않고 그것을 낸다), `early_only`가 아니면 장부의 `require_open`(위 2)을 예측 앞에서 본다. `early_only`이면 학습과 앞 시험에 쓸 예측만(검증 구간 끝까지) 낸다.
- `train`과 `run_in_process`(예측의 일을 새 프로세스에서 돌리는 것)는 시험이 명령의 몸통을 처음부터 끝까지 가짜 학습과 가짜 예측으로 돌리게 바꿔 넣는 자리다.

### 5.6 그날의 목표 비중

모의 매매 서비스가 매일 장 시작 전에 부를 그날의 목표 비중을 낸다(M3-T5, S42). [roboframework.experiments.targets](../../../src/roboframework/experiments/targets.py)에 있다. 계산은 [make_live_targets](Backtest.md#63-run_walk_forward)가 한다. 시도로 세지 않고, 시도 기록과 순위를 바꾸지 않으며, 홀드아웃을 열지 않는다.

**쓰는 시도** [choose_attempt](../../../src/roboframework/experiments/targets.py#choose_attempt)`(journal, settings, day, number=None, *, allows_early_data=False) -> ChosenAttempt`. `allows_early_data`는 [모든 날로 다시 배울 때](#562-모든-날로-다시-배운-모델)만 켠다.

- `number`가 없으면 지금 연구 설정의 순위 1위 시도다. 순위는 `day`가 든 분기의 것이고, 그 분기에 순위에 선 시도가 없으면 같은 연구 설정의 순위가 있는 가장 늦은 앞 분기의 것이다. 분기가 바뀐 직후에는 아직 다시 돌린 실험이 없어 목표를 못 내게 되기 때문이다. 쓴 분기를 `ranking_quarter`로 남긴다.
- `number`가 있으면 사용자가 고른 그 시도다. 성공했고 연구 설정의 `id`가 같아야 한다. 분기는 보지 않는다.
- 다시 돌릴 수 있는 것은 실험 하나의 시도뿐이다. [합친 시도](#52-예측-합치기), 전략 시도, 운용 시도, 매매할 수 없는 예측 대상은 `cannot_rerun`이다. 합친 시도는 멤버마다 다시 학습해야 하므로 지금은 하지 않는다.
- [ChosenAttempt](../../../src/roboframework/experiments/targets.py#ChosenAttempt): `attempt`, `experiment`, `chosen_by`(`"ranking"`이나 `"user"`. 목표 파일에는 [가리키는 파일](#564-가리키는-파일의-1층과-정책)이 정했으면 `"policy"`가 든다), `ranking_quarter`(순위로 고르지 않았으면 `None`).

**결정하는 날** [find_close_day](../../../src/roboframework/experiments/targets.py#find_close_day)`(day, index_days, quote_days, close=None, *, calendar=None) -> date`. `day`는 주문할 날(장이 열릴 날), `index_days`는 저장된 KOSPI 종가의 날, `quote_days`는 시세(원주가)의 거래일, `calendar`는 거래일 달력(아래)이다.

- 결정하는 날은 `close`를 주면 그날, 아니면 `day` 앞의 가장 늦은 KOSPI 종가의 날이다. 주는 `close`는 KOSPI 종가가 있고 `day`보다 일러야 하며, 아니면 `ValueError`다.
- **직전 거래일의 종가여야 한다**(M3-T12). `close`를 주지 않으면 `calendar.previous_trading_day(day)`로 `day`의 직전 거래일을 구하고, `day` 앞의 가장 늦은 KOSPI 종가의 날이 그날이 아니면 `stale_calendar`로 거부한다. 메시지에 빠진 날(그 직전 거래일)과 마지막 종가의 날을 적는다. 거꾸로 마지막 종가가 직전 거래일보다 뒤이면(휴장일 파일에 쉬는 날로 적힌 날에 장이 열림) 종가를 더 모을 일이 아니므로, 같은 `stale_calendar`로 거부하되 메시지는 그날을 휴장일 파일에서 고치라고 한다. 묵은 종가로 주문하지 않기 위해서다(예전에는 10일 안의 종가면 받아들였다). 연휴 뒤 첫날은 직전 거래일이 연휴 앞날이므로 그대로 통과한다(2026-12-28의 직전 거래일은 12-25 휴장 때문에 12-24다).
- 달력이 `day`나 직전 거래일의 해를 모르거나 `calendar`를 주지 않았으면 짐작하지 않고 `unknown_calendar`로 거부하고 까닭을 적는다. 모르면 주문하지 않는다는 원칙(S79)이다.
- 사람이 `close`로 날을 정하면 이 검사를 하지 않는다(예전 동작 그대로).
- 규칙 기반 목표와 3층 운용 정책 목표(5.6.1)가 모두 `make_daily_targets`에서 이 검사를 지난다.

**거래일 달력** [MarketHolidays](../../../src/roboframework/experiments/trading_days.py#MarketHolidays). [read_market_holidays](../../../src/roboframework/experiments/trading_days.py#read_market_holidays)`(path) -> MarketHolidays`가 [휴장일 파일](Deploy.md#132-거래일과-휴장일)(매매 서비스와 같은 JSON. 해마다 `holidays`와 `late_open`, 값이 날짜 목록 하나이면 `holidays`만, 밑줄로 시작하는 키는 메모)을 읽는다. 거래일은 평일이면서 그해의 휴장일이 아닌 날이다.

- `calendar`는 [TradingCalendar](../../../src/roboframework/experiments/trading_days.py#TradingCalendar)(`previous_trading_day`를 가진 것)이다. 명령은 `--market-holidays`나 [MARKET_HOLIDAYS_VARIABLE](../../../src/roboframework/experiments/trading_days.py#MARKET_HOLIDAYS_VARIABLE)(`ROBOFRAMEWORK_MARKET_HOLIDAYS`)의 파일을 쓴다.
- `previous_trading_day(day) -> date`: `day` 앞의 가장 늦은 거래일. 거슬러 가다 파일에 없는 해를 만나면 [CalendarUnknown](../../../src/roboframework/experiments/trading_days.py#CalendarUnknown)이다.
- 파일을 읽을 수 없거나 모양이 틀리면(날짜가 아님, 다른 해의 날짜) `ValueError`다. 주말 날짜는 받는다.
- 매매 서비스의 [MarketCalendar](Deploy.md#132-거래일과-휴장일)는 서비스 패키지에 있어 실험 패키지가 가져오지 않는다(서비스가 실험을 부르는 쪽이다). 그래서 같은 파일 모양을 여기서 따로 읽는다. 둘을 하나로 합치려면 그 읽기를 서비스 아래가 아닌 곳으로 옮겨야 한다(infra).
- 시세의 마지막 거래일이 결정하는 날이 아니면 `stale_quotes`다. 그날 원주가를 아직 받지 못한 것이다.
- **결정하는 날의 수정주가가 모자라면 `stale_adjusted`다**(I75). 수정주가가 없는 날은 그 종목이 거래가 없던 날로 보이므로([StoredDailyMarketData](Backtest.md#44-storeddailymarketdata)의 `missing_adjusted`), 그대로 두면 수정주가가 온 일부 종목만으로 목표를 만든다. [check_adjusted_coverage](../../../src/roboframework/experiments/targets.py#check_adjusted_coverage)`(data, close_day)`가 결정하는 날에 원주가가 있고 거래된(저가가 0보다 크고 거래량이 있는) 대상 종목의 수와, 그 가운데 수정주가도 있는 종목의 수를 견준다. 있는 종목이 [ADJUSTED_COVERAGE](../../../src/roboframework/experiments/targets.py#ADJUSTED_COVERAGE)(99%)보다 적으면 거부하고 메시지에 있는 수와 있어야 할 수를 적는다. 수집기는 종목 번호 순서로 100개씩 저장하므로([일봉 수집기](Data.md#9-일봉-수집기)), 멈춘 수집은 끝 번호 쪽 종목을 통째로 빠뜨린다. 그래서 기준은 한 묶음(100개)도 빠지지 않을 만큼 높게 둔다. 있어야 할 종목이 100개보다 적은 작은 자료에서는 99%가 하나도 빠지지 않아야 한다는 뜻이 되며, 하나까지 봐주는 예외는 두지 않는다. 모르면 주문하지 않는다는 원칙(S79)이고, 실제 자료는 2,000개를 넘어 이 경우가 없다. 거래정지로 그날 거래가 없던 종목은 있어야 할 수에 들지 않으므로 정지 종목이 많은 날에도 거부하지 않는다. 그날의 수정주가가 통째로 없으면 시세를 열 때 [MissingAdjustedError](Backtest.md#44-storeddailymarketdata)가 나고, 그 날에 결정하는 날이 들었으면 같은 `stale_adjusted`로 거부한다(시세를 열지 못해 있어야 할 수는 모르므로 메시지에 0개라고만 적는다). 결정하는 날과 함께 앞의 날도 통째로 비었으면 메시지에 그 앞의 날들도 적는다(앞의 날은 기다려도 채워지지 않을 수 있으므로 사람이 채워야 한다). 결정하는 날은 차 있고 더 앞날만 통째로 빠진 것은 기다려도 풀리지 않으므로 그대로 `failed`다. 잡는 것은 이 하위 예외뿐이다. CD 금리가 30일보다 오래되었거나 지수 종가가 빠져 난 `MissingMarketDataError`는 수정주가 탓이 아니므로 `stale_adjusted`로 바꾸지 않고 `failed`로 그 까닭을 그대로 낸다. 2026년 모든 거래일에서 거래된 종목 가운데 수정주가가 있는 비율은 가장 낮은 날도 99.97%였으므로(리드의 측정) 99%는 평소 날을 막지 않는다. 평소 날에는 이 검사가 아무것도 바꾸지 않으므로 목표 파일도 앞과 같다. 규칙 기반 목표와 3층 운용 정책 목표가 모두 이 검사를 지난다. 시세 묶음이 `missing_adjusted`를 주지 않으면 빠진 종목을 알 수 없으므로 검사를 끄지 않고 `failed`로 거부한다. 명령은 늘 [StoredDailyMarketData](Backtest.md#44-storeddailymarketdata)를 쓰므로 이 거부는 다른 시세 묶음을 잘못 넘긴 때만 난다. 모르면 주문하지 않는다는 원칙(S79)이다.
- **원주가가 올라오는 때.** 원주가는 공급원이 다음 영업일 13시 뒤에 올린다([일봉 수집기 9.2](Data.md#92-원주가)). 그래서 장 시작 전(9시 앞)에는 어제의 원주가가 없고, 결정하는 날을 정하지 않으면 늘 `stale_quotes`다. 장 시작 전에 돌리려면 `close`로 하루 앞의 거래일을 주어(결정에서 주문까지 하루가 더 걸림) 돌리거나, 어제의 시세를 저녁에 받는 길을 수집기에 더해야 한다. 어느 쪽으로 할지는 사용자가 정한다.

**결과 파일.** [TargetsBook](../../../src/roboframework/experiments/targets.py#TargetsBook)`(directory)`는 주문할 날마다 `<폴더>/<YYYY-MM-DD>.json` 하나를 둔다. 다 쓴 뒤 바꿔 넣는다. `read(day) -> dict | None`, `write(day, document) -> None`(이미 있으면 `ValueError`).

| 키 | 내용 |
| --- | --- |
| `format`, `format_version` | `"roboframework.daily-targets"`, 1 |
| `day`, `close_day` | 주문할 날과 결정하는 날 |
| `account` | 어느 계좌의 목표인지: `"paper"`(모의)나 `"live"`(실전). 이름을 준 때만 있다(아래) |
| `attempt`, `experiment_id`, `settings_id` | 쓴 시도의 번호, 실험 ID, 연구 설정의 `id` |
| `chosen_by`, `ranking_quarter` | 위의 [ChosenAttempt](#56-그날의-목표-비중) |
| `created_at` | 만든 시각(UTC, ISO 8601) |
| `target` | 계좌의 목표: `weights`(종목마다 `market`, `asset_class`, `symbol`, `weight`. 종목 코드 순서), `cash`(원화 현금 비중). 비중은 `Decimal`의 글이고 합이 1 이하다. |
| `tranches` | 몫마다 `choice_day`, `chooses_today`, `weights`, `cash` |
| `predictions` | `prediction_name`과 `days`(고르는 날마다 종목의 `market`, `asset_class`, `symbol`, `prediction`) |

**계좌의 이름**(M7-T4의 1단계, [EngineLive.md 4.1](EngineLive.md#41-정한-것)). `account`에 [ACCOUNTS](../../../src/roboframework/experiments/targets.py#ACCOUNTS)(`"paper"`, `"live"`) 가운데 하나를 주면 목표 파일의 맨 바깥에 `account`를 적는다. 규칙(1층의 고정 규칙과 `equal_weight`), 운용 시도, 가리키는 파일, 현금, 실전의 길에서 모두 같은 자리다. 다른 이름이면 `ValueError`다.

- **주지 않으면 칸이 없고** 앞의 파일과 바이트까지 같다. 칸이 없는 파일은 모의의 것이다.
- **가리키는 파일의 `account`와 다르면 거절한다**([WrongAccount](../../../src/roboframework/experiments/policy_pointer.py#WrongAccount), `ValueError`이고 명령은 2). 정책의 탈이 아니라 설정이 틀린 것이라 `no_policy`로 내지 않는다. 그래서 이름을 준 목표의 `allocation.deployed.account`는 늘 맨 바깥의 `account`와 같다.
- **그날 파일이 다른 계좌의 것이면** 돌려주지 않고 `ValueError`다. 이름을 주지 않은 부름과 칸이 없는 파일은 모두 `"paper"`로 친다. 옛 파일에 칸을 더해 쓰지는 않는다.
- **명령**은 `--account`나, 주지 않으면 환경 변수 `ROBOFRAMEWORK_ACCOUNT`를 쓴다. 둘이 다르면 2다. 목표를 내지 않은 때의 출력에도 같은 이름의 `account`를 더한다(`{"targets": null, "reason", "message", "account"}`). 2로 끝나면 출력이 없으므로, 결과 파일을 쓰는 서비스가 자기가 준 이름을 적는다.
- `"live"`는 [실전의 길](#566-실전-계좌의-목표)만 적는다. 다른 길에 `"live"`를 주면 `ValueError`다. 실전 목표의 파일이 있다는 것이 실전 주문을 뜻하지 않는다.

**만들기** [make_daily_targets](../../../src/roboframework/experiments/targets.py#make_daily_targets)`(*, journal, settings, book, day, load_data, index_days, number=None, close=None, clock=None, calendar=None, full_history=None, cash_only=False, policy_pointer=None, account=None, live_pointer=None, live_ledger=None) -> dict`(`full_history`는 [5.6.2](#562-모든-날로-다시-배운-모델), `cash_only`는 [5.6.3](#563-1층이-없음인-날의-현금-목표), `policy_pointer`는 [5.6.4](#564-가리키는-파일의-1층과-정책), 뒤의 둘은 [5.6.6](#566-실전-계좌의-목표)). 명령(`targets`)은 `--market-holidays <휴장일 파일>`이나, 주지 않으면 환경 변수 `ROBOFRAMEWORK_MARKET_HOLIDAYS`의 파일을 달력으로 쓴다. 둘 다 없거나 읽을 수 없으면 `unknown_calendar`다(목표 서비스는 이 변수를 이미 꼭 받는다, [Deploy.md 13.7](Deploy.md#137-목표-서비스)).

1. 그날 파일이 이미 있으면 다시 계산하지 않고 그 내용을 돌려준다. 그래서 같은 날 다시 부르면 같은 결과(`created_at`까지)다. 다만 파일의 연구 설정 `id`가 지금과 다르거나, 준 `number`나 `close`가 파일의 시도나 결정하는 날과 다르면 `ValueError`다. 다시 만들려면 사람이 그 파일을 치운다.
2. 시도를 고르고, `index_days(day)`로 KOSPI 종가의 날을 읽어 결정하는 날을 정한다.
3. 새 프로세스(`spawn`)에서 `load_data(close_day)`로 결정하는 날까지의 시세를 열고, 시세의 거래일을 보아 `stale_quotes`를, 수정주가의 수를 보아 `stale_adjusted`를 가린 뒤 `make_live_targets`를 부른다. 실험처럼 학습 라이브러리가 부른 쪽에 남지 않게 하기 위해서다. 학습이나 시세 열기가 실패하거나 프로세스가 죽으면 `failed`다.
4. 파일을 쓰고 내용을 돌려준다.

목표를 내지 않을 때는 [TargetsRefused](../../../src/roboframework/experiments/targets.py#TargetsRefused)(`reason`: [RefusalReason](../../../src/roboframework/experiments/targets.py#RefusalReason)의 `stale_calendar`, `stale_quotes`, `stale_adjusted`(이 셋은 시세가 갱신되면 풀리므로 갱신되지 않음(`is_stale`)으로 친다), `unknown_calendar`(거래일 달력이 그해를 모름. 기다려도 풀리지 않으므로 갱신되지 않음(`is_stale`)으로 치지 않는다), `no_attempt`(순위에 선 시도가 없거나 고른 번호의 시도를 쓸 수 없음), `cannot_rerun`, `failed`, 아래 5.6.1의 `no_policy`, `no_inputs`, 그리고 5.6.6의 `no_ledger`)를 내고 파일을 쓰지 않는다. 주문하지 않는 쪽이다.

#### 5.6.1 3층 운용 정책으로 정하기

운용 시도의 번호를 주면, 그날 목표를 세 층으로 만든다(M3-T12, E966). 1층은 위와 같이 고른 예측 시도의 실험이고, 2층은 그 운용 시도의 설정에 든 포트폴리오들, 3층은 그 운용 시도가 학습해 저장한 GRPO 정책이나 단순한 규칙(아래)이다. 정책은 명세를 입력으로 받으므로(S34) 정책을 배운 예측 시도와 연구 설정이 지금과 달라도 되고, 그 사실을 파일에 남긴다. 번호를 주지 않으면 위의 동작 그대로다. 학습하지 않으며, 시도로 세지 않고, 시도 기록과 순위를 바꾸지 않는다.

**정책 고르기** [choose_policy](../../../src/roboframework/experiments/targets.py#choose_policy)`(allocations: ExperimentJournal, number: int, *, journal=None, allows_equal_weight=False) -> ChosenPolicy`. 운용 시도 기록에서 번호 `number`의 시도를 읽는다.

- 성공한 운용 시도이고 규칙이 `grpo`여야 한다. 쓰는 정책은 결과의 마지막 워크포워드 구간(`result.allocation.folds`의 마지막 `number`)의 최선 정책 `folds/<구간>/policy/`(`policy.json`, `weights.safetensors`)다. 없는 번호, 실패한 시도, 운용 시도가 아니거나 `grpo`가 아닌 시도, 구간이나 정책 파일이 없으면 `no_policy`다.
- **단순한 규칙.** `make_daily_targets`는 규칙이 `equal_weight`([EqualWeightRule](Portfolio.md#113-단순한-규칙-둘): 포트폴리오마다 같은 몫)인 운용 시도의 번호도 받는다(`allows_equal_weight=True`, [EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례)). 배운 정책이 없으므로 `fold`, `files`, `fingerprint`, `learned_on`이 `None`이고 구간과 정책 파일을 보지 않는다. 굴리기, 주기, 탐색 자리, 거부는 정책과 같고, 규칙만 [build_rule](#55-운용-시도)로 만든다. 다른 단순한 규칙(`inverse_volatility`)은 `no_policy`다. 3층의 처음 규칙을 견주어 고르지 않고 미리 정했기 때문이다.
  - 번호는 `rule`이 `equal_weight`인 운용 설정으로 [allocate](#6-명령줄)를 한 번 돌려 얻는다. 배우지 않으므로 [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)가 필요 없다.
  - 탐색 자리에 시험 중인 후보가 있고 그 자리가 다른 운용 시도의 설정으로 만든 것이면(정책에서 규칙으로 바꾼 때) `no_policy`로 거절한다([5.8](#58-탐색-자리)).
- **배운 예측이 [에이전트의 코드가 계산한 열](#59-에이전트의-코드가-계산한-열)을 읽었으면 `no_policy`다.** 지금의 1층이 보통 실험이어도 그렇다. 정책에 그 코드의 값에서 배운 것이 남아 있기 때문이다. `journal`(예측 시도의 기록)에서 배운 시도를 찾고, 합친 시도면 구성원까지 모두 본다. 시도가 없거나 실험 ID가 운용 시도가 적은 것과 다르면 모르는 것이라 역시 `no_policy`다. 목표(`make_daily_targets`)와 [묶음의 견줌](#573-두-묶음의-같은-날-순수익-견줌)은 `journal`을 꼭 준다. 주지 않는 것은 연구인 [진단](#55-운용-시도)뿐이다. `equal_weight`는 배운 것이 없어 보지 않는다.
- [ChosenPolicy](../../../src/roboframework/experiments/targets.py#ChosenPolicy): `trial`(운용 시도 번호), `setting`([AllocationSetting](#55-운용-시도)), `fold`, `files`(정책 파일 이름마다 내용), `fingerprint`(지문, 아래), `learned_on`(정책이 배운 예측 시도의 `attempt`, `experiment_id`와 운용 시도의 `settings_id`), `base_id`(운용 시도의 설정 ID. 탐색 자리의 설정으로 바꿔도 그대로).
- **지문**은 정책 파일들을 이름 순서로 `이름 + 0 바이트 + 내용의 길이(10진수) + 0 바이트 + 내용`으로 이어 붙인 SHA-256이다. 같은 파일이면 같고, 한 바이트라도 바뀌면 다르다.
- 정책은 새 프로세스에서 [AllocationPolicy.from_files](Portfolio.md#1111-숫자-묶음과-정책의-코드)로 CPU(배정밀도)에 읽는다. 읽을 수 없거나(모양, 판, 숫자가 틀림, PyTorch가 없음) 정책의 설정이 운용 설정의 `grpo_settings()`와 다르면 `no_policy`다. 고정 규칙으로 바꾸지 않는다.

**굴리기의 기간.** 굴리기의 첫날 `roll_start`는 설정값이고 기본은 [DEFAULT_ROLL_START](../../../src/roboframework/experiments/live_allocation.py#DEFAULT_ROLL_START) = 2026-10-01이다. 분기가 바뀌어도 옮기지 않아, 같은 날의 결정이 늘 같은 이력에서 나온다.

- 기본 `roll_start`는 예측 시도의 홀드아웃 끝(`result.split.holdout_end`) 뒤여야 한다. 아니면(또는 시도에 `split`이 없으면) `no_inputs`다. 홀드아웃 기간의 예측과 성과는 계산하지 않는다(E310). 그 기간의 시세는 학습에만 쓴다(`make_live_targets`와 같음). 다음 분기의 예측 시도는 홀드아웃이 이 날을 덮으므로 거부된다. 그때 첫날을 옮길지는 리드가 정한다.
- 모의 정책에 `holdout_warm_start`가 있으면 홀드아웃의 시세와 예측을 운용 초기 상태에 쓸 수 있다(S90). 굴리기 첫날은 홀드아웃 첫날보다 앞설 수 없고 주문일은 홀드아웃과 정책 학습의 끝 뒤여야 한다. 운용 이력은 공식 시험 결과와 별도다. 잠근 시험은 기존 구간과 판정으로 계속 잰다.
- **예측**은 `roll_start`부터 결정하는 날까지 날마다 [predict_forward](Backtest.md#63-run_walk_forward)로 워크포워드로 낸다. 학습은 `roll_start`부터 `retrain_days`(기본 [DEFAULT_RETRAIN_DAYS](../../../src/roboframework/experiments/live_allocation.py#DEFAULT_RETRAIN_DAYS) = 20)거래일마다 다시 하고, 날마다의 예측은 그날보다 정답까지의 날 A 이상 앞에서 끝난 학습만 쓴다. 그래서 이 예측의 줄은 모두 배우지 않은 줄이다.
- **포트폴리오 굴리기의 첫날**은 `roll_start`부터 예측 기간 H거래일 뒤의 거래일이다. 첫 결정(그 앞 거래일 장 마감)에서 몫마다 쓰는 고르는 날이 모두 `roll_start` 이후가 되게 하기 위해서다. 결정하는 날이 이 첫 결정의 날보다 이르면 `no_inputs`다.

**계산** [allocation_parts](../../../src/roboframework/experiments/live_allocation.py#allocation_parts)(새 프로세스에서 부른다).

1. 시세를 결정하는 날까지만 보이게 감싼다.
2. 위의 예측으로 운용 설정의 포트폴리오마다 [PortfolioSpec](Backtest.md#615-여러-포트폴리오를-함께-굴리기)을 운용 시도(5.5)와 같은 `make_allocation_specs`로 만든다. 전략은 `choice.build(H)`와 지금 연구 설정의 몫, 명세의 만드는 법은 예측 시도의 실험 ID, `model_days`는 예측마다의 학습 마지막 날, `trial_count`는 지금 시도 기록의 시도 수다.
3. [decide_allocation_day](Backtest.md#615-여러-포트폴리오를-함께-굴리기)로 포트폴리오 굴리기의 첫날부터 결정하는 날까지 `run_allocation`과 같은 계좌로 굴리고, 결정하는 날 장 마감의 상태에서 다음 거래일의 계좌 목표를 낸다. 규칙은 `GrpoRule(정책)`(가장 그럴듯한 행동)이고, 주기(`rebalance_days`, `settings_days`, `risk_aversion`)는 운용 설정의 것, 비용·시작 현금·체결 모델(첫 씨앗)은 지금 연구 설정의 것이다. 결정 시점은 굴리기의 첫 결정 날부터 `rebalance_days`거래일마다라서 날마다 옮겨 가지 않는다.
4. 계좌의 목표 비중은 10⁻¹²보다 작은 자리를 버리고, 현금은 1에서 비중의 합을 뺀 값이다. 그래서 종목 비중과 현금의 합이 정확히 1이다.

- 정책은 [load_policy](../../../src/roboframework/experiments/live_allocation.py#load_policy)`(files, setting) -> GrpoRule`이 읽고, 지문은 [policy_fingerprint](../../../src/roboframework/experiments/live_allocation.py#policy_fingerprint)`(files) -> str`이 낸다. 읽을 수 없으면 [PolicyUnusable](../../../src/roboframework/experiments/live_allocation.py#PolicyUnusable)(`no_policy`), 입력을 만들 수 없으면 [InputsUnavailable](../../../src/roboframework/experiments/live_allocation.py#InputsUnavailable)(`no_inputs`)이다. 둘 다 `ValueError`의 하위 클래스다.
- `allocation_parts(*, data, close_day, experiment, experiment_id, settings, setting, rule, roll_start, retrain_days, trial_count, models_dir=None, history=None) -> `[LiveAllocation](../../../src/roboframework/experiments/live_allocation.py#LiveAllocation): `close_day`, `day`([AllocationDay](Backtest.md#615-여러-포트폴리오를-함께-굴리기)), `predictions`(결정하는 날에 몫마다 쓰는 고르는 날의 예측), `choice_days`(포트폴리오마다 몫의 차례대로 고르는 날), `roll_start`, `retrain_days`, `trial_count`, `missing_inputs`. 빈 값의 이름은 [missing_inputs](../../../src/roboframework/experiments/live_allocation.py#missing_inputs)`(inputs) -> tuple[str, ...]`가 낸다(명세 안은 사전을 따라 내려가며 `None`인 키, 목록 안은 보지 않음).

굴리기의 성과(수익률, 총자산, 보상)는 정책의 입력으로만 쓰고, 모델 고르기와 순위에 쓰지 않으며 파일과 화면에 적지 않는다. [함께 굴리기](#565-같은-날에-모델들을-함께-굴리기)의 기록에도 비중만 적는다. 예외는 달이 끝난 뒤의 [순수익의 견줌](#573-두-묶음의-같은-날-순수익-견줌) 하나다. 기록이 짧아 비는 명세 값(첫 결정의 명세, 60일 창, 놀람 등)은 정책이 학습 때 쓰던 결측 처리(`None`을 "모름"으로 받음, [Portfolio.md 11.11](Portfolio.md#1111-숫자-묶음과-정책의-코드))를 그대로 따르고, 비는 값의 이름을 `missing_inputs`에 적는다.

**파일.** 위의 키는 그대로이고(판 1, `target`의 모양도 같음) 다음이 다르다.

| 키 | 내용 |
| --- | --- |
| `target` | 위의 계좌의 목표 |
| `tranches` | 포트폴리오마다 몫마다 `portfolio`, `choice_day`, `chooses_today`, `weights`, `cash`. 오늘 고르지 않는 몫은 그 몫의 모의 계좌가 지금 든 비중이다. |
| `predictions` | 결정하는 날에 몫마다 쓰는 고르는 날의 워크포워드 예측 |
| `allocation` | 아래 |

`allocation`의 키:

| 키 | 내용 |
| --- | --- |
| `trial`, `rule` | 운용 시도 번호와 규칙(`"grpo"`나 `"equal_weight"`) |
| `fold`, `fingerprint` | 정책의 구간과 지문. 단순한 규칙이면 `null` |
| `learned_on` | 정책이 배운 예측 시도의 `attempt`, `experiment_id`와 그 운용 시도의 연구 설정 `settings_id`. 단순한 규칙이면 배운 것이 없어 `null` |
| `rule_setting` | 3층의 설정 `{"rule", "values", "rebalance_days", "settings_days", "setting_id", "predictions"}`: 규칙의 이름과 값, 두 주기, 배운 정책이면 운용 시도의 설정의 `policy_id`(아래. 탐색 자리가 포트폴리오를 바꿔도 그대로다)와 배운 예측의 실험 ID(단순한 규칙이면 둘 다 `null`). 같은 설정을 다시 돌려 `trial`만 바뀌면 이 칸은 그대로다. 이 칸이 없는 옛 파일은 "모름"이다 |
| `choices` | 그날 쓴 운용 설정의 포트폴리오마다의 선택: 이름 → `{"strategy", "parameters", "settings", "candidate_id"}`([AllocationSetting.choices](../../../src/roboframework/experiments/allocation.py#AllocationSetting.choices)). 값은 적지 않은 것까지 채운 글이라 2층 확인 장부의 `resolved`와 바로 견준다. `candidate_id`는 2층의 확인을 거쳐 탐색 자리로 들어온 것의 후보 ID이고, 처음부터 있던 것은 `null`이다. 정책이 날마다 바꾸는 값은 `settings`(아래)에 있다. **이 칸이 없는 옛 파일은 "모름"이다** |
| `choices_without_trial` | 탐색 자리에서 시험 중인 후보가 있을 때만: 뺀 쪽(나간 것이 돌아오고 후보가 없는 쪽, [5.8](#58-탐색-자리))의 선택. 모양은 `choices`와 같다 |
| `roll_start`, `first_decision_day`, `retrain_days` | 굴리기의 첫날, 첫 결정 날, 다시 학습하는 주기 |
| `holdout_warm_start` | 홀드아웃 이력으로 예열한 모의 정책의 결과에 참으로 적는다. |
| `rebalances_today`, `last_rebalance_day` | 결정하는 날이 결정 시점인지와 마지막으로 다시 정한 날(결정하는 날까지) |
| `weights`, `cash` | 다음 거래일의 목표에 쓴 포트폴리오마다 맡긴 비중과 현금 비중(다시 정한 날이면 정책이 낸 값, 아니면 그 뒤 움직인 값) |
| `policy_weights`, `policy_cash` | 마지막 결정에서 정책이 낸 포트폴리오마다 비중과 현금 비중 |
| `settings` | 포트폴리오마다 지금 하이퍼파라미터 값 |
| `backtest_trades` | 백테스트라면 다음 거래일에 계좌가 매매하는지(결정 시점이거나 어느 포트폴리오의 몫이 고름) |
| `trial_count`, `missing_inputs` | 명세에 넣은 시도 수와 마지막 결정의 입력에서 빈 값의 이름(`<포트폴리오>.report`, `<포트폴리오>.report.<키>…`, `<포트폴리오>.surprise`, `market.<키>`) |

비중은 모두 `Decimal`의 글이다.

**`setting_id`의 셈**([AllocationSetting.policy_id](../../../src/roboframework/experiments/allocation.py#AllocationSetting.policy_id)). 정책의 설정이 뜻으로 같으면 같은 값이다. 시도를 가리는 [운용 설정의 ID](#55-운용-시도)(`AllocationSetting.id`)와 다른 값이고, 그 ID와 시도의 ID는 그대로다. 운용 설정의 ID는 이름표를 바꾸거나 기본값을 글로 적기만 해도 달라져, 진 묶음이 다른 묶음으로 돌아올 수 있기 때문에 따로 둔다.

- 판 1: 다음을 키의 순서로 놓고 빈칸 없이 적은 JSON(UTF-8)의 SHA-256이다. `format`(`roboframework.policy-setting-id/1`), `rule`, `values`(기본값을 채우거나 뺀 정규형. `baseline`이 `B3`가 아니면 쓰이지 않는 `premium_per_day`는 뺌), `portfolios`(포트폴리오마다 [resolved](#917-2층의-확인-명령)의 값을 그 JSON의 글 순서로 놓은 목록), `rebalance_days`, `settings_days`, `risk_aversion`.
- **빠지는 것**: 포트폴리오의 이름과 차례, 씨앗, 탐색 자리의 줄(`exploration`). 같은 전략이 둘이면 둘로 센다.
- **차례를 보지 않는 까닭**: 정책은 이름도 몇 번째인지도 읽지 않는다. 숫자 묶음의 자리는 묶음의 숫자로 정하고([Portfolio.md 7절](Portfolio.md#7-강화학습이-명세를-읽는-얼개)), 학습할 때 무작위로 빼고 섞는다. 이름이나 차례가 바뀌면 그 무작위가 달라져 가중치는 다를 수 있지만, 씨앗만 다른 것과 같은 차이라 같은 설정이다.
- 방법을 바꾸면 `format`의 판을 올린다. 그러면 모든 값이 바뀌므로, 달을 세는 가운데에는 바꾸지 않는다. 전략의 기본값이 바뀌어도 값이 바뀐다.

**만들기.** [make_daily_targets](#56-그날의-목표-비중)에 `allocations`(운용 시도 기록)와 `allocation`(번호), `roll_start`, `retrain_days`, `models_dir`를 더 준다. 번호가 있으면 시도를 고른 뒤 정책을 고르고 홀드아웃을 검사하며, 새 프로세스에서 `allocation_parts`를 부른다. 그날 파일이 이미 있으면 위와 같이 돌려주되, 준 번호가 파일의 `allocation.trial`과 다르면(파일에 `allocation`이 없으면 포함) `ValueError`다.

- `models_dir`를 주면 다시 학습하는 구간마다의 모델을 `<models_dir>/<실험 파일의 SHA-256 앞 16자>-<학습 첫날>-<학습 마지막 날>/`에 두고 다음 날 다시 쓴다. 다시 만들어도 같은 모델이면 같은 예측이다(학습은 씨앗으로 정해짐). 모델은 학습한 날까지의 시세로만 정해지므로, 저장된 시세를 고쳤으면 폴더를 지운다. 주지 않으면 임시 폴더에 학습하고 지운다(날마다 모든 구간을 다시 학습함).

**거부 까닭**(더한 것): `no_policy`(정책이 없거나 깨짐, 위), `no_inputs`(굴리기의 첫날이 홀드아웃 안, 결정하는 날까지 날이 모자람, 학습할 날이 모자람). 나머지 실패는 `failed`다. 모두 종료 코드 4다.

**모델 갈아 끼우기.** 3층 정책을 바꾸려면 새 운용 시도를 돌려(5.5) 성공시키고 그 번호를 준다(`--allocation`이나 `ROBOFRAMEWORK_ALLOCATION_TRIAL`). 1층 예측 시도를 바꾸려면 순위나 `--attempt`로 고른다. 코드는 바꾸지 않는다. 바꾼 날부터 새 파일에 새 번호와 지문이 적히고, 이미 있는 그날 파일은 다른 번호로 다시 부르면 `ValueError`이므로 사람이 치운 뒤 다시 만든다. `models_dir`는 실험 파일의 내용으로 나뉘므로 예측 시도를 바꿔도 지우지 않아도 된다. 운용 설정의 포트폴리오나 주기가 바뀌면 굴리기도 새로 계산되므로(첫날은 그대로) 따로 할 일이 없다.

#### 5.6.2 모든 날로 다시 배운 모델

1층에 합격한 설정을 매매에 쓸 때, 마지막 `training_days`일이 아니라 2016년부터의 모든 날로 다시 배운다([9.2](#92-구간과-쓰임), S63, S68, 9.9의 단계 9). [full_history](../../../src/roboframework/experiments/full_history.py)에 있다. `make_daily_targets`에 `full_history`([FullHistory](../../../src/roboframework/experiments/full_history.py#FullHistory): 긴 시세를 여는 함수, 1층 확인 장부와 홀드아웃 장부의 폴더, 배우기 시작하는 날)를, 명령에는 `--full-history`를 준다. **주지 않으면 앞과 바이트까지 같다.** 가짜 시세로만 시험했다.

- **자격**([require_eligible](../../../src/roboframework/experiments/full_history.py#require_eligible)). 번호로 고른 시도의 후보 ID가 지금 기준의 판으로 1층에 합격했고(관문 5까지), 확인 때의 연구 설정이 지금과 같고, 모의 계좌에 들어갈 자격([may_enter](../../../src/roboframework/experiments/acceptance.py#may_enter), [9.20](#920-1층의-잠근-시험과-비용-견딤))이 있어야 한다. 두 장부로만 보며, 아니거나 장부를 읽을 수 없으면 `no_attempt`다. 순위 1위로는 쓰지 못하고 번호를 꼭 준다(없으면 `ValueError`). 자격은 날마다 다시 본다.
  - 이때만 `early_data`가 있는 시도도 번호로 고를 수 있다([3절](#3-시도-기록)의 예외).
  - **기준의 판(`CRITERIA.version`)을 올리면 옛 판으로 합격한 후보는 자격을 잃어 그날부터 목표가 거절된다.** 판을 올리기 앞에 `--full-history`를 빼거나 다른 번호로 바꾼다.
- **배우기.** 학습만 [FULL_HISTORY_FIRST_DAY](../../../src/roboframework/experiments/full_history.py#FULL_HISTORY_FIRST_DAY)(2016-01-04)부터의 긴 시세로 하고, 예측, 고르는 날, 정책은 2020년부터의 시세로 한다([Backtest.md 6.3](Backtest.md#63-run_walk_forward)의 `history`). 실험 ID, 씨앗, 하이퍼파라미터는 그대로다. 규칙 기반 목표와 [3층 운용 정책](#561-3층-운용-정책으로-정하기) 길에 똑같이 쓴다. 명령은 폐지 종목까지 합친 자료(`require_merged`)가 아니면 목표를 내지 않는다(`failed`).
- **시험한 길이도 함께 만든다.** 견주는 동안에는 마지막 `training_days`일로 배운 모델로도 같은 날의 목표를 만들어 함께 적는다. 매매는 긴 모델의 목표(`target`)로 한다. 목표는 날마다 그날까지의 자료로 다시 배워 내므로, 적힌 두 목표는 모두 그 뒤의 날을 배우지 않고 낸 것이다.
- **기록.** 목표 폴더의 `full_history.json`([LengthBook](../../../src/roboframework/experiments/full_history.py#LengthBook))에 실험 ID마다 날마다의 두 목표와 끝낸 견줌(`checks`)을 둔다. 지우면 견줌이 처음부터 다시 시작하고, 시험한 길이로 돌아간 것도 잊는다. 읽을 수 없으면 돌아갔는지 알 수 없으므로 `failed`로 거절한다.
- **견줌**([run_due_checks](../../../src/roboframework/experiments/full_history.py#run_due_checks)). 두 목표가 모두 있고 시세도 있는 거래일이 [LENGTH_CHECK_DAYS](../../../src/roboframework/experiments/full_history.py#LENGTH_CHECK_DAYS)(63일, 126일)만큼 찼을 때 한 번씩, 모두 두 번이다. 늘 첫 63일과 첫 126일로 셈하므로 늦게 돌려도 결과가 같다. 두 목표를 같은 비용과 체결 씨앗으로 따라 돌려 씨앗을 평균하고, 시장 영향을 뺀 날마다 수익의 차이(긴 것 − 시험한 것)를 뒤로 5일까지 깎은 t값이 **−2 이하**면 시험한 길이로 돌아간다. 돌아간 뒤에는 긴 모델을 배우지 않고, 두 번을 모두 지나면 시험한 길이를 배우지 않는다.
- **견줌은 목표를 막지 않는다.** 견줌, 시험한 길이의 학습, 기록 쓰기가 실패하면 까닭을 `problem`에 적고(명령은 표준 오류로도 알림) 목표는 낸다. 실패한 견줌은 다음 날 다시 한다. 긴 모델의 학습이 실패하면 목표를 내지 않는다.
- **목표 파일**에 `full_history` 칸이 더해진다.

| 키 | 내용 |
| --- | --- |
| `used` | 매매에 쓴 모델: `full`(모든 날)이나 `tested`(시험한 길이로 돌아감) |
| `first_day`, `early_data` | 배우기 시작하는 날과 긴 시세의 표시(돌아갔으면 `null`) |
| `compared_days` | 이 날의 앞까지 견줄 수 있게 쌓인 거래일의 수 |
| `checks` | 끝낸 견줌마다 `day_count`, `start`, `end`, `t`, `reverts` |
| `tested` | 시험한 길이의 `target`과 두 모델의 예측의 순위 상관 `rank_correlation`(`day`, `value`, `stock_count`). 만들지 않았으면 `null` |
| `problem` | 견줌이나 기록이 실패한 까닭, 없으면 `null` |

- 그날 파일이 이미 있는데 `full_history` 칸이 없으면 `ValueError`다. 사람이 치운 뒤 다시 만든다. 거꾸로 칸이 있는 파일은 `--full-history` 없이 불러도 그대로 돌려준다.
- **시간과 메모리는 재지 않았다.** 시세를 두 번 열고(2020년부터와 2016년부터) 모델을 두 번 배우므로 지금보다 길고 크다. 켜기 앞에 실제 자료로 한 번 재어 [목표 서비스](Deploy.md#137-목표-서비스)의 시간 한도와 견준다.

#### 5.6.3 1층이 "없음"인 날의 현금 목표

1층의 예측을 "없음"으로 둔 동안([9.8](#98-아무것도-지나지-못하면)) 종목 없이 현금 1의 목표를 낸다. `make_daily_targets`에 `cash_only=True`를, 명령에는 `--attempt none`을 준다. 주지 않으면 앞과 바이트까지 같다.

- 시도를 고르거나 배우지 않고 시세도 열지 않는다. 그래서 `stale_quotes`, `stale_adjusted`, `no_attempt`로 막히지 않고 새 프로세스도 띄우지 않는다. 결정하는 날과 거래일 달력의 검사(`stale_calendar`, `unknown_calendar`)는 다른 목표와 같다.
- **파일**은 위의 키 그대로다. `attempt`, `experiment_id`, `ranking_quarter`는 `null`, `chosen_by`는 `"none"`, `target`은 `{"weights": [], "cash": "1"}`, `tranches`는 빈 목록, `predictions`는 `{"prediction_name": null, "days": {}}`다. `allocation`과 `full_history`는 없다. 읽는 쪽은 `attempt`가 `null`일 수 있는 것을 알아야 한다.
- **틀린 짝은 거절한다**(`ValueError`, 명령은 2): 시도 번호, 운용 시도 번호(`--allocation`), `--full-history`와 함께 준 것. 굳힌 번호나 정책을 쓰려는지 현금을 쓰려는지 알 수 없기 때문이다. 명령에서 `--attempt`를 번호와 `none`으로 두 번 준 것도 거절한다.
- **환경 변수 `ROBOFRAMEWORK_ALLOCATION_TRIAL`은 이때 쓰지 않는다.** 늘 켜 두는 서비스의 설정이라, 1층만 "없음"으로 바꾼 날에 목표가 거절되어 보유를 팔지 못하는 일을 막기 위해서다. 값이 틀려도 현금의 목표를 막지 않게 읽어 풀지 않고, 쓰지 않았다고 표준 오류에 알린다. `ROBOFRAMEWORK_ALLOCATION_START`도 이때 읽지 않는다. 목표 서비스는 1층이 "없음"이면 `--allocation`을 넘기지 않아야 한다(infra).
- 그날 파일이 이미 있으면 그 파일도 현금 목표여야 하고, 아니면 `ValueError`다. 거꾸로 현금 목표의 파일이 있는 날에 현금을 달라고 하지 않았으면, 번호를 주지 않은 부름(순위)도 `ValueError`다(명령은 2). 그대로 돌려주면 "없음"을 푼 날에 보유를 모두 파는 목표가 성공으로 보이기 때문이다. 글에는 그 파일이 현금의 목표라는 것과, 파일을 옮기고 다시 부르라는 것을 적는다.
- 그날 파일에 `attempt`, `settings_id`, `close_day`, `chosen_by` 가운데 하나라도 없으면 무엇으로 만든 것인지 모르므로, 어느 부름이든 없는 칸의 이름을 적은 `ValueError`로 거절한다.

#### 5.6.4 가리키는 파일의 1층과 정책

운용 시도의 번호 대신, 믿는 코드가 두는 파일 하나가 1층과 다시 배운 정책을 함께 정한다([EngineRetrain.md 9.1](EngineRetrain.md#91-단계-2-가리키는-파일을-읽는-길), M6-T4의 단계 2). 읽는 코드는 [roboframework.experiments.policy_pointer](../../../src/roboframework/experiments/policy_pointer.py)이고 쓰는 코드는 engine이 맡는다. **켜는 것은 사람이다.** `make_daily_targets`에 `policy_pointer`(`live` 폴더)를, 명령에는 `--policy-pointer <live 폴더>`를 준다. 주지 않으면 앞과 바이트까지 같다.

**폴더의 모양.** `<live>/`[current.json](../../../src/roboframework/experiments/policy_pointer.py#POINTER_FILE)과 `<live>/`[policies](../../../src/roboframework/experiments/policy_pointer.py#POLICIES_FOLDER)`/<이름>/`이다. 정책의 폴더에는 [deploy.json](#551-두-구간-시험과-운용할-정책)과, 그 `policy`가 적은 자리(예: `seeds/0/policy/`) 그대로의 정책 파일 둘이 있다. `current.json`에서 읽는 칸은 다음이고, 나머지 칸(`changed_by`, `stage`, `used_from`, `previous`)은 보지 않는다.

| 칸 | 내용 |
| --- | --- |
| `format`, `format_version` | `"roboframework.policy-pointer"`, 1 |
| `account` | `"paper"`. 다른 값은 거부한다(실전의 파일은 [5.6.6](#566-실전-계좌의-목표)) |
| `prediction` | 굳힌 1층: `attempt`, `experiment_id`, `settings_id`, `roll_start`, 예열을 승인했으면 `holdout_warm_start: true` |
| `policy` | `policies/` 아래의 폴더 이름. 경로 구분자나 `..`가 있으면 거부한다 |
| `fingerprint` | 정책 파일의 [지문](#561-3층-운용-정책으로-정하기) |
| `test_id`, `setting_id`, `training_end` | 통과한 시험의 ID, 운용 설정의 ID(`AllocationSetting.id`), 배운 끝 |
| `month`, `changed_at` | 배운 달(`YYYY-MM`)과 바뀐 때(시간대가 있는 시각) |

**읽기.** [read_policy_pointer](../../../src/roboframework/experiments/policy_pointer.py#read_policy_pointer)`(folder, allocations, day, account=None) -> `[PointedPolicy](../../../src/roboframework/experiments/policy_pointer.py#PointedPolicy)가 파일을 읽고 서로 맞는지 본다. 정책의 폴더는 [read_deployed_policy](../../../src/roboframework/experiments/policy_pointer.py#read_deployed_policy)`(folder) -> `[DeployedPolicy](../../../src/roboframework/experiments/policy_pointer.py#DeployedPolicy)가 읽고, [두 묶음의 견줌](#573-두-묶음의-같은-날-순수익-견줌)도 같은 함수를 쓴다. 다음 가운데 하나라도 어긋나면 [PointerUnusable](../../../src/roboframework/experiments/policy_pointer.py#PointerUnusable)이고 목표는 `no_policy`로 거부된다. 정책 폴더의 검사는 [read_checked_policy](../../../src/roboframework/experiments/policy_pointer.py#read_checked_policy) 하나이고 [함께 굴리는](#565-같은-날에-모델들을-함께-굴리기) 후보도 그것으로 본다. **앞의 정책이나 운용 시도의 정책으로 돌아가지 않는다.**

- 파일이나 폴더가 없거나, 읽을 수 없거나, 모양과 판이 다르다. `source`가 없는 옛 `deploy.json`도 그렇다.
- 가리키는 파일과 정책의 폴더가 다르다: 지문, 시험의 ID, 설정의 ID, 배운 끝, 1층의 시도 번호·실험 ID·연구 설정 ID.
- `deploy.json`의 두 시험이 모두 통과가 아니거나, 시험의 ID가 이 설정·씨앗들·1층·연구 설정으로 셈한 것과 다르다.
- `deploy.json`의 `source.allocation_trial`이 운용 시도 기록에 성공한 시도로 없거나, 그 시도의 설정이나 1층이 정책의 것과 다르다. 그 시도의 구간 정책 파일은 보지 않는다.
- 배운 끝이 주문할 날보다 앞이 아니다.
- 정책의 구조가 설정의 `grpo_settings()`와 다르다(위의 `load_policy`가 새 프로세스에서 봄).

**목표.** 위의 3층 목표와 같은 길이고 다음만 다르다.

- **1층은 굳힌 번호다.** 순위를 보지 않고 `choose_attempt`에 `prediction.attempt`를 준다. 그 시도의 실험 ID나 연구 설정이 가리키는 파일의 것과 다르거나, 지금 연구 설정과 다르거나, 성공한 시도가 아니면 `no_attempt`다. `chosen_by`는 `"policy"`이고 `ranking_quarter`는 `null`이다.
- **굴리기의 첫날은 `prediction.roll_start`다.** 새 분기의 순위 1위가 바뀌어도 `no_inputs`가 되지 않는다. `holdout_warm_start`를 승인한 모의 포인터에서만 홀드아웃 안의 시세를 초기 상태에 쓴다.
- **틀린 짝은 거절한다**(`ValueError`, 명령은 2): 시도 번호(`--attempt`, `none`도), 운용 시도 번호(`--allocation`), `--roll-start`. 명령은 환경 변수 `ROBOFRAMEWORK_ALLOCATION_TRIAL`이나 `ROBOFRAMEWORK_ALLOCATION_START`가 있어도 거절한다. 어느 쪽을 쓰려는지 알 수 없기 때문이다. 명령은 가리키는 파일의 자리를 환경 변수에서 읽지 않는다(서비스가 인자로 넘김).
- **`--full-history`와 함께 쓸 수 있다.** 굳힌 번호를 `--attempt`로 치고 자격은 [5.6.2](#562-모든-날로-다시-배운-모델)대로 본다. `early_data` 표시가 있는 시도도 그때만 풀린다.
- **탐색 자리**는 번호로 줄 때와 같다. 자리의 바탕 설정이 정책의 설정과 다르면 `no_policy`다.
- **파일의 칸.** `allocation`에 `source`(`"deployed"`)와 `deployed`(`account`, `policy`, `test_id`, `setting_id`, `training_end`, `month`, `changed_at`)를 더한다. `trial`은 정책이 나온 운용 시도의 번호(`source.allocation_trial`), `fold`는 `null`, `fingerprint`는 정책 파일의 지문이다. 판은 올리지 않는다(칸을 더하기만 함). 운용 시도의 번호로 만든 파일에는 `source`가 없고, 없으면 운용 시도의 정책이다. 앞의 파일과 바이트까지 같게 두려고 적지 않는다.
- **같은 날의 파일.** 그날 파일이 이미 있으면 `source`, 지문, 1층의 번호, 굴리기의 첫날이 지금 가리키는 것과 모두 같을 때만 돌려주고, 하나라도 다르면 `ValueError`다. 그래서 가리키는 파일이 바뀌어도 그날 목표는 다시 만들어지지 않는다. 가리키는 파일을 읽을 수 없으면 그날 파일이 있어도 `no_policy`다. 거꾸로 가리키는 파일로 만든 날에 운용 시도의 번호를 주면, 번호가 같아도 정책이 다르므로 `ValueError`다.

#### 5.6.5 같은 날에 모델들을 함께 굴리기

주문하는 모델과 함께, 다시 배운 후보와 이전 모델이 **진짜 자료에서 탈 없이 목표를 내는지** 날마다 본다([EngineRetrain.md 5.2](EngineRetrain.md#52-함께-굴리기), M6-T4의 단계 5). 코드는 [roboframework.experiments.shadow_targets](../../../src/roboframework/experiments/shadow_targets.py)이고 명령은 `shadow-targets`다. 주문하지 않고, 아침의 목표 폴더와 모델 폴더에 닿지 않으며, **수익률, 총자산, 보상, 매매 수는 적지도 출력하지도 않는다.** 부르는 것은 믿는 코드(engine)가 맡는다.

**하는 일** [make_shadow_targets](../../../src/roboframework/experiments/shadow_targets.py#make_shadow_targets)`(*, journal, allocations, settings, day, policy_pointer, policies, shadow_dir, models_dir, load_data, index_days, calendar, apart=(), retrain_days=20, trial_count=None, full_history=None) -> dict`

- **모델.** 첫 모델은 늘 [가리키는 파일](#564-가리키는-파일의-1층과-정책)의 것(쓰는 모델)이고, `policies`는 더 굴릴 정책의 폴더(`deploy.json`이 있는 곳)와 지문의 짝이다. 1층의 번호, 굴리기의 첫날, 운용 설정은 가리키는 파일의 것을 모든 모델이 함께 쓴다.
- **셈은 아침의 목표와 같다.** 같은 자료, 결정하는 날(`day`의 직전 거래일), 시도 수면 목표도 비중도 같다. 탐색 자리도 같게 따른다. 결정하는 날 뒤의 시세는 읽지 않는다. 시도 수는 그날의 첫 모델이 쓴 것을 나머지도 쓴다.
- **모든 날로 다시 배운 1층**은 `full_history`를 줄 때만 쓴다. 시험한 길이로 돌아갔는지는 아침의 목표 폴더에 있는데 여기서는 그 폴더를 읽지 않으므로, 부르는 쪽이 그날 목표 파일의 `full_history.used`가 `"full"`일 때만 준다.
- **모델마다 새 프로세스에서 차례로** 굴린다([밤에 나눠 배우기](#551-두-구간-시험과-운용할-정책)의 프로세스와 같아, 명령이 죽으면 함께 끝난다). 1층의 모델은 `models_dir`에 두고 함께 쓴다. 깨진 모델이 있으면([broken_model](../../../src/roboframework/experiments/live_allocation.py#broken_model)) 이름을 말하고 멈춘다. `models_dir`와 `shadow_dir`가 기록 폴더나 `apart`(아침의 목표와 모델, 장부)와 겹치면 `ValueError`다.

**기록** `<shadow_dir>/<YYYY-MM>/<YYYY-MM-DD>.json`. 달은 `day`의 달이다.

| 칸 | 내용 |
| --- | --- |
| `format`, `format_version` | `"roboframework.retrain-shadow"`, 1 |
| `day`, `close_day` | 주문할 날과 결정하는 날 |
| `prediction` | 굳힌 1층: `attempt`, `experiment_id`, `settings_id`, `roll_start` |
| `retrain_days`, `trial_count`, `full_history` | 굴리기의 값. `full_history`는 모든 날로 배운 1층이면 참 |
| `used` | 쓰는 모델의 지문 |
| `models` | 모델마다 아래의 칸. 첫째가 쓰는 모델 |

| `models`의 칸 | 내용 |
| --- | --- |
| `fingerprint` | 정책 파일의 지문(부른 쪽이 준 것) |
| `refused`, `message` | 목표를 내지 못한 까닭([RefusalReason](../../../src/roboframework/experiments/targets.py#RefusalReason))과 글. 냈으면 `null`이고, 거부면 아래 칸이 모두 `null`이다 |
| `decided`, `last_rebalance_day` | 그날이 비중을 새로 정하는 날인지와, 마지막으로 정한 날 |
| `weights`, `cash` | 정책이 마지막으로 정한 포트폴리오마다의 비중(`policy_weights`)과 현금. 숫자다 |
| `difference` | 쓰는 모델과의 비중의 차이(현금도 넣은 절댓값의 합의 절반). 쓰는 모델 자신이거나 쓰는 모델이 거부됐으면 `null` |
| `target` | 종목마다의 목표 비중과 현금([목표 파일](#56-그날의-목표-비중)의 `target`과 같은 모양) |
| `missing_inputs` | 정책의 빈 입력의 이름 |

- **적는 거부와 적지 않는 탈.** 다시 해도 같은 것만 적는다: `no_policy`(폴더가 없거나 깨짐, 지문·설정·1층·시험이 다름, 통과하지 않은 시험, 없는 운용 시도, 배운 끝이 그날보다 앞이 아님. 아침의 가리키는 파일과 같은 함수 [read_checked_policy](../../../src/roboframework/experiments/policy_pointer.py#read_checked_policy)로 봄), `no_inputs`, 그리고 굴리기가 낸 값의 오류(`failed`). 자료가 아직 없음(`stale_*`), 프로세스의 죽음, 메모리나 디스크 부족(PyTorch와 XGBoost가 다른 예외로 낸 것도, [5.5.1](#551-두-구간-시험과-운용할-정책)의 표와 같음)은 **적지 않고** 멈춘다. 다음 부름이 이어서 한다. 끝내 못 하면 그날은 기록에 없거나 그 모델이 빠져, 읽는 쪽이 빠진 날로 센다. 컴퓨터의 탈을 후보의 거부로 세지 않기 위해서다.
- **잇기.** 모델 하나를 마칠 때마다 파일을 바꿔 쓴다. 다시 부르면 이미 적은 모델은 굴리지도 고치지도 않고 없는 모델만 더한다. 모두 있으면 시세를 열지 않는다. 가리키는 정책, 1층, 굴리기의 값이 그 파일과 다르면 `ValueError`이고 파일은 그대로다. 깨진 파일도 덮지 않는다. 겹쳐 부르면 뒤의 것이 멈춘다(잠금).
- **종료 값**: 0 모두 적음(거부를 적은 것도), 1 죽음이나 뜻밖의 실패(다시 부르면 잇는다), 2 인자나 설정이나 파일이 틀림, 3 시세가 갱신되지 않음, 4 그날은 어느 모델도 굴릴 수 없음(가리키는 파일을 못 씀, 1층을 못 씀, 달력을 모름). 3과 4는 `{"shadow": null, "reason", "message"}`를 출력한다.

#### 5.6.6 실전 계좌의 목표

완화 모의 검증으로 전환한 묶음에는 별도 형식 판 3의 `pilot` 포인터를 쓴다. 포인터는 `soft-pilots/`에 동결한 20거래일 증거의 해시와 예측 시도 및 시작일을 가리킨다. 종전의 정책, 단순 규칙과 현금은 판 2를 쓴다. [LivePilot](../../../src/roboframework/experiments/live_pointer.py#LivePilot), [SOFT_PILOTS_FOLDER](../../../src/roboframework/experiments/live_pointer.py#SOFT_PILOTS_FOLDER), [read_live_pilot](../../../src/roboframework/experiments/live_pointer.py#read_live_pilot)

장부에 반영한 뒤에 증거에 든 예측과 정책으로 목표를 만든다. 모의 때의 굴리기 시작일, 예측 시도 수, 다시 배우는 간격을 쓰고 목표 파일에 `soft_pilot` 출처와 증거의 해시를 적는다. 이미 만들어 둔 목표도 같은 증거와 장부를 다시 확인한다. [require_pilot_target](../../../src/roboframework/experiments/live_pointer.py#require_pilot_target)

실전 계좌의 목표를 만드는 길이다(M7-T4의 7단계, [EngineLive.md 4.3](EngineLive.md#43-실전-목표를-만드는-길)). `make_daily_targets`에 `live_pointer`(실전의 `live-account/` 폴더)와 `live_ledger`(실전 장부의 폴더)를, 명령에는 `--live <실전의 폴더>`를 준다. 주지 않으면 앞과 바이트까지 같다. 다만 `account`에 `"live"`를 적는 것은 이 길만 한다.

**실전의 가리키는 파일.** `<실전의 폴더>/current.json`이다. 모의의 것([5.6.4](#564-가리키는-파일의-1층과-정책))과 형식 이름이 같고 계좌와 형식 판이 실전의 것을 확인한다. [LivePointer](../../../src/roboframework/experiments/live_pointer.py#LivePointer)가 그 내용이고 [read_live_pointer](../../../src/roboframework/experiments/live_pointer.py#read_live_pointer)`(folder)`가 읽는다. 쓰지 않는 묶음은 `null`이고, `pilot` 칸은 판 3에만 있다.

| 칸 | 내용 |
| --- | --- |
| `format`, `format_version` | `"roboframework.policy-pointer"`, 종전은 2, 완화는 3 |
| `account` | `"live"`. 다른 이름이면 [WrongAccount](#56-그날의-목표-비중)(명령은 2) |
| `kind` | [PointerKind](../../../src/roboframework/experiments/live_pointer.py#PointerKind): `"policy"`(다시 배운 정책), `"pilot"`(완화 모의 검증의 정책), `"rule"`(`equal_weight`의 운용 시도), `"cash"`(모두 팔 때의 현금 1) |
| `planned` | 이 파일을 넣은 장부의 `planned` 줄의 해시(64자). 장부가 적는 파일의 해시는 이 칸을 빼고 셈한다 |
| `changed_at` | 바꾼 때(시간대가 있는 시각) |
| `prediction` | 1층([LivePrediction](../../../src/roboframework/experiments/live_pointer.py#LivePrediction)): `attempt`, `experiment_id`, `settings_id`, `roll_start`, `full_history`(모든 날로 다시 배우면 참). 현금이면 `null` |
| `policy` | [LivePolicy](../../../src/roboframework/experiments/live_pointer.py#LivePolicy): `name`(`policies/` 아래의 폴더), `fingerprint`, `test_id`, `setting_id`, `training_end`, `month`. `kind`가 `policy`일 때만 |
| `rule` | [LiveRule](../../../src/roboframework/experiments/live_pointer.py#LiveRule): `name`([LIVE_RULE](../../../src/roboframework/experiments/live_pointer.py#LIVE_RULE), `"equal_weight"`), `allocation_trial`(운용 시도 번호), `setting_id`(`AllocationSetting.id`). `kind`가 `rule`일 때만 |
| `pilot` | `evidence_id`(완화 모의 검증 증거의 해시). `kind`가 `pilot`일 때만 |

**읽기.** 다음이면 [PointerUnusable](#564-가리키는-파일의-1층과-정책)이고 목표는 `no_policy`다. 앞의 것이나 현금으로 바꾸지 않는다.

- 폴더나 파일이 없거나 링크다. 정책의 폴더와 그 안의 파일도 링크이면 거절한다. 다른 곳의 파일이 실전에 쓰이지 않게 하기 위해서다.
- 보통 파일이 아니거나, 64KiB보다 크거나, JSON이 아니거나, 같은 칸이 두 번 있다.
- 모르는 칸이 있거나, 칸이 빠졌거나, 값의 모양이 틀렸거나, `kind`와 묶음이 맞지 않는다.

**쓰는 것인지 보기.** [choose_live](../../../src/roboframework/experiments/targets.py#choose_live)`(folder, pointer, day, *, journal, allocations, settings)`가 1층의 시도와 3층의 정책을 고른다. 쓰기 앞과 목표를 만들 때 같은 함수로 본다.

- 1층은 `choose_attempt`로 고르고 실험 ID와 연구 설정이 파일의 것과 같아야 한다(`no_attempt`). 상자에서 계산한 열을 읽는 실험은 [거기서 거절된다](#59-에이전트의-코드가-계산한-열)(`cannot_rerun`). 굴리기의 첫날은 홀드아웃 뒤여야 한다(`no_inputs`).
- 다시 배운 정책은 [read_live_policy](../../../src/roboframework/experiments/live_pointer.py#read_live_policy)가 링크를 거른 뒤 `read_checked_policy`로 보고 [PointedLivePolicy](../../../src/roboframework/experiments/live_pointer.py#PointedLivePolicy)를 낸다. 규칙은 성공한 `equal_weight` 시도이고 설정의 ID가 파일의 것과 같아야 한다. 규칙은 배우지 않으므로 그 시도가 어느 예측으로 돌았는지는 보지 않는다.
- **[탐색 자리](#58-탐색-자리)는 실전에 쓰지 않는다.** 그 자리는 모의에서 시험 중인 후보를 넣는 곳이라, 따르면 장부를 거치지 않고 실전의 묶음이 바뀐다. 설정 자체에 시험 중인 후보가 든 것도 `no_policy`다.
- `full_history`가 참이면 [5.6.2의 자격](#562-모든-날로-다시-배운-모델)을 본다. 두 장부의 폴더를 주지 않았으면 `ValueError`다.
- 현금이면 시도 기록, 시세, 모델을 열지 않는다. [현금의 목표](#563-1층이-없음인-날의-현금-목표)와 같은 파일이다.
- 실전에 들어갈 자격(두 계좌의 차례, 손실의 문)과, 이 파일이 장부의 지금 줄의 것인지는 여기서 보지 않는다. 앞은 넣는 명령이, 뒤는 [주문 명령](EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사)이 본다.

**쓰기** [write_live_pointer](../../../src/roboframework/experiments/live_pointer_change.py#write_live_pointer)`(folder, pointer, *, journal=None, allocations=None, settings=None, full_history=None, clock=None) -> Path | None`. 장부의 줄은 쓰지 않는다. `clock`은 지금 시각을 주는 함수이고 없으면 컴퓨터의 시계다. 부르는 쪽이 `planned` → 이 함수 → `entered`의 차례를 지킨다.

1. 바꾼 때(`changed_at`)가 서울의 07:00~18:00이면 거절한다. 아침의 목표와 주문 사이에 바뀌지 않게 하기 위해서다. 현금도 같다.
2. 위의 두 검사를 모두 한다. 쓰일 첫날(07:00 앞이면 그날, 18:00부터는 다음 날)로 본다. 현금은 기록이 깨져 있어도 쓸 수 있게 모양만 본다.
3. 있던 파일을 [previous](../../../src/roboframework/experiments/live_pointer.py#PREVIOUS_FOLDER)`/<바꾼 때(UTC)>-<내용의 SHA-256 앞 16자>.json`에 그대로 남긴다. 깨진 파일도 남기고 바꾼다. 남기지 못하면 바꾸지 않는다. 있던 것이 링크나 폴더면 거절한다.
4. 쓰기 바로 앞에 `clock`으로 시각을 다시 본다. 07:00~18:00이 되었거나, 쓰일 첫날이 `changed_at`으로 본 것과 다르거나, `clock`의 값에 시간대가 없으면 `ValueError`이고 있던 파일은 그대로다(3에서 남긴 사본은 남는다). 2의 검사나 잠금을 기다리는 동안 때가 지났을 수 있기 때문이다.
5. 다 쓴 뒤 바꿔 넣는다. 바꿔 넣은 뒤에 실패하면(폴더의 fsync) 있던 내용으로 되돌리고 실패를 낸다. 되돌리기도 실패하면 새 내용이 남았을 수 있다고 적은 `OSError`다. 그때는 사람이 파일을 봐야 한다. 남긴 파일의 자리를 돌려주고, 있던 것이 없거나 내용이 같으면 `None`이다.

2부터 5까지 폴더의 잠금(`.lock`)을 쥔다([write_lock](Data.md#1-원칙)). 두 쪽이 함께 바꿔도 임시 파일이 섞이지 않고, **실패했다고 답한 쪽의 내용은 남지 않는다.** 다른 쪽이 쥐고 있으면 30초까지 기다리고, 넘으면 `StorageError`로 아무것도 바꾸지 않는다. 뒤에 쓴 쪽이 앞에 쓴 내용을 `previous/`에 남긴다. 잠금 파일이 링크면 거절한다.

**목표의 파일.** 맨 바깥에 `account`(`"live"`)와 `pointer`(읽은 가리키는 파일의 내용 그대로)를 더한다. 읽는 쪽은 `account`로 계좌를, `pointer`(그 안의 `planned`)로 장부의 줄을 견준다. `chosen_by`는 정책과 규칙이면 `"policy"`, 현금이면 `"none"`이다. 다시 배운 정책이면 `allocation.source`와 `deployed`도 5.6.4처럼 적는다. 그날 파일이 이미 있으면 `pointer`가 지금 파일의 내용과 같을 때만 돌려준다.

**목표의 폴더는 계좌마다 따로다.** 폴더에 다른 계좌의 목표가 하루라도 있으면 아무것도 쓰지 않고 `ValueError`(명령은 2)다. 그날의 파일이 아니어도 같다. `account`가 없는 파일은 모의의 것이다. 모의도 실전의 목표가 있는 폴더를 거절한다. 읽을 수 없는 목표 파일은 누구의 것인지 모르므로 실전은 거절하고, 모의는 앞처럼 넘어간다. 이름이 날짜여도 보통 파일이 아니면(이름 있는 파이프, 폴더) 목표가 아니므로 두 계좌 모두 열지 않고 건너뛴다. 읽다가 멈추지 않기 위해서다. 그날의 자리에 그런 것이 있으면 `ValueError`다. 보통 파일을 가리키는 링크는 읽는다.

**틀린 부름은 거절한다**(`ValueError`, 명령은 2): 시도 번호, 운용 시도 번호, 굴리기의 첫날, 현금, `policy_pointer`, `close`(묵은 날의 종가로 주문하지 않게 한다), 모의의 이름을 함께 준 것, 장부의 폴더를 주지 않은 것. 명령은 이에 더해 다음을 거절한다.

- 환경 변수 `ROBOFRAMEWORK_ALLOCATION_TRIAL`, `ROBOFRAMEWORK_ALLOCATION_START`, [FIRST_LAYER_VARIABLE](../../../src/roboframework/experiments/cli.py#FIRST_LAYER_VARIABLE)(`ROBOFRAMEWORK_TARGETS_ATTEMPT`) 가운데 하나라도 값이 있음. 마지막 것은 서비스가 읽는 1층의 번호다. 목표 명령은 값을 쓰지 않고 있는지만 본다.
- `--targets-dir`이나 `--models-dir`이 없음. 기본값이나 `ROBOFRAMEWORK_TARGETS_MODELS_DIR`이 모의의 폴더라 인자로만 받는다.
- `--full-history`를 줌(파일이 정함). `--confirmation-dir`과 `--holdout-dir`은 함께 줄 수 있고, 파일이 켰을 때만 쓴다.

**장부의 `length` 줄.** 장부는 [read_ledger](EngineLive.md#61-장부의-코드)로 읽고 마지막 `length` 줄만 쓴다. 모의의 명령은 환경 변수 `ROBOFRAMEWORK_LIVE_LEDGER_DIR`이 있을 때만 읽는다. **없으면 목표 파일과 출력이 앞과 바이트까지 같다.**

- 장부를 주었고 모든 날로 배우는 1층이면, 다음 가운데 하나일 때 시험한 길이로 만든다(`used`가 `tested`): 줄의 실험이 이 1층이고 첫날이 되었다. 앞서 이 1층으로 낸 이 계좌의 마지막 목표가 이미 시험한 길이다. 스스로 견준 기록이 돌아갔다. 뒤의 둘은 장부의 줄이 다른 1층의 것으로 바뀌어도 긴 길이로 돌아가지 않게 한다.
- 견준 기록이 아니라 앞의 둘 때문이면 `full_history`에 `reverted_by`(`"ledger"`나 `"previous_targets"`)를 더하고, 긴 모델을 배우지 않고 견주지도 않는다.
- **장부를 읽지 못하면** 실전은 `no_ledger`로 거절한다(4). 그날 파일이 있어도, 현금이어도 같다. 모의는 목표를 만들고 맨 바깥에 `ledger`(`"unknown"`)를 적으며 표준 오류로 알린다. 길이는 앞 목표의 것을 잇고, 앞 목표가 없으면 스스로 견준 기록만 따른다.
- 끝맺지 않은 `planned`가 있어도 `length` 줄은 읽힌다. 그날 주문하지 않는 것은 주문 명령이 정한다.

#### 5.6.7 모의 보유 종목의 추가 예측

`targets --paper-holdings-file <파일>`을 주면 그날 쓰는 1층 모델로 거래대금 순위 밖의 보유 주식도 예측한다. [보유 종목 예측](../../../src/roboframework/backtest/predictions.py#predict_held_stocks)은 그날의 기본 종목군을 먼저 고르고, 그날 종가와 필요한 통계량이 있는 국내 보유 주식을 더한다. 순위 모델의 이 예측은 확장한 종목군에서 잰다. 결과에는 상태, 조회 시각, 예측일과 종목별 점수를 담는다. 자료가 부족해 예측하지 못한 보유 종목도 종목 코드와 함께 남긴다. 계좌 자료가 없거나 오래된 경우는 보유가 0종목인 경우와 구별한다.

보유 분석용 결과는 목표 문서의 `held_predictions`에 넣는다. 이 값은 오늘 목표에 쓰는 모의 조회와 기준 종가일의 예측을 묶은 것이다. 저장 시세에서 국내 주식으로 확인할 수 없거나 종가·통계량을 구할 수 없는 코드는 예측 불가로 남는다. 과거 워크포워드 예측, 2층의 신규 매수 후보, 3층의 배분과 주문 목표는 기존 기본 종목군과 전략을 따른다. 이미 만들어진 목표를 돌려줄 때는 보유 자료를 다시 읽지 않는다.

`--account paper`, `--apply-paper-holdings`, `--paper-holdings-file`을 함께 지정하면 모의 목표에 보유 판단을 적용한다. 기준 종가일에 읽은 보유 목록이 필요하다. 확인된 빈 목록을 허용한다. 전체 목록이나 이 날의 예측을 신뢰할 수 없으면 새 목표를 내지 않는다. 설정을 끄면 기존 판 1과 보고 전용 경로를 쓴다. 같은 모의 폴더의 지난 판 1·2는 함께 보존한다. 그날 파일이 이미 다른 판으로 만들어졌으면 새 설정으로 다시 만들려는 요청을 거절한다.

기준 종가일에는 기본 종목군과 시세가 있는 보유를 같은 모델로 한 번에 예측한다. 같은 계산으로 나온 점수와 종목군을 예측 전략의 기준일 판단에 전달한다. 과거의 순환 계좌 기록과 전략별 운용 정책은 기존 계산을 잇는다. 전략별 판단은 기존 운용 비중으로 합치므로 예측 전략이 한 보유를 내보내도 다른 전략이 남긴 비중은 유지된다. 점수가 없는 보유의 양의 목표는 현금 비중으로 돌리고 검토 대상으로 기록한다. 그 결과를 모의 `account: "paper"`의 목표 파일 판 2로 쓰며, `holdings_review.known`에는 확인한 보유 코드 전체, `holdings_review.review`에는 예측 자료가 없는 보유 코드를 적는다. [주문 파일과 수량 보호](EngineTrading.md#93-목표-파일)

기본 목표의 [당일 계산](../../../src/roboframework/backtest/validation.py#make_live_targets)과 3층을 쓸 때의 [워크포워드](../../../src/roboframework/backtest/validation.py#predict_forward)는 그날 쓰는 모델을 다시 학습하지 않고 추가 보유 종목도 예측한다. [보유 종목군 시험](../../../tests/unit/roboframework/backtest/test_forward_predictions.py#TestPredictHeldStocks)과 [미래 시세 차단 시험](../../../tests/unit/roboframework/backtest/test_live_targets.py#TestMakeLiveTargets.test_later_quotes_change_nothing), [추가 계산 실패 시험](../../../tests/unit/roboframework/backtest/test_live_targets.py#TestMakeLiveTargets.test_the_supplemental_forecast_can_fail_without_losing_the_target)으로 기본 목표가 유지되는지 본다.

### 5.7 모델 관리 화면이 읽을 자료

> [!NOTE]
> 2층(`portfolio`)을 포함한 세 층 공통 관리 단위와 독립 교체(1단계 읽기 API·앱 화면, 2단계 2층 묶음 분리와 3층 재사용·재학습 조건)는 [Portfolio.md 14절](Portfolio.md#14-세-층-공통-관리-단위와-독립-교체s88)에 있다. 아래는 1단계 읽기 전용 `portfolio` 확장까지 포함한다.

모델 관리 화면(M4-T4)이 읽을 자료를 시도 기록에서 **읽기만 해서** JSON으로 낸다. [roboframework.experiments.catalog](../../../src/roboframework/experiments/catalog.py)에 있다. 시도로 세지 않고, 시도 기록·순위·목표 파일·매매 설정을 고치지 않으며, 시세와 모델을 열지 않는다. 화면과 API는 다음 일이다.

**읽는 곳** [CatalogSources](../../../src/roboframework/experiments/catalog.py#CatalogSources)`(*, journal, allocations=None, targets=None, holdout=None, allocation_trial=None, portfolio_confirmations=None)`: 예측 시도 기록 폴더, 운용 시도 기록 폴더, 목표 폴더(`TargetsBook`의 폴더), 홀드아웃 [시도 장부](Backtest.md#71-시도-장부)의 폴더, 매매 서비스에 설정한 운용 시도 번호(`ROBOFRAMEWORK_ALLOCATION_TRIAL`의 값), 2층 확인 장부 폴더(`ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR`). 없는 것은 `None`이고 그 자료는 "모름"으로 낸다.

**깨진 기록**(5.7의 (마)). 시도 폴더를 번호마다 따로 읽어, 읽을 수 없는 폴더는 `{"number", "status": "broken", "error"}`(오류의 종류와 파일 경로)로 내고 나머지는 그대로 낸다. 다른 명령(6절)은 깨진 기록이 있으면 멈추지만(순위가 달라지므로), 이 자료는 보기만 하므로 멈추지 않고 `broken_count`로 알린다. 제안을 적다가 멈춘 빈 폴더도 `broken`이다. 홀드아웃 장부의 깨진 파일도 같은 식으로 센다.

**숫자를 싣는 법**(5.7의 (바)). 좋아 보이는 숫자 하나만 내지 않는다.

- 수익률은 늘 `{"value", "start", "end", "after_costs", "benchmark": {"name", "value"}}`로 싣는다. `after_costs`는 비용을 뺀 값인지(`total_return`은 참, `gross_return`은 거짓)이고, 견준 지수는 비교 지수 `KOSPI`(백테스트의 `index_close`)의 같은 기간 수익률이다. 견줄 기준의 `kospi`는 지수라서 비용과 배당이 없어 `after_costs`가 거짓이고, 바구니 둘(`equal_weight`, `low_volatility`)은 연구 설정의 비용 모델로 매매하므로 참이다.
- 운용 시도의 `net_return`은 날마다의 평균 수익률이고 비용과 무위험 수익률을 이미 뺐다: `{"mean", "error", "deflated", "unit": "return", "per": "day", "start", "end", "after_costs": true, "benchmark": {"name": "risk_free", "already_subtracted": true}}`. `reward`는 수익률이 아니라 효용(보상)이므로 수익률의 모양에 넣지 않고 `{"mean", "error", "deflated", "unit": "utility", "per": "day", "start", "end"}`로 따로 낸다. 구간별 `rewards`와 `baselines`도 같은 모양이고(`deflated`는 `null`), 기간은 그 구간의 시험 기간(`baselines`는 이은 시험 기간 전체)이다.
- 성적에는 표본 수와 오차를 함께 둔다. 예측 시도는 고른 횟수(`choice_count`)와 체결 씨앗 사이의 흩어짐(`fills`의 `spread`, 하나뿐이면 `null`), 운용 시도는 날 수와 평균의 오차(`error`)다.
- 시도 횟수를 반영한 값: 예측 시도는 그 시도의 연구 설정과 분기에서 잰 우연의 기준(`chance_threshold`, [3절](#3-시도-기록))과 넘었는지, 운용 시도는 지금의 N으로 깎은 평균(`deflated`, [5.5](#55-운용-시도))이다. 깨진 기록은 시도 수에는 들고 기준의 표준편차에는 들지 않는다(`broken_count`로 보임).

**목록** [list_attempts](../../../src/roboframework/experiments/catalog.py#list_attempts)`(sources, *, kind="prediction") -> dict`. `kind`는 `"prediction"`(예측 시도 기록: 실험, 합친 것, 전략 시도)이나 `"allocation"`(운용 시도 기록).

| 키 | 값 |
| --- | --- |
| `kind`, `attempt_count`, `broken_count` | 고른 기록, 폴더 수(시도 횟수), 깨진 폴더 수 |
| `attempts` | 번호 순서의 항목(아래). 깨진 것은 `{"number", "status": "broken", "error"}` |

항목: `number`, `kind`(`experiment`, `combination`, `strategy`, `allocation`), `model`(실험이면 `architecture`, `target`, `features`(이름들), `calibrated`. 합친 것이면 `members`. 전략 시도면 `strategy`와 예측 시도 번호. 운용 시도면 `rule`, `rules_version`, 예측 시도 번호), `created_at`(시작한 시각), `finished_at`, `status`(`succeeded`, `failed`, `unfinished`), `reason`, `proposed_by`, `quarter`, `settings_id`, `error`(실패한 시도의 오류, 아니면 `null`), `validation`(아래, 성공하지 않았으면 `null`), `holdout_seen`(아래 홀드아웃의 `seen`). `early_data`(2020년 앞의 날을 쓴 시도의 [표시](#3-시도-기록), 없으면 `null`).

`validation`:

- 실험과 합친 것: 비교 기간의 `start`, `end`, `adjusted_sharpe`, `sample_count`(`choice_count`), `spread`(체결 씨앗 사이의 `adjusted_sharpe` 흩어짐), `total_return`과 `gross_return`(위의 수익률 모양), `annual_cost`. 매매할 수 없는 예측이면 `null`.
- 전략 시도: 비교 기간의 전략과 지금 정책의 같은 값을 `strategy`와 `policy`로 나란히(4절의 `strategies`).
- 운용 시도: `start`, `end`, `day_count`, `reward`(효용)와 `net_return`(위의 모양), `allocation_count`(N).

**자세히** [show_attempt](../../../src/roboframework/experiments/catalog.py#show_attempt)`(sources, number, *, kind="prediction") -> dict`. 목록의 항목에 다음을 더한다. 없는 번호는 `ValueError`, 깨진 것은 목록과 같은 `broken` 항목이다.

| 키 | 값 |
| --- | --- |
| `experiment` | 시도 기록의 실험 칸 그대로(실험의 설정, 합친 것, 전략, 운용 설정) |
| `parent`, `seconds` | 바탕이 된 실험 ID, 걸린 시간 |
| `whole` | 검증 구간 전체의 `validation`과 같은 모양. 전략 시도는 결과의 `whole`이 비므로 `strategies.whole`을 쓴다. 운용 시도는 `null` |
| `folds` | 구간마다의 성적. 실험이면 네 날짜, `total_return`(수익률 모양, 견준 지수 포함), 검증의 `rank_correlation`, `error_ratio`. 운용 시도면 구간마다 `training`·`validation`·`test`의 기간과 시험 구간의 `rewards`(GRPO와 견준 규칙들, 위의 `reward`·`net_return` 모양) |
| `references` | 실험이면 [견줄 기준](Backtest.md#68-견줄-기준) 셋(`kospi`, `equal_weight`, `low_volatility`)의 비교 기간 지표에 `start`, `end`, `after_costs`를 붙이고 `total_return`을 수익률 모양으로 바꾼 것. 운용 시도면 결과의 `baselines`(위의 `reward`·`net_return` 모양) |
| `multiple_testing` | 예측 시도는 `trial_count`, `chance_threshold`, `passes`, `broken_count`. 기준은 [순위](#3-시도-기록)와 같이 2020년 앞의 날을 쓴 시도(`early_data`)의 성적을 넣지 않고, 그 시도도 횟수에는 든다. 운용 시도는 `allocation_count`와 `reward`·`net_return`의 `deflated` |
| `holdout` | 아래 |

**홀드아웃**(5.7의 (라)). 장부(`holdout`)에서 그 실험 ID(운용 시도와 전략 시도는 빌려 온 예측의 실험 ID)의 기록을 찾는다.

- `seen`: 장부에 그 실험의 기록이 하나라도 있으면 참(끝나지 않거나 실패한 평가도 모델이 홀드아웃을 본 것이다), 없으면 거짓, 장부 폴더를 모르면 `null`. 장부 파일의 이름이 실험 ID(`<분기>/<실험 ID>.json`)라서 파일이 깨졌어도 본 적이 있는지는 안다.
- `evaluated`: **사용자가 이미 평가해 끝난 것만**(장부에 `passed`와 지표가 적힌 것) `quarter`, `started_at`, `passed`, 홀드아웃 기간 `start`·`end`(장부의 `split.holdout_start`·`holdout_end`), `after_costs`(참: 연구 설정의 비용 모델로 매매함, [7.3](Backtest.md#73-새-프로세스에서-평가하기)), `benchmark`(`{"name": "KOSPI", "value": null, "why"}`. 장부에 그 기간의 KOSPI 수익률이 없어서이며, 지표의 `information_ratio`가 KOSPI와 견준 값이다), `metrics`(성과 지표 전부)로 낸다. 평가는 사용자가 고른 것만 하므로(E310) 장부의 끝난 기록이 곧 사용자가 평가한 것이다. **[1층의 잠근 시험](#920-1층의-잠근-시험과-비용-견딤)(`measures`에 `layer`가 있는 것)은 넣지 않는다.** 그 성적은 장부에만 있어야 하기 때문이다. `seen`은 참이 되고 `incomplete_count`에도 들지 않는다.
- `incomplete_count`: 끝나지 않거나 실패한 평가의 수. 그 오류는 내지 않는다(잠긴 시세가 샐 수 있어 7.2와 같이 장부에서만 본다).
- `ledger_broken_count`: 장부 전체에서 읽을 수 없는 파일의 수([readable_attempts](Backtest.md#71-시도-장부)). 깨진 파일은 `evaluated`와 `incomplete_count`에 들지 않는다.
- 운용 시도는 홀드아웃을 열지 않는다(E310). 그래서 운용 시도의 `holdout`은 빌려 온 예측의 것이다.

**지금 매매에 쓰는 것** [current_models](../../../src/roboframework/experiments/catalog.py#current_models)`(sources) -> dict`. 매매 쪽 설정을 고치는 길은 없다.

- 목표 폴더에서 가장 늦은 날의 목표 파일([5.6](#56-그날의-목표-비중))을 읽는다. 파일이 없거나 목표 폴더를 모르면 `prediction`과 `allocation`이 `null`이고 `reason`에 까닭을 적는다.
- `targets_day`, `close_day`, `created_at`: 그 파일의 날.
- `prediction`: 쓴 시도의 `number`, `experiment_id`, `chosen_by`, `ranking_quarter`, `why`(`ranking`이면 "그 분기 순위 1위", `user`면 "사용자가 고름", `policy`면 "가리키는 파일이 굳힘"), 그 시도의 목록 항목(`attempt`, 읽을 수 없으면 `broken` 항목). [모든 날로 다시 배운](#562-모든-날로-다시-배운-모델) 목표면 `full_history`(`used`, `first_day`, `compared_days`, `checks`, `problem`, 두 길이의 예측의 순위 상관 `rank_correlation`)가 더 있다. 1층이 ["없음"인 날](#563-1층이-없음인-날의-현금-목표)의 파일이면 `prediction`과 `allocation`이 `null`이고 `reason`에 그렇다고 적으며, 정책을 일부러 쓰지 않은 것이라 `allocation_mismatch`는 거짓이다.
- `allocation`: 목표 파일의 `allocation`(운용 시도 번호, 규칙, 구간, 지문, 배운 예측, 굴리기 첫날)과 그 운용 시도의 목록 항목, `why`("매매 서비스 설정의 운용 시도"). 파일에 없으면 `null`. [가리키는 파일](#564-가리키는-파일의-1층과-정책)로 만든 목표면 `source`와 `deployed`가 더 있고 `why`가 그렇게 말한다.
- `configured_allocation`: 매매 서비스에 설정한 운용 시도 번호(`allocation_trial`). 파일의 운용 시도와 다르면 `allocation_mismatch`가 참이다(설정을 바꾼 뒤 아직 새 목표 파일이 없는 것). 가리키는 파일로 만든 목표인데 번호가 설정되어 있으면 번호가 같아도 참이다.
- `portfolio`(1단계, S88): 현재 목표에 실제로 쓰이는 2층 전략 묶음. 2단계 분리 전이라 `number`는 `null`이고, `source`(`"allocation_trial"` 또는 `"exploration"`), `allocation_trial`, `rules_version`, `count`, `strategies`(`name`, `id`, `strategy`, `qualification`, `rules_changed`, `weight`), `reason`을 담는다. 목표가 없거나 현금 전용이면 `null`이다.

**2층 목록·상세**(`kind="portfolio"`, 1단계 S88): `list_attempts(sources, kind="portfolio")`는 2층 확인 장부(`portfolio_confirmations`)와 운용 시도에 실린 전략을 읽어 `{"kind": "portfolio", "attempt_count", "broken_count", "unreadable", "attempts": [...]}`를 돌려준다. 2층은 아직 독립 묶음 번호가 없으므로 항목의 `number`는 `null`, `id`는 64자 소문자 16진수(확인 기록은 `candidate_id`, 미확인 내장 전략은 `resolved`의 SHA-256)다. 확인·잠근 시험의 수치 크기는 싣지 않고 `gates`(`confirmation`, `stress`, `failed_conditions` 이름만)와 공통 합격 상태 `qualification`(`initial`, `not_measured`, `confirmed`, `accepted`, `provisional`, `failed`, `needs_review`, `rules_changed`), 연결 정보 `links`(`prediction_experiment_id`, `allocation_trials`, `in_use`), `is_current`만 낸다. [show_portfolio](../../../src/roboframework/experiments/catalog.py#show_portfolio)`(sources, portfolio_id)`는 같은 64자 `id`의 상세를 내고, 없으면 `ValueError`, 깨진 파일이면 `status: "broken"` 항목이다.

**명령** `python -m roboframework.experiments catalog list|show|current [<번호>] --journal-dir <기록 폴더> [--allocations] [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--holdout-dir <홀드아웃 장부 폴더>]`. 연구 설정은 받지 않는다. `--allocations`면 운용 시도 기록을 본다. 운용 시도 번호는 `ROBOFRAMEWORK_ALLOCATION_TRIAL`에서 읽는다. 기본 폴더는 다른 명령과 같다(`<기록 폴더>/../allocations`, `<기록 폴더>/../targets`). 홀드아웃 장부는 기본이 없다(주지 않으면 `seen`이 `null`). 출력은 위의 JSON이고, 성공은 0, 없는 번호나 틀린 인자는 2, 깨진 시도를 `show`로 부르면 그 항목을 출력하고 2다.

#### 5.7.1 후보를 한눈에 보는 자료

지금의 묶음, 사람이 할 수 있는 일, 세 층의 후보, 남은 자리를 JSON 하나로 낸다([EngineEvolution.md 7.6](EngineEvolution.md#76-한눈에-보는-자리), 단계 4). [roboframework.experiments.candidates](../../../src/roboframework/experiments/candidates.py)에 있다. **읽기만 하고** 시세와 모델을 열지 않으며, 새로 재지도 세지도 않고, 결과를 파일로 남기지 않는다. `roboframework.agents`에서 부르지 않고, 결과를 에이전트의 폴더, 주간 요약, 답을 해석하는 LLM에 넘기지 않는다(같은 문서 7.5의 벽).

**확인(관문 2·3)과 잠근 시험(관문 4·5)의 크기는 어느 칸에도 없다.** 통과 여부와 지키지 못한 조건의 이름만 있다. 기록의 오류 글, 파일의 경로, 시험 중인 후보의 수익도 싣지 않는다.

**읽는 곳** [CandidateSources](../../../src/roboframework/experiments/candidates.py#CandidateSources)`(*, journal, allocations, targets, policy_tests, settings=None, prediction_confirmations=None, portfolio_confirmations=None, locked_tests=None, allocation_trial=None, live_ledger=None)`: 시도 기록, 운용 시도 기록, 목표, 정책 시험의 폴더, 연구 설정 파일(잠근 시험의 분기 상한과, 시도가 같은 설정의 것인지 보는 데 씀), 1층·2층 확인 장부와 홀드아웃 장부의 폴더, 매매 서비스에 설정한 운용 시도 번호, [실전 장부](EngineLive.md#6-실전-장부)의 폴더.

**만들기** [show_candidates](../../../src/roboframework/experiments/candidates.py#show_candidates)`(sources, *, now) -> dict`. 맨 위의 칸은 늘 다음과 같다.

| 칸 | 값 |
| --- | --- |
| `created_at`, `quarter` | 부른 시각(ISO 8601)과 그 한국 날짜의 분기 |
| `now` | `{"paper", "live"}`. `live`는 실전 장부의 폴더를 주지 않으면 늘 `null`(아래) |
| `next` | 사람이 지금 할 수 있는 일. 층마다 많아야 하나, 없으면 `[]` |
| `layers` | `{"prediction", "portfolio", "policy"}` |
| `slots` | `{"prediction_confirmations", "portfolio_confirmations", "locked_tests"}` |
| `blocked` | 할 일이 있는데 `next`에 내지 못한 까닭 `{"layer", "action", "name", "why"}`의 목록 |
| `unreadable` | 읽지 못한 쪽 `{"name", "why", "count"}`의 목록. 모두 읽었으면 `[]` |

**`unreadable`.** `name`은 `settings`, `journal`, `allocations`, `targets`, `prediction_confirmations`, `portfolio_confirmations`, `locked_tests`, `exploration`(탐색 자리의 장부), `exploration_days`(두 계좌의 날들), `policy_tests`, `allocation_trial`, `live`(실전 장부. 폴더를 주지 않은 것은 여기에 없다)이다. `why`는 `not_given`(자리나 번호를 주지 않음), `missing`(준 자리가 없음), `broken`(읽을 수 없음), `broken_records`(기록 `count`개만 깨짐. 나머지는 보인다), `unmatched_records`(`policy_tests`에만. 홀드아웃 장부에 적힌 정책 시험 가운데 결과도 없고 어느 운용 시도의 것인지도 모르는 것이 `count`개)이고, `count`는 뒤의 둘이 아니면 `null`이다. 깨진 `gate1_common.json`도 `journal`의 `broken_records`로 센다. JSON 응답으로 보낼 수 없는 값(`NaN`, `Infinity`, 짝 없는 유니코드 글자)이 줄에 실릴 칸에 있으면 깨진 것이다: 시도 기록과 운용 시도 기록은 그 기록만 세고, 확인 장부와 목표는 그 쪽이 `broken`이다. 이 자료가 쓰는 칸의 형식이 틀린 것(글이어야 할 ID가 숫자, 모르는 `format`의 운용 설정 등)도 같다. **어느 기록의 어느 칸이 깨져도 예외로 멈추지 않고 나머지를 보인다.** 지금 쓰는 운용 시도의 신청이 깨졌으면 `unqualified`의 3층은 `unknown`이다. 목표 파일이 `equal_weight`로 냈다고 적은 시도는 예외로, 신청이 깨졌어도 시험이 필요 없는 규칙이라 모자란 것이 없다. 다만 목표를 낸 시도나 설정한 시도의 번호가 운용 시도 기록에 없으면 `equal_weight`여도 `unknown`이다.

- **읽지 못한 것은 "없음"이나 "남음"이 아니라 `null`이다.** 장부의 폴더가 없으면 빈 장부로 보지 않는다. 잘못 친 경로와 아직 만들지 않은 장부를 가릴 수 없기 때문이다. 첫 확인 앞에는 사람이 빈 폴더를 만들어 둔다. 장부에 깨진 파일이 하나라도 있으면 그 장부 전체가 `broken`이다. 확인 장부의 `returns` 폴더가 있는데 안의 파일을 볼 수 없을 때도 같다. 다만 2층 확인의 `trial_count`만 형식이 틀렸으면 그 기록만 `broken_records`로 세고 줄로 보이지 않는다(자리의 수에는 든다). 정책 시험의 폴더만은 없어도 된다(위의 폴더를 읽지 못해 있는지 모르면 없는 것이 아니라 `broken`이다. 시험이 없는 것. 홀드아웃 장부에 적힌 시험이 있으면 아래처럼 드러난다). 목표의 폴더는 있는데 파일이 없으면 `paper`만 `null`이고 `unreadable`에는 없다.
- 읽지 못한 쪽에 기대는 일은 `next`에 없다. 읽었지만 내지 못한 일은 `blocked`에 있다. 그래서 **`next`, `blocked`, `unreadable`이 모두 비어야 할 일이 없는 것이다.** 할 일이 있는데 셋이 함께 비는 일은 없다.

**`slots`.** 두 확인은 `{"used", "quarter_used", "quarter_left", "quarter_limit", "total_left", "total_limit", "chance_any_luck_passed", "chance_up_to_gate"}`이고, 뒤의 둘은 우연한 후보가 하나라도 지날 확률의 범위 `[낮은, 높은]`와 그 확률이 보는 마지막 관문(1층 2, 2층 5)이다. 1년 기준에서는 확률을 따로 산정하기 전까지 시험을 한 번 이상 쓴 경우 가능한 범위 `[0, 1]`을 표시한다. 2층의 다시 보기는 세지 않는다. `locked_tests`는 `{"used", "quarter_used", "quarter_left", "quarter_limit"}`이고 세 층이 함께 쓴다.

**`now.paper`.** 목표 폴더의 가장 늦은 파일에서 읽는다: `{"targets_day", "since", "prediction", "portfolios", "policy", "unqualified"}`.

- `since`(들어온 날): 가장 늦은 파일부터 거꾸로, 1층의 실험, 운용 시도의 번호, 포트폴리오의 이름이 모두 같은 가장 이른 목표의 날. 그 사이에 읽을 수 없는 파일이 있으면 `null`이다.
- `prediction`: `{"number", "experiment_id", "is_full_history"}`. 1층이 "없음"이면 `null`이다. `is_full_history`는 그날 [모든 날로 다시 배운](#562-모든-날로-다시-배운-모델) 모델로 냈는지다.
- `portfolios`: `{"name", "strategy", "status"}`의 목록. `status`는 `initial`(처음부터 있던 것), `trying`(탐색 자리에서 시험 중), `kept`(남기로 한 것). 목표 파일의 `allocation.choices`([5.6.1](#561-3층-운용-정책으로-정하기))에서 읽는다. 그 칸이 없는 옛 파일이면 지금의 탐색 자리로 알아내고, 탐색 자리를 읽지 못했거나 목표를 낸 운용 시도가 설정한 번호와 다르면 `strategy`와 `status`가 `null`이다.
- `policy`: `{"trial", "rule"}`. 운용 시도 없이 냈으면 `null`.
- `unqualified`: 처음 실제 돈의 자격([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례))이 모자란 까닭 `{"layer", "name", "reason"}`의 목록. `reason`은 1층 `none`, `not_accepted`, `may_not_replace_33`, `not_full_history`(모든 날로 배우게 켜지 않음. 켰다가 [두 길이의 견줌](#562-모든-날로-다시-배운-모델)으로 시험한 길이로 돌아간 것은 모자라지 않음), 2층 `none`, `not_accepted`(처음 정한 값 그대로인 처음의 세 전략 [FIRST_STRATEGIES](../../../src/roboframework/experiments/candidates.py#FIRST_STRATEGIES)이거나 2층 합격이어야 함), `rules_changed`(합격했으나 그 뒤에 전략의 규칙의 판이나 값이 바뀜), `needs_review`(예측을 쓰는 합격 전략인데 지금 1층의 예측으로는 확인도 다시 보기도 지나지 않음), 3층 `none`, `not_tested`(`equal_weight`이거나 두 구간 시험을 지난 정책이어야 함), `other_predictions`(정책이 지금 1층과 다른 예측으로 배웠거나 시험한 것임)이고, 장부를 읽지 못했거나 그 후보의 시험이 언제 끝났는지(`judged_on`, `finished_at`) 읽을 수 없어 모르면 `unknown`이다. 시험 중이면 실제 돈의 후보인 **뺀 쪽**의 포트폴리오로 본다: 시험 중인 후보는 넣지 않고, 그 때문에 나간 것은 넣는다. 셈은 [5.7.2](#572-묶음의-자격을-날마다-보기)와 같은 코드다.

**`now.live`**(M7-T4의 2단계). 실전 장부의 지금 묶음이다. 장부는 [read_ledger](EngineLive.md#61-장부의-코드)로만 읽는다. 폴더는 명령이 환경 변수 `ROBOFRAMEWORK_LIVE_LEDGER_DIR`에서 받고, 비었으면 주지 않은 것이다.

| 장부 | `now.live` | `unreadable`의 `live` |
| --- | --- | --- |
| 폴더를 주지 않음 | `null` | 없음. 출력이 이 칸이 생기기 전과 바이트까지 같다 |
| 열었으나 들어간 묶음이 아직 없음 | `null` | 없음 |
| 묶음이 들어가 있음 | 아래의 칸 | 없음 |
| 현금이 들어가 있음(물러남) | 아래의 칸. `prediction`과 `policy`가 `null`, `portfolios`가 `[]`(`now.paper`의 현금과 같음) | 없음 |
| 장부 파일이 없음 | `null` | `missing` |
| 깨짐, 쓰다 끊김, 끝맺지 않은 바꾸기가 있음, 볼 수 없음 | `null` | `broken` |

칸의 이름은 `now.paper`와 같다. 장부에 없어 모르는 것은 `null`이고 짐작하지 않는다.

- `targets_day`: 늘 `null`. 장부는 날마다의 목표가 아니다.
- `since`: 지금 묶음이 끊기지 않고 쓰인 첫날. 어느 날에 쓰인 것은 `from`이 그날이거나 그 앞인 것 가운데 가장 늦게 적은 것이다. 그래서 `from`이 더 앞선 것을 뒤에 적었으면 앞선 날이고, 사이에 넣었으나 하루도 쓰이지 않은 묶음은 이어진 것을 끊지 않는다. 정책을 새로 배워 다시 넣은 것은 같은 묶음이다. 저녁에 바꾸면 다음 거래일이므로 **오늘보다 뒤일 수 있다**. 그때까지는 앞의 묶음이 쓰인다.
- `prediction`: `number`는 시도 기록에서 그 실험의 성공한 시도가 꼭 하나일 때만 있고 아니면 `null`이다. `is_full_history`는 그 1층이 시험한 길이로 돌아갔다는 `length` 줄의 첫날이 되었으면 `false`, 아니면 `null`(모름)이다. 배운 길이는 묶음에 들지 않는다.
- `portfolios`: `strategy`만 있고 `name`과 `status`는 `null`이다. 이름표는 묶음에 들지 않는다. 차례는 전략의 이름 순서다.
- `policy`: `{"trial", "rule"}`.
- `unqualified`: 늘 `null`(보지 않음). 자격은 들어가기 앞에 본다. `[]`로 내면 모자란 것이 없다는 말이 된다.

`layers`의 `in_use`와 `in_use_number`는 모의가 쓰는 것이다. 실전의 묶음은 줄과 할 일을 바꾸지 않는다. `experiments`에서 `trading`을 가져오는 곳은 이것 하나이고, 폴더를 주었을 때만 함수 안에서 가져온다(`trading`도 `experiments`를 함수 안에서만 가져와 서로 물리지 않는다). 다른 보기와 에이전트가 읽는 자료에는 장부의 내용도, 변수가 있는지도 나오지 않는다.

**`layers`의 층마다** `{"candidates", "chosen_count", "unmeasured_count", "broken_count"}`이거나, 그 층의 기록(1층은 시도 기록과 확인 장부, 2층은 확인 장부, 3층은 운용 시도 기록)을 읽지 못했으면 `null`이다. `chosen_count`는 관문 1을 지난 후보의 수, `unmeasured_count`는 관문 1의 값이 저장되지 않아 "재지 않음"인 성공한 후보의 수(2층은 `null`), `broken_count`는 깨진 기록의 수다. `candidates`는 관문 1을 지난 것 가운데 앞의 [SHOWN_CANDIDATES](../../../src/roboframework/experiments/candidates.py#SHOWN_CANDIDATES)(20)개, 확인이나 시험을 한 번이라도 한 것 **모두**, 그리고 지금 쓰는 것이다. 떨어진 것도 숨기지 않는다. 줄마다:

| 칸 | 값 |
| --- | --- |
| `name`, `candidate_id`, `number` | 1층은 `attempt 34`, 장부의 후보 ID, 시도 번호(시도 기록에 없으면 `null`). 2층은 포트폴리오의 이름, 후보 ID(확인한 적이 없으면 `null`), `null`. 3층은 `allocation attempt 3`, 운용 설정의 ID, 운용 시도 번호 |
| `proposed_by` | 낸 쪽. 2층은 장부에 없어 `null` |
| `stage` | `chosen`(관문 1을 지남), `confirmed`(확인을 지남), `accepted`(합격), `waiting`(1층은 합격했으나 시도 33을 바꾸지 못함, 2층은 합격하고 줄에 섬), `trying`, `in_use`, `failed`. 읽지 못한 쪽에 달려 있으면 `null` |
| `gates` | `{"name", "status", "failed_conditions"}`의 목록. 이름과 차례는 1층 `choosing`, `confirmation`, `stress`, `locked_test`, `cost`, 2층은 거기에 `trial`(탐색 자리의 252거래일), 3층은 `choosing`, `two_period_test`. `status`는 `passed`, `failed`, `held`, `not_yet`, `not_needed`(시험이 없는 단순한 규칙), 모르면 `null` |
| `next_gate` | 다음에 볼 관문의 이름. 떨어졌거나, 끝났거나, 시작한 것이 끝나지 않았거나, 모르면 `null` |
| `replacement` | 1층에만: 시도 33을 바꾸는 조건의 `{"passed", "failed_conditions"}`. 합격하지 않았거나 모르면 `null` |
| `in_use_number` | 3층에만: 지금 쓰는 운용 시도 번호. 이 후보의 시도를 쓰고 있지 않거나 목표를 읽지 못했으면 `null`. 같은 설정을 다시 돌렸으면 `number`와 다를 수 있다 |
| `choosing` | `{"value", "period", "trial_count", "note"}`. 고르기의 값과 어느 구간의 값인지, 그 기록의 시도 수, 뽑힌 값이라 부풀어 있다는 글. 값이 없으면 `value`가 `null`이고 `note`가 그 까닭이다 |

- **`failed_conditions`**는 9.13, 9.17, 9.18, 9.20의 조건 이름이다. 이 자료가 더하는 이름: `error`(실행이 오류로 끝남), `not_finished`(시작을 적었고 끝이 없음. `status`는 `not_yet`. 도는 중인지 죽었는지 여기서는 가리지 않는다), `old_criteria`(지금 판의 기준으로 잰 것이 아님), `older_evaluation`(관문을 두기 전에 홀드아웃을 이미 봄), `early`·`late`(두 구간 시험의 앞과 뒤), `removed`·`dropped`·`withdrawn`·`untested`(탐색 자리에서 나간 까닭).
- **차례**: 1층은 고르기의 `m`이 큰 것부터(값이 없는 것은 뒤), 2층은 합격한 날(없으면 확인한 날)이 이른 것부터, 3층은 에이전트의 순위 규칙([EngineAgents.md 18.3](EngineAgents.md#183-무엇으로-나음을-보나))과 같다: 강화학습은 두 단순한 규칙과의 날마다 보상 차이의 t값 가운데 작은 것(`rules_t`)이 큰 것부터, 배우지 않는 규칙은 따로 세운 줄(`simple_rules`)에서 현금과의 차이의 t값(`cash_t`)이 큰 것부터다. 값이 없으면 뒤다. 확인이나 잠근 시험의 값으로 줄을 세우지 않는다.
- **1층**: 후보는 실험이다. 고르기의 값은 [`gate1_common.json`](#915-에이전트가-읽는-1단계의-값)에 저장된, 열린 구간의 마지막 504거래일의 `m`과 `sharpe`이고 `period`에 첫날, 끝날, 날 수를 적는다. 검증 구간 전체의 값이 아니다. 관문 1의 `choosing`도 이 값으로 본다. 같은 실험의 시도가 여럿이면 값이 있는 가장 늦은 번호의 것이다(좋은 쪽을 고르지 않는다). 견줄 대상인 시도 33, 합친 예측, 2020년 앞의 날을 쓴 시도는 후보가 아니다. **지금 쓰는 1층은 후보가 아니거나 값을 재지 않았어도 늘 줄로 보인다**(지금의 시도 33). 관문 1을 지난 후보가 아니고 확인도 받지 않았으면 `next_gate`가 `null`이라 할 일을 권하지 않고, 후보가 아닌 것은 `chosen_count`와 `unmeasured_count`에 넣지 않는다.
- **2층**: 고르기의 `m₂`는 저장되지 않는다. 그래서 줄은 확인 장부부터이고 `choosing.value`는 늘 `null`이며 `period`는 `null`이다. **지금 쓰는 전략은 확인한 기록이 없어도 늘 줄로 보인다**(처음의 세 전략). 그 줄은 확인한 후보들의 뒤에 있고, `candidate_id`가 `null`, `stage`가 `in_use`(시험 중이면 `trying`), 관문이 모두 `not_yet`(`choosing`은 `not_measured`), `next_gate`가 `null`이며 `chosen_count`에 넣지 않는다. 같은 이름의 후보가 확인 장부에 있는데 그것을 쓰는 것인지 가릴 수 없으면 더하지 않는다: 탐색 자리를 읽지 못했거나, 목표를 낸 운용 시도의 번호가 설정한 번호와 다르거나, 탐색 자리의 지금 묶음에 그 이름이 없을 때다. 관문 4·5 앞에 줄에 선 후보의 `stage`는 `confirmed`다.
- **3층**: `candidates`는 성공한 강화학습(`grpo`)의 운용 시도다. `value`는 `{"rules_t", "harder_rule", "reward", "net_return"}`이고, `rules_t`는 시도의 결과에 저장된 `mean_excess` ÷ `excess_error`([5.5](#55-운용-시도), [excess_t](../../../src/roboframework/experiments/allocation.py#excess_t)), `harder_rule`은 그 규칙의 이름이다(`equal_weight`나 `inverse_volatility`. 다른 값이면 깨진 기록이다). 새로 재지 않는다. 저장된 값이 없으면 `null`이고 `choosing`은 `not_yet`(`not_measured`), `unmeasured_count`에 든다. **`rules_t`가 0보다 커야 `choosing`을 지난다**(아니면 `failed`, 조건 `rules`). 지나지 못했거나 재지 않은 정책은 `next_gate`가 `null`이라 잠근 시험을 권하지 않는다.
- **3층의 `simple_rules`**: 이 층에만 있는 칸으로, 배우지 않는 규칙의 줄이다. 줄의 모양은 `candidates`와 같고 `value`는 `{"cash_t", "index_t", "reward", "net_return"}`이다. `cash_t`는 무위험을 뺀 날마다 수익(`net_return`)의 t값이다. `index_t`는 저장된 `index_excess`([5.5](#55-운용-시도))의 t값이고, 그 칸이 생기기 전의 시도는 `null`이다. 없는 시도와 있는 시도를 한 잣대로 세울 수 없으므로 차례에는 쓰지 않는다. 앞의 20개와 지금 쓰는 것을 보인다. `chosen_count`와 `unmeasured_count`에는 들지 않는다.
- 3층에서 운용 설정(씨앗은 빼고), 예측, 연구 설정이 같은 시도가 여럿이면 한 후보이고 값이 있는 가장 늦은 번호의 것을 보인다. 그 가운데 하나라도 지금 쓰는 번호면 `in_use`이고, 쓰는 번호는 `in_use_number`에 있다. 두 구간 시험의 결과는 정책 시험 폴더의 `policy_test.json`에서 읽는다. `passed`가 앞과 뒤의 `passed`를 모두 지난 것과 어긋나면 깨진 기록이다(`policy_tests`가 `broken`). 시험의 ID는 씨앗과 씨앗의 수마다 다르므로, 그 후보의 모든 시도의 씨앗과 씨앗의 수 1~32(와 결과 파일에 적힌 수)로 맞춘다. 결과가 여럿이면 지나지 못한 것을 보인다. 홀드아웃 장부에는 있는데 결과가 없으면 `not_finished`다. 짝을 찾지 못한 것이 남으면 `unmatched_records`로 드러내고 새 시험(`two_period_test`)을 내지 않는다. 그것이 이 후보의 시험이면 잠근 시험의 자리를 한 번 더 쓰게 되기 때문이다. 강화학습이 아닌 규칙은 시험이 없어 `accepted`다.

**`next`의 일마다** `{"layer", "action", "name", "commands", "fill_in", "guide", "uses"}`. `commands`는 차례로 칠 명령 줄이고, `fill_in`은 그 안의 대문자 자리(예: `JOURNAL_DIR`)마다의 설명이다. 응답에 경로를 싣지 않으므로 사람이 바꿔 넣는다. `guide`는 명령이 아니라 문서의 차례를 따르는 일의 문서와 절(아니면 `null`), `uses`는 한 번 쓰는 자리의 이름(`slots`의 칸, 안 쓰면 `null`)이다. 층마다 위의 줄부터 보아 할 수 있는 첫 일 하나다. `next`와 `blocked`는 `candidates`에 보이는 20개가 아니라 관문 1을 지난 모두에서 찾는다.

| 층 | `action` | 언제 | 명령 | `uses` |
| --- | --- | --- | --- | --- |
| 1 | `use_prediction` | 합격했고 33을 바꿀 수 있는 것이 있는데, 지금 쓰는 1층은 그렇지 않음. 여럿이면 고르기의 `m`이 가장 큰 것 하나 | 없음. `guide`는 Deploy.md 13.7.4 | `null` |
| 1 | `locked_test` | 확인을 지났고 잠근 시험의 자리가 남음 | `holdout-prediction` | `locked_tests` |
| 1 | `confirm` | 관문 1을 지났고 확인의 자리가 남음 | `save-model 33` → `save-model <후보>` → `confirm` | `prediction_confirmations` |
| 2 | `record_locked_test` | 잠근 시험이 끝났는데(또는 시작한 지 하루가 지나도 끝이 없는데) 결과가 탐색 자리에 옮겨지지 않음. 같은 명령을 다시 부르면 다시 재지도 세지도 않고 옮기기만 한다 | `holdout-portfolio` | `null` |
| 2 | `withdraw_trial` | 시험 중인 후보가 잠근 시험에 떨어짐 | `exploration withdraw` | `null` |
| 2 | `settle_trial` | 60일이나 252일의 판단이 날 때가 됨 | `exploration settle` | `null` |
| 2 | `enter_trial` | 시험 중인 것이 없고 줄의 첫 후보가 합격함 | `exploration enter` | `null` |
| 2 | `locked_test` | 확인을 지났고 잠근 시험의 자리가 남음 | `save-model <시험할 예측>` → `holdout-portfolio` | `locked_tests` |
| 3 | `deploy_policy` | 두 구간 시험을 지났고 아직 다시 배우지 않음 | `deploy-policy` | `null` |
| 3 | `two_period_test` | 두 단순한 규칙을 이겼고 시험하지 않은 강화학습 후보가 있고 자리가 남음 | `policy-test` | `locked_tests` |

- 1층의 잠근 시험에는 **확인한 그 모델 폴더**를 준다. 그래서 `confirm`과 `holdout-prediction`의 자리 이름이 같다(`MODEL_<시도 번호>`, `MODEL_33`).
- 지금 쓰는 1층이 이미 합격했고 33을 바꿀 수 있는 것이면 `use_prediction`은 내지 않고 다음 일로 간다. 합격한 것끼리 바꾸는 규칙은 첫 교체 뒤에 정한다([EngineEvolution.md 7.3](EngineEvolution.md#73-1층의-끝맺음)). 모든 날로 다시 배우기를 켜지 않은 것은 `unqualified`의 `not_full_history`로 보인다.
- `save-model`은 이미 있는 폴더를 고치지 않고 거절한다. **그 시도의 모델 폴더를 이미 만들었으면 그 줄을 건너뛴다.** 이 자료는 폴더가 있는지 모르므로 늘 함께 싣고, `fill_in`의 `MODEL_<시도 번호>`에도 그렇게 적는다. `record_locked_test`의 `MODEL_DIR`은 읽히지 않으므로 아무 폴더나 준다.
- **`blocked`의 `why`**: `no_room`(확인이나 잠근 시험의 자리가 없음), `other_settings`(시도나 확인이 준 연구 설정 파일의 것이 아님), `no_attempt`(시도 기록에 그 실험의 시도가 없음), `no_reference`(시도 33이 없거나 다른 연구 설정의 것), `no_returns`(관문 5가 쓸 확인 구간의 날마다의 수익 파일이 없음), `needs_review`(운용의 예측이 바뀌어 다시 보기를 먼저 지나야 함), `rules_changed`(확인 뒤 전략의 규칙이 바뀜. 그 후보 자신의 전략을 지금 규칙으로 풀 수 없는 것도 든다. 풀 수 없는 다시 보기는 없는 것으로 보아 `needs_review`다), `no_days`(시험 중인 후보의 두 계좌의 날들이 아직 없음), `not_finished`(2층의 잠근 시험이 시작한 지 하루가 되지 않음. 도는 중일 수 있음), `no_trade_gate`(강화학습의 표시가 없음)다. 층, 일, 까닭이 같으면 앞의 후보 하나만 적는다. 다른 후보의 일이 `next`에 있어도 적는다.
- 장부에 기록이 없으면 `--new-ledger`를 붙인다.
- 3층의 두 일은 [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)가 있을 때만 낸다.
- 시도 기록이나 운용 시도 기록에 깨진 것이 하나라도 있으면 그것을 읽는 명령이 멈추므로, 그 기록에 기대는 일을 내지 않는다(시도 기록은 세 층, 운용 시도 기록은 2·3층). 고르기의 값(`gate1_common.json`)만 깨졌으면 차례를 믿을 수 없는 1층의 일만 내지 않는다.
- 2층의 새 후보를 확인하는 일은 내지 않는다. 어떤 전략이 관문 1을 지났는지 저장되지 않기 때문이다.
- 명령을 돌릴 수 있는지를 모두 보지는 않는다(시세, 에이전트의 계산 창, 거래일은 명령이 본다).

**명령** `python -m roboframework.experiments catalog candidates --journal-dir <기록 폴더> [--settings <연구 설정 파일>] [--confirmation-dir <1층 확인 장부 폴더>] [--portfolio-confirmation-dir <2층 확인 장부 폴더>] [--holdout-dir <홀드아웃 장부 폴더>] [--allocation-dir <폴더>] [--targets-dir <폴더>] [--policy-dir <폴더>]`. 기본 폴더와 운용 시도 번호는 `catalog`의 다른 보기, `policy-test`와 같다. 실전 장부의 폴더는 환경 변수 `ROBOFRAMEWORK_LIVE_LEDGER_DIR`다. 읽지 못한 쪽이 있어도 0이다(`unreadable`로 안다).

#### 5.7.2 묶음의 자격을 날마다 보기

실제 돈에 가는 묶음의 한 달([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례))을 셀 때, 매매한 날마다 그 묶음이 자격이 있었는지를 본다. 한눈 보기의 `unqualified`와 같은 코드로 셈하고, 읽기만 하며, 결과를 파일로 남기지 않는다. 결과는 합격을 드러내므로 `roboframework.agents`에서 부르지 않고 에이전트에게 넘기지 않는다.

- [read_bundle](../../../src/roboframework/experiments/candidates.py#read_bundle)`(document) -> `[Bundle](../../../src/roboframework/experiments/candidates.py#Bundle): 목표 파일의 내용에서 **실제 돈의 후보 묶음**을 읽는다. 탐색 자리가 시험 중이던 날은 뺀 쪽이다. 형식이 틀리면 `ValueError`다. `Bundle(*, attempt, experiment_id, is_full_history, portfolios, trial, rule, rule_setting=None, is_reverted=False, fingerprint=None)`의 `portfolios`는 이름 → [BundlePortfolio](../../../src/roboframework/experiments/candidates.py#BundlePortfolio)`(*, strategy, parameters, settings, candidate_id=None)`이고, 선택을 적지 않은 옛 파일이면 값이 `None`(모름)이다. 1층이 "없음"이면 `experiment_id`가, 운용 시도 없이 냈으면 `trial`과 `rule`이 `None`이다. `rule_setting`은 목표 파일의 같은 이름의 칸이고, `is_reverted`는 모든 날로 배우다 시험한 길이로 돌아간 날이다.
- [Bundle.is_same](../../../src/roboframework/experiments/candidates.py#Bundle.is_same)`(other) -> bool | None`: 두 날의 묶음이 같은지다. 1층의 실험과 배운 날들(시험한 길이로 돌아가면 다른 묶음이라 달을 새로 센다), 포트폴리오들의 전략과 값, 3층의 설정을 견준다. 운용 시도의 번호, 시도 번호, 포트폴리오의 이름과 차례, 후보 ID, `fingerprint`([가리키는 파일](#564-가리키는-파일의-1층과-정책)의 다시 배운 정책의 지문. 달마다 바뀜)는 보지 않는다. 다른 것이 보이면 거짓이고, 다른 것이 보이지 않는데 한쪽이라도 선택이나 설정을 적지 않은 옛 파일이면 `None`(모름)이다.
- [judge_bundles](../../../src/roboframework/experiments/candidates.py#judge_bundles)`(sources, bundles) -> dict[date, `[Eligibility](../../../src/roboframework/experiments/candidates.py#Eligibility)`]`: 주문할 날마다의 묶음을 받아 날마다의 자격을 낸다. 기록은 한 번만 읽는다. `sources`는 한눈 보기의 [CandidateSources](../../../src/roboframework/experiments/candidates.py#CandidateSources)이고 운용 시도 기록, 세 장부, 정책 시험만 읽는다.
- `Eligibility(*, is_qualified, shortfalls)`: `is_qualified`는 자격이 있었으면 참, 없었으면 거짓, 모르면 `None`이다. 뚜렷이 모자란 것이 하나라도 있으면 다른 것을 몰라도 거짓이다. `shortfalls`는 까닭 [Shortfall](../../../src/roboframework/experiments/candidates.py#Shortfall)`(*, layer, name, reason, source=None)`들이고 `reason`은 [5.7.1](#571-후보를-한눈에-보는-자료)의 `unqualified`와 같다. `unknown`이면 `source`가 읽지 못한 쪽이다: `targets`(파일에 선택이 없음), `prediction_confirmations`, `portfolio_confirmations`, `locked_tests`, `allocations`, `policy_tests`.

**보는 것**은 7.4의 1과 다시 보기다.

- 1층: 합격했고 시도 33을 바꾸는 조건을 지켰으며, 모든 날로 배운 모델이거나 그러다 견줌으로 시험한 길이로 돌아간 모델이다. 처음부터 시험한 길이로 낸 것(목표 파일에 `full_history` 칸이 없음)은 모자란다.
- 2층: 처음부터 있던 것(`candidate_id`가 `null`)이고 처음의 셋이 **처음 정한 값 그대로**(`FIRST_STRATEGIES`에 적은 값: [Portfolio.md 5.1~5.3](Portfolio.md#5-전략-후보-넷)의 처음 기본값)면 된다. 값을 하나라도 바꿨거나 다른 전략이면 2층 합격이어야 한다. 전략의 기본값을 나중에 바꿔도 이 값은 따라 바꾸지 않는다. `candidate_id`가 있으면 그 기록만 보고, 없으면 이름과 관계없이 같은 전략(`resolved`)의 기록을 본다.
  - 어느 쪽이든 합격한 기록의 규칙의 판(`rules_version`)이 지금 판이고 `resolved`가 그날 돌린 값과 같아야 한다([is_same_strategy](../../../src/roboframework/experiments/portfolio_confirmation.py#is_same_strategy). [잠근 시험](#918-2층의-잠근-시험과-비용-견딤)이 확인 기록을 볼 때와 같은 함수). 아니면 `rules_changed`다. 다시 보기도 같은 조건으로 본다.
- 1층이 바뀐 뒤의 다시 보기([Portfolio.md 12.6](Portfolio.md#126-1층이-바뀌거나-아직-합격하지-못했을-때)): 합격한 전략이 예측을 쓰면, 확인이 이 묶음의 1층 예측으로 잰 것이거나 그 예측으로 다시 보기를 지났어야 한다. 아니면 `needs_review`다. 다시 보기를 지나지 못한 것도 같다. 처음의 셋은 합격으로 들어온 것이 아니라 다시 보지 않는다.
- 3층: `equal_weight`이거나 두 구간 시험을 지난 정책이다. 정책은 이 묶음의 1층의 예측으로 배우고 시험한 것이어야 한다: 목표 파일의 `rule_setting.predictions`와 그 운용 시도(시험을 찾는 열쇠)의 예측이 모두 1층의 실험과 같아야 하고, 하나라도 다르면 `other_predictions`다. 다른 것이 보이지 않는데 옛 파일이라 `rule_setting`이 없으면 `unknown`(`targets`)이다. 같은 실험을 모든 날로 다시 배웠거나 시험한 길이로 돌아간 것은 같은 1층이고, 단순한 규칙에는 보지 않는다.

**그날 앞에 끝난 기록만 본다.** 그날 아침의 목표에 쓸 수 있던 것은 전날까지 끝난 기록이고, 뒤에 적힌 합격이 앞의 날을 자격 있음으로 만들면 안 되기 때문이다. 날짜는 모두 한국 날짜다.

- 잠근 시험은 판정한 날(`judged_on`), 두 구간 시험은 끝난 때(`finished_at`)로 본다. 끝난 때가 없는 기록(확인과 다시 보기)은 **시작한 다음 날에 끝난 것**으로 본다. 그래서 하루 늦게 셀 수는 있어도 일찍 세지는 않는다.
- 그날 돌고 있던 것은 끝나지 않은 것으로, 그날이나 그 뒤에 시작한 것은 없는 것으로 본다. 그래서 뒤에 떨어진 기록이 앞의 날을 바꾸지도 않는다. 끝난 때를 읽을 수 없으면(형식이 틀리거나, 관문의 결과가 있는 기록에 `judged_on`이 없거나, 두 구간 시험에 `finished_at`이 없음) 그 후보는 `unknown`이고, 날을 받지 않는 한눈 보기에서도 같다. 끝난 때가 오늘보다 뒤(앞날)로 적힌 기록은 한눈 보기에서도 끝나지 않은 것으로 보아 자격이 없다.
- 기준의 판과 전략 규칙의 판은 지금 판이다. 판을 올리면 옛 판으로 합격한 묶음은 앞의 날도 자격이 없다.

#### 5.7.3 두 묶음의 같은 날 순수익 견줌

한 달 동안 두 묶음(또는 같은 묶음의 두 정책)을 **같은 날, 같은 시작 현금, 같은 체결·비용**으로 굴려 순수익을 견준다. 셈은 [EngineRetrain.md 5.3](EngineRetrain.md#53-판정)의 "순수익의 셈"이고, 쓰는 곳은 묶음의 한 달([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례))과 다시 배운 정책의 판정이다. 날 수의 문턱(10거래일, 5분의 4)과 무엇을 견줄지는 부르는 쪽이 정한다. 코드는 [bundle_returns](../../../src/roboframework/experiments/bundle_returns.py)에 있다.

- [compare_bundles](../../../src/roboframework/experiments/bundle_returns.py#compare_bundles)`(sources, first, second, month, *, used_from=None, first_policy=None, second_policy=None, trial_count=None) -> `[ReturnComparison](../../../src/roboframework/experiments/bundle_returns.py#ReturnComparison): `first`는 이전(실전) 묶음, `second`는 새 묶음이고 둘 다 [Bundle](#572-묶음의-자격을-날마다-보기)이다. `month`는 그달의 아무 날이다. 셈할 수 없으면 까닭(`reason`)이 있는 [ComparisonRefused](../../../src/roboframework/experiments/bundle_returns.py#ComparisonRefused)를 낸다.
- **견주는 날**은 달력이 정하는 그달의 모든 거래일이다. `used_from`을 주면 그날부터이고, 끝은 늘 그달의 마지막 거래일이다. 날을 골라 다시 물을 수 없게 하기 위해서다.
- **셈.** 아침의 목표와 같은 [allocation_parts](#561-3층-운용-정책으로-정하기)로 `roll_start`부터 그달의 끝까지 한 번에 굴린다. 순수익 = 마지막 날의 총자산 ÷ 첫날의 앞 거래일의 총자산 − 1이고, 하루의 비율은 그날 ÷ 앞 거래일 − 1이다(그래서 순수익은 하루 비율을 더한 것이 아니라 곱해 이은 것이다). 배당은 없고(S71), 갈아탈 때의 비용도 없다(저마다 자기 계좌를 이어 굴림). 크기는 총자산의 정확한 비로 견주고, **비기면 앞의 것**이다(`second_is_larger`가 거짓). `luck_width`는 하루 차이의 표준편차 × √(날 수)다.
- 정책의 입력에 드는 시도 수(`trial_count`)는 두 쪽에 같은 값 하나를 쓰고 답에 적는다. 주지 않으면 셈하는 때의 수다.

**묶음을 굴릴 수 있는 것으로 되돌리기.** `Bundle`에는 이름과 값만 있으므로 [ReturnSources](../../../src/roboframework/experiments/bundle_returns.py#ReturnSources)로 나머지를 찾는다.

| 필요한 것 | 찾는 곳 |
| --- | --- |
| 1층의 실험 내용 | 시도 기록의 `attempt`. 실험 ID가 묶음의 것과 같아야 한다 |
| 1층이 배운 날들 | `is_full_history`면 `full_history`(긴 시세와 두 장부의 폴더)로 모두 배운다. 이때도 자격을 본다([5.6.2](#562-모든-날로-다시-배운-모델)). 아니면 시험한 길이다 |
| 운용 설정(포트폴리오, 주기) | 포트폴리오는 **묶음의 값**으로 되만들고([choice_from_resolved](../../../src/roboframework/experiments/portfolio_choice.py#choice_from_resolved)), 규칙과 주기는 운용 시도의 설정이다. 되만든 묶음이 준 묶음과 같을 때(`Bundle.is_same`이 참)만 굴린다. 그래서 탐색 자리가 그 뒤에 바뀌어도 앞 묶음을 굴린다. **2층 규칙의 판은 묶음에 적혀 있지 않다.** 값은 그대로인데 규칙의 판만 오른 것은 알 수 없고, 지금 규칙으로 굴린다 |
| 정책의 파일과 배운 끝 | 운용 시도의 마지막 구간. 다시 배운 정책은 `first_policy`, `second_policy`로 그 폴더(`deploy.json`이 있는 곳, [5.5.1](#551-두-구간-시험과-운용할-정책))를 준다. 설정(`policy_id`)이 묶음과 같고, 시험의 ID가 이 1층의 실험과 연구 설정으로 셈한 것과 같아야 한다. [가리키는 파일](#564-가리키는-파일의-1층과-정책)로 만든 목표의 묶음([Bundle](#572-묶음의-자격을-날마다-보기)의 `fingerprint`가 있음)은 폴더를 꼭 준다. 폴더는 `<live>/policies/<목표 파일의 allocation.deployed.policy>`다. 주지 않으면 운용 시도의 정책으로 대신 굴리지 않고 `unknown_bundle`이다. 다른 달의 정책을 줄 수도 있으므로 지문이 같은지는 보지 않으며, 답의 이름에 쓴 정책의 지문이 남는다 |
| 시세, 임시 날, 달력, 연구 설정, `roll_start`, `retrain_days` | 부르는 쪽. 아침의 목표와 같은 값을 준다 |

**거절.** 다음은 셈하지 않는다. 글에는 수익을 싣지 않는다.

| `reason` | 때 |
| --- | --- |
| `unknown_bundle` | 1층이나 3층이 없는 묶음, 기록에서 찾을 수 없거나 값이 다른 묶음, 선택이나 설정을 적지 않은 옛 목표 파일, 지금 전략으로 같은 값을 되만들 수 없는 묶음, 자격이 없는 모든 날의 모델, 읽을 수 없는 정책 |
| `learned_days` | 견주는 날 가운데 하루라도 **어느 쪽 정책이든 배운 끝**보다 뒤가 아니다. 배운 끝은 학습과 검증의 마지막 날(검증으로 바퀴를 골랐으므로)이고 `deploy.json`이면 `training.end`다. 배운 끝을 읽을 수 없어도 같다. 규칙에는 배운 끝이 없다. 1층은 날마다 그날 앞의 자료로만 배우고 `roll_start`가 시도의 홀드아웃 뒤여야 한다(아니면 이 까닭) |
| `not_final` | `roll_start`부터 마지막 날까지 원주가가 임시인 날이 있다([provisional_days](Data.md)로 앎) |
| `missing_data` | 그 사이 달력의 거래일과 시세의 거래일이 다르다(글에 처음 다섯 날과 어느 쪽에만 있는지를 적는다. 휴장일 파일에는 `roll_start` 뒤의 지난 휴장일이 모두 있어야 한다), 굴리는 날 가운데 수정주가가 99%보다 적은 날이 있다, 달력이 그해를 모른다, 굴리기가 견주는 날의 앞 거래일보다 늦게 시작한다, `used_from`부터 거래일이 없다 |
| `failed` | 그 밖의 실패, 읽을 수 없는 답 파일, 답의 폴더에 남은 1층 모델이 깨짐(글이 지울 폴더를 말한다), 다른 견줌이 도는 중 |

**답은 한 번이다.** 답은 `<answers>/<달>/<물음의 ID 앞 16자>.json`에 남고, 같은 물음에는 기록과 시세를 열지 않고 그 답을 준다. 물음의 ID는 두 쪽의 이름(`identity`), 견주는 첫날과 마지막 날, 연구 설정, `roll_start`, `retrain_days`의 SHA-256이다.

- **한쪽의 이름은 묶음의 값만으로 정한다**: 1층의 시도 번호와 실험 ID, 모두 배웠으면 첫날, 포트폴리오들의 값(이름과 차례는 보지 않음), `rule_setting`, 정책이면 운용 시도의 번호(다시 배운 정책이면 지문과 배운 끝). 그래서 기록이나 탐색 자리가 바뀌어 묶음을 되돌리지 못해도 이미 낸 답은 그대로다. 실험이 같아도 시도 번호가 다르면 다른 물음이다(씨앗이 다를 수 있음). 단순한 규칙에서는 운용 시도의 번호를 보지 않는다.
- 두 쪽의 차례를 바꾼 물음은 같은 물음이고 답만 뒤집는다. 시도 수와 셈한 때는 물음에 넣지 않는다. 시도가 늘거나 시세가 고쳐졌다고 다른 답이 나오면 안 되기 때문이다.
- 답을 읽을 때 물음의 ID, 두 이름, 날들이 물은 것과 같은지, 총자산까지 든 내용이 적어 둔 해시(`sha256`)와 맞는지 본다. 하나라도 틀리면 `failed`이고 덮지 않는다. 해시는 실수로 바뀐 것을 드러낼 뿐, 일부러 고친 것을 막지는 못한다.
- 거절은 남기지 않는다.
- `<answers>`는 두 견줌이 함께 쓰지 못하게 잠근다. 1층의 모델은 `<answers>/models/<마지막 날>/`에 두어 같은 달의 견줌들이 같은 1층을 쓴다. 모델을 쓰다 끊겨 남은 임시 폴더(`.<이름>.<글>.tmp`)는 읽지도 지우지도 않는다. 다른 프로세스가 지금 쓰는 것일 수 있기 때문이다.
- `<answers>`가 시도 기록, 운용 시도 기록, `apart`에 준 폴더(아침의 목표와 모델, 장부)와 같거나 그 안이거나 그것을 품으면 `ValueError`다.

**걸리는 것.** 실제 자료로 2026-11을 자기와 견주어 129초, 메모리 3.5GB였고 차이는 0이었다(2026-12-27).

**벽**([EngineEvolution.md 7.5](EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽)). 답은 "감춤"이다. `roboframework.agents`에서 이 모듈을 부르지 않고, `experiments`에서는 명령줄만 부른다. 답의 폴더를 에이전트의 폴더, 주간 요약, LLM에 넘기지 않는다. 목표 파일과 한눈 보기에도 적지 않는다.

**매매에 잇는 모양.** 묶음의 한 달은 `compare(MonthQuestion) -> MonthComparison`으로 묻는다([EngineTrading.md 9.12](EngineTrading.md#912-묶음의-한-달)). 그 안에서 `compare_bundles`의 남은 답만 읽고, 답이 없거나 `ComparisonRefused`면 모름이다.

### 5.8 탐색 자리

3층에 새로 합격한 포트폴리오를 하나씩 시험하는 자리다([Portfolio.md 12.8](Portfolio.md#128-3층으로-넘기기), 계산은 [13.9](Portfolio.md#139-탐색-자리의-3층-몫)). 강화학습을 다시 배우지 않는다(S64). [exploration](../../../src/roboframework/experiments/exploration.py)이 설정의 모양과 규칙을, [exploration_slot](../../../src/roboframework/experiments/exploration_slot.py)이 장부를 맡는다. **시험 중인 후보도 장부도 없으면 설정 파일, ID, 결과, 그날의 목표가 이 절이 생기기 전과 바이트까지 같다.**

**설정의 칸.** 운용 설정 파일에 `exploration`을 둘 수 있다. 없으면 적지 않는다.

| 키 | 내용 |
| --- | --- |
| `lines` | 새로 들어온 포트폴리오의 이름마다 [PortfolioLine](../../../src/roboframework/experiments/exploration.py#PortfolioLine): `passed_on`, `chosen_on`, `entered_on`, `review`(2층 확인 장부의 기록 `id`와 기준 판 `version`), `trial_count`, `provisional` |
| `trial` | 시험 중인 후보의 이름. 없으면 `null` |
| `left` | 그 후보 때문에 나간 포트폴리오의 `name`과 `portfolio`(전략 파일의 내용). 없으면 `null` |

- [Exploration](../../../src/roboframework/experiments/exploration.py#Exploration)이 검사한다. 포트폴리오는 [MAX_PORTFOLIOS](../../../src/roboframework/experiments/exploration.py#MAX_PORTFOLIOS)(4)개까지다. 날짜는 [read_day](../../../src/roboframework/experiments/exploration.py#read_day)로 읽는다.
- `AllocationSetting.without_trial()`이 **뺀 쪽**, 곧 들어오기 바로 앞의 설정이다(나간 것이 돌아오고 후보가 없다).
- `build_rule(거래일, 오늘)`이 시험 중이면 규칙을 [EnteringRule](../../../src/roboframework/experiments/exploration.py#EnteringRule)로 감싼다. 규칙은 그날을 [DecisionClock](Backtest.md#615-여러-포트폴리오를-함께-굴리기)으로 안다. 한 번 굴릴 때 후보와 나간 것을 모두 넣고, `entered_on` 앞의 결정에는 뺀 쪽의 포트폴리오만, 그날부터는 넣은 쪽만 안의 규칙에 보인 뒤 몫을 자른다(`ExplorationSlotRule`). 그래서 들어온 날까지 두 계좌가 같다. 거래일마다 몫이 모두 고르지 않는 설정(몫 1개)에서는 후보의 매매하는 날에 계좌도 함께 맞춰져 작은 차이가 날 수 있다.
- `grpo` 설정의 운용 시도(`allocate`)는 시험 중인 후보를 받지 않는다(ValueError). 이미 배운 정책으로 그날의 목표를 낼 때만 감싼다.

**몫의 첫 배분.** 후보에게 처음 돈을 맡기는 것은 `entered_on` 그날이 아니라 **`entered_on`부터(그날 포함) 처음 오는 결정 시점**(굴리기의 첫 결정 날부터 센 `rebalance_days`거래일마다)의 장 마감이고, 매매는 그 다음 거래일이다. 그 앞까지 두 계좌는 같다. 60거래일과 252거래일은 첫 배분이 아니라 `entered_on`부터 센다. 그래서 처음 많아야 `rebalance_days − 1`거래일의 차이는 0이다. `entered_on`이 거래일이 아니면(휴장일 파일이 틀렸던 때) 그 뒤 첫 거래일에 들어온 것으로 굴린다. 그 까닭으로 목표가 나오지 않는 일은 없다.

**장부.** [ExplorationBook](../../../src/roboframework/experiments/exploration_slot.py#ExplorationBook)이 운용 시도 기록 폴더 바로 아래의 `exploration.json`을, [AccountDaysBook](../../../src/roboframework/experiments/exploration_slot.py#AccountDaysBook)이 **목표 폴더**의 `exploration_days.json`을 바꿔치기로 쓴다. 시도로 세지 않는다. 날마다의 파일이 목표 폴더에 있는 까닭은 목표를 내는 컨테이너가 운용 시도 기록 폴더를 읽기만 하고 목표 폴더에만 쓰기 때문이다([Deploy.md 13.6](Deploy.md#136-컨테이너)).

- `exploration.json`: [ExplorationSlot](../../../src/roboframework/experiments/exploration_slot.py#ExplorationSlot). `base`(배포된 운용 시도의 설정), `running`(지금 쓰는 설정, 포트폴리오만 다를 수 있음), `queue`([QueuedPortfolio](../../../src/roboframework/experiments/exploration_slot.py#QueuedPortfolio)), `events`([SlotEvent](../../../src/roboframework/experiments/exploration_slot.py#SlotEvent), 지운 후보와 까닭. 관문 4·5를 지난 것은 `accepted`, 지나지 못한 것은 `rejected`)
- `exploration_days.json`: [AccountDays](../../../src/roboframework/experiments/exploration_slot.py#AccountDays). 들어온 날부터 두 계좌의 날마다 수익률, 후보가 바란 금액·사지 못한 금액, 후보 때문에 나간 포트폴리오에 뺀 쪽 계좌가 맡긴 비중(`left`, `left_shares`). 금액은 종목을 정한 차례(시장, 종류, 코드)로 더해 같은 날을 다시 만들면 바이트까지 같다. 날마다 들어온 날부터 모두 새로 셈하므로 어느 날 쓰지 못해도 다음 날 다시 다 찬다. 같은 후보의 더 긴 파일이나 더 늦게 들어온 후보의 파일은 덮지 않는다(지난 날의 목표를 다시 만들 때)

| 메서드 | 하는 일 |
| --- | --- |
| `add(후보, 오늘, 까닭)` | 줄에 세운다 |
| `accept(이름, 날, provisional)`, `reject(이름, 날, 까닭)` | 관문 4·5의 결과를 옮긴다. 지났으면 줄의 `관문 4·5 전`을 지우고 `passed_on`과 줄의 날을 그날로, 못 지났으면 줄에서 뺀다 |
| `enter(오늘, correlate, shares=, fallback=)` | 시험 중인 후보가 없으면 [waiting](../../../src/roboframework/experiments/exploration_slot.py#ExplorationSlot)의 차례(관문 4·5를 지난 것이 먼저, 그 안에서 합격한 날이 빠른 순)로 들인다. `correlate`(지금 포트폴리오와의 초과수익 상관의 가장 큰 값)는 차례가 온 후보에만 부르고, 0.9 이상이면 지우고 상관을 적는다(뒤의 후보가 들어오든 아니든). 포트폴리오가 넷이면 `shares`(최근 126거래일의 맡긴 비중)에서 가장 적은 것이 나간다. 먼저 들어온 순서는 `entered_on`이고, 줄이 없는 처음의 것이 앞이다(같으면 이름 순) |
| `settle(두 계좌의 날, fallen=)` | 60거래일에 바란 금액의 절반을 담지 못했으면 "시험되지 못함"으로 내보내고 줄의 끝에 한 번만 다시 세운다(두 번째면 지움). 252거래일이면 `judge`로 남기거나 뺀다. 아직이면 그대로다. **시험 중에 관문 4나 5를 지나지 못한 후보면 날 수와 관계없이 ValueError로 거절하고 `withdraw`를 권한다** |
| `withdraw(오늘, 까닭, fallen=)` | 사람이 거둔다. 판단하지 않고 줄에도 서지 않는다 |

- 후보가 빠지면 나갔던 것이 돌아온다. `fallen`(그동안 다시 보기에서 떨어진 것)은 돌아오지 않는다.
- 남기로 한 뒤에는 그 포트폴리오가 처음부터 있던 것으로 굴린다. 그날 계좌의 비중이 한 번 뛸 수 있다.
- [compare_accounts](../../../src/roboframework/experiments/exploration_slot.py#compare_accounts)가 두 계좌의 줄에서 차이를 낸다. 두 계좌의 거래일이 같은 차례로 같고, `entered_on`부터 빠진 거래일이 없는지 **먼저** 본다. 하나라도 다르면 ValueError로 멈춘다(`judge`는 날짜를 받지 않는다).

**쓰는 곳.**

- 단순한 규칙의 `allocate`: 결과의 `allocation.exploration_days`에 두 계좌의 날(첫 체결 씨앗)을 적는다.
- [그날의 목표 비중](#561-3층-운용-정책으로-정하기): 장부의 `running`이 `base`와 다르면(시험 중인 후보나 남기로 한 것이 있으면) 배포된 정책을 그대로 쓰고 포트폴리오만 `running`의 것으로 한다. 그때 장부의 `base`가 고른 운용 시도의 설정과 다르면 `no_policy`로 거부한다. **같으면(줄에 서 있기만 하면) 장부를 보지 않은 것과 같다**: 다른 운용 시도로 바꿔도 거부하지 않고 목표 파일도 바이트까지 같다. 장부를 읽을 수 없으면 후보가 있는지 모르므로 `no_policy`다.
  - 후보가 있으면 두 계좌를 함께 굴려 목표 폴더의 `exploration_days.json`을 쓰고, 목표 파일의 `allocation.exploration`에 `trial`, `entered_on`, `days_saved`(날마다의 파일을 남겼는지), `days_problem`(남기지 못한 까닭, 남겼으면 `null`)을 적는다. 수익은 적지 않는다. **뺀 쪽을 굴리다가, 두 계좌를 견주다가, 파일을 쓰다가 실패해도 목표는 그대로 낸다.** 명령은 그때 표준 오류에도 알린다.
- 몫 하나로 날마다 고르는 전략(전략 C)은 목표 파일의 고르는 날이 결정하는 날 하나다.

**들이고 내보내는 길**([exploration_run](../../../src/roboframework/experiments/exploration_run.py), 명령 `exploration`). 장부를 고치는 일은 모두 잠금 파일 `.exploration.lock`을 쥐고 읽어서 고쳐 쓴다.

| 일 | 누가 | 하는 일 |
| --- | --- | --- |
| 줄에 세우기 [queue_passed](../../../src/roboframework/experiments/exploration_run.py#queue_passed) | [2층의 확인 명령](#917-2층의-확인-명령)이 통과하면 저절로. 확인과 줄 사이에 죽었으면 같은 확인 명령을 다시 부르면 이것만 한다 | 2층 확인 장부의 지금 판으로 통과한 기록만 받는다. 한 번이라도 줄에 섰던 이름은 저절로 다시 세우지 않는다. 사람이 다시 세우려면(12.8의 4) `exploration add <후보 ID>`다. 잠근 시험을 지난 후보면 `--holdout-dir`도 준다. 줄에 서는 것은 목표를 바꾸지 않는다 |
| 관문 4·5의 결과 [queue_tested](../../../src/roboframework/experiments/exploration_run.py#queue_tested) | [2층의 잠근 시험](#918-2층의-잠근-시험과-비용-견딤)이 끝나면 저절로 | 지나면 2층 합격으로 바꾸고, 못 지나면 줄에서 빼고 까닭(관문과 조건의 이름)을 적는다. 못 지난 후보는 `exploration add`로도 다시 서지 못한다. 줄이나 자리에 있는 같은 이름의 후보가 다른 후보 ID(`review_id`)면 아무것도 적지 않고 거절한다 |
| 들이기 [enter_candidate](../../../src/roboframework/experiments/exploration_run.py#enter_candidate) | **사람만**(`exploration enter`) | 매일의 모의투자를 바꾸므로 저절로 하지 않는다. 들이는 날(`--date`, 기본 오늘)이 휴장일 파일의 거래일이 아니거나 오늘보다 앞이거나 달력이 그해를 모르면 거절한다. 상관은 시도 33의 검증 구간에서 저장한 예측으로 잰다(아래). `예측 바뀜`을 새로 보려고 2층 확인 장부(`--confirmation-dir`)를 읽는다. 들일 후보가 `관문 4·5 전`이면 `--accept-provisional`을 줄 때만 들인다 |
| 정하기 [settle_candidate](../../../src/roboframework/experiments/exploration_run.py#settle_candidate) | 사람(`exploration settle [--fallen <이름>]`) | 목표 폴더의 `exploration_days.json`으로 `settle`을 부른다. 아직이면 아무것도 쓰지 않는다 |
| 거두기 [withdraw_candidate](../../../src/roboframework/experiments/exploration_run.py#withdraw_candidate) | 사람(`exploration withdraw --reason <까닭> [--fallen <이름>]`) | `withdraw`를 부른다. 12.6의 다시 보기에서 떨어진 시험 중인 후보도 이것으로 뺀다 |

- **2층 합격과 잠정.** [Portfolio.md 12.8](Portfolio.md#128-3층으로-넘기기)은 관문 5까지 지난 것을 줄에 세운다. 확인 명령은 관문 2·3을 지난 후보를 미리 줄에 세우고 `provisional`에 `관문 4·5 전`을 적는다(1층 미합격이면 그것도). 이 표시가 있으면 사람이 `--accept-provisional`로 밝혀야 들어온다. [holdout-portfolio](#918-2층의-잠근-시험과-비용-견딤)를 지나면 표시가 사라져 그냥 들이고, 표시가 있는 후보보다 먼저 들어온다. `1층 미합격`만 남은 후보는 표시를 보이되 막지 않는다. `passed_on`은 처음에는 확인을 시작한 날, 지난 뒤에는 **관문 5를 지난 날**(판정한 한국 날짜)이다.
- **표시(`provisional`)는 기록에서 셈한다.** `1층 미합격`은 확인, 다시 보기, 잠근 시험 가운데 가장 새 기록의 것이다. `예측 바뀜`([Portfolio.md 12.6](Portfolio.md#126-1층이-바뀌거나-아직-합격하지-못했을-때))은 예측을 쓰는 후보인데 `--allocation`의 운용 시도가 쓰는 예측으로는 확인도 다시 보기도 지나지 않았으면 붙는다. 줄에 설 때, 잠근 시험을 지날 때, 들어올 때 새로 본다(줄에 선 뒤 운용의 예측이 바뀔 수 있다). 보이기만 하고 막지 않는다. 이미 들어와 있는 것의 표시는 고치지 않는다. 운용 설정이 바뀌면 그날의 목표도 바뀌기 때문이다.
- **초과수익 상관** [max_similarity](../../../src/roboframework/experiments/exploration_run.py#max_similarity): 시도 33의 검증 구간 전체에서 후보와 지금 포트폴리오를 저마다 혼자 돌려([12.1의 현금과 건너뛰기](Portfolio.md#121-무엇을-합격으로-보나)) 잰 [excess_mean](Backtest.md#617-관문의-값을-재는-실행)끼리의 상관의 가장 큰 값이다.
- **나갈 것**: 포트폴리오가 넷이면 [recent_shares](../../../src/roboframework/experiments/exploration_run.py#recent_shares)가 목표 폴더의 마지막 126개 목표 파일에 적힌 `allocation.weights`로 `least_allocated`의 `shares`를 만든다. 실제로 맡긴 비중이기 때문이다. 파일에 이름이 없는 날은 운용에 없던 날이다. 126일 내내 없던 것은 앞 후보의 `exploration_days.json`의 `left_shares`를 쓰고, 그것도 없으면 거절한다.
- **굴리기의 첫날을 옮기면**(5.6.1) 옮긴 날 앞의 두 계좌를 다시 셈할 수 없다. `entered_on`보다 늦은 날로 옮기면 목표는 나오지만 `days_saved`가 거짓이고 `exploration_days.json`이 그날에 멈춘다. 시험 중에는 첫날을 `entered_on`보다 늦게 옮기지 않는다.

### 5.9 에이전트의 코드가 계산한 열

에이전트의 코드는 [격리된 상자](EngineAgents.md#197-합격한-부품으로-실제-계산하기)에서 돌고, 알파 검사와 실험은 그 값의 [열 파일](Features.md#131-열-파일)만 읽는다. 계산과 거절의 바탕은 [Backtest.md 6.19](Backtest.md#619-에이전트의-코드가-계산한-열)다.

**자리.** 기본은 시도 기록 폴더 옆의 [TOOL_COLUMNS_FOLDER](../../../src/roboframework/experiments/runner.py#TOOL_COLUMNS_FOLDER)(`<기록 폴더>/../tool_columns/`)다. 실행기의 `tool_columns_dir`이나 명령의 `--tool-columns-dir`로 바꾼다. 파일 이름은 `<SHA-256>.jsonl`이고, 옛 파일을 지우지 않는다.

**읽는 때.** `run`, `compare_calibration`, `screen`은 번호를 받기 앞에 쓰는 파일을 모두 읽어 해시를 견준다. 없거나 다르면 `ToolColumnError`이고 시도로 세지 않는다. **이미 성공한 시도나 검사를 돌려줄 때도** 같다. 검사는 비교용 알파(약한 알파 풀)의 파일도 본다. 새 프로세스가 같은 폴더에서 다시 읽는다. 읽지 않는 실험은 폴더를 보지 않는다.

**기록.** 열을 읽는 시도와 검사의 `proposal.json`에만 `tool_columns`(열 이름 → 파일의 SHA-256, [column_hashes](../../../src/roboframework/experiments/journal.py#column_hashes))를 적는다. 검사는 후보와 비교용 알파([screening_features](../../../src/roboframework/experiments/screening.py#screening_features))의 것을 모두 적고, 이름이 겹치면 후보의 것이다. 기록의 `tool_columns(number)`([ExperimentJournal.tool_columns](../../../src/roboframework/experiments/journal.py#ExperimentJournal.tool_columns), [ScreeningJournal.tool_columns](../../../src/roboframework/experiments/screening.py#ScreeningJournal.tool_columns))로 읽는다. 열을 읽지 않는 시도의 ID, 기록, 결과는 앞과 바이트까지 같다.

**같은 후보인지.** 날을 이으면 파일의 SHA-256이 바뀐다. 같은 계산을 새 후보로 세지 않도록 [후보의 열쇠](#54-알파-검사)에서는 SHA-256을 빼고 열의 열쇠로 가른다. 요청과 실험의 ID에는 그대로 들어가 다시 돈다.

**약한 알파 풀의 옛 열.** 풀에는 넣은 때의 파일이 적혀 있어, 분기가 바뀌면 새 날이 없다. 그래서 `screen`은 번호를 받기 앞에 [newest_columns](../../../src/roboframework/experiments/column_files.py#newest_columns)로 풀의 정의가 읽는 열마다 같은 열쇠의 가장 새 파일을 찾아 바꾼다. 부르는 쪽이 준 비교용 알파도 같다.

- 머리의 열쇠가 같은 파일(풀의 파일도 듦) 가운데 **그 검사의 [기간](Backtest.md#614-알파-검사의-기간과-입력)의 거래일을 모두 담은 것**을 먼저 고른다. 뒤쪽 며칠만 든 파일이 마지막 날이 늦다는 까닭으로 뽑히면 비교용 알파의 값이 사라지기 때문이다. 그런 것이 여럿이거나 하나도 없으면 마지막 날이 늦은 것, 날이 많은 것, 나중에 쓴 것의 차례다. 그래서 같은 날까지 다시 계산한 파일도 새 파일이다. 하나도 없으면 앞처럼 그 알파를 빼고 경고로 알린다.
- 기간은 견줄 파일이 있을 때만 [find_alpha_period](Backtest.md#614-알파-검사의-기간과-입력)로 셈한다. 거래일은 실행기의 `trading_days`가 준다. 명령은 원주가의 날만 읽는 [stored_trading_days](Backtest.md#44-storeddailymarketdata)를 넘긴다. 주지 않으면 시세를 열어 얻는다. 날이 모자라 기간을 정할 수 없으면 담았는지를 보지 않고 고르고, 검사가 그 까닭으로 실패한다.
- 이 검사의 후보가 같은 열쇠의 열이면 기간을 담았는지와 상관없이 후보가 읽는 파일을 쓴다. 한 검사에서 같은 이름의 열이 두 파일의 값이 되지 않게 하기 위해서다.
- **함께 든 날 가운데 [지문](Features.md#131-열-파일)이 같은 날은 종목과 값이 비트까지 같아야 한다.** 같은 입력에서 다른 답이 나온 것이므로, 하루라도 다르면 두 파일과 날을 적은 `ToolColumnError`로 멈추고 검사로 세지 않는다. 옛 파일을 계속 쓰지도 않는다.
- 시세가 바로잡혀 지문이 달라진 날은 값이 달라도 되고 새 파일의 값을 쓴다. 이때도 멈추면 시세가 하루만 바로잡혀도 모든 검사가 선다. 지문이 같은 날이 하나도 없어도 새 파일을 쓴다.
- 풀의 기록은 고치지 않는다. 그 검사의 `references`와 `tool_columns`에 쓴 파일이 남는다. 이미 끝난 검사를 돌려줄 때는 그때 적힌 파일을 본다.
- 머리를 읽을 수 없는 파일은 같은 열쇠인지 모르므로 건너뛴다. 같은 열쇠인데 몸이 깨진 파일은 멈춘다.

**통계량 상관**([9.15](#915-에이전트가-읽는-1단계의-값)). 실험이 끝나면 자기 열의 짝만 잰다. 앞 시도들의 열을 실험마다 다시 읽지 않기 위해서다. 나머지 짝은 `gate1-common`이 재고, 이 명령은 앞 시도의 열 파일이 하나라도 없으면 시세를 읽기 앞에 멈춘다. 넘긴 열이 기본 종목군의 것이 아니거나 그 504일을 다 담지 않으면 그 통계량을 빼고 경고로 알린다. 분기가 바뀐 뒤의 옛 열이 이렇다.

**명령마다의 정책.**

| 명령 | 열을 읽는 실험이면 |
| --- | --- |
| `run`, `compare-calibration`, `screen`, `homework`, `gate1-common` | 받는다(`--tool-columns-dir`) |
| `targets`, `shadow-targets`, `compare-returns`, `save-model`, `policy-test`, `deploy-policy`, `confirm`, `holdout-prediction`, `confirm-portfolio`, `holdout-portfolio`, `research-paper-targets` | **시세를 열기 앞에 거절한다** |
| `research-allocate` | 저장한 예측과 입력 사본으로 열린 관문을 확인한다. 목표를 만들 때는 위의 거절 규칙을 적용한다 |
| `replay` | 환경 명세에 고정한 입력 사본의 열을 사용한다 |
| 나머지 | 실험을 계산하지 않는다. 저장한 예측이나 기록만 읽는다 |

- `targets`, `shadow-targets`, `compare-returns`, `save-model`은 시도를 고르는 자리(`choose_attempt`)에서 거절한다. 앞의 셋의 까닭은 있던 `cannot_rerun`(`compare-returns`는 `unknown_bundle`)이다. 순위 1위가 그런 시도면 다음 순위로 내려가지 않고 거절한다. 합친 시도가 1위일 때와 같다.
- `targets`와 `compare-returns`는 1층이 보통 실험이어도 [열을 읽는 예측에서 배운 정책](#561-3층-운용-정책으로-정하기)이면 거절한다.
- `compare-strategies`와 `allocate`는 저장한 예측만 쓰는 연구라 받는다. 그 정책을 매매에 쓰는 명령(`policy-test`, `deploy-policy`, `targets`)이 거절한다.
- 모든 날로 다시 배우기는 [require_eligible](#562-모든-날로-다시-배운-모델)도 거절한다.
- [시험](../../../tests/unit/roboframework/experiments/test_tool_columns.py)이 명령줄의 모든 명령을 이 표와 견준다. 표에 없는 새 명령이 생기거나, 거절할 명령이 시세를 열면 실패한다.

### 5.10 실전 연습의 자료

[실전 연습](EngineLive.md)에 쓸 시세 사본, 지어낸 실험 기록, 날마다의 목표 파일을 **연습의 뿌리**(이미 있는 폴더) 안에 만드는 도구다. [practice_data](../../../src/roboframework/experiments/practice_data.py)에 있고 `python -m roboframework.experiments.practice_data`로 부른다([main](../../../src/roboframework/experiments/practice_data.py#main)). 진짜 실험의 [명령](#6-명령줄)에는 넣지 않는다. 증권사와 GPU를 쓰지 않고, 학습하지 않으며, 성적이 없다.

| 명령 | 하는 일 |
| --- | --- |
| `create --root <뿌리> --data-dir <저장된 자료> --market-holidays <휴장일 파일> --start <날> --end <날>` | [create](../../../src/roboframework/experiments/practice_data.py#create): 아래를 모두 만든다. `start`가 든 달의 첫 거래일부터다. 거절하면 만들던 것을 치운다(아래 "멈춘 뒤") |
| `targets --root <뿌리> --start <날> --end <날> [--account paper\|live] [--live-pointer <뿌리 안의 폴더>]` | [add_targets](../../../src/roboframework/experiments/practice_data.py#add_targets): 목표를 더한다([write_targets](../../../src/roboframework/experiments/practice_data.py#write_targets)). 있던 날의 내용이 다르면 하나도 쓰지 않는다. 실전은 `start`부터다 |
| `lose --root <뿌리> --day <날>` | [lose_eligibility](../../../src/roboframework/experiments/practice_data.py#lose_eligibility): 그날의 주문부터 묶음이 자격을 잃는다. 앞날까지는 그대로다. **한 분기에 한 번뿐이다**(그날의 앞날이 든 분기). 되돌리려면 새 뿌리에 다시 만든다 |
| `check --root <뿌리>` | [check](../../../src/roboframework/experiments/practice_data.py#check): 있는 목표의 날마다 자격과 모자란 까닭 |

되면 0, 거절하면 까닭을 적고 2다. `create`는 읽는 쪽에 줄 환경 변수를 함께 낸다.

**뿌리** [PracticeRoot](../../../src/roboframework/experiments/practice_data.py#PracticeRoot), [open_root](../../../src/roboframework/experiments/practice_data.py#open_root). 링크가 없는 절대 경로여야 한다. 뿌리나 그 위의 폴더에 시세(`marketdata`)나 실험 기록이 있으면 거절한다. 지어낸 기록이 진짜 기록과 순위에 섞이지 않게 하기 위해서다. 뿌리와 위의 폴더마다 그 폴더 자신과, 그 안의 이름이 `journal`, `allocations`, `screenings`, `holdout`, `confirmations`, `portfolio_confirmations`인 폴더를 본다. 다른 이름의 이웃 폴더는 열지 않으므로, 이름을 바꾼 장부의 옆은 알아보지 못한다. 기록은 바로 아래에 있는 것의 모양으로 알아본다: 시도 기록(`<번호>/proposal.json`), 홀드아웃 장부(`<분기>/<ID>.json`), 확인 장부(형식 이름이 적힌 `<ID>.json`). 볼 권한이 없는 것은 건너뛴다. 만든 뿌리를 다시 열 때는 위의 폴더만 본다.

뿌리 밖에는 쓰지 않는다. 모든 명령이 먼저 뿌리 안을 훑어, 링크나 이름이 둘 이상인 파일(하드 링크)이 하나라도 있으면 거절한다. 볼 수 없는 폴더가 있어도 거절한다. 목표의 임시 파일은 있던 것을 지우고 새로 만들 때만 연다.

**멈춘 뒤.** `create`는 `.practice-data.tmp`에 다 만든 뒤 옮긴다. 거절, 오류, Ctrl+C면 그 폴더와 옮긴 것을 치운다. 프로세스가 죽거나 컴퓨터가 꺼지면 `.practice-data.tmp`, `data`, `experiments`, `targets`가 남을 수 있다. 다시 부르면 남은 것의 경로를 말하고 거절하니, 지우고 다시 부른다. 함께 남는 `holidays.json`은 내용이 같으면 그대로 쓴다. 도구가 스스로 지우지는 않는다.

| 뿌리 안의 자리 | 내용 |
| --- | --- |
| `data/marketdata/` | 시세의 사본 |
| `holidays.json` | 준 휴장일 파일의 사본. 이미 있으면 내용이 같아야 한다 |
| `targets/<날>.json`, `live-targets/<날>.json` | 모의와 실전의 목표. [한 폴더에 섞지 않는다](#566-실전-계좌의-목표) |
| `experiments/` | `settings.json`, `journal`, `allocations`, `confirmations`, `portfolio_confirmations`(비어 있음), `holdout` |
| [MARKER_FILE](../../../src/roboframework/experiments/practice_data.py#MARKER_FILE)(`practice-data.json`) | 이 도구가 만들었다는 표시, 기간, 옮긴 파일마다의 SHA-256. 마지막에 쓰며, 없으면 다른 명령이 거절한다 |

**시세의 사본.** 원본은 읽기로만 열고 바이트를 새 파일에 쓴다. 링크나 하드 링크를 만들지 않고, 원본 파일이나 준 폴더 아래의 중간 폴더가 링크면 거절한다. 옮기는 것은 다음뿐이다. 토큰, 키, 로그, 호출 수를 비롯한 나머지는 이름이 여기에 없어 옮기지 않는다. **고르는 것은 이름뿐이고 내용은 보지 않는다.** 아래 이름의 파일에 다른 것이 적혀 있으면 그대로 옮긴다.

- 원주가와 수정주가의 그해들과 앞 해의 파일, 임시 날과 쓰기 상태, 증권그룹, `KOSPI`·`KOSPI200`·`CD91`의 종가.
- 종목 마스터의 원본(`<이름>.mst.zip`)과 받은 기록(`.mst.json`): 첫날에 볼 수 있던 가장 새 날부터 마지막 날까지. 없으면 없는 대로 만들고, 옮긴 날을 `master_days`로 보인다.
- 시세 파일은 한 해가 하나라 **연습의 오늘보다 뒤의 날도 들어 있다.** 읽는 쪽이 오늘까지만 읽어야 한다.
- 첫 거래일의 앞 거래일부터 마지막 날까지 원주가가 하루라도 없으면 거절한다.

**지어낸 기록.** 실험 하나(시도 1), 포트폴리오가 `low_volatility` 하나인 `equal_weight`의 운용 시도 1, 합격한 1층의 확인과 잠근 시험이다. 까닭, 제안한 쪽, 모델의 이름, 결과에 연습(`practice`)이라고 적는다. 적은 때는 첫날의 분기 첫날보다 100일 앞이다. 만든 뒤 [choose_live](#566-실전-계좌의-목표)와 [require_eligible](#562-모든-날로-다시-배운-모델)로, 목표를 쓰기 앞에는 [judge_bundles](#572-묶음의-자격을-날마다-보기)로 본다. `lose`는 앞날 09:00에 떨어진 잠근 시험 하나를 더한다.

**목표.** 날은 [order_days](../../../src/roboframework/experiments/practice_data.py#order_days)가 휴장일 파일에서 정한다. 칸은 [5.6](#56-그날의-목표-비중)과 [5.6.1](#561-3층-운용-정책으로-정하기)의 것이고, 모든 날로 배운 1층(`full_history.used`가 `full`)과 운용 시도 1의 묶음이라고 적는다. **비중은 그 묶음이 낸 것이 아니라 아래의 작은 규칙이다.** 그래서 `predictions.prediction_name`이 `practice`다. `created_at`은 그날 07:30으로 적어, 같은 입력이면 모든 파일이 바이트까지 같다.

- [choose_stocks](../../../src/roboframework/experiments/practice_data.py#choose_stocks): 결정하는 날(앞 거래일)까지 20거래일을 하루도 쉬지 않고 거래됐고 종가가 [MAX_PRICE](../../../src/roboframework/experiments/practice_data.py#MAX_PRICE)(10만 원)까지인 주식 가운데 거래대금의 합이 큰 [STOCK_COUNT](../../../src/roboframework/experiments/practice_data.py#STOCK_COUNT)(5)종목을 [STOCK_WEIGHT](../../../src/roboframework/experiments/practice_data.py#STOCK_WEIGHT)(16%)씩 든다. 나머지 20%는 현금이다. 300만 원이면 한 종목에 48만 원이다.
- 거래가 멈춘 종목은 그다음 거래일의 목표부터 빠진다. 다섯이 안 되거나, 20거래일이 모자라거나, [수정주가가 모자라면](#56-그날의-목표-비중) 거절한다.
- 실전의 목표는 `account`가 `live`이고, `--live-pointer`를 주면 그 가리키는 파일이 정한 규칙이나 현금을 내고 내용을 `pointer`에 적는다. 다시 배운 정책은 받지 않는다.

### 5.11 실험 환경 명세와 재현

저장 시세를 쓰는 새 예측, 예측 합치기, 보정 비교의 새 후보, 전략 비교, 운용 시도마다 `environment.json`을 시도 폴더에 쓴다. 주말 숙제가 이 실행기로 만든 예측에도 같은 기록이 남는다. 이미 성공한 시도를 돌려줄 때는 기존 기록을 사용한다. 통계량 사전 검사, 정식 확인, 잠근 시험과 배포는 각각의 명령과 장부를 쓴다.

- 계산 전에 모델과 연구 설정의 원문, 쓴 코드와 파일 지문, 패키지·장치·실행 변수, 실행 시각과 시세 경계, 예측 및 체결 씨앗을 고정한다. 전략·운용의 설정에는 구성 포트폴리오와 원래 예측 시도가 포함된다. 끝나면 재현 결과와 비교할 예측·정답·일별 결과 지문을 더한다.
- 국내 연구 시세와 사용한 원래 예측, 통계량 열은 시도 장부 옆의 `experiment-inputs`에 내용별로 보존한다. 바이트가 같은 파일은 함께 보관하고, 계산기는 그 사본을 읽는다. 에이전트의 계산 열은 그 실험이 참조하는 파일만 보존한다. 사본을 보존할 수 없으면 실행 전에 오류를 낸다.
- `replay SPEC --output-dir NEW_PATH`는 새 실행 환경에 기록된 변수를 적용하고 코드, 장치, 설치 환경과 사본의 지문을 검사한 뒤 기록 시각과 설정으로 다시 계산한다. 사본의 보관 위치가 바뀌면 `--inputs-dir`로 지정한다. 소스 코드가 다르면 로컬에 있는 기록 커밋의 소스와 의존성 잠금 파일을 임시 폴더에 펼치고 지문을 확인한다. 원래 커밋이 없거나 커밋 전 변경을 복원할 수 없으면 같은 소스를 준비하라고 오류를 낸다. 새 출력 폴더에는 결과와 새 명세를 적고 이미 있는 예측 장부에는 적지 않는다.
- GRPO 재현은 현재 시각의 실제 학습 관문을 통과해야 한다. 기록 시각은 연구 구간 선택에 쓴다. 실행기를 쓰던 옛 중단 시도에 명세가 없으면 종전의 이어 가기를 유지하고, 명세가 있는 시도는 같은 환경과 사본에서 잇는다.
- 장부의 조건이 같아도 계산 결과의 지문이 다르면 오류로 보고한다. 중단되거나 실패한 시도의 명세에는 비교할 결과 지문이 없을 수 있다.

[실행 환경 모듈](../../../src/roboframework/experiments/environment.py)은 [명세](../../../src/roboframework/experiments/environment.py#ExperimentEnvironment)를 [기록](../../../src/roboframework/experiments/environment.py#capture_environment)하고, [중단 시도](../../../src/roboframework/experiments/environment.py#resume_environment)의 입력과 [완료 결과 지문](../../../src/roboframework/experiments/environment.py#record_environment_outputs)을 다룬다. [입력 사본 모듈](../../../src/roboframework/experiments/replay_inputs.py)은 파일을 [보존](../../../src/roboframework/experiments/replay_inputs.py#capture_inputs)하고 그 지문을 [검증](../../../src/roboframework/experiments/replay_inputs.py#verify_inputs)한다.

[재현 모듈](../../../src/roboframework/experiments/replay.py)의 [명령](../../../src/roboframework/experiments/replay.py#run_replay)은 [실행 환경 모듈](../../../src/roboframework/experiments/replay_runtime.py)이 [기록](../../../src/roboframework/experiments/replay_runtime.py#capture_runtime)한 조건을 [검사](../../../src/roboframework/experiments/replay_runtime.py#verify_runtime)한다. [코드 복원](../../../src/roboframework/experiments/replay_runtime.py#prepare_replay_code)은 이미 로컬에 있는 커밋을 읽고, [변수 복원](../../../src/roboframework/experiments/replay_runtime.py#replay_environment)은 새 프로세스를 시작할 때 적용한다.

[입력 사본 시험](../../../tests/unit/roboframework/experiments/test_replay_inputs.py), [실행 환경 시험](../../../tests/unit/roboframework/experiments/test_replay_runtime.py), [재현 시험](../../../tests/unit/roboframework/experiments/test_replay.py)에서 사본 무결성, 환경 차이 거절, 새 장부의 결과 지문 일치를 확인한다.

## 6. 명령줄

[roboframework.experiments.cli](../../../src/roboframework/experiments/cli.py)의 [main](../../../src/roboframework/experiments/cli.py#main)이 명령을 실행한다. 진입점은 [\_\_main\_\_](../../../src/roboframework/experiments/__main__.py)이다.

격리된 `research-allocate`와 `research-paper-targets`의 인자와 출력은 [완화 심사의 연구용 강화학습](#9161-완화-심사의-연구용-강화학습)에 있다.

```text
python -m roboframework.experiments run <실험 파일> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --reason <이유> [--parent <실험 ID>] [--proposed-by <제안한 쪽>] [--tool-columns-dir <열 폴더>]
python -m roboframework.experiments compare-calibration <run과 같은 인자>
python -m roboframework.experiments compare-predictions <시도 번호> <시도 번호> … --journal-dir <기록 폴더> --settings <연구 설정 파일>
python -m roboframework.experiments combine <시도 번호> <시도 번호> … --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --reason <이유> [--proposed-by <제안한 쪽>]
python -m roboframework.experiments compare-strategies <시도 번호> <전략 파일> … --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --reason <이유> [--proposed-by <제안한 쪽>]
python -m roboframework.experiments screen <검사 파일> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --reason <이유> [--proposed-by <제안한 쪽>] [--tool-columns-dir <열 폴더>]
python -m roboframework.experiments screenings [<검사 번호>] --journal-dir <기록 폴더> --settings <연구 설정 파일>
python -m roboframework.experiments allocate <시도 번호> <운용 설정 파일> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --reason <이유> [--proposed-by <제안한 쪽>] [--allocation-dir <운용 시도 기록 폴더>] [--stop-at <시간대가 있는 ISO 시각>] [--trade-gate-dir <1층 확인 장부 폴더>]
python -m roboframework.experiments allocations --journal-dir <기록 폴더> --settings <연구 설정 파일> [--allocation-dir <운용 시도 기록 폴더>]
python -m roboframework.experiments homework plan|run|summary|review|accept [<판>] --journal-dir <기록 폴더> --settings <연구 설정 파일> [--data-dir <시세 폴더>] [--plan-file <계획 파일>] [--week <ISO 주나 예약 회차>] [--tool-columns-dir <열 폴더>]
python -m roboframework.experiments ranking --journal-dir <기록 폴더> --settings <연구 설정 파일>
python -m roboframework.experiments diagnose-allocation <운용 시도 번호> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <그 운용 시도의 연구 설정 파일> [--allocation-dir <운용 시도 기록 폴더>] [--diagnosis-dir <진단 폴더>] [--episodes 8] [--horizons 5,20,60] [--discount 1] [--premium-per-day 0.0002] [--cash-range <낮은 값>:<높은 값>] [--episode-days 120] [--seed 0] [--workers 1] [--rebalance-days <결정 주기>]
python -m roboframework.experiments summarize-diagnosis <진단 폴더> [--premium-per-day <μ̂>]
python -m roboframework.experiments policy-test <운용 시도 번호> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> --holdout-dir <홀드아웃 장부 폴더> [--trade-gate-dir <1층 확인 장부 폴더>] [--allocation-dir <운용 시도 기록 폴더>] [--policy-dir <시험 폴더>] [--seed-count 3] [--early-start <날짜> [--accept-survivors-only]] [--early-only] [--models-dir <모델 폴더>]
python -m roboframework.experiments deploy-policy <운용 시도 번호> --rounds <고른 바퀴 수> <policy-test와 같은 인자(--early-only 말고)> [--output-dir <나갈 폴더>] [--data-end <YYYY-MM-DD>] [--trial-count <수>] [--stop-at <시간대가 있는 시각>] [--parallel-seeds 1]
python -m roboframework.experiments catalog list|show|current [<번호>] --journal-dir <기록 폴더> [--allocations] [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--holdout-dir <홀드아웃 장부 폴더>]
python -m roboframework.experiments catalog candidates --journal-dir <기록 폴더> [--settings <연구 설정 파일>] [--confirmation-dir <1층 확인 장부 폴더>] [--portfolio-confirmation-dir <2층 확인 장부 폴더>] [--holdout-dir <홀드아웃 장부 폴더>] [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--policy-dir <시험 폴더>]
python -m roboframework.experiments choosing-values <시도 번호> … --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--reference <견줄 시도 번호, 기본 33>]
python -m roboframework.experiments gate1-common <시도 번호> … --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--tool-columns-dir <열 폴더>]
python -m roboframework.experiments remeasure fill_seeds|yearly_m|cscv <시도 번호> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--seeds <새 체결 씨앗의 수, 기본 5>]
python -m roboframework.experiments save-model <시도 번호> <새 저장 모델 폴더> --settings <연구 설정 파일> --data-dir <시세 폴더> --journal-dir <시도 기록 폴더>
python -m roboframework.experiments confirm <저장 모델 폴더> --settings <연구 설정 파일> --data-dir <시세 폴더> --confirmation-dir <확인 장부 폴더> --incumbent <시도 33의 저장 모델 폴더> --journal-dir <시도 기록 폴더> [--new-ledger] [--alpha-samples <열 이름 → 표본 기간 JSON>] [--portfolio-confirmation-dir <2층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더>]
python -m roboframework.experiments holdout-prediction <확인한 저장 모델 폴더> --incumbent <시도 33의 저장 모델 폴더> --settings <연구 설정 파일> --data-dir <시세 폴더> --journal-dir <시도 기록 폴더> --confirmation-dir <1층 확인 장부 폴더> --portfolio-confirmation-dir <2층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더> [--new-ledger] [--agents-dir <에이전트 폴더>] [--market-holidays <휴장일 파일>]
python -m roboframework.experiments confirm-portfolio <시도 33의 저장 모델 폴더> <전략 파일> --name <이름> --chosen-on <YYYY-MM-DD> --settings <연구 설정 파일> --data-dir <시세 폴더> --journal-dir <시도 기록 폴더> --allocation <운용 시도 번호> [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] --confirmation-dir <2층 확인 장부 폴더> --layer1-dir <1층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더> [--new-ledger] [--review]
python -m roboframework.experiments holdout-portfolio <지금 쓰는 예측의 저장 모델 폴더> <후보 ID> --settings <연구 설정 파일> --data-dir <시세 폴더> --journal-dir <시도 기록 폴더> --allocation <운용 시도 번호> [--allocation-dir <운용 시도 기록 폴더>] --confirmation-dir <2층 확인 장부 폴더> --layer1-dir <1층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더> [--new-ledger]
python -m roboframework.experiments leak-ledger --layer1-dir <1층 확인 장부 폴더> [--layer2-dir <2층 확인 장부 폴더>] [--holdout-dir <홀드아웃 장부 폴더>] [--journal-dir <시도 기록 폴더>] [--allocation-dir <운용 시도 기록 폴더>] [--agents-dir <에이전트 폴더>]
python -m roboframework.experiments exploration show|add|enter|settle|withdraw [<후보 ID>] --journal-dir <시도 기록 폴더> --allocation <운용 시도 번호> [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--settings <연구 설정 파일>] [--data-dir <시세 폴더>] [--confirmation-dir <2층 확인 장부 폴더>] [--holdout-dir <홀드아웃 장부 폴더>] [--market-holidays <휴장일 파일>] [--date <YYYY-MM-DD>] [--accept-provisional] [--reason <까닭>] [--fallen <이름>]
python -m roboframework.experiments compare-returns --first <목표 파일> --second <목표 파일> --month <YYYY-MM> --answers-dir <답의 폴더> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--models-dir <아침의 모델 폴더>] [--first-policy <정책 폴더>] [--second-policy <정책 폴더>] [--used-from <YYYY-MM-DD>] [--trial-count <수>] [--roll-start <YYYY-MM-DD>] [--retrain-days 20] [--market-holidays <휴장일 파일>] [--confirmation-dir <1층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더>]
python -m roboframework.experiments shadow-targets --date <YYYY-MM-DD> --policy-pointer <live 폴더> [--policy <정책 폴더> <지문>]... --shadow-dir <기록할 폴더> --models-dir <모델 폴더> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--allocation-dir <운용 시도 기록 폴더>] [--targets-dir <목표 폴더>] [--market-holidays <휴장일 파일>] [--retrain-days 20] [--trial-count <수>] [--full-history --confirmation-dir <1층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더>]
python -m roboframework.experiments targets --date <YYYY-MM-DD> --data-dir <시세 폴더> --journal-dir <기록 폴더> --settings <연구 설정 파일> [--attempt <시도 번호>|none] [--close <YYYY-MM-DD>] [--market-holidays <휴장일 파일>] [--targets-dir <목표 폴더>] [--allocation <운용 시도 번호>] [--policy-pointer <live 폴더>] [--live <실전의 폴더>] [--account paper|live] [--allocation-dir <운용 시도 기록 폴더>] [--roll-start <YYYY-MM-DD>] [--retrain-days <거래일>] [--models-dir <모델 폴더>] [--full-history --confirmation-dir <1층 확인 장부 폴더> --holdout-dir <홀드아웃 장부 폴더>]
```

모든 명령은 `--screening-dir <검사 기록 폴더>`를 받는다. 주지 않으면 기록 폴더 옆의 `screenings`(`<기록 폴더>/../screenings`)다.

- `run`은 실험 하나를 돌리고 시도를 JSON으로 출력한다. 시세는 [StoredDailyMarketData](Backtest.md#44-storeddailymarketdata)로 오늘까지 연다. `--proposed-by`의 기본값은 `user`다.
- `run`과 `screen`은 `--early-start`(와 `--accept-survivors-only`)를 받으면 시도로 세지 않고 까닭(`the days before 2020-01-02 are the confirmation period of the first layer …`)을 오류로 내고 2로 끝난다(M10-T3, [9.2](#92-구간과-쓰임)). 2016~2019의 1층 성적은 확인 구간이라 고르기에서 보이면 안 되기 때문이다. 앞쪽 날은 3층의 정책 시험(`policy-test`, `deploy-policy`)만 쓴다. ExperimentRunner의 `early_data`(결과에 남기는 표시)와, 이미 그 표시가 있는 옛 시도를 순위에서 빼는 규칙(3절)은 그대로 둔다.
- `compare-calibration`은 실험 파일 하나로 예측의 크기를 맞춘 것과 맞추지 않은 것을 견줘 t값, 통과했는지, 두 시도를 JSON으로 출력한다. 켤지는 선형과 트리의 실험 파일로 한 번씩 돌려 [정한 표](Models.md#145-어디에-두고-어떻게-켜나)대로 사람이 정한다. t값은 파일에 남기지 않으며, 다시 부르면 시도를 늘리지 않고 다시 잰다.
- `compare-predictions`는 시도들의 예측이 서로 얼마나 닮았는지를 [5.2](#52-예측-합치기)의 `agreement`와 같은 모양으로 출력한다. 시도로 세지 않으므로 합치기 전에 먼저 본다.
- `combine`은 시도들의 예측을 합쳐 평가하고 시도를 출력한다. 결과에도 `agreement`가 든다.
- `compare-strategies`는 시도 하나의 예측으로 지금 정책과 전략 파일마다의 전략을 [견주고](#53-전략-견주기) 시도들을 `{"attempts": […]}`로 출력한다. 시도마다 결과의 `strategies`에 지금 정책과 그 전략의 비용을 뺀 수익과 한 해 비용이 나란히 있다.
- `screen`은 [알파를 검사](#54-알파-검사)하고 검사 기록의 값에 `tested_count`(M), `judged`(지금의 M으로 본 판정), `exploration`(아래 확률의 판정과 탐색 기록), `strong`(강한 알파), `pool`(이 검사가 풀에 더한 알파), `explored`(탐색으로 고른 후보), `uncomputed_references`(계산할 수 없던 풀의 비교용 알파의 이름)를 더해 출력한다. `--reference-request <검사 파일>`(그 요청의 알파)과 `--reference-experiment <실험 파일>`(그 실험의 통계량 가운데 종목마다의 숫자인 것, 예: 기본11)은 여러 번 줄 수 있고, 준 차례대로 [준 비교용 알파](#54-알파-검사)가 된다. 비교용 알파의 정의는 검사 기록의 `references`에, 잰 상관과 `is_computed`는 `result.references`에 있다. 실패하면 1이고 넷은 `null`이다.
- `screen`과 `screenings`는 `--explore-rate <확률>`(기본 0.05)을 받는다. 0 이상 1 이하가 아니면 검사를 돌리기 전에 2로 끝난다. 그 확률로 아직 고르지 않았으면 고르고 기록한다.
- `screenings`는 번호가 없으면 M, 약한 알파 풀(`pool`)과 검사마다 `number`, `status`, `quarter`, `candidate_count`, `reference_count`(비교용 알파의 수), `uncomputed_references`(판정한 검사에서 계산할 수 없던 비교용 알파의 이름, 판정하지 않았으면 `null`), `reason`을, 번호가 있으면 그 검사를 `screen`과 같은 모양으로 출력한다.
- `run`의 출력에는 `screening`(`tested_count`, `unscreened`, `explored`)이 더 있다.
- `allocate`는 시도 하나의 예측으로 [운용 시도](#55-운용-시도)를 돌리고 시도를 출력한다. 출력에는 운용 시도 수(`allocation_count`, N)와 지금의 N으로 깎은 `reward`·`net_return`(`deflated`)이 더 있다. `allocations`는 N과 시도마다 `number`, `status`, `rule`, `rules_version`, 예측의 `experiment_id`, `reward`와 `net_return`(`mean`, `error`, `deflated`)을 출력한다. 둘 다 `--allocation-dir`(기본 `<기록 폴더>/../allocations`)을 받는다. `allocate`의 종료 코드는 0 끝남, 1 실패로 적음, 2 거절(견줄 수 없는 시도, 틀린 설정 파일, 시간대가 없는 `--stop-at`, [S64의 표시](#916-강화학습을-시작해도-되는지의-표시)가 없는 `grpo`. 시도로 세지 않음), 3 [`--stop-at`에서 멈춤](#55-운용-시도)(기록은 끝나지 않았고 같은 명령이 이어 간다)이다.
- `diagnose-allocation`은 GRPO 운용 시도의 정책으로 [기준값 진단](#55-운용-시도)을 돌리고(이어 가며) 요약을 출력한다. 시도로 세지 않는다. 틀린 인자나 쓸 수 없는 운용 시도·연구 설정이면 2, 정책을 쓸 수 없으면 4다. `summarize-diagnosis`는 진단 폴더의 에피소드 파일로 요약만 다시 계산해 출력한다(기록 폴더와 연구 설정이 필요 없음, 읽을 수 없으면 2).
- `policy-test`는 GRPO 운용 시도 하나로 [두 구간 시험](#551-두-구간-시험과-운용할-정책)을 하고 결과를 출력한다. `--policy-dir`의 기본은 `<기록 폴더>/../policy_tests`다. `--early-start`가 있으면 그날부터의 시세로 앞 시험을 하고 그 [EarlyData](Backtest.md#441-2020년-앞의-날) 표시를 넘긴다. [check_early_days](Backtest.md#441-2020년-앞의-날)가 멈추거나(채우기 표시가 없거나 살아남은 종목뿐인데 `--accept-survivors-only`가 없음) `--early-start`가 없으면 앞 시험을 할 수 없으므로 그 까닭으로 학습과 장부 앞에서 멈추고 2로 끝난다. `--accept-survivors-only`로 연 살아남은 종목뿐인 자료는 `--early-only`(앞 시험만 돌려 보기)로만 시험한다. `--early-only`는 `policy-test`에만 있다. `deploy-policy`는 같은 인자와 `--rounds`(시험이 고른 바퀴 수)로 [운용할 정책](#551-두-구간-시험과-운용할-정책)을 만들고 그 기록을 출력한다. `--stop-at`에서 멈추면 어디까지 했는지를 출력하고 3으로 끝나며, 같은 명령이 이어 간다. 둘 다 틀린 인자나 쓸 수 없는 운용 시도, 2020년 뒤로 배운 예측, 통과한 설정과 다른 설정, 홀드아웃 장부의 상한, [S64의 표시](#916-강화학습을-시작해도-되는지의-표시)가 없음이면 2다.
- `catalog candidates`는 [후보를 한눈에 보는 자료](#571-후보를-한눈에-보는-자료)를 출력한다. `--settings`, `--confirmation-dir`, `--portfolio-confirmation-dir`, `--policy-dir`은 이 보기만 쓰고, 다른 보기에 주면 2다.
- `catalog`의 다른 보기는 [모델 관리 화면이 읽을 자료](#57-모델-관리-화면이-읽을-자료)를 출력한다. 연구 설정이 필요 없고, 깨진 시도 기록이 있어도 멈추지 않는다(아래 줄의 예외).
- `homework`는 [자기개선 숙제](ExperimentsHomework.md#11-역할-나누기)의 계획, 실행, 요약, 점검, 확인이다.
- `ranking`은 지금 분기의 순위, M(`screening_tested_count`), 시도마다 검사하지 않은 통계량(`unscreened`)과 탐색으로 고른 통계량(`explored`), 시도마다 예측의 크기를 맞췄는지(`is_calibrated`)와 합친 시도의 번호(`members`), 시도 횟수, 우연의 기준과 넘었는지, 시도마다 쓴 장치와 장치가 섞였는지(`devices_differ`), 전략 시도의 규칙의 판(`rules_version`)을 JSON으로 출력한다.
- `targets`는 [그날의 목표 비중](#56-그날의-목표-비중)을 만들어(이미 있으면 읽어) 파일의 내용을 출력한다. `--date`는 주문할 날, `--attempt`는 쓸 시도(없으면 순위 1위), `--close`는 결정하는 날(없으면 `--date` 앞의 마지막 KOSPI 종가의 날), `--targets-dir`의 기본은 `<기록 폴더>/../targets`다. `--policy-pointer`는 [가리키는 파일](#564-가리키는-파일의-1층과-정책)의 1층과 정책을 쓴다. `--account`는 [계좌의 이름](#56-그날의-목표-비중)이다. 목표를 내지 않으면 `{"targets": null, "reason", "message"}`(이름을 주었으면 `account`도)를 출력하고 시세가 갱신되지 않았으면(`stale_calendar`, `stale_quotes`, `stale_adjusted`) 3, 쓸 시도가 없거나 다시 돌릴 수 없으면(`no_attempt`, `cannot_rerun`, `failed`), 또는 실전의 장부를 읽지 못하면(`no_ledger`) 4로 끝난다. 인자가 틀리거나 그날 파일과 다른 연구 설정, `--attempt`, `--close`면 2다. 어느 경우에도 시도로 세지 않는다.
  - `--allocation`을 주면 [3층 운용 정책](#561-3층-운용-정책으로-정하기)으로 정한다. 주지 않으면 환경 변수 `ROBOFRAMEWORK_ALLOCATION_TRIAL`(정수)을 쓰고, 그것도 비었으면 운용 정책 없이 위와 같다. `--roll-start`(기본 `ROBOFRAMEWORK_ALLOCATION_START`, 그것도 없으면 2026-10-01), `--retrain-days`(기본 20), `--models-dir`(기본 `ROBOFRAMEWORK_TARGETS_MODELS_DIR`, 없으면 임시 폴더)는 운용 정책을 쓸 때만 본다. `--allocation-dir`의 기본은 `<기록 폴더>/../allocations`다. 환경 변수의 값이 틀리면 2다. `no_policy`와 `no_inputs`는 4다.
  - `--live`는 [실전 계좌의 목표](#566-실전-계좌의-목표)다. 실전의 가리키는 파일만 받는다.
  - `--attempt none`은 1층이 "없음"이라 [현금 1의 목표](#563-1층이-없음인-날의-현금-목표)를 낸다. 번호, `--allocation`, `--full-history`와 함께 주면 2다. 환경 변수의 운용 시도 번호는 쓰지 않고 표준 오류로 알린다.
  - `--full-history`는 1층에 합격한 `--attempt`의 설정을 [모든 날로 다시 배워](#562-모든-날로-다시-배운-모델) 쓴다. `--attempt`, `--confirmation-dir`, `--holdout-dir`을 꼭 함께 주고, 하나라도 빠지거나 두 폴더만 주면 2다. 합격하지 못했거나 자격이 없으면 `no_attempt`로 4다. 견줌이 실패하면 목표는 내고 표준 오류로 알린다.
- `shadow-targets`는 쓰는 모델과 `--policy`로 준 모델들을 [같은 날에 함께 굴려](#565-같은-날에-모델들을-함께-굴리기) 비중만 적고 그 기록을 출력한다. `--targets-dir`(없으면 기록 폴더 옆의 `targets`)와 `ROBOFRAMEWORK_TARGETS_MODELS_DIR`는 두 폴더가 그것과 겹치지 않는지만 본다.
- `compare-returns`는 두 목표 파일의 묶음을 [그달의 같은 날에 굴려 견주고](#573-두-묶음의-같은-날-순수익-견줌) 답을 출력한다. `--roll-start`와 `--market-holidays`는 주지 않으면 `targets`와 같은 환경 변수를 쓴다. `--models-dir`(없으면 `ROBOFRAMEWORK_TARGETS_MODELS_DIR`)와 `--targets-dir`(없으면 기록 폴더 옆의 `targets`)는 답의 폴더가 그 안에 들지 않는지만 본다. 모든 날로 배운 묶음이면 두 장부의 폴더를 함께 준다. 답이 나오면 어느 쪽이 크든 0, 셈할 수 없으면 까닭을 `{"comparison": null, "reason", "message"}`로 내고 4, 인자가 틀리면 2다.
- `choosing-values`는 시도들의 [관문 1의 값과 초과수익 상관](#914-관문-1의-값을-보는-명령)을 출력한다. 시도로 세지 않고 아무것도 적지 않는다.
- `gate1-common`은 이미 끝난 실험들의 [1단계의 값](#915-에이전트가-읽는-1단계의-값)을 저장한 예측으로 만들어 더하고, 기록에 있는 통계량의 상관을 갱신한다. 이미 있는 파일은 두고, `available`(파일이 있는 시도), `not_measurable`(504일이 안 되는 시도), `errors`, `correlation_pairs_written`을 출력한다. 쓸 수 없는 시도가 하나라도 있으면 1이다. 시도로 세지 않는다.
- `remeasure`는 [휴장일의 셋](#915-에이전트가-읽는-1단계의-값) 가운데 하나를 재어 시도 폴더에 더하고 그 내용을 출력한다. 쓸 수 없는 시도면 2다. 시도로 세지 않고, 이미 잰 것이면 적은 것을 출력한다.
- `save-model`은 시도 번호 하나로 [확인할 모델](#92-구간과-쓰임)을 만든다. 그 시도의 실험을 열린 구간의 마지막 `training_days`일로 배워 저장하고, 번호, 실험 ID, 후보 ID, 폴더와 그 해시, 배운 첫날과 마지막 날을 출력한다. `confirm`, `holdout-prediction`, `confirm-portfolio`, `holdout-portfolio`에 줄 폴더이고, 시도 33과 후보에 똑같이 쓴다. 성적을 재거나 내지 않으므로 시도로 세지 않고, 시도 기록과 장부를 바꾸지 않는다.
  - 다음은 2로 거절하고 아무것도 쓰지 않는다: 폴더가 이미 있음(덮어쓰지 않음), 없거나 성공하지 못한 시도, 지금과 다른 연구 설정, 합친 시도나 전략·운용 시도, 매매할 수 없는 예측 대상, 2020년 앞의 날을 쓴 시도, 부품의 판이 바뀌어 지금 만든 실험의 ID가 기록과 다른 시도.
  - 다시 만들어 해시가 같은 것은 저장된 시세가 그대로이고 분기와 부품, 배우는 환경(라이브러리, 장치)도 같을 때다. 그 사이에 수정주가가 보정되거나 폐지 종목을 합치면 같은 번호라도 해시가 다를 수 있다.
  - 열린 구간은 명령이 도는 날의 분기로 정한다. 분기가 바뀌면 같은 번호라도 다른 모델이 되므로, 확인에 쓴 폴더는 [지우지 않는다](#913-확인-명령과-잠근-시험의-관문).
- `confirm`은 저장 모델 하나를 [확인](#913-확인-명령과-잠근-시험의-관문)하고 통과 여부와 재기 시작한 첫날, 잰 거래일 수(`measured`)만 출력한다. 장부에 한 번 센다. 통과면 0, 떨어지거나 보류면 1, 장부에 적기 전에 거절한 것(자료, 설정, 모델, 시도 33, 장부의 폴더, 한도, 같은 후보, 준비의 실패, 잰 구간의 문턱)은 세지 않고 2, 장부에 적은 뒤 실패한 것은 세고 2다. 장부의 폴더가 없거나 기록이 없으면(빈 폴더도) `--new-ledger`를 줄 때만 쓴다. `--incumbent`와 `--journal-dir`은 꼭 준다(없으면 명령의 인자 오류로 2). `--incumbent`는 그 기록의 시도 33과 실험 ID가 같아야 하고, 시도 33 자신은 확인하지 않는다. 이미 확인한 후보로 다시 부를 때도 같은 명령줄이지만, 그때는 시도 33의 모델과 기록을 읽기 전에 답한다. `--alpha-samples`의 키는 통계량의 열 이름(식은 `formula_<해시>`)이다.
- `confirm`에 `--portfolio-confirmation-dir`을 주면 확인이 끝난 뒤(거절하거나 실패할 때도) 두 층의 확인 장부와 홀드아웃 장부로 [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)를 새로 하고 출력에 `trade_gate`를 더한다. 이때는 `--holdout-dir`도 주어야 하고, 하나만 주면 아무것도 하지 않고 2다. 둘 다 주지 않으면 표시를 건드리지 않는다. 두 잠근 시험의 출력에도 `trade_gate`가 있다.
- `holdout-prediction`은 1층의 확인을 지난 후보 하나의 [잠근 시험과 비용 견딤](#920-1층의-잠근-시험과-비용-견딤)을 재고 홀드아웃 장부에 한 번 센다. 두 관문을 모두 지나면 0(시도 33을 바꾸는 조건을 지키지 못해도), 떨어지면 1, 적기 전의 거절(세지 않음)과 적은 뒤의 실패(셈)는 2다. [prediction_cli](../../../src/roboframework/experiments/prediction_cli.py)에 있다.
- `confirm`, `holdout-prediction`, `confirm-portfolio`, `holdout-portfolio`는 `--agents-dir`과 `--market-holidays`도 받고, 모델 에이전트의 계산 창에는 [시작하지 않는다](#919-새어-나간-횟수의-장부와-확인-명령의-시간). 거절은 세지 않고 2다.
- `leak-ledger`는 [새어 나간 횟수의 장부](#919-새어-나간-횟수의-장부와-확인-명령의-시간)에 없는 줄을 더하고 요약과 더한 줄의 수(`added`)를 출력한다. 준 폴더의 것만 보고, 준 폴더가 없으면 2다. `--holdout-dir`을 주지 않으면 `after_review`가 실제보다 적을 수 있다고 표준 오류에 알린다. `--agents-dir`에는 `--journal-dir`이, 탐색 자리(`--allocation-dir`, 기본 `<시도 기록 폴더>/../allocations`)에는 `--layer2-dir`이 있어야 한다.
- 2층의 세 명령은 [portfolio_cli](../../../src/roboframework/experiments/portfolio_cli.py)에 있고, 오류와 JSON의 출력은 [cli_common](../../../src/roboframework/experiments/cli_common.py)을 함께 쓴다.
- `confirm-portfolio`는 2층의 후보 하나를 [확인](#917-2층의-확인-명령)한다. 종료 코드는 `confirm`과 같다. `holdout-portfolio`는 확인을 통과한 후보 하나의 [잠근 시험과 비용 견딤](#918-2층의-잠근-시험과-비용-견딤)을 재고 홀드아웃 장부에 한 번 센다. 두 관문을 모두 지나면 0, 떨어지면 1, 적기 전의 거절(세지 않음), 적은 뒤의 실패(셈), 셌지만 결과를 탐색 자리에 옮기지 못한 것(`slot`이 `null`. 같은 명령을 다시 부른다)은 2다. `exploration`은 [탐색 자리](#58-탐색-자리)를 보고 고친다. `add`는 `--confirmation-dir`과 후보 ID, `enter`는 `--settings`, `--data-dir`, 휴장일 파일이 있어야 한다. 끝나면 0, 거절하면 아무것도 고치지 않고 2다. 세 명령의 `--allocation`은 없으면 `ROBOFRAMEWORK_ALLOCATION_TRIAL`이고, `targets`에 쓰는 것과 같은 번호여야 한다.
- 종료 코드: 성공 0(견주기는 통과하지 못해도 0), 실험이 실패하면 1(전략 견주기는 시도 하나라도 실패하면 1), 인자, 파일, 고른 장치, 구조마다 정한 크기 맞추기가 틀리거나, 실험이나 검사가 쓰는 지수의 종가가 저장소에 없거나 합칠 수 없는 시도, 견줄 수 없는 시도나 전략 파일이면 2. 2로 끝난 것은 시도로 세지 않는다. `deploy-policy`는 거절(2)과 죽음(1)을 [5.5.1](#551-두-구간-시험과-운용할-정책)의 표대로 가른다.
- 시도 기록의 파일이 하나라도 깨졌으면 `catalog`를 뺀 모든 명령이 그 파일의 경로를 담은 한 줄 오류를 내고 2로 끝난다. 조용히 빼면 순위와 우연의 기준이 달라지기 때문이다. 사람이 그 파일을 고친 뒤 다시 돌린다.

연구 설정 파일은 [ResearchSettings](Backtest.md#65-researchsettings)의 JSON이다. 비율은 예이고, 실제 값은 사람이 정한다. `calibrated_architectures`는 기준을 통과한 선형과 부스팅만 켠 것이고(E438), 작은 CNN(`small_cnn`)은 통과하지 못해 없다.

```json
{
  "format": "roboframework.research-settings",
  "format_version": 3,
  "buy_fee_rate": "0.00015",
  "sell_fee_rate": "0.00015",
  "sell_tax_rate": "0.002",
  "initial_cash": "100000000",
  "calibrated_architectures": ["boosted_trees", "rank_linear_with_average"],
  "gap_days": 210,
  "comparison_days": 252,
  "holding_count": 20,
  "tranche_count": 4,
  "holdout_limit": 3,
  "skip_threshold": "0.005",
  "annualization": 252
}
```

## 7. 정한 것과 남은 것

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 시도의 폴더 이름은 번호다. | 실험 ID | 실패한 실험을 다시 돌린 것도 따로 남고 순서가 보인다. |
| 경계를 정하는 날은 늘 오늘이다. | 명령에서 날짜를 받음 | 날짜를 옮겨 잠긴 구간의 일부를 여는 길을 만들지 않는다. |
| 요약과 예측만 남긴다. | 날마다의 매매도 남김, 요약만 남김 | 매매는 예측으로 곧 다시 만든다. 예측은 다시 만들려면 학습해야 하고 합치기에 쓴다. 시도마다 약 3MB로 어림한다. |
| 실제 수익률도 예측 파일에 둔다. | 합칠 때 시세에서 다시 계산 | 시세를 열지 않고 견줄 수 있고, 시도 사이에 시세가 바뀐 것을 알아낸다. |
| 합친 예측의 순서는 순위의 평균, 값은 그 종목의 예측의 평균이다(E261, E267). | 순위 점수를 그대로 예측으로 씀, 순위마다의 예측의 평균을 값으로 씀 | 종목마다 기대수익이 무위험보다 높은 것만 산다([백테스트 설계](Backtest.md#611-예측-합치기)). |

- 하루 시도 한도와 자동 되풀이는 M6-T2에서, 파일과 네트워크를 막는 격리와 시간·메모리 한도는 M5-T2에서 만든다.
- 매주 알파 검사와 모델 변형 실험을 숙제로 저절로 돌리고 4주마다 숙제를 고치는 자기개선 순환은 [자기개선 숙제 설계](ExperimentsHomework.md)에 있다(E692, 설계만).
- 1층(알파와 예측)의 합격 기준과 그것을 재는 길은 [9절](#9-1층의-합격-기준)에 있다(M10-T3, 설계만).

## 8. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다. 시세 폴더와 작은 실험은 [conftest](../../../tests/unit/roboframework/experiments/conftest.py)에 있다.

- **빠르게 돌리기.** 가짜 시세는 시험이 보는 날만 촘촘히 둔다. 같은 준비(마친 두 구간 시험, 운용 시도가 얹힐 실험, 모델)는 모듈마다 한 번 만들고 읽기만 하며, 고치는 시험은 복사본을 쓴다.
- **새 프로세스 대신 같은 프로세스.** conftest의 `in_process`를 쓰는 시험은 실행기와 목표의 일을 이 프로세스에서 하되, 일과 결과를 새 프로세스처럼 직렬화해 주고받는다. 프로세스가 죽는 것을 보는 시험, 명령을 끝까지 돌리는 시험 하나씩, XGBoost로 배우는 시험은 진짜 새 프로세스로 둔다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [experiments/test_journal](../../../tests/unit/roboframework/experiments/test_journal.py) | [3. 시도 기록](#3-시도-기록): 다시 열어도 남는 값, 끝나지 않은 시도, 두 번 끝내기 거부, 같은 조건만 견주고 모든 시도를 세는 순위, 장치가 섞인 순위와 장치가 없는 옛 결과, 예측 파일이 없는 옛 시도, 바뀌거나 빠진 실제 수익률, 깨진 파일, 잘못된 제안 |
| [experiments/test_prediction_file](../../../tests/unit/roboframework/experiments/test_prediction_file.py) | [3.1 예측 파일](#31-예측-파일): 쓴 것과 읽은 것이 같음, 빈 날과 정답이 없는 날, 순서 점수, 일부만 빠진 실제, 깨진 파일 |
| [experiments/test_acceptance](../../../tests/unit/roboframework/experiments/test_acceptance.py) | [9.12 만든 바탕](#912-만든-바탕): 문턱의 기본값(판 4, 단순 기준 우위의 수와 잰 구간의 문턱)과 필드 하나로 바꾸기, 틀린 문턱, t_돈과 m, IC t의 지연과 null_scale, 씨앗 평균 S, 분기 묶음, 해마다의 t와 없는 해, 날마다 차이의 t, 연 α, 날을 두 번 세지 않기, 실력 없는 후보 300개의 m, 관문 다섯과 시도 33을 바꾸는 조건 |
| [experiments/test_confirmation](../../../tests/unit/roboframework/experiments/test_confirmation.py) | [9.12 만든 바탕](#912-만든-바탕)의 확인 장부: 후보 ID, 돌리기 전에 적고 끝나면 결과만 적기, 한 후보 한 번, 분기 3번과 전체 10번, 깨진 장부의 거절, 틀린 기록, 동시에 쓰기, 시도 33의 ID·해시를 적고 바꾸지 못함(그 키가 없는 옛 기록도 읽음), 폴더의 모르는 파일 거절 |
| [experiments/test_confirmation_run](../../../tests/unit/roboframework/experiments/test_confirmation_run.py) | [9.13](#913-확인-명령과-잠근-시험의-관문), [9.14](#914-관문-1의-값을-보는-명령): 가짜 2015~2021 시세(확인 전 한 종목 폐지)로 통과 여부만 보이고 값은 장부에, 견줄 대상의 날마다 종목 수가 모두 값을 가진 첫날부터 폐지로만 줆, 확인 구간을 본 알파를 열 이름으로 가림, 시도 33의 ID·해시와 9.8의 ②·③ 값을 장부에 남김, 적은 뒤의 실패는 한 번, 준비 중에 죽은 프로세스는 세지 않음, 한도는 돌리기 전에 거부, 폐지 종목을 합치기 전의 자료 거부, 적기 전의 거절(2016-01-04가 없는 자료, 확인 구간을 배운 모델, 시도 33이 아닌 `--incumbent`, 밝히지 않은 새 폴더와 기록이 없는 빈 폴더, 모르는 파일, 남은 `.tmp`와 푸는 법의 글, 남은 수익 파일, 잰 구간이 짧거나 100종목이 없음), 이미 확인한 후보는 다른 검사보다 먼저 장부로 답함, 결과에 보이는 첫날과 잰 날 수, 예측 기간이 5일과 20일로 다른 후보와 시도 33(두 방향, 날마다의 시세), 잰 구간의 문턱(2019년, 공동 관측 234거래일, 95%, 없는 해), IC의 정답이 2019년 마지막 거래일에서 끊김, 2016-01-04에 시작하는 날마다의 시세로 명령을 끝까지 돌림, 새 프로세스(명령)와 같은 값, 정답의 판, 관문 5의 모은 날과 없는 파일, 잠근 시험의 관문 판정과 옛 기록, 파일과 장부 사이의 죽음, 관문 1의 다시 셈(기록의 S와 같음)과 상관, 시도로 세지 않음 |
| [experiments/test_tool_columns](../../../tests/unit/roboframework/experiments/test_tool_columns.py) | [5.9 에이전트의 코드가 계산한 열](#59-에이전트의-코드가-계산한-열)과 [Backtest.md 6.19](Backtest.md#619-에이전트의-코드가-계산한-열): 기본 부품의 값을 열로 쓴 검사(비트까지)와 실험(1e-9)이 본래와 같음, 기록의 SHA-256, 없거나 바뀐 파일은 다시 볼 때도 실패, 빠뜨린 열은 비교용 알파와 상관에서도 멈춤, 풀의 옛 열을 검사 기간을 담은 가장 새 파일로 바꾸기와 지문이 같은 날의 값이 다르면 멈춤, 1층은 보통이고 정책만 열에서 배운 것의 거절, 흐름의 거절, 모든 명령을 표와 견주고 거절할 명령은 시세를 열기 앞에 거절 |
| [experiments/test_combination](../../../tests/unit/roboframework/experiments/test_combination.py) | [5.2 예측 합치기](#52-예측-합치기): 새 프로세스에서 합쳐 평가하기, 다시 세지 않기, 합칠 수 없는 시도, 견주기, 학습 라이브러리를 올리지 않음, 명령 |
| [experiments/test_strategies](../../../tests/unit/roboframework/experiments/test_strategies.py) | [5.3 전략 견주기](#53-전략-견주기): 전략 파일마다 시도 하나이고 순위에 서지 않지만 셈, 지금 정책의 결과가 예측만으로 실행한 것과 같음, 줄과 명세, 다시 세지 않기, 함수와 시도의 값이 같음, 세지 않는 잘못된 시도와 전략, 전략 파일, 후보 A·G·C·D의 이름과 받는 값, 명령 |
| [experiments/test_screening](../../../tests/unit/roboframework/experiments/test_screening.py) | [5.4 알파 검사](#54-알파-검사): 준 비교용 알파(정의의 모양, 풀과 이름이 같거나 후보인 것은 더하지 않음, 실제 검사에서 상관이 남고 M은 후보만 셈, 값이 같아도 풀의 판정에서 빼지 않음), 시세 밖의 자료가 없으면 검사 번호를 받기 전에 거부하고 그 입력을 읽지 않는 검사는 묻지 않음, 비교용 알파의 정의와 기록, 다른 검사에서 풀에 든 알파와 값이 같은 후보가 풀에 들지 않음, 비교용 알파가 M에 들지 않음, 계산할 수 없는 비교용 알파가 기록과 출력에 남고 후보는 풀에 듦, references가 없는 옛 기록, 쌍까지 모든 후보를 적고 M을 서로 다른 후보로 셈, 다시 검사하면 세지 않음, 실패하거나 멈춘 검사도 셈, 검사하지 않은 통계량과 쌍의 열쇠, 탐색의 기록과 씨앗과 다시 보아도 같음과 실험의 표시, 검사 파일, 명령 |
| [experiments/test_allocation](../../../tests/unit/roboframework/experiments/test_allocation.py) | [5.5 운용 시도](#55-운용-시도): 운용 설정 파일과 씨앗을 뺀 ID, 새 프로세스에서 규칙 둘로 돌린 결과와 줄, 다시 세지 않기, 실험의 시도 수와 따로 셈, 세지 않는 잘못된 시도와 설정, 깎은 평균의 세 경우, 명령, `grpo` 설정의 값(에피소드, 검증, 멈춤, 구간 수 포함)과 ID. PyTorch가 있으면 GRPO 운용 시도(워크포워드 구간마다 학습 마지막 날 < 검증 < 시험 첫날과 간격, 구간마다 `rounds.jsonl`·`policy/`·`latest/`, 결과의 `folds`·`training`·`baselines`와 이은 값, 첫 구간의 학습 구간이 모자라면 오류, 끝나지 않은 시도에서 이어 감, 다른 씨앗으로는 이어 가지 않고 기록을 그대로 둠, 앞 판으로 멈춘 시도는 이어 가지 않음), 2층 규칙의 판(판마다 다른 전략 시도·운용 시도 ID, 판 1은 옛 ID와 같음, 판이 없는 옛 기록을 판 1로 보이고 같은 설정을 다시 부르면 새 시도), 체결 씨앗 여럿이 실험의 `comparison`·`whole`과 운용 시도에 닿아 평균을 냄(PyTorch가 있으면 GRPO 시험도), 숨긴 표의 시도만 낸 쪽이 ID에 들고 앞의 ID는 그대로, 에이전트의 보기가 읽는 칸, `--stop-at`에서 바퀴나 시험 앞에서 멈춰 3으로 끝나고, 걸음마다 끊어도 한 번에 돌린 것과 정책이 바이트까지·결과가 같으며 끝난 시험을 다시 굴리지 않음, 저장하다 죽은 바퀴를 마저 씀, S64의 표시가 없으면 `grpo`를 배우지 않음 |
| [experiments/test_targets](../../../tests/unit/roboframework/experiments/test_targets.py) | [5.6 그날의 목표 비중](#56-그날의-목표-비중): 순위 1위와 고른 번호, 앞 분기의 순위로 내려감, 쓸 수 없는 시도(합친 시도, 다른 연구 설정, 실패, 없는 번호), 결정하는 날과 갱신되지 않은 시세·달력, 새 프로세스에서 만든 파일의 값(합 1 이하, 몫, 예측), 같은 날 다시 부르면 같은 파일, 다른 시도 번호·결정하는 날·연구 설정 거부, 죽은 프로세스, 시도 수를 늘리지 않음, 명령과 종료 코드, 명령의 `--market-holidays`와 `ROBOFRAMEWORK_MARKET_HOLIDAYS`, 휴장일 파일이 없으면 `unknown_calendar`로 4, 결정하는 날의 수정주가가 모자람(`stale_adjusted`: 통째로 없음, 일부만 있음, 기준 바로 위와 아래, 거래정지 종목이 많은 날은 거부하지 않음, 명령의 종료 코드 3, 3층 정책 길에서도 통째로 빈 날과 일부만 빈 날을 거부, 결정하는 날과 함께 빈 앞날을 글에 적음, 앞날만 빈 것과 오래된 CD 금리는 `failed`로 그 까닭을 그대로 냄, `missing_adjusted`가 없는 시세 묶음은 `failed`), 1층이 "없음"인 날의 현금 목표와 틀린 짝, 현금의 파일이 있는 날에 현금을 달라고 하지 않은 모든 부름의 거절(번호가 없는 것도), 무엇으로 만들었는지 적히지 않은 파일의 거절, 틀린 정책 환경 변수가 현금의 목표를 막지 않음, 계좌의 이름(현금·규칙의 목표와 거절의 출력에 적힘, 주지 않으면 칸이 없음, 다른 계좌의 그날 파일과 틀린 이름의 거절) |
| [experiments/test_trading_days](../../../tests/unit/roboframework/experiments/test_trading_days.py) | [5.6](#56-그날의-목표-비중)의 직전 거래일 검사: 2026-12-24 종가로 12월 28일 목표(12-25 휴장), 설 연휴 뒤 첫날과 새해 첫 개장일은 통과, 하루 묵은 종가와 50일 공백 뒤 일부만 채워진 종가는 빠진 날을 적고 `stale_calendar`, 휴장일로 적힌 날의 종가는 휴장일 파일을 고치라는 `stale_calendar`, 달력이 모르는 해와 달력이 없을 때는 `unknown_calendar`(갱신되지 않음으로 치지 않음), `close`를 주면 달력을 보지 않음, 휴장일 파일의 모양(목록 하나, 메모 키, 틀린 날짜·해·파일); [Backtest.md 4.4](Backtest.md#44-storeddailymarketdata)의 `require_stored_indexes`: KOSPI200의 가운데가 빠지면 빠진 날의 수와 첫날을 알리고, 모두 있으면 통과 |
| [experiments/test_allocation_diagnosis](../../../tests/unit/roboframework/experiments/test_allocation_diagnosis.py) | [5.5](#55-운용-시도)의 장기 보상 값과 기준값 진단: 기본값을 적지 않아 옛 설정의 내용과 ID·`GrpoSettings`가 그대로, 값마다 ID가 바뀌고 학습 값으로 읽힘, `advantage`·`state_version`·계좌 크기의 범위가 `GrpoSettings`로 가고 `reward_scale`이 학습 값으로 감, 틀린 값 거부. PyTorch가 있으면 장기 보상으로 학습한 GRPO 운용 시도의 정책으로 진단, 프로세스 하나와 둘의 에피소드 파일과 요약이 같음, 요약만 다시 계산해도 같고 명령이 냄, 결정 주기를 바꾸면 다른 요청이고 그 주기로 정함, 운용 시도로 세지 않음, 끊긴 뒤 없는 에피소드만 다시 돌림, 없는 시도 거부, 명령의 종료 코드 |
| [experiments/test_catalog](../../../tests/unit/roboframework/experiments/test_catalog.py) | [5.7](#57-모델-관리-화면이-읽을-자료)의 모델 관리 자료: 기록이 없으면 빈 목록과 까닭, 깨진 시도·빈 폴더는 `broken` 항목이고 나머지는 그대로 나옴, 실패한 시도의 오류, 끝나지 않은 시도, 수익률마다 기간·비용 포함 여부·견준 지수, 구간마다의 성적과 견줄 기준, 시도 횟수와 우연의 기준(깨진 것은 시도 수에만 듦), 홀드아웃은 끝난 평가만 성적을 내고 끝나지 않은 평가는 본 것으로만 셈, 장부 폴더를 모르면 `null`, 깨진 장부 파일도 이름으로 본 적을 앎, 운용 시도는 빌려 온 예측의 홀드아웃과 무위험 기준의 수익, 가장 늦은 목표 파일의 예측 시도와 운용 정책과 고른 까닭, 설정한 운용 시도와 다르면 표시, 깨진 목표 파일, `catalog` 명령의 종료 코드, 견줄 기준의 수익률에 기간·비용(지수는 비용 없음)·지수, 사용자가 평가한 홀드아웃 성적에 홀드아웃 기간·비용·지수가 없다는 까닭, 운용의 `net_return`은 무위험을 이미 뺐다는 표시와 날마다의 평균이고 `reward`는 효용으로 따로 냄, 구간별 `rewards`와 `baselines`의 시험 기간, 전략 시도의 `whole`은 `strategies.whole`, 목록·자세히·지금 쓰는 모델의 항목마다 `early_data`(표시가 없으면 `null`), 우연의 기준이 순위와 같이 표시된 시도의 성적을 뺌 |
| [experiments/test_candidates](../../../tests/unit/roboframework/experiments/test_candidates.py) | [5.7.1 후보를 한눈에 보는 자료](#571-후보를-한눈에-보는-자료): 층마다의 단계와 관문과 차례, 앞의 20개와 확인한 것 모두, 재지 않은 시도, 장부마다 없음·없는 폴더·깨짐이 `null`과 까닭으로 나오고 자리나 할 일로 보이지 않음, 확인과 잠근 시험의 크기·오류 글·경로가 새지 않음, 남은 자리, 지금의 묶음과 들어온 날과 모자란 자격, 할 일이 있는데 `next`, `blocked`, `unreadable`이 함께 비는 상태가 없음(상태를 두루 만들어 봄), 할 일의 명령이 지금의 명령줄로 읽히고 `save-model` → `confirm` → `holdout-prediction`의 모델 자리가 이어짐, 읽은 뒤 폴더가 그대로임, 명령의 종료 코드, 실전 장부의 지금 묶음·현금·모름, 임의의 장부의 `since`를 날마다 쓰인 묶음과 견줌, 장부를 주지 않은 때의 같은 출력, 다른 보기에는 장부가 드러나지 않음. [5.7.2 묶음의 자격](#572-묶음의-자격을-날마다-보기): 층마다의 까닭, 뒤에 적히거나 돌고 있던 기록이 앞의 날을 바꾸지 않음, 새 예측의 다시 보기, 시험 중의 뺀 쪽, 돌아간 길이, 번호나 이름표만 바뀐 같은 묶음, 합격 뒤에 바뀐 규칙과 값, 처음 정한 값이 아닌 처음의 셋, 날을 읽을 수 없는 시험, 옛 파일과 읽지 못한 장부는 모름 |
| [experiments/test_bundle_returns](../../../tests/unit/roboframework/experiments/test_bundle_returns.py) | [5.7.3 두 묶음의 순수익](#573-두-묶음의-같은-날-순수익-견줌): 자기와 견주면 0, 아침의 목표와 같은 결정과 같은 총자산, 손으로 셈한 비율, 비기면 앞의 것, 배운 끝·임시 날·빠진 날·짧은 굴리기의 거절, 다시 배운 정책의 폴더, 탐색 자리의 뺀 쪽과 둘째 후보를 남긴 뒤의 앞 묶음, 모든 날의 모델, 같은 물음의 같은 답(시도가 늘거나 차례를 바꾸거나 기록이 없어져도), 고치거나 깨진 답과 깨진 모델의 거절, 끊겨 남은 임시 폴더를 그대로 두고 견줌, 예측 앞에 정책을 모두 읽는 차례, 아침의 폴더에 쓰지 않음, 부르는 모듈의 벽, 명령의 종료 코드 |
| [experiments/test_policy_test](../../../tests/unit/roboframework/experiments/test_policy_test.py) | [5.5.1 두 구간 시험과 운용할 정책](#551-두-구간-시험과-운용할-정책): 학습이 2020년과 간격의 날을 보지 않고 검증 구간 끝까지만 봄, 씨앗마다 배우고 고른 바퀴 수, 앞과 뒤의 성적이 시작 금액마다 따로(KOSPI200·현금·똑같이 나누기, 가장 큰 하락, 평온한 때·거친 때), 손대지 않은 시험이 아니라는 글과 2020년을 본 횟수, 뒤 시험은 장부의 한 번이고 같은 시험은 배우기 전에 거부; 2019년 뒤로 배운 앞 시험의 예측과 그날의 자료로 배운 예측은 아무것도 하지 않고 거부; 앞 시험을 할 수 없거나(자료 없음, `--early-start` 없음) 살아남은 종목뿐인 자료면 학습과 장부 앞에서 멈추고 홀드아웃 기회를 쓰지 않음, 앞 시험만 돌려 보기(장부를 쓰지 않고 뒤 시험을 하지 않음, `early_only.json`, 명령의 `--early-only`), 시험 파일과 `deploy.json`의 `based_on`에 남는 `EarlyData` 표시, 살아남은 종목뿐이거나 표시가 없는 시험으로는 운용할 정책을 만들지 않음; 통과한 설정(설정, 씨앗, 바퀴 수, 연구 설정)과 다르거나 통과하지 않은 시험이면 운용할 정책을 만들지 않음; 모든 구간으로 검증 없이 정한 바퀴만큼 배우고 성능을 적지 않으며 씨앗마다 결정이 갈리는 정도를 냄, 그날의 자료로 배운 예측이면 만들지 않음; 명령은 쓸 수 없는 운용 시도면 2; 명령의 몸통을 가짜 시세로 처음부터 끝까지(`policy-test`, `--early-only`, `deploy-policy`): 바구니가 둘째 거래일부터 굴리는 날을 덮음, 시세의 첫날부터 굴려야 하면 거부, 시세를 읽기 전과 예측 앞에서 멈춤, 끝난 결과는 예측 없이 냄 |
| [experiments/test_shadow_targets](../../../tests/unit/roboframework/experiments/test_shadow_targets.py) | [5.6.5 함께 굴리기](#565-같은-날에-모델들을-함께-굴리기): 아침의 목표와 같은 비중, 성과가 없는 기록, 끊었다 잇기와 두 번 적지 않음, 뒤의 시세를 바꿔도 같음, 적는 거부와 적지 않는 탈, 다른 가리킴의 거절, 폴더의 겹침, 다시 학습의 판정이 읽는 모양, 명령과 종료 값 |
| [experiments/test_policy_pointer](../../../tests/unit/roboframework/experiments/test_policy_pointer.py) | [5.6.4 가리키는 파일](#564-가리키는-파일의-1층과-정책): 같은 정책의 운용 시도와 같은 목표, 더한 칸, 순위가 바뀌어도 굳힌 1층, 없거나 깨지거나 어긋난 것마다의 거부, 같은 날의 파일, 틀린 짝, 모든 날의 길, 견줌에 폴더가 꼭 있어야 함, 화면의 자료, 명령과 환경 변수, 준 계좌의 이름과 가리키는 파일의 계좌가 다르면 거절 |
| [experiments/test_live_targets](../../../tests/unit/roboframework/experiments/test_live_targets.py) | [5.6.6 실전 계좌의 목표](#566-실전-계좌의-목표): 실전과 모의를 차례로 만든 같은 묶음의 목표, 정책·규칙·현금, 틀린 파일과 링크와 다른 계좌의 거절, 1층과 3층이 파일과 다르면 쓰기도 목표도 거절, 탐색 자리와 열을 읽는 실험을 쓰지 않음, 다른 계좌의 목표가 있는 폴더의 거절, 바꾸는 때와 앞 파일을 남김, 함께 바꾸기와 바꾼 뒤의 실패, 쓰기 앞에 다시 보는 시각, 장부의 줄과 맞음, 두 계좌가 따르는 길이 줄, 읽지 못하는 장부, 명령의 거절과 앞과 같은 모의의 파일 |
| [experiments/test_practice_data](../../../tests/unit/roboframework/experiments/test_practice_data.py) | [5.10 실전 연습의 자료](#510-실전-연습의-자료): 정한 파일만 베낀 진짜 사본, 원본을 건드리지 않음, 휴장일이 든 달의 거래일마다의 목표, 거래 정지와 비싼 종목을 뺌, 같은 입력이면 같은 파일, 지어낸 기록의 자격과 그것을 잃기(한 분기에 한 번), 뿌리 안의 링크와 하드 링크를 거절해 밖을 바꾸지 않음, 멈춘 뒤에 할 일, 실전에 넣는 진짜 함수가 받음, 실전의 규칙과 현금, 진짜 폴더 안의 뿌리와 모자란 자료의 거절, 명령 |
| [experiments/test_input_gaps](../../../tests/unit/roboframework/experiments/test_input_gaps.py) | [5.4.1 새 자료의 입력이 빈 비율](#541-새-자료의-입력이-빈-비율): 2%를 넘는 입력과 그것을 읽는 알파, 꼭 2%는 넘지 않음, 막은 알파는 없음, 명령의 출력과 종료 코드 |
| [experiments/test_deploy_steps](../../../tests/unit/roboframework/experiments/test_deploy_steps.py) | [밤에 나눠 배우기](#551-두-구간-시험과-운용할-정책): 진짜 작은 GRPO로 끊었다 이은 것, 한 번에 배운 것, 씨앗마다 다른 프로세스로 배운 것의 정책이 바이트까지 같음, 부를 때마다 한 걸음, 남긴 예측이 한 번에 낸 예측과 같음, 자료의 끝 뒤의 시세를 바꿔도 같음, 다른 자료(지수와 금리도), 인자, 코드, 장치로는 잇지 않음, 깨진 `progress.json`·없어진 학습 상태·바뀐 정책과 `deploy.json`의 거절, 다른 부름의 폴더를 덮지 않음, 다 배운 것은 다시 배우지 않음, 없는 날은 아무것도 남기지 않음, 씨앗이 죽으면 1로 끝나고 다음 부름이 같은 정책을 냄, 거절과 죽음의 종료 값, 부모를 SIGKILL로 죽이면 정지된 자식까지 끝남, 인자의 검사와 종료 코드 3. 정책을 배우는 시험은 PyTorch가 없으면 건너뛴다 |
| [experiments/test_live_allocation](../../../tests/unit/roboframework/experiments/test_live_allocation.py) | [5.6.1 3층 운용 정책](#561-3층-운용-정책으로-정하기): 정책 고르기와 지문, 없거나 깨진 정책과 다른 설정의 정책 거부, 홀드아웃 안의 첫날과 모자란 날 거부, 종목 비중과 현금의 합 1, 같은 날 다시 계산하면 같음, 결정하는 날 뒤의 시세를 바꿔도 같음, 다시 정하는 날과 아닌 날, 다른 정책으로 바꾸면 다른 지문과 결정, `run_allocation`과 같은 결정과 줄, 번호가 없으면 지금과 같은 파일, 다른 번호 거부, 명령과 환경 변수, 단순한 규칙(`equal_weight`)의 목표와 그 거절, 그날의 선택과 뺀 쪽의 선택 |
| [experiments/test_exploration](../../../tests/unit/roboframework/experiments/test_exploration.py) | [5.8 탐색 자리](#58-탐색-자리): 후보가 없으면 파일과 ID가 그대로([TestSetting](../../../tests/unit/roboframework/experiments/test_exploration.py#TestSetting)), 줄의 차례·닮은 후보·나갈 것·시험되지 못함·판단·거두기([TestSlot](../../../tests/unit/roboframework/experiments/test_exploration.py#TestSlot)), 두 계좌의 거래일이 다르면 멈춤, 파일 되읽기, 더 긴 날들을 덮지 않음, 거래일이 아닌 날에 들어온 장부, 실제로 돌린 두 계좌가 들어온 날까지 같고 그 뒤 후보가 15~25%를 받음 |
| [experiments/test_gate1](../../../tests/unit/roboframework/experiments/test_gate1.py) | [9.15 에이전트가 읽는 1단계의 값](#915-에이전트가-읽는-1단계의-값): 성공한 실험이 남기는 두 파일의 모양, 값이 있으나 없으나 결과가 같음, 열린 구간 뒤의 날이 없는 시세로도 같은 값, 첫 검증일이나 2021-01-04 앞에 걸치면 없음, 옛 시도를 저장한 예측으로 채우면 바이트까지 같음([TestCommonValues](../../../tests/unit/roboframework/experiments/test_gate1.py#TestCommonValues)); 이미 있는 파일을 바꾸지 않음, 도중에 죽어도 반쯤 쓴 파일이 없음([TestAddedFiles](../../../tests/unit/roboframework/experiments/test_gate1.py#TestAddedFiles)); 이미 잰 짝은 두고 없는 짝만 잼, 기간이 바뀌면 모두 새로([TestCorrelations](../../../tests/unit/roboframework/experiments/test_gate1.py#TestCorrelations)); 셋은 파일을 더할 뿐 앞 결과와 시도 수가 그대로, 새 체결 씨앗, 명령([TestRemeasures](../../../tests/unit/roboframework/experiments/test_gate1.py#TestRemeasures)); CSCV의 확률([TestOverfitting](../../../tests/unit/roboframework/experiments/test_gate1.py#TestOverfitting)) |
| [experiments/test_portfolio_confirmation](../../../tests/unit/roboframework/experiments/test_portfolio_confirmation.py) | [9.17 2층의 확인 명령](#917-2층의-확인-명령)과 [5.8](#58-탐색-자리)의 들이고 내보내는 길: 후보 ID가 전략의 적는 법과 관계없음, 통과 여부만 보이고 값은 장부에, 한도와 셈하지 않는 다시 보기, 적기 전의 거절, 준비하다·재다가·적은 뒤에 죽여도 한 번, 두 장부의 판을 보는 표시, 확인 → 줄 → 들이기 → 날마다의 목표 → 판단 → 내보내기를 한 번에, 거래일이 아닌 날의 거절, 날마다의 파일을 쓰지 못해도 나오는 목표, 줄만 있을 때 바이트까지 같은 목표 |
| [experiments/test_trade_gate](../../../tests/unit/roboframework/experiments/test_trade_gate.py) | [9.16 강화학습을 시작해도 되는지의 표시](#916-강화학습을-시작해도-되는지의-표시): 두 층에 모두 관문 5까지 합격한 후보가 있을 때만 쓰고 없어지면 지움, 확인만 지난 것·다른 층·옛 판·칸이 빠진 기록은 세지 않음, 세 장부 어느 것이 깨져도 지움, 어느 명령으로 불러도 같음, 확인으로 세지 않고 모르는 파일로 거절하지 않음, 쓰다가 죽으면 앞의 것이 남음, 표시가 없거나 깨졌으면 배우지 않음 |
| [experiments/test_leak_ledger](../../../tests/unit/roboframework/experiments/test_leak_ledger.py) | [9.19 새어 나간 횟수의 장부와 확인 명령의 시간](#919-새어-나간-횟수의-장부와-확인-명령의-시간): 장부의 기록마다 한 줄, 다시 돌려도 바이트까지 같음, 쓰다 죽음, 옛 장부에서 채움, 10번에서 알림, 요약에 수만 있음, 사람이 뒤에 쓴 것의 표시, 탐색 자리에서 나감, `--holdout-dir` 없이 돌리면 알림, 창 안의 거절과 꺼짐·모름, 휴장일 파일이 없거나 깨지면 창 밖에서도 거절, 창에 걸침 |
| [experiments/test_portfolio_holdout](../../../tests/unit/roboframework/experiments/test_portfolio_holdout.py) | [9.18 2층의 잠근 시험과 비용 견딤](#918-2층의-잠근-시험과-비용-견딤): 보이는 것과 장부의 값, 적기 앞에 홀드아웃을 예측하지 않음, 어디서 죽어도 한 번, 거절과 세지 않음, 결과를 옮기지 못할 기록·이름·자리·폴더는 세기 앞에 거절하고 재는 사이 못 옮기게 되면 0으로 끝나지 않음, 분기가 바뀌어도 한 번, 다른 층과 나눠 쓰는 한도, 관문 4·5의 떨어짐, 새 예측과 다시 보기, 판정한 날, 줄에서 합격과 빠짐, `예측 바뀜`과 가장 새 기록의 표시, 같은 이름의 다른 후보, 명령 |
| [experiments/test_prediction_holdout](../../../tests/unit/roboframework/experiments/test_prediction_holdout.py) | [9.20 1층의 잠근 시험과 비용 견딤](#920-1층의-잠근-시험과-비용-견딤): 보이는 것과 장부의 값, 적기 앞에 홀드아웃을 예측하지 않음, 두 관문의 떨어짐, 시도 33과의 차이와 바꾸는 조건, 33을 재다 실패하거나 죽거나 멈춰도 남는 판정, 읽는 사이에 바뀐 폴더, 정답이 나올 날이 없는 구간, 시도 번호로 저장 모델을 만들어(`save-model`과 그 거절) 확인과 잠근 시험까지 잇기, 거절과 세지 않음, 어디서 죽어도 한 번, 다른 층과 나눠 쓰는 한도, 명령을 새 프로세스로 끝까지, 두 층이 합격한 뒤의 표시, 어떤 예외로 끝나도 새로 하는 표시 |
| [experiments/test_full_history](../../../tests/unit/roboframework/experiments/test_full_history.py) | [5.6.2 모든 날로 다시 배운 모델](#562-모든-날로-다시-배운-모델): 자격이 없거나 장부를 읽을 수 없으면 거절, 합격한 시도에만 풀리는 `early_data`, 두 길이의 목표와 순위 상관의 기록, 켜지 않으면 같은 목표, 시험한 길이나 기록이 실패해도 나오는 목표, 견주는 때와 날, 차이의 부호, 돌아감과 두 번 뒤의 멈춤, 실험마다의 기록, 운용 정책 길, 명령의 인자 |
| [experiments/test_holdout_process](../../../tests/unit/roboframework/experiments/test_holdout_process.py) | [백테스트 설계 7.3](Backtest.md#73-새-프로세스에서-평가하기): 새 프로세스에서 평가해도 같은 결과, 새 프로세스의 오류와 죽음을 장부에 적고 기회로 셈, 넘길 수 없는 시세 함수 |
| [experiments/test_runner](../../../tests/unit/roboframework/experiments/test_runner.py) | [5. 실행기](#5-실행기), [6. 명령줄](#6-명령줄): 저장소의 시세로 새 프로세스에서 끝까지 돌기, 학습 전에 적기, 오류와 죽은 프로세스, 부른 쪽이 죽으면 XGBoost가 계산하는 중이어도 함께 끝나기, 쓴 장치 남기기, 쓸 수 없는 장치를 시도로 세지 않기, 같은 실험을 다시 돌리지 않기, 구조마다 정한 크기 맞추기와 다른 실험 거부, 다음 날 시가에서 재는 1일과 5일 예측, 크기를 맞춘 것과 견주기와 이미 있는 시도를 다시 세지 않기, 실험 파일 하나 돌리기와 순위, 틀린 파일, 깨진 기록, 2020년 앞의 날을 쓴 시도는 결과에 `early_data`를 남기고 이전 결과를 다시 쓰지 않으며 순위와 `find_result`에 들지 않고(시도 횟수에는 듦) `run` 말고는 거부, 채우기 표시가 없으면 `run --early-start`가 시도로 세지 않고 2로 끝남, 지수와 금리만 2016년부터 채워도 기본 시세로 학습한 결과(예측 지문과 성과)가 같음, 종목의 원주가·수정주가까지 채우고 표시를 남겨도 기본 길의 시세, 학습 결과, 그날의 목표가 같음, 표시된 시도를 합치기·전략 시도·운용 시도·`targets --attempt`가 까닭을 말하며 거부하고 세지 않음, 숙제의 이미 해 본 실험에서 뺌, `run --early-start`의 지수 검사가 그 첫날부터, 표시를 시작할 때 적어 끊기거나 실패한 시도에도 남음 |

## 9. 1층의 합격 기준

1층(알파와 예측, [Portfolio.md](Portfolio.md))의 예측을 "쓸 만하다"고 보는 기준과 그 기준으로 재는 길이다(M10-T3). **결과를 보기 전에 정한 설계다.** 사용자가 9.10의 여섯 물음에 답했고(S68), 1~3단계는 만들었다([9.12](#912-만든-바탕)). 날짜는 2026Q4의 경계(열린 구간 2020-01-02~2024-07-08, 홀드아웃 2025-05-23~2026-09-30)로 적는다. 분기가 바뀌면 [9.2](#92-구간과-쓰임)의 규칙대로 옮겨진다. 운용 정책(3층)의 두 구간 시험(S62)은 이 절과 따로 돈다.

### 9.1 무엇을 합격으로 보나

합격은 **비용을 낸 뒤에도 시장 몫 밖의 수익이 남는 예측**이다. 순위 상관(IC)이 높아도 회전이 커 비용에 다 먹히면 쓸 수 없고, 수익이 나도 시장을 탄 것이면 예측이 아니다. 그래서 두 갈래를 함께 본다.

| 갈래 | 값 | 왜 이것인가 |
| --- | --- | --- |
| 돈 | **비용을 뺀 시장 영향을 뺀 성과** S: [adjusted_sharpe](Backtest.md#67-시장-영향을-뺀-성과)를 연구 설정의 체결 씨앗마다 재어 평균한 것. 비용은 연구 설정의 `kis` 비용 모델(뱅키스 수수료와 그 시기의 매도 세금, [Allocation.md 3.5](Allocation.md#35-kiscostmodel)), 체결은 연구 설정의 [체결 모델](Backtest.md#521-체결-모델)(고가와 저가 사이의 무작위 가격)이며, 상한가·하한가로 잠긴 날과 거래정지의 체결 실패는 [실행기](Backtest.md#52-run_backtest)가 그대로 셈한다. 매매 정책은 지금처럼 상위 20종목, 몫으로 나눈 매매다. 돈의 t값은 `t_돈 = S × √(날 수 ÷ 252)`다. | 실험의 줄을 세우는 값([투자 모델 설계 11.7](Models.md#117-시도-기록과-결과))과 같아 따로 만들 것이 적다. 시장 바구니로 회귀해 남은 몫이라 시장이 오른 구간에서 부풀지 않고, 현금을 든 전략이 내린 시장에서 좋아 보이지도 않는다. |
| 돈 | **비용 1.5배 견딤**(S68): `연 α − 0.5 × 한 해 비용 ≥ 0`. 연 α는 위 회귀의 절편 × 252(비용을 뺀 수익으로 잰 것), 한 해 비용은 [annual_cost](Backtest.md#37-비용의-크기)다. 비용을 절반 더 낸 것으로 어림한다(다시 돌리지 않는다). **구간 하나가 아니라 확인과 잠근 시험의 날을 모아** 한 번 본다(관문 5). 고르기의 날은 넣지 않는다. 고르기를 지난 후보는 그 구간에서 좋게 나온 것만 뽑힌 것이라 그 날의 수익이 후하기 때문이다(평가자의 모의: 진짜 Sharpe 0.3인 후보가 고르기의 날을 넣으면 관문 5를 78% 지나고, 빼면 59%). | 모의투자 계좌의 실제 수수료를 아직 확인하지 못했고([Allocation.md 3.5](Allocation.md#35-kiscostmodel)), 체결 모델은 호가 차이와 시장 충격을 넣지 않는다. 회전율에 따로 문턱을 두지 않고 이것으로 대신한다. 회전율이 높은 이상현상이 비용 뒤에 사라진다는 것이 Novy-Marx·Velikov(2016)의 결론이고, 문제는 회전율 자체가 아니라 회전이 낳는 비용이기 때문이다. 구간마다 보면 짧은 구간의 잡음 때문에 진짜 후보도 자주 떨어지므로(9.3의 모의) 모은 날(약 4.5년)로 본다. |
| 예측 | **IC와 그 깎은 t값** `t_IC`: 날마다 예측과 정답의 순위 상관([6.6](Backtest.md#66-예측의-채점))의 평균을 [알파 검사](Models.md#132-검사-항목)와 같은 Newey–West 분산(뒤로 2A일)으로 나눈 것. 예측이 날마다 닮아 t값이 부푸는 몫은 알파 검사의 가짜 알파 배율(`null_scale`)로 나눈다. | IC는 날마다 200종목을 견주므로 돈보다 힘이 세다(Grinold의 기본 법칙: 정보비율 ≈ IC × √폭). 다만 정답이 겹치는 만큼 깎이므로, 정답 20일이면 3년여에 서로 겹치지 않는 묶음이 40개쯤뿐이다. |
| 예측 | **IC의 흔들림**: 63거래일(분기) 묶음마다의 IC 평균이 양수인 비율, 해마다의 IC 평균의 깎은 t값 | 평균이 좋아도 한두 분기에 몰린 예측은 다음 분기에 기대기 어렵다. |

**두 갈래를 한 값으로 묶는다.** 관문의 주된 값은 `m = (t_IC + t_돈) ÷ 2`(두 t값의 평균)다. 한 갈래만으로는 힘이 모자라다. 돈은 3년에 진짜 연 Sharpe 1도 t값이 1.7쯤이고, IC는 정답 20일에서 깎임이 크다. 두 t값은 같은 우연에 함께 움직이므로(상관 ρ) 합의 분산이 `(2 + 2ρ) ÷ 4`이고, ρ가 1이어도 1을 넘지 않는다. 그래서 `m`을 표준정규분포로 읽으면 늘 우연을 덜 받는 쪽이다(ρ = 0.5면 표준편차가 0.87이라 이름보다 엄하다).

- **정보비율(KOSPI 대비), Sharpe, 최대 하락률, 회전율, 현금 비중**은 결과에 함께 적되 문턱으로 쓰지 않는다.
- **Fitness(WorldQuant BRAIN)**는 쓰지 않는다. 회전율의 하한 0.125(하루 12.5%)가 우리 몫 매매의 회전율(H=20이면 하루 몇 %)보다 커서 늘 하한에 걸리고, 비용을 직접 재는 지금 틀에서는 비용 견딤이 같은 일을 한다([공개 알파 목록 1.4](../../../reference/research/공개알파목록.md#14-worldquant-brain의-평가-기준)).
- 모든 관문(9.3)은 **같은 연구 설정**(같은 `id`)으로 잰다.
- **배당은 넣지 않는다**(사용자의 결정, 2026-12-26). 정답, 백테스트, 지수 견줌의 수익률은 모두 가격만이고, 견줄 지수는 배당을 뺀 코스피(가격 지수)다. 그래서 정답의 판([ANSWER_VERSION](../../../src/roboframework/experiments/confirmation_run.py#ANSWER_VERSION), 9.13)은 1 그대로다.

### 9.2 구간과 쓰임

**본 횟수.** 2026-12-25까지 각 구간을 얼마나 보았는지와 그 구간의 성적을 얼마나 믿을지다.

| 구간 | 지금까지 본 것 | 믿는 정도와 쓰임 |
| --- | --- | --- |
| 2016-01-04~2019-12-30 (폐지 종목 포함) | 1층의 예측 성적은 본 적이 없다. 살아남은 종목만의 앞쪽 자료가 운용 정책의 학습에 쓰였다(E1414, 성적은 보지 않음). 지수 추가학습([Models.md 16.7](Models.md#167-다시-재는-규칙))이 학습 자료로 쓴다(성적을 재지 않음). 폐지 130종목까지 든 자료는 사본에 있고 원래 자료에는 2026-12-30 뒤에 합친다. | **1층에는 가장 새것.** 확인 구간(관문 2)으로 쓴다. 한 후보를 한 번만 보고 본 횟수를 장부로 센다(9.4). 9.6의 치우침을 함께 읽는다. |
| 2020-01-02~2020-12-30 | 열린 구간의 첫해라 모든 실험의 학습 자료였다. 알파 검사의 누적 817개 후보가 이 해를 검사 기간에 넣어 보았다(E821). 운용 정책의 앞 시험(S62)이 몇 번 보았고, 지수 예측의 측정(16.6)도 이 해를 넣었다. | **여러 번 본 것.** 급락과 급등이 한 해에 든 구간이라 "견디는가"(관문 3)로만 보고, 좋은 성적을 합격의 근거로 쓰지 않는다. |
| 2021-01-04~2024-07-08 (열린 구간의 나머지) | 모든 실험의 워크포워드 검증과 비교 기간(마지막 252거래일, 약 2023-07~2024-07-08)을 시도마다 보았고, 숙제가 매주 본다. 시도 수는 시도 기록이 센다. | **가장 많이 본 구간.** 고르기(관문 1)에만 쓴다. 이 구간의 크기는 [우연의 기준](Models.md#117-시도-기록과-결과)만큼 깎아 읽는다. 앞 결과를 보고 고쳐 가는 순환에서는 그 5%도 지켜지지 않는다(11.7). |
| 2024-07-09~2025-05-22 (홀드아웃 앞의 간격) | 종목 모델은 보지 않았다. 지수 예측의 측정이 2025-05-22까지 보았다. | 잠긴 채 둔다. 경계가 분기마다 움직여 따로 쓰지 않는다. |
| 2025-05-23~2026-09-30 (홀드아웃) | 홀드아웃 장부에 적힌 평가(운용 정책의 뒤 시험 포함)만큼 보았다. | 잠근 시험(관문 4). 장부의 횟수와 함께 읽는다. |
| 2026-10-01~ (이번 분기와 그 뒤) | 아무도 보지 않았다. | 모의투자가 처음 보는 날이다. 마지막 확인이다([Models.md 11.9](Models.md#119-남는-한계)). |

**나눔의 규칙.**

- 쓰임은 셋이다. **고르기**는 여러 번 보아도 되는 곳(열린 구간), **확인**은 미리 적은 후보를 한 번씩만 보는 곳(판 5부터 2019년 한 해, 견딤은 2020년), **잠근 시험**은 지금의 홀드아웃 잠금 그대로다([Backtest.md 7](Backtest.md#7-홀드아웃-잠금), E310).
- **정식 확인의 한 해(S91).** 2020년 견딤 바로 앞의 온전한 해인 2019년을 1·2층의 새 확인 구간으로 정했다. 1월 2일부터 12월 30일까지 저장 시세에 246거래일이 있다. 최소 공동 관측일은 이 거래일의 95%를 올린 234일이다. 평가 첫날의 몫을 채우는 데 필요한 앞선 예측은 만들되 수익률과 IC는 2019년 안에서만 잰다. 2016~2018년에 이미 쓴 자료의 이력은 보존한다.
- **검증 구간의 길이.** 2026Q4의 열린 구간은 약 1,130거래일이다. 검증 구간 전체(구간 수 × `validation_days`)는 실험의 `training_days`와 통계량 창에 따라 252일(비교 기간을 덮는 가장 짧은 길이)부터 약 600일까지다. 예의 실험(학습 504일, 검증 126일)이면 약 500일이다. **1층 후보는 검증 구간 전체가 504일 이상이어야 한다.** 252일이면 관문 1의 힘이 크게 준다(9.3의 모의에서 진짜 Sharpe 1·IC 0.03의 통과가 5일 예측 54% → 49%, 20일 35% → 29%). 이 규칙 때문에 **지금은 학습이 약 620거래일을 넘는 설정은 1층 후보가 될 수 없다**(열린 구간에서 학습, 통계량 창, 간격을 빼면 검증이 504일보다 짧아진다). 시도 33(학습 756일)도 그래서 후보가 아니라 견줄 대상(9.5)일 뿐이다. 열린 구간은 분기마다 약 50거래일씩 늘어나므로 이 한계도 그만큼 늘어난다.
- **확인할 모델.** 후보의 설정으로 열린 구간의 마지막 `training_days`일을 배운 모델 하나([train_final_model](Backtest.md#63-run_walk_forward)이 만드는 것, 예의 실험이면 2022-06~2024-07-08)를 저장한다. 명령은 [save-model](#6-명령줄)이다. 그 모델로 2019년과 2020년을 거꾸로 예측해 관문 2와 3을 재고, **같은 저장 모델**이 잠근 시험에 간다([HoldoutEvaluator](Backtest.md#72-잠금-평가)가 저장 모델을 받는 것과 같다). 다시 배우지 않으므로 고른 것 자체를 시험한다. 학습 구간의 첫날이 2021-01-04보다 이르면(학습이 2020년을 덮으면) 관문 3은 "잴 수 없음"으로 적고 **지나지 못한 것으로 본다**(9.3). 학습 구간의 첫날과 2020년의 마지막 날 사이가 A거래일보다 짧으면 2020년의 마지막 A거래일은 재지 않는다.
  - 다른 선택지는 2016년부터의 워크포워드다. 학습할 날을 빼면 2018년 뒤만 남아 확인이 짧아지고, 고른 모델과 다른 모델을 시험하게 된다. 거꾸로 시험은 "그때 쓸 수 있었던 모델"이 아니라 "같은 관계가 다른 시대에도 남는가"를 묻는다. 1층의 물음이 그것이라 이쪽을 고른다. 그 대가로 9.6의 치우침이 생긴다.
- **합격한 뒤 매매에 쓸 모델은 다시 배운다(S63).** 관문이 검증하는 것은 설정(실험)이고 가중치가 아니다. 모든 관문을 지난 설정은 그대로 다시 배워 매매에 쓰고, 다시 배운 모델의 성적은 관문에 쓰지 않는다.
  - **다시 배우는 자료: 2016년부터 쓸 수 있는 모든 날**(S68, 사용자의 답). 2016-01-04(폐지 종목까지 든 자료의 첫날)부터 가장 새로운 날까지로, 관문이 시험한 설정(특성, 구조, 하이퍼파라미터, 예측 대상)을 그대로 쓰고 학습 구간만 늘린다. 만든 것은 [5.6.2](#562-모든-날로-다시-배운-모델)다(9.9의 단계 9). 켜기 전까지 모의투자는 지금 길([5.6](#56-그날의-목표-비중)의 `make_live_targets`, 마지막 `training_days`일)로 배운 모델을 쓴다.
  - **까닭.** 배울 날이 몇 배로 늘어 드문 국면(2018년 하락, 2020년 급락)을 함께 배우고, 확인과 견딤 구간이 학습에 들어가도 그 구간은 이미 관문에 쓴 뒤다(S63: 방법과 구조는 떼어 둔 구간으로 검증하고, 매매에 쓸 모델은 모든 구간으로 다시 배운다).
  - **위험.** ① 관문이 시험한 것은 `training_days`일로 배운 모델이고, 열 배 가까운 길이로 배운 모델은 시험하지 않았다. 나무 모델은 같은 하이퍼파라미터라도 날 수가 늘면 나무의 깊이와 잎의 크기가 다른 뜻이 되고, 신경망은 같은 횟수의 학습이 다른 양이 된다. ② 오래된 시장의 관계(2016~2019는 세율, 거래 규칙, 시장의 짜임이 달랐다)가 섞여 최근 관계가 묽어질 수 있다. ③ 2016~2019의 자료는 폐지 종목을 채운 뒤의 것이라 채움의 빈틈(9.6)이 학습에 든다.
  - **살피는 방법**(5.6.2). 다시 배울 때 같은 설정으로 마지막 `training_days`일만 배운 모델(시험한 길이의 모델)도 함께 만들어 둘의 목표를 함께 기록한다. 매매는 긴 모델로 한다. 견주는 날은 **다시 배운 뒤에 온 날**뿐이다(두 모델 모두 그 앞의 날은 배웠으므로). 만든 것은 [5.6.2](#562-모든-날로-다시-배운-모델)이고, 목표를 내는 날마다 다시 배우므로 두 목표가 적힌 날이 모두 그런 날이다.
    - **돌아가는 기준.** 다시 배운 뒤 첫 분기와 둘째 분기만큼 지났을 때(달력의 분기가 아니라 두 목표가 모두 있는 거래일 63일과 126일로 센다) 한 번씩, **모두 두 번까지만** 견준다. 그때까지 온 날의 두 모델의 날마다 시장 영향을 뺀 수익의 차이(긴 모델 − 짧은 모델)의 깎은 t값(Newey–West, 뒤로 5일)이 **−2 이하**이면 긴 모델을 내리고 시험한 길이의 모델로 돌아간다. 두 번을 넘기면 견주기를 그만두고, 그 뒤는 9.8의 유지 조건으로만 본다.
    - **우연히 걸릴 확률**(모의 1만 번, 저장소의 `daily_mean`으로 잼, 모두 한쪽 꼬리 `t ≤ −2`). 두 모델이 실제로 같을 때 두 번 가운데 한 번이라도 걸릴 확률은 날마다 차이가 서로 독립이면 5.6%(첫 분기 3.8%, 둘째 3.0%), 하루 자기상관이 0.1이면 5.8%, 0.2면 6.9%다. 하루 수익은 겹치는 정답이 아니라 서로 거의 독립이므로 깎는 지연을 정답 길이(2A)가 아닌 5일로 둔다. 2A(정답 20일이면 40일)로 63일을 깎으면 t값의 꼬리가 두꺼워져, 서로 독립인 하루 수익에서도 첫 분기에 12%, 두 번 가운데 한 번이라도 15%가 걸리고(평가자의 모의 11%, 15%와 같다), 정답처럼 20일씩 겹친 값이면 19%와 23%다. 긴 모델이 연 Sharpe 1만큼 못할 때 이 기준이 잡는 확률은 16%, 2만큼이면 36%뿐이다. 반년으로는 작은 차이를 가릴 수 없으므로, 이 기준은 크게 나빠진 것만 잡고 나머지는 9.8이 본다.
    - **사람에게 알리는 값.** 같은 날의 두 모델의 예측의 날마다 순위 상관은 모델 관리 자료(5.7)에 보이기만 하고 돌아가는 기준에 쓰지 않는다. 관계가 그대로여도 학습 길이가 달라 0.54~0.72쯤이 나와 0.5 같은 문턱으로는 나빠진 것을 가려내지 못한다.
  - 다시 배운 모델의 성적은 관문에 쓰지 않는다. 다시 배운 모델은 2016~2020과 홀드아웃을 모두 배웠으므로 그 구간의 성적은 학습 성적일 뿐이다.
- **경계를 2020-01-02부터의 거래일로 정한다(만듦, [Backtest.md 6.1](Backtest.md#61-홀드아웃-경계)).** 지금 [split_holdout](Backtest.md#61-홀드아웃-경계)은 받은 시세의 모든 거래일의 20%를 잠그므로, 2016년부터의 시세를 주면 잠그는 구간이 약 200거래일 앞당겨지고 열린 구간의 끝도 그만큼 당겨진다. 2026Q4에는 앞당겨진 홀드아웃이 옛 간격 안에 들어 열린 구간을 잠그지는 않지만, 같은 분기 안에서도 시세의 첫날에 따라 홀드아웃과 열린 구간이 달라진다. 이 문제는 `run`, `screen`, `policy-test`, 홀드아웃 평가에 모두 있다(모두 `data.trading_days()`를 그대로 넘긴다). 그래서 경계는 늘 2020-01-02부터의 거래일로 계산하고, 그 앞의 날은 경계 계산에서 뺀다.
- **1층의 `run`과 `screen`은 2020-01-02 앞의 날을 성적에 쓰지 않는다(만듦, [6절](#6-명령줄)).** 확인 구간의 성적이 고르기에서 보이면 확인이 확인이 아니게 된다. 그래서 1층의 실험(`run`)과 알파 검사(`screen`)는 `--early-start`를 받으면 종료 코드 2로 거부한다. 2016~2019의 1층 성적을 보는 길은 확인 명령(9.9의 단계 5) 하나이고, 돌릴 때마다 확인 장부에 센다. 숙제도 같은 명령만 쓰므로 막힌다. 운용 정책(3층)의 학습이 앞쪽 자료를 쓰는 것(S62, E1414)은 1층 성적을 내지 않으므로 그대로 둔다. 리드가 시도 기록을 본 바 2026-12-25까지 2020년 앞의 자료로 돈 1층 시도는 없다(3층의 정책 시험뿐). 앞으로 그런 기록이 생기면 그 기록이 본 날을 확인 장부에 "본 것"으로 옮겨 적는다.
- **옛 경계의 정책 시험 기록.** 경계를 2020-01-02부터 세기 전(M10-T3 앞)에 2020년 앞의 자료로 뒤 시험(홀드아웃)까지 돌린 3층 정책 시험이 있다면, 그 기록의 `split`은 받은 시세 전체의 20%로 센 **옛 경계**다. 2026Q4에는 그 홀드아웃이 옛 간격 안에서 약 200거래일 앞당겨진 곳이라 지금의 홀드아웃과 날이 다르다. 그런 기록의 뒤 시험 성적은 지금 경계의 성적과 견주지 않고, 기록 옆에 옛 경계라고 적어 읽는다. 홀드아웃 장부의 횟수는 그대로 센다. 실제로 그런 기록이 있는지는 리드가 본다.
- 분기가 바뀌면 경계는 지금처럼 앞으로만 옮겨진다. 옛 홀드아웃의 앞쪽은 간격이 되고, 옛 간격의 앞쪽은 고르기 구간이 된다. 이렇게 열린 날은 "본 적 없음"이 아니라 홀드아웃 장부의 횟수만큼 본 것으로 읽는다.

### 9.3 관문

후보는 관문을 차례로 지난다. 앞 관문을 지나지 못하면 뒤 관문에 올리지 않는다. 문턱은 **기준 판 5**다. 판 5는 정식 확인 구간을 2019년 한 해로 정했다(S91). 판 4는 단순 기준을 이겨야 하는 수를 다섯에서 넷으로 낮췄다(S89). 판 1은 결과를 보기 전에 모의로 너무 높다는 것이 드러나 바꿨다. 판 1로 본 후보는 없다. 판 3은 판 2에 확인으로 인정할 구간의 문턱(관문 2의 ⑥, 리드의 정함 R77)만 더한 것이다. 장부에 적기 전에 거절하는 조건이라 성적의 문턱은 판 2와 같다. 판 2의 비용 배수는 사용자의 답(S68)으로 처음의 두 배에서 1.5배로 정했다. 아직 확인 구간을 본 후보가 없을 때 정한 것이라 판을 올리지 않았다. 결과를 본 뒤에 문턱을 바꾸지 않는다. 바꾸려면 판을 올리고, 새 판은 아직 확인 구간을 보지 않은 후보에만 쓴다(Models.md 16.7과 같은 규칙).

| 관문 | 구간 | 지나는 조건(모두) |
| --- | --- | --- |
| 1. 고르기 | 열린 구간의 워크포워드(지금 실험 그대로), 검증 구간 전체 504일 이상 | ① 검증 구간 전체의 S > 0. ② 검증 구간 전체의 `m ≥ 0.5`. 우연의 기준과 [견줄 기준](Backtest.md#68-견줄-기준)은 지금처럼 적기만 한다. |
| 2. 확인 | 2019-01-02~2019-12-30(거꾸로 시험) | ① S > 0. ② `m ≥ 1.645`(한쪽 5%). ③ 순서대로 묶은 63거래일의 IC 평균이 양수인 묶음의 비율 ≥ 50%이고, 2019년 IC 평균의 깎은 t값 > −2다. ④ 9.5의 단순 기준 다섯을 모두 재고, 그중 적어도 넷보다 S가 높다(점추정, 판 4). 동률은 우위에 들지 않는다. ⑤ 9.6의 폐지 검사에 걸리지 않는다. ⑥ **잰 구간**(판 5, S91): 후보와 다섯 대상이 **모두 함께** 100종목 이상을 가진 날이 234거래일 이상이고 재는 구간의 거래일 중 95% 이상이다. 시도 33을 함께 재면 시도 33도 같은 날에 값을 가져야 한다. ⑥을 못 채우면 장부에 적기 전에 거절한다(9.13). |
| 3. 견딤 | 2020(거꾸로 시험) | ① IC 평균의 깎은 t값 > −2. ② S > −1. 한 해로 잰 연 Sharpe의 오차가 약 1이라, 오차 하나보다 더 나쁘지 않으면 지난다. 학습이 2020년을 덮어 잴 수 없으면(9.2) **지나지 못한다**. 재지 못한 것을 지난 것으로 치면 학습 길이를 늘려 관문을 피하는 길이 생기기 때문이다. |
| 4. 잠근 시험 | 홀드아웃 | 사람이 고른 것만, 분기마다 모두 합쳐 3번까지(지금 그대로). 판정 `judge`: ① S(씨앗 평균) > 0. ② `m > 0`. |
| 5. 비용 견딤 | 관문 2·4의 날을 모은 것. 고르기의 날은 넣지 않는다(9.1). | 모은 날의 날마다 시장 영향을 뺀 수익으로 잰 `연 α − 0.5 × 한 해 비용 ≥ 0`(비용 1.5배, S68) |

- 관문 5를 지나면 **1층 합격**이고, 그 설정을 다시 배워(9.2) 모의투자에 쓸 수 있다. 쓰기 시작한 뒤에는 9.8의 유지 조건으로 계속 본다.
- 지금 [HoldoutEvaluator](Backtest.md#72-잠금-평가)의 `judge`는 성과 지표(`PerformanceMetrics`)만 받고 첫 체결 씨앗 하나로 돈다. 관문 4에는 IC와 씨앗 평균이 필요하므로 판정에 넘기는 값을 넓힌다(9.9의 단계 6).
- 홀드아웃의 분기마다 3번은 운용 정책의 두 구간 시험과 함께 센다. 1층 후보와 3층 정책이 같은 자리를 나눠 쓴다.

**판 1에서 바꾼 것과 까닭**(아래 모의의 결과).

| 판 1 | 판 2 | 까닭 |
| --- | --- | --- |
| 관문 1의 ④: 비교 기간 1년에 견줄 대상 다섯을 모두 이김 | 관문 2(3.5년)로 옮김 | 1년에 다섯을 모두 이기는 것은 진짜 Sharpe 1도 절반쯤만 된다. 우연을 거르는 힘은 작고 진짜를 많이 떨어뜨린다. |
| 관문 1·2·4마다 비용 두 배 견딤 | 확인과 잠근 시험의 날을 모아 한 번(관문 5) | 정답 5일은 한 해 비용이 연 α의 90%쯤이라 구간마다 보면 잡음만으로 진짜 후보의 절반 가까이가 떨어진다. |
| 관문 1의 `t_IC ≥ 2`, 관문 2의 `t_IC` 한쪽 5%와 Holm, 관문 4의 `t_IC ≥ 1.65` | 두 t값의 평균 `m`(관문 1은 0.5, 관문 2는 1.645, 관문 4는 0 초과), Holm 대신 9.4 | 정답 20일에서 IC만으로는 3.5년에 서로 겹치지 않는 묶음이 40개쯤이라 진짜 IC 0.03도 t값이 1.6쯤이다. 홀드아웃 333일이면 1쯤이라 1.65를 넘는 것이 넷에 하나다. 돈의 증거를 함께 써야 닿는다. |
| 분기 묶음의 양수 비율 ≥ 60% | ≥ 50% | 정답 20일에서 분기 하나의 IC t값이 0.4쯤이라 60%는 진짜 후보도 절반쯤 떨어뜨린다. 50%는 "대부분의 분기에 거꾸로가 아니다"를 본다. |

**통과 확률의 모의.** 관문 1~5의 통과 확률을 모의했다. 모의 코드는 저장소에 두지 않는다.

- 가정: 시장 영향을 뺀 날마다 수익의 연 변동성 13%, 진짜 연 Sharpe(비용 뒤) S, 날마다 IC의 평균 μ와 표준편차 0.12, 정답 H일의 겹침은 H일 이동합(MA)으로 만들고 깎은 t값은 뒤로 2H일의 Newey–West로 잰다(`null_scale`은 1로 둠). 수익의 우연과 IC의 우연의 상관 0.5. 한 해 비용은 몫 매매의 회전율과 왕복 비용 약 0.23%(뱅키스 수수료 + 2026년 매도 세금 0.20%)로 어림해 정답 5일 11.6%, 20일 2.9%. 견줄 대상 다섯은 진짜 S가 0이고 후보와 상관 0.3. 날 수는 검증 구간 전체 504(비교 기간은 그 마지막 252), 확인 800, 2020년 248 − H, 홀드아웃 333. 체결 씨앗의 차이는 넣지 않았다. 구간끼리는 독립.
- 칸은 그 관문까지 모두 지난 비율(%)이다. 관문 5는 비용 1.5배(S68)로 다시 모의한 값이다(같은 씨앗이라 관문 1~4는 같다). 6,000번씩이라 50% 근처는 ±1.3%p, 1% 근처는 ±0.15%p쯤 흔들린다. 관문 5는 확인과 잠근 시험의 날(800 + 333일)만 모아 잰다.
- 판 1을 같은 가정으로 모의하면 진짜 S 1.0·IC 0.03이 정답 5일 7%, 20일 3%만 지나, 평가자의 모의(12%, 1.5%)와 같은 결론이다. 판 2를 평가자가 따로 모의한 값(S 1.0·IC 0.03이 44%와 32%, 우연 0.45%)도 아래 표와 거의 같다.

| H | 후보 | 관문 1 | 2 | 3 | 4 | 5 |
| --- | --- | --- | --- | --- | --- | --- |
| 5 | 우연(S 0, IC 0) | 27.0 | 0.57 | 0.42 | 0.13 | 0.13 |
| 5 | 우연에 비용을 낸 것(S −0.89, IC 0) | 6.6 | 0.02 | 0.00 | 0.00 | 0.00 |
| 5 | S 0.3, IC 0.03 | 66.7 | 16.3 | 14.6 | 9.0 | 8.2 |
| 5 | S 0.7, IC 0.03 | 83.6 | 42.8 | 40.9 | 31.8 | 30.4 |
| 5 | S 0.7, IC 0.05 | 84.0 | 45.8 | 43.3 | 34.1 | 32.3 |
| 5 | S 1.0, IC 0.03 | 91.0 | 64.4 | 62.7 | 55.0 | 54.1 |
| 5 | S 1.0, IC 0.05 | 92.3 | 70.0 | 67.7 | 59.8 | 58.5 |
| 5 | S 1.5, IC 0.03 | 97.4 | 87.9 | 87.3 | 83.4 | 83.3 |
| 5 | S 1.5, IC 0.05 | 98.2 | 92.4 | 91.9 | 88.3 | 88.0 |
| 20 | 우연(S 0, IC 0) | 27.8 | 0.82 | 0.65 | 0.27 | 0.27 |
| 20 | 우연에 비용을 낸 것(S −0.22, IC 0) | 21.4 | 0.27 | 0.17 | 0.12 | 0.12 |
| 20 | S 0.3, IC 0.03 | 59.1 | 10.0 | 8.8 | 5.6 | 5.6 |
| 20 | S 0.7, IC 0.03 | 73.2 | 26.3 | 24.5 | 18.5 | 18.5 |
| 20 | S 0.7, IC 0.05 | 82.1 | 39.7 | 37.7 | 29.9 | 29.7 |
| 20 | S 1.0, IC 0.03 | 82.6 | 43.1 | 41.5 | 34.7 | 34.7 |
| 20 | S 1.0, IC 0.05 | 89.4 | 60.6 | 58.9 | 51.2 | 51.2 |
| 20 | S 1.5, IC 0.03 | 91.9 | 66.3 | 64.9 | 60.0 | 60.0 |
| 20 | S 1.5, IC 0.05 | 96.7 | 83.7 | 82.9 | 78.7 | 78.7 |

- **겨냥에 닿았다.** 진짜 S 1.0인 후보는 정답 5일에서 54~58%, 20일에서 35~51%가 다섯 관문을 지난다(셋에 하나 이상). 비용을 두 배로 보면 5일이 43~46%였다. 우연한 후보는 고르기에서 확인까지 합쳐 0.6~0.8%, 비용을 낸 우연은 0.3% 아래다.
- **20일·IC 0.03이 가장 빠듯하다(35%).** 막는 것은 자료의 길이다. 정답이 20일이면 확인 800일에 서로 겹치지 않는 묶음이 40개라 관문 2에서 절반 넘게 떨어진다. 검증 구간 전체가 252일이면 29%로 내려간다(5일은 54% → 49%). 닿을 수 있는 가장 나은 조합이 위 판 2다. 관문 2를 더 엄하게 하면(아래) 20일 후보부터 떨어진다.
- **관문 5는 정답 5일에서만 깎는다**(S 1.0·IC 0.03이 55% → 54%). 비용 두 배였으면 55% → 43%였다. 정답 5일은 한 해 비용이 연 α의 90%쯤이라 배수에 민감하고, 20일은 비용이 작아 관문 5에서 거의 떨어지지 않는다. 우연과 비용을 낸 우연은 1.5배에서도 관문 5까지 0.3% 아래다.
- **견줄 규칙에 진짜 성과가 있으면.** 위 표는 견줄 대상 다섯의 진짜 S를 0으로 두었다. 다섯 모두 진짜 S 0.3이면 S 1.0·IC 0.03의 통과가 5일 42%, 20일 28%로 준다(비용 1.5배로 다시 셈. 비용 두 배일 때는 내 모의 35%와 28%, 평가자의 모의 36%와 26%였다). 관문 2의 ④(다섯 모두를 이김)가 더 자주 걸리기 때문이다. 우연은 관문 2까지 0.3~0.4%, 관문 5까지 0.1% 안팎으로 오히려 준다. 실제 규칙의 성과는 확인 구간에서 함께 재므로 결과에 적는다.
- **`null_scale`이 1보다 크면.** 위 표는 `null_scale`을 1로 두었다. 실제 정답 20일의 알파에서 `null_scale`은 1.16~1.49다. 1.49이면 IC의 t값이 그만큼 작아져 S 1.0·IC 0.03의 통과가 20일 35% → 27%, IC 0.05는 51% → 43%로 준다(비용 1.5배로 다시 셈, 20일은 관문 5에서 거의 떨어지지 않아 두 배일 때와 같다)(5일은 `null_scale`을 1로 두었다). 20일 후보가 셋에 하나에 못 미치는 것은 이 경우다. 막는 것은 역시 겹치는 정답과 자료의 길이다.
- **관문 2를 엄하게 하면**(비용 1.5배로 다시 셈). `m ≥ 2.326`(한쪽 1%)이면 S 1.0·IC 0.03이 5일 43%, 20일 19%이고, `m ≥ 2.576`(10번으로 나눈 한쪽 0.5%)이면 36%, 13%다. 우연은 고르기에서 확인까지 0.15% 아래가 된다. 거꾸로 `m ≥ 1.282`(한쪽 10%)로 느슨하게 하면 20일이 35% → 41%, 5일이 54% → 56%로 오른다(1.5배에서는 관문 5가 거의 막지 않으므로 5일도 관문 2에서 더 지난 만큼 오른다). 우연은 고르기에서 확인까지 1.0% 안팎으로, 관문 5까지 0.25~0.37%로 는다.

### 9.4 시험한 횟수의 셈

여러 번 시험하면 우연히 좋은 것이 나온다. 구간마다 따로 세고, 세는 것은 시험하기 **전에** 적는다.

| 어디서 | 세는 것 | 쓰는 곳 |
| --- | --- | --- |
| 알파 검사 | 서로 다른 후보의 수 M(지금 그대로, [Models.md 13.5](Models.md#135-시험한-수를-남기는-방법)) | 강한 알파의 문턱 `required_z(M)`, 약한 알파 풀의 FDR(13.12) |
| 고르기 | 같은 연구 설정의 시도 수 N(지금 그대로, 숙제 포함) | 우연의 기준(표시만) |
| 확인 | **확인 장부**의 모든 기록(새로 만듦) | 확인의 상한(아래)과, 결과에 함께 보이는 전체 횟수 |
| 잠근 시험 | 홀드아웃 장부(지금 그대로) | 분기마다의 상한과 전체 횟수 |

**확인의 문턱은 한 번마다 고정이다(Holm을 쓰지 않는다).** 판 1은 확인마다 앞의 모든 확인과 함께 Holm으로 보정했다. 앞의 후보가 모두 우연이면 새 후보의 p값이 가장 작은 것이 되어 문턱이 `0.05 ÷ k`이므로, 10번 동안 하나라도 잘못 받을 확률은 `0.05 × (1 + 1/2 + … + 1/10) ≈ 14.6%`다. 이름(5%)보다 세 배쯤 크다. 그렇다고 처음부터 10으로 나누면 정답 20일의 진짜 후보가 14%만 지난다(9.3). 그래서:

- 확인 한 번의 문턱은 `m ≥ 1.645`로 고정한다. 이전의 긴 확인 구간을 사용한 모의에서 관문 1을 지난 우연한 후보가 관문 2를 지날 확률은 약 2%(정답 5일)~3%(20일)다(`m`의 분산이 1보다 작고 다른 조건도 걸리므로 5%보다 작다).
- **확인은 모두 합쳐 10번까지**이고 분기마다 3번까지다. 이전 구간의 모의값으로는 10번이 모두 우연한 후보라도 하나라도 관문 2까지 지날 확률이 약 19~25%(`1 − (1 − 0.021)^10`부터 `1 − (1 − 0.029)^10`), 관문 5까지 지날 확률은 약 4%(정답 5일)~9%(20일)다. 잠근 시험과 모의투자가 그 뒤를 거른다. 10번을 다 쓰면 2016~2019를 "여러 번 본 구간"으로 적고, 새 확인 구간(그 뒤의 새 날)을 사람이 정한다.
- 새 판의 결과는 확인 장부의 전체 횟수와 함께 확률이 취할 수 있는 범위를 표시한다. 1년 기준의 모의값은 따로 산정하며, 그 전에는 시험을 한 번 이상 쓴 경우 `[0, 1]`로 표시한다.
- 사용자는 이 문턱(9.10의 결정 1, 지금 안)을 골랐다(S68). 나중에 바꾸면 판을 올리고 이 절의 셈을 새 값으로 다시 한다.

**확인 장부.** [홀드아웃 장부](Backtest.md#71-시도-장부)와 같은 모양으로, 진화와 에이전트가 쓸 수 없는 폴더에 둔다.

- 확인 하나가 파일 하나(`<폴더>/<후보 ID>.json`)다. 후보 ID는 실험 ID이고, 합친 예측이면 구성 실험 ID들을 이름순으로 이은 것의 SHA-256이다. 같은 후보는 한 번만 확인한다.
- **돌리기 전에** 후보 ID, 연구 설정 `id`, 기준 판, 저장 모델 폴더의 해시, 시세 폴더의 표시(`early_data`)와 폐지 목록의 SHA-256을 적는다. 끝나면 관문 2와 3의 값과 통과 여부를 적는다. 멈추거나 실패해도 센다. 지우는 기능은 없다.
- 확인에 떨어진 후보를 보고 고친 후보는 새 후보이고 새로 센다.
- **새어 나간 횟수**는 따로 [leaks.jsonl](#919-새어-나간-횟수의-장부와-확인-명령의-시간)에 적고 10번에서 알린다. 확인의 한도와는 다른 셈이라 두 층과 다시 보기를 모두 센다.
- **함께 쓰는 생각.** Bailey·López de Prado의 Deflated Sharpe Ratio(시도 수만큼 최고값의 문턱을 올림), Harvey·Liu·Zhu(여러 번 시험한 분야에서는 t값 3쯤이 필요하다), Holm의 차례 보정과 그 한계다. 고르기 구간의 과최적화 정도를 재는 CSCV(Bailey 외의 Probability of Backtest Overfitting)는 시도 기록의 예측 파일로 계산할 수 있으므로 보고용으로만 단계 7에 둔다.

### 9.5 견줄 대상

같은 연구 설정, 같은 매매 정책(상위 20종목, 몫으로 나눈 매매), 같은 날에 돌려 견준다. 예측만 다르다.

| 대상 | 예측 | 이겨야 하나, 얼마나 |
| --- | --- | --- |
| 늘 같은 순위 | 구간 첫 고르는 날의 60거래일 평균 거래대금 순위를 끝까지 그대로 쓴다. | 관문 2에서 우위 횟수에 넣는 다섯 기준 가운데 하나다. |
| 간단한 규칙 넷 | 기본 지표 넷 하나씩: 6개월 모멘텀(높은 순), 1개월 수익률(낮은 순, 단기 되돌림), 60거래일 변동성(낮은 순), 거래대금(높은 순) | 늘 같은 순위와 함께 다섯 기준을 이루며, 관문 2를 지나려면 그중 네 개 이상에서 우위여야 한다. 고르기 구간에서는 결과를 적는다. |
| 지금 쓰는 예측 모델(시도 33) | 같은 실험을 같은 방법으로 다시 배운 저장 모델(확인은 거꾸로 시험) | **이기지 않아도 1층 합격**이다(9.1의 기준만 본다). **시도 33을 바꾸려면** 확인 구간에서 날마다의 시장 영향을 뺀 수익의 차이의 깎은 t값 ≥ 1이고, 잠근 시험에서 그 차이의 평균이 0 이상이어야 한다. 더 낫지 않은 후보가 둘을 함께 지날 확률은 약 16% × 50% = 8%다. 바꾸는 비용(새 모델의 운영 위험)이 있으므로 "조금이라도 나음"보다 높게, 그러나 3~4년으로 가릴 수 없는 유의성(t ≥ 2)보다 낮게 둔다. 처음 합격한 1층도 이 조건을 지나야 모의 계좌에 들어간다. 판정은 [9.20](#920-1층의-잠근-시험과-비용-견딤)의 명령이 한다. |

- 늘 같은 순위와 간단한 규칙 넷은 [Backtest.md 6.16](Backtest.md#616-1층의-견줄-대상)의 예측 표로 만든다(단계 4, 만듦). 시도 33은 저장 모델의 예측 표다.
- 견줄 대상은 후보가 아니라서 시험 횟수(9.4)에 들지 않는다. 결과를 보고 고르는 일이 없기 때문이다. 다만 확인 장부의 그 후보 기록에 함께 적는다.
- 지금 결과의 [견줄 기준](Backtest.md#68-견줄-기준)(KOSPI, 같은 비중, 낮은 변동성)은 그대로 적는다. 위 표의 간단한 규칙은 매매 정책까지 후보와 같게 맞춘 것이라 따로 돈다.

### 9.6 폐지 종목까지 든 긴 자료와 거꾸로 시험의 치우침

확인 구간은 그때 폐지된 종목까지 든 자료로만 잰다. 살아남은 종목만으로 재면 성과가 부풀기 때문이다.

- **자료의 조건.** [check_early_days](Backtest.md#441-2020년-앞의-날)가 `accept_survivors_only` 없이 지나야 한다(`survivors_only` 거짓, 폐지 목록이 일부가 아님). 원래 자료에 합친 뒤(2026-12-30 뒤)이고 [합치기 전 점검](Data.md#1613-합치기-전-점검)을 지난 뒤에만 확인을 돌린다. 합치는 동안에는 돌리지 않는다(Data.md 16.12).
- **종목군은 그날 상장된 종목이다.** 그날 원주가에 행이 있으면 상장된 것으로 보는 지금 규칙(4.4.1) 그대로다. 폐지된 보유는 [R71의 셈](Backtest.md#522-상장폐지된-보유)으로 현금이나 0이 된다.
- **2020년 앞에는 상장주식수가 없다**([Data.md 16.8](Data.md#168-상장주식수가-빈-연도)). 주식 수 배율은 원주가와 수정주가의 비율로만 정한다(4.4.1). 그래서 원주가와 수정주가 모두에 빠진 감자·병합(2020년 뒤의 052670 같은 것)은 2016~2019에서 찾을 길이 없고 실행기의 자르기(`capped`)만 막는다. 시가총액이나 상장주식수를 쓰는 통계량은 2016~2019에 계산할 수 없으므로, 그런 통계량을 쓰는 후보는 관문 2를 "잴 수 없음"으로 적고 확인을 할 수 없다.
- **2019-06-03 앞의 매도 세금.** 지금 `KisCostModel`은 그 앞의 날을 거부한다([Allocation.md 3.5](Allocation.md#35-kiscostmodel)). 그때는 코스피 거래세 0.15% + 농어촌특별세 0.15% = 0.30%, 코스닥 0.30%였다(2019-06-03 양도분부터 0.05%p 내림). 표에 이 줄을 더해야 확인을 돌릴 수 있다(단계 2).

셈이 틀어질 수 있는 곳과 다루는 법:

| 곳 | 무엇이 틀어지나 | 다루는 법 |
| --- | --- | --- |
| 정리매매의 봉 | 가격제한폭 없이 30분 단일가로 7거래일 동안 −90%대로 내린다. 거래대금이 커 거래대금 상위 200종목에 들 수 있고, 되돌림 같은 예측이 이런 종목을 살 수 있다. 체결 모델(고가~저가 무작위)은 단일가 매매를 흉내 내지 못한다. | 종목군 규칙은 바꾸지 않는다(바꾸면 연구 설정이 달라져 모든 시도를 새로 센다). 대신 평가하는 쪽이 폐지 목록으로 **정리매매 안의 매수**(폐지 전 마지막 7봉 안에 산 것)를 사후에 가려 그 수와 그 매수가 낳은 손익을 적는다. 그 손익의 절댓값이 전체 손익(비용 전) 절댓값의 5%를 넘으면 관문 2를 지나지 못한다. 폐지 목록은 평가에만 쓰고 예측과 전략에는 보이지 않는다(R71). |
| 다음 가격이 없는 정답 | 정답은 t+H까지 마지막으로 거래된 가격으로 잰다(R14, [Models.md 16.9](Models.md#169-상장폐지될-때의-손실-셈하기)). 그 창 뒤에 긴 정지 끝에 폐지된 종목은 정답이 실제보다 좋다. | 그런 줄(날과 종목)의 수를 적고, 그 줄의 정답을 −100%로 바꿔 IC를 다시 잰다. 바꾼 쪽에서 관문 2의 ②나 ③이 뒤집히면 지나지 못한다. 백테스트의 돈은 R71이 이미 0으로 센다. |
| 수정주가가 없는 65종목 | 수정주가가 없으면 주식 수 배율을 알 수 없어 실행기가 그날 사고팔지 못하게 하고(4.4의 `missing_adjusted`), 통계량도 계산하지 못해 종목군에서 빠진다. 빠진 종목이 폐지 종목에 몰려 있으면 성과가 부푼다. | 원주가 기준으로 거래대금 상위 200종목에 들었을 종목·날 가운데 이 종목들의 몫을 잰다. 1%를 넘으면 관문 2는 "보류"이고(지나지도 떨어지지도 않음, 확인 장부에는 센다), 자료를 고친 뒤 사람이 다시 정한다. |
| 버린 마지막 봉 | 폐지된 보유의 마지막 봉이 수정주가가 없어 버려지면 앞 가격으로 현금이 된다(`unpriced_day`). | 그런 보유의 값이 그날 총자산의 1%를 넘는 일이 있으면 보류다. |
| 긴 정지 뒤의 뜀 | 정지 중 병합이 빠진 종목 | 실행기의 자르기(`capped`)가 이익을 막는다. 잘린 보유의 수를 적는다. |

**앞뒤가 바뀐 확인의 치우침.** 확인 구간이 고르기 구간보다 앞이라 생기는 일이다. 결과를 이것과 함께 읽는다.

- **공개된 알파는 그 시기를 보았을 수 있다.** 2016~2019 뒤에 나온 연구는 그 시기의 자료로 찾았을 수 있다. 예: 밤사이 수익률의 국내 연구(전용호 2020), 미국 연구(Lou·Polk·Skouras 2019, [공개 알파 목록 C2](../../../reference/research/공개알파목록.md#c2-밤사이-수익률--loupolkskouras-2019-전용호-2020)). 발표된 예측력은 표본 밖에서 26%, 발표 뒤 58% 준다(McLean·Pontiff 2016). 그래서 후보의 알파 가운데 출처 연구의 표본이 2016~2019를 덮는 것이 있으면 확인 장부에 "확인 구간을 본 알파"로 적고, 그 후보의 관문 2 통과는 근거로 약하게 읽는다(통과 여부는 바꾸지 않는다). 숙제의 카탈로그는 출처를 이미 적으므로 그 표본 기간을 함께 적는다.
- **LLM은 그 시기를 안다.** 제안하는 쪽의 지식은 가릴 수 없다([Models.md 11.9](Models.md#119-남는-한계)). 확인은 이것을 막지 못하고, 마지막 확인은 모의투자다.
- **뒤의 관계로 앞을 맞힌다.** 2022~2024에 배운 관계가 2016~2019에도 맞는지를 보므로 "그때 쓸 수 있던 모델"의 성적이 아니다. 성적의 크기를 그대로 기대 수익으로 쓰지 않는다.
- **제도가 달랐다.**
  - 매도 세금: 2019-06-02까지 0.30%, 그 뒤 0.25%, 2021년 0.23%, …, 2026년 0.20%([Allocation.md 3.5](Allocation.md#35-kiscostmodel)). 비용 모델이 날마다 그 시기의 값을 쓰므로 셈은 맞지만, 회전이 큰 후보는 2016~2019에서 더 불리하다.
  - 공매도: 2016~2019에는 모든 종목에서 할 수 있었다. 2020-03 전면 금지, 2021-05부터 코스피200·코스닥150만 허용, 2023-11-06~2025-03-30 다시 전면 금지, 2025-03-31 전면 재개. 공매도가 막힌 때는 고평가가 늦게 풀려, 하락을 맞히는 예측의 힘이 구간마다 다를 수 있다.
  - 가격제한폭은 2015-06-15부터 ±30%라 확인 구간 전체가 지금과 같다. 정리매매가 그때도 지금(7매매일, 30분 단일가)과 같았는지는 확인하지 못했다([상장폐지 손실의 조사 5](../../../reference/research/상장폐지손실조사.md#5-확인하지-못한-것)). 위의 5% 문턱은 그 차이와 관계없이 흉내 낼 수 없는 매매의 몫을 막는다.

### 9.7 알파 하나와 합친 예측, 닮은 알파

- **심사하는 것은 예측이다.** 알파 하나는 지금처럼 [알파 검사](#54-알파-검사)로 약한 알파 풀에 들 뿐 1층 합격이 아니다. 알파를 1층으로 쓰려면 그 알파 하나로 순위를 매기는 실험(통계량 하나의 선형 모델)을 만들어 같은 관문을 지나게 한다. 그 실험도 시도로 센다.
- **합친 예측**([5.2](#52-예측-합치기))도 후보 하나로 심사한다. 확인 장부의 후보 ID가 구성 실험들로 정해지므로, 같은 구성을 다른 이름으로 다시 확인할 수 없다. 구성원을 고른 것은 이미 고르기 구간의 시도 수에 들어 있다.
- **닮은 후보.** 고르기 구간에서 두 후보의 예측의 순위 상관 평균이 0.7 이상이거나 초과수익 상관([3.6](Backtest.md#36-채택-전략과의-상관))이 0.7 이상이면 한 무리로 본다. 한 무리에서는 한 분기에 하나만 확인에 올린다(고르기 성과가 높은 것). 0.7은 알파 검사의 "겹침"과 약한 알파 풀의 문턱과 같고, WorldQuant BRAIN의 자기 상관 기준으로 알려진 값과도 같다. 닮은 것 여럿을 올리면 같은 우연을 여러 번 시험하는 것이다.
- 시도 33과 초과수익 상관이 0.9 이상인 후보는 "사실상 같은 예측"으로 적고, 바꾸는 조건(9.5)을 지나지 않으면 확인에 올리지 않는다. 장부의 자리를 쓰지 않기 위해서다.

### 9.8 아무것도 지나지 못하면

- **시도 33을 그대로 둔다**, 다음 셋을 모두 지키는 동안. ① 모의투자를 시작한 뒤의 날에서, 정답이 나온 마지막 120거래일의 날마다 시장 영향을 뺀 수익의 평균의 깎은 t값이 −2보다 크다(뚜렷이 손해를 내지 않음). ② 확인 구간에서 견줄 대상으로 돌린 시도 33의 IC 평균의 깎은 t값이 −2보다 크다. ③ 늘 같은 순위와 간단한 규칙 넷 가운데 어느 것에도 확인 구간에서 날마다 차이의 깎은 t값이 −2 이하로 지지 않는다.
- 셋 가운데 하나라도 어기면 1층의 예측을 "없음"으로 둔다. 그때 운용은 현금을 든다(9.10의 결정 2, S68). 그 목표를 내는 길은 [5.6.3](#563-1층이-없음인-날의-현금-목표)이다.
- 지나지 못한 것도 모두 기록에 남는다. 관문마다 어디서 떨어졌는지를 결과에 적어, 다음 후보를 만들 때 쓴다.

### 9.9 만드는 단계와 걸리는 시간

시간은 작업자 하루(테스트와 문서 포함)를 단위로 한 어림이다. 근거는 비슷한 모양의 지금 코드다.

| 단계 | 할 일 | 맡는 곳 | 어림 | 근거 |
| --- | --- | --- | --- | --- |
| 1 | 경계를 2020-01-02부터의 거래일로 정하기(`run`, `screen`, `policy-test`, 홀드아웃 평가), 1층 `run`·`screen`의 `--early-start` 거부, 확인 장부(9.4) | backtest, experiments | 1.5일 | 홀드아웃 장부(`flock`, 분기, 원자적 쓰기)를 거의 그대로 옮긴다. 경계는 `split_holdout`에 넘기는 거래일을 자르는 몇 줄이고, 거부는 명령의 인자 검사다. |
| 2 | 2019-06-03 앞의 매도 세금 줄 | allocation | 0.5일 | 표에 줄 하나와 경계 테스트다. |
| 3 | 관문의 값 계산: 씨앗마다의 S, `m`, IC의 깎은 t값과 배율, 분기·해마다의 흔들림, 날마다 차이의 t값, 모은 날의 비용 견딤 | experiments | 1.5일 | 깎은 t값과 가짜 알파 배율은 알파 검사의 함수를 부른다. 새로 쓰는 것은 묶음과 판정이다. |
| 4 | 견줄 대상: 늘 같은 순위와 간단한 규칙을 예측 표로 만들어 같은 몫 매매로 돌리기 | backtest | 1일 | 예측 표만 바꾸면 지금의 `run_predictions`로 돈다. 규칙은 기본 지표 넷을 그대로 쓴다. |
| 5 | 확인 명령: 저장 모델로 2016~2020을 거꾸로 예측해 관문 2·3을 재고 장부에 적기, 9.6의 폐지 검사와 "확인 구간을 본 알파" 표시 | experiments, backtest | 2일 | 홀드아웃 평가의 새 프로세스 순서(7.3)를 따른다. 돌리는 시간은 후보 하나에 예측 약 15~20분(지금 워크포워드 818초, 2016~2020도 비슷한 날 수) + 백테스트 씨앗 다섯, 견줄 대상 여섯(시도 33 포함)까지 한 번에 약 1시간이다. |
| 6 | 잠근 시험의 판정: `judge`에 IC와 씨앗 평균을 넘기기, 관문 5의 모은 날(사람이 부르는 명령은 [9.20](#920-1층의-잠근-시험과-비용-견딤)) | backtest | 1일 | `HoldoutEvaluator`의 판정 인자와 장부의 지표를 넓힌다. 장부의 옛 기록을 읽을 수 있게 둔다. |
| 7 | 결과 보기: 모델 관리 자료(5.7)에 관문별 통과와 장부 횟수, CSCV의 보고 | experiments | 1일 | 지금 `catalog`에 키를 더하는 일이다. |
| 8 | 날마다의 수익 남기기: 확인과 잠근 시험의 날마다 시장 영향을 뺀 수익(씨앗마다)과 한 해 비용을 확인 장부와 홀드아웃 장부 곁의 파일(`<후보 ID>.returns.json`)에 남겨, 관문 5가 두 구간을 모아 다시 열지 않고 셈하게 하기 | backtest, experiments | 0.5일 | 장부를 쓰는 곳에서 이미 가진 값이라 파일 하나를 원자적으로 더 쓰는 일이다. 홀드아웃은 다시 열 수 없으므로 이것이 없으면 관문 5를 셀 수 없다. |
| 9 | 2016년부터의 모든 날로 다시 배우기(9.2, S68): `make_live_targets`에 학습 첫날(2016-01-04)을 고정하는 길, 시험한 길이의 모델을 함께 만들어 예측의 순위 상관과 모의투자의 날마다 차이를 견주고 기준을 어기면 시험한 길이로 돌아가기, 모델 관리 자료에 보이기 | experiments | 1일 | 학습 첫날을 받는 인자는 몇 줄이다. 두 모델을 함께 만들고 견주는 일과 그 테스트가 나머지다. 학습이 길어져 목표 만들기 시간이 늘므로(나무 모델은 날 수에 거의 비례) 목표 서비스의 시간 한도를 함께 본다. |

- 1~9가 모두 약 10일이다. 1~4는 만들었다([9.12](#912-만든-바탕)). 9도 만들었다([5.6.2](#562-모든-날로-다시-배운-모델)). 실제 자료로 걸리는 시간은 재지 않았다. 1과 2는 서로 독립이라 함께 할 수 있고, 3·4는 1 뒤에, 5는 2·3·4 뒤에, 6과 8은 3 뒤에 한다.
- 첫 확인은 원래 자료에 폐지 종목을 합친 뒤(2026-12-30 뒤)에만 돌릴 수 있다.

### 9.10 사용자가 정한 것

사용자가 2026-12-26에 여섯 물음에 답했다(S68). 정한 것과 까닭이다.

| 결정 | 정한 것 | 까닭 |
| --- | --- | --- |
| 1. 기준의 엄함 | 지금 안: 확인 `m ≥ 1.645`, 한 번마다 고정, 모두 10번과 분기 3번(9.3, 9.4) | 실력이 꽤 좋은 예측(비용 뒤 연 Sharpe 1)이 5일 예측은 둘에 하나쯤, 20일은 셋에 하나쯤 지나고, 운 좋은 가짜는 확인까지 150개에 하나쯤 남는다. 더 엄하게(2.576) 하면 20일 예측이 실력이 좋아도 여덟에 하나만 지나고(13%), 느슨하게(1.282) 하면 20일이 41%로 오르지만 가짜가 두 배 가까이 남아 홀드아웃과 모의투자의 짐이 는다(비용 1.5배로 셈한 값, 9.3). |
| 2. 아무것도 지나지 못하고 시도 33도 손해를 낼 때 | 현금(9.8) | 예측이 없으면 사지 않는다는 원칙에 맞고, 틀린 예측으로 잃지 않는다. 변동이 작은 종목이나 시장 바구니는 예측이 아닌 것을 1층 자리에 둔다. |
| 3. 2016~2019의 쓰임 | 확인에만 쓴다(9.2) | 아직 어떤 종목 예측도 성적을 본 적이 없는 유일한 긴 구간이다. 고르기와 학습에 더하면 확인할 곳이 홀드아웃과 모의투자뿐이 된다. 3층 정책의 학습은 1층 성적을 내지 않으므로 그대로 쓴다. |
| 4. 시도 33을 바꾸는 조건 | 확인에서 날마다 차이의 깎은 t ≥ 1이고 홀드아웃에서 차이의 평균 ≥ 0(9.5) | 더 낫지 않은 후보가 둘을 함께 지날 확률이 약 8%다. 조금이라도 나으면 바꾸면 우연에 흔들리고, t ≥ 2는 3~4년 자료로 거의 가릴 수 없다. |
| 5. 비용의 배수 | **1.5배**(관문 5: `연 α − 0.5 × 한 해 비용 ≥ 0`). 추천은 두 배였다. | 사용자가 1.5배를 골랐다. 정답 5일의 실력이 꽤 좋은 예측이 관문 5에서 거의 떨어지지 않는다(S 1.0·IC 0.03이 끝까지 54%, 두 배면 43%). 대신 비용의 어림(모의 계좌의 실제 수수료, 넣지 않은 호가 차이와 시장 충격)이 절반 넘게 틀리면 실제로 잃을 수 있다. 그래서 모의투자의 실제 비용을 백테스트와 견주는 일(M6-T5)의 결과로 배수를 다시 본다. 바꾸면 판을 올린다. |
| 6. 매매에 쓸 모델의 학습 자료 | **2016년부터 쓸 수 있는 모든 날**(9.2). 추천은 시험한 길이만큼 최근 날이었다. | 사용자가 모든 날을 골랐다(S63의 "모든 구간"의 뜻). 배울 날과 드문 국면이 늘어난다. 시험하지 않은 학습 길이의 모델을 쓰게 되는 위험은 시험한 길이의 모델과 견주어 살피고, 기준을 어기면 돌아간다(9.2). 만드는 일은 단계 9다. |

### 9.12 만든 바탕

9.9의 1~4단계로 만든 것이다(M10-T3). 견줄 대상(단계 4)은 [Backtest.md 6.16](Backtest.md#616-1층의-견줄-대상)에 있다. 확인 명령과 잠근 시험의 관문(5·6·8단계)은 [9.13](#913-확인-명령과-잠근-시험의-관문)에 있다. 명령의 동작은 가짜 시세로 시험했다. 실제 후보 판정은 해당 기준 판의 확인 장부에 남긴다.

**경계와 앞쪽 날.** 홀드아웃의 20%는 2020-01-02부터의 거래일로 센다([Backtest.md 6.1](Backtest.md#61-홀드아웃-경계)). 1층의 `run`과 `screen`은 `--early-start`를 거부한다([6절](#6-명령줄)). 2019-06-03 앞의 매도 세금은 [Allocation.md 3.5](Allocation.md#35-kiscostmodel)에 있다.

**문턱** [roboframework.experiments.acceptance](../../../src/roboframework/experiments/acceptance.py)의 [AcceptanceCriteria](../../../src/roboframework/experiments/acceptance.py#AcceptanceCriteria)와 그 기본값 [CRITERIA](../../../src/roboframework/experiments/acceptance.py#CRITERIA)가 9.3과 9.4의 문턱을 모두 한곳에 둔다. 9.10의 결정(S68)이 정한 값과, 나중에 바꿀 수 있는 값은 이 객체의 필드 하나씩이다.

| 필드 | 기본값 | 뜻(바꿀 수 있는 결정) |
| --- | --- | --- |
| `version` | 5 | 기준 판. 문턱을 바꾸면 올린다(9.3). |
| `min_reference_wins` | 4 | 관문 2에서 엄격히 이겨야 하는 단순 기준의 최소 수. 다섯 기준의 측정값이 모두 필요하다. |
| `min_validation_days` | 504 | 관문 1의 검증 구간 전체의 가장 짧은 길이 |
| `choosing_m`, `confirmation_m`, `holdout_m` | 0.5, 1.645, 0 | 관문 1·2·4의 `m`의 문턱. `confirmation_m`은 결정 1(엄하게면 2.576, 느슨하게면 1.282) |
| `quarter_share`, `year_t_floor` | 0.5, −2 | 관문 2의 흔들림 |
| `stress_ic_t_floor`, `stress_sharpe_floor` | −2, −1 | 관문 3 |
| `cost_multiple` | 1.5 | 관문 5의 비용 배수(결정 5, S68) |
| `replace_t` | 1 | 시도 33을 바꾸는 날마다 차이의 t값(결정 4) |
| `confirmations_per_quarter`, `confirmations_total` | 3, 10 | 확인 장부의 한도(9.4) |
| `quarter_days` | 63 | 흔들림을 재는 분기 묶음의 날 수 |
| `min_confirmation_days`, `min_value_stocks`, `value_day_share` | 234, 100, 0.95 | 관문 2의 ⑥: 재는 첫날부터 2019년 마지막 거래일까지 값이 있는 날의 수, 그날 표마다 가져야 하는 종목 수, 값이 있는 날의 몫(R77). 값이 있는 날은 모든 표가 함께 값을 가진 날이다 |

- 필드의 타입이 틀리면 `TypeError`, 판이나 날 수나 한도가 1보다 작거나, `min_reference_wins`가 가능한 기준의 수를 넘거나, 값이 유한하지 않거나, `value_day_share`가 0~1 밖이거나, `cost_multiple`이 1보다 작거나, `quarter_share`가 0~1 밖이거나, `confirmations_per_quarter`가 `confirmations_total`보다 크면 `ValueError`다. `to_document()`는 결과와 장부에 적는 JSON 값이다.

**관문의 값.** 모두 날짜를 키로 한 `float` 매핑을 받는 순수 함수다. 날짜가 비거나 값이 유한하지 않으면 `ValueError`다.

- [seed_sharpes](../../../src/roboframework/experiments/acceptance.py#seed_sharpes)`(seed_returns, benchmark) -> SeedSharpes`: 체결 씨앗마다의 날마다 수익으로 잰 [adjusted_sharpe](Backtest.md#67-시장-영향을-뺀-성과)의 `values`(씨앗 순)와 `mean`. S다.
- [money_t](../../../src/roboframework/experiments/acceptance.py#money_t)`(sharpe, day_count)`: `S × √(날 수 ÷ 252)`.
- [ic_t](../../../src/roboframework/experiments/acceptance.py#ic_t)`(daily_ic, *, answer_days, null_scale)`: 날마다 IC의 Newey–West 깎은 t값(뒤로 2A일, [daily_mean](Models.md#132-검사-항목)) ÷ `null_scale`. `null_scale`은 0보다 커야 한다. 예측의 `null_scale`은 [estimate_null_scale](../../../src/roboframework/backtest/gate_measure.py#estimate_null_scale)이 알파 검사의 방법으로 잰다(9.13, 9.14).
- [combined_t](../../../src/roboframework/experiments/acceptance.py#combined_t)`(t_ic, t_money)`: `m = (t_IC + t_돈) ÷ 2`.
- [positive_quarter_share](../../../src/roboframework/experiments/acceptance.py#positive_quarter_share)`(daily_ic, *, criteria=CRITERIA)`: 날짜 순으로 `quarter_days`일씩 끊은 묶음 가운데 IC 평균이 양수인 비율. 끝의 모자란 묶음은 버리고, 묶음이 하나도 없으면 `None`.
- [yearly_ic_t](../../../src/roboframework/experiments/acceptance.py#yearly_ic_t)`(daily_ic, *, answer_days, null_scale)`: 해마다의 `ic_t`.
- [difference_t](../../../src/roboframework/experiments/acceptance.py#difference_t)`(one, other, *, answer_days)`: 두 날마다 수익의 차이(둘 다 있는 날)의 깎은 t값. 견줄 대상과 시도 33을 견줄 때 쓴다. 둘 다 있는 날이 3일보다 적으면 `ValueError`.
- [annual_alpha](../../../src/roboframework/experiments/acceptance.py#annual_alpha)`(returns, benchmark)`: 바구니로 회귀한 절편 × 252. 날짜가 같아야 한다.
- [join_days](../../../src/roboframework/experiments/acceptance.py#join_days)`(*parts)`: 관문 5가 확인과 잠근 시험의 날을 모은다. 겹치는 날이 있으면 `ValueError`(같은 날을 두 번 세지 않게).

**관문의 판정.** 값을 받아 [Gate](../../../src/roboframework/experiments/acceptance.py#Gate)(`name`, `passed`, `failures`: 지키지 못한 조건의 글, `to_document()`)를 낸다. 9.3의 표 그대로다.

- [choosing_gate](../../../src/roboframework/experiments/acceptance.py#choosing_gate)`(*, sharpe, m, validation_days, criteria=CRITERIA)`
- [confirmation_gate](../../../src/roboframework/experiments/acceptance.py#confirmation_gate)`(*, sharpe, m, quarter_share, yearly_t, beats_references, delisting_ok, criteria=CRITERIA, required_years=())`: `quarter_share`가 `None`이거나, `required_years`(확인은 2017~2019년) 가운데 `yearly_t`에 없는 해가 있으면 지나지 못한다(`years without IC`).
- [stress_gate](../../../src/roboframework/experiments/acceptance.py#stress_gate)`(*, ic_t, sharpe, criteria=CRITERIA)`: 둘 가운데 하나라도 `None`(잴 수 없음)이면 지나지 못한다.
- [holdout_gate](../../../src/roboframework/experiments/acceptance.py#holdout_gate)`(*, sharpe, m, criteria=CRITERIA)`
- [cost_gate](../../../src/roboframework/experiments/acceptance.py#cost_gate)`(*, alpha, annual_cost, criteria=CRITERIA)`: `연 α − (cost_multiple − 1) × 한 해 비용 ≥ 0`. 연 α는 비용을 뺀 수익으로 잰 것이라 비용을 한 번 더 내면 두 배다.
- [replacement_failures](../../../src/roboframework/experiments/acceptance.py#replacement_failures)`(*, confirmation_t, holdout_mean, criteria=CRITERIA) -> tuple[str, ...]`: 9.5의 시도 33을 바꾸는 조건 가운데 지키지 못한 것의 이름. `None`(재지 않음)은 지키지 못한 것이다.
- [may_enter](../../../src/roboframework/experiments/acceptance.py#may_enter)`(*, is_accepted, failed_replacement) -> bool`: 1층 후보가 모의 계좌에 들어갈 자격([9.20](#920-1층의-잠근-시험과-비용-견딤)).

**확인 장부** [ConfirmationLedger](../../../src/roboframework/experiments/confirmation.py#ConfirmationLedger)`(directory, *, criteria=CRITERIA)`는 [roboframework.experiments.confirmation](../../../src/roboframework/experiments/confirmation.py)에 있다. 9.4의 장부다. 폴더는 진화와 에이전트가 쓸 수 없는 곳이어야 한다.

- 확인 하나가 `<폴더>/<후보 ID>.json` 파일 하나다. 같은 후보는 분기와 관계없이 한 번만 확인한다. 후보 ID는 [candidate_id](../../../src/roboframework/experiments/confirmation.py#candidate_id)`(experiment_ids)`: 실험 하나면 그 ID, 여럿(합친 예측)이면 이름순으로 줄바꿈으로 이은 것의 SHA-256이다. 64자리 16진수가 아니거나 겹치거나 비면 `ValueError`다.
- `begin(attempt)`: 확인을 **돌리기 전에** 적는다. 폴더의 잠금 파일(`flock`)을 쥐고, 같은 후보가 있으면 [ConfirmationAlreadyUsedError](../../../src/roboframework/experiments/confirmation.py#ConfirmationAlreadyUsedError), 시작한 한국 날짜의 분기에 `confirmations_per_quarter`번이 있거나 모두 `confirmations_total`번이 있으면 [ConfirmationLimitError](../../../src/roboframework/experiments/confirmation.py#ConfirmationLimitError)다. 결과가 있는 기록은 `ValueError`다. 쓰기는 원자적이다([write_atomically](Data.md#3-파일)).
- **손상된 장부는 거절한다.** 읽을 수 없는 파일(깨진 JSON, 너무 깊게 겹친 JSON, 틀린 기록)이 하나라도 있으면 `begin`, `attempts`가 `StorageError`를 낸다. 셈을 믿을 수 없는 장부로 확인을 더 하지 않게 하기 위해서다. `count()`는 읽을 수 없는 파일까지 센다.
- `require_open(attempt)`: 적지 않고 지금 `begin`하면 거부될지만 본다(긴 준비 앞에서).
- `require_known_files()`: 폴더에 기록(`<64자리 16진수>.json`), `.lock`, `returns/`(안에는 `<64자리 16진수>.json`만) 밖의 것이 있으면 `ValueError`다. 믿는 쪽이 함께 두는 `trade_gate.json`([9.16](#916-강화학습을-시작해도-되는지의-표시)), `trade_rounds.jsonl`, 새어 나간 횟수의 두 파일([9.19](#919-새어-나간-횟수의-장부와-확인-명령의-시간))은 받고, 확인으로 세지 않는다. 확인 명령이 적기 전에 부른다([9.13](#913-확인-명령과-잠근-시험의-관문)).
- `finish(attempt)`: 시작한 기록에 결과를 적는다. 시작하지 않았거나 이미 끝났거나 후보가 아닌 다른 값(연구 설정, 기준 판, 모델 해시, 시작 시각)이 바뀌었으면 `ValueError`다.
- [ConfirmationAttempt](../../../src/roboframework/experiments/confirmation.py#ConfirmationAttempt): `candidate_id`, `settings_id`, `criteria_version`, `model_sha256`(64자리 16진수), `early_data`(시세 표시의 JSON 값이나 `None`), `delisted_sha256`(폐지 목록의 SHA-256이나 `None`), `started_at`(시간대 있음), `passed: bool | None`, `gates`(관문 2·3의 [Gate](../../../src/roboframework/experiments/acceptance.py#Gate) 문서와 값, JSON 값), `error`, `incumbent`(함께 잰 시도 33의 실험 ID와 모델 해시, JSON 값이나 `None`. 시작할 때 적고 끝낼 때 바꾸지 못한다). 끝나지 않은 기록은 뒤의 셋이 모두 비고, 끝난 기록은 `passed`와 `gates`가 함께 있거나 `error`만 있다. `quarter`가 분기다.
- 파일은 `{"format": "roboframework.confirmation", "format_version": 1, …}`이고 모르는 키, 빠진 키, 틀린 값은 읽을 수 없는 파일이다. `incumbent` 키는 시도 33을 함께 잰 기록에만 있다(없으면 옛 기록과 같은 모양이고, 옛 기록은 그대로 읽는다). 파일 이름이 기록의 후보 ID와 달라도 읽을 수 없다.
- **두 층이 함께 쓴다.** `ConfirmationLedger(…, record=ConfirmationAttempt)`의 `record`가 기록의 종류다. 2층은 [PortfolioConfirmationAttempt](../../../src/roboframework/experiments/confirmation.py#PortfolioConfirmationAttempt)(형식 이름 `roboframework.portfolio-confirmation`, 칸 `portfolio`가 더 있음)를 쓴다. 형식이 달라 한 층의 장부를 다른 층의 명령에 주면 읽을 수 없는 장부로 거절한다. `is_counted`가 거짓인 기록(12.6의 다시 보기)은 적되 `count()`와 두 한도에 들지 않는다. 1층의 기록은 모두 센다.
- **"2층 확인을 본 뒤"의 표시**([Portfolio.md 12.2](Portfolio.md#122-구간과-쓰임-1층과-나눠-쓰기)의 4). `confirm`에 2층 장부를 주었고 그때 끝난 2층 확인이 있으면 1층 기록에 `finished_portfolio_confirmations`(그 수)를 적는다. 저장 모델에는 만든 때가 없어, 후보를 만든 때가 아니라 확인하는 때로 본다(실제보다 넓게 표시한다). 통과 여부는 바꾸지 않는다. 없으면 키도 없고 파일은 앞과 바이트까지 같다.
- **동시에 쓰기.** 잠금은 열린 파일마다 걸리므로 여러 프로세스나 스레드가 함께 `begin`해도 한도를 넘지 않는다(테스트는 스레드 여섯이 한 분기에 셋만 적는 것을 본다).
- **실력 없는 후보의 m.** 정답 5일과 20일의 실력 없는 후보 300개씩(504일, `null_scale` 1)을 모의하면 `m`의 표준편차는 0.66과 0.72, `m ≥ 1.645`는 1.0%와 1.7%다. 테스트가 5일로 표준편차 1 미만, 5% 미만을 본다.

### 9.13 확인 명령과 잠근 시험의 관문

9.9의 단계 5·6·8이다(M10-T3). [roboframework.experiments.confirmation_run](../../../src/roboframework/experiments/confirmation_run.py)에 있고, 명령은 [6절](#6-명령줄)의 `confirm`이다. 판 5의 시험은 2016년부터의 가짜 시세로 2019년의 1년 확인을 끝까지 돌린다. 103종목의 시세를 쓰는 시험은 234일과 100종목의 기본값을 적용한다.

- [ConfirmationRunner](../../../src/roboframework/experiments/confirmation_run.py#ConfirmationRunner)`(*, data, settings, directory, backfill_status, load_data=None, clock=None, alpha_samples=None, incumbent_id=None, create_ledger=False, criteria=CRITERIA, null_scale_count)`. `data`는 경계와 모델 검사에만 쓰는 2020년부터의 시세, `load_data`는 새 프로세스가 2016년부터의 시세를 여는 함수(7.3처럼 넘길 수 있어야 한다)다. `directory`가 [확인 장부](#912-만든-바탕)의 폴더이고 진화와 에이전트가 읽거나 쓸 수 없는 곳이어야 한다. `incumbent_id`는 정해 둔 시도 33의 실험 ID다(명령은 `--journal-dir`의 시도 기록에서 읽는다). `criteria`의 잰 구간의 문턱(9.3의 ⑥)은 준비하는 프로세스에도 넘긴다.
- **장부에 적기 전에 거절하는 것.** 성적과 관계없이 미리 알 수 있는 실패는 모두 장부에 적기 전에 거절하고 세지 않는다. 이미 확인한 후보(아래), 자료(채우기 표시, 확인 구간의 거래일, 2016년 첫 거래일), 설정(연구 설정과 모델의 간격, 크기 맞춤), 모델(매매할 수 있음, 열린 구간 안에서 배움, 학습이 예전 확인 자료까지 포함하는 보호 구간 2016-01-01~2019-12-31과 겹치지 않음), 시도 33(정해 둔 실험 ID, 같은 검사), 장부의 폴더(아래), 그리고 확인 구간의 예측과 첫날 정하기와 잰 구간의 문턱(새 프로세스의 준비)이다. 예측은 정답이나 수익을 보지 않으므로 성적이 드러나지 않는다.
- **시도 33은 명령에서 꼭 준다**(리드의 정함). 확인은 후보마다 한 번뿐이라, 33과의 차이를 그때 재지 않으면 [바꾸는 조건](#920-1층의-잠근-시험과-비용-견딤)을 지킬 길이 없기 때문이다. 후보가 시도 33 자신이면 적기 전에 거절한다. 코드의 `confirm(folder, incumbent=None)`은 33 없이도 돈다(시험이 쓴다).
- **저장 모델 폴더를 지우지 않는다.** 시도 33의 저장 모델 폴더와, 확인한 후보의 저장 모델 폴더는 잠근 시험이 끝날 때까지 그대로 둔다(고치거나 파일을 더해도 안 된다). 장부에 적힌 해시와 같은 폴더만 받으므로, 같은 설정으로 다시 배운 모델은 대신할 수 없다.
  - 후보의 폴더가 없으면 `confirm`과 `holdout-prediction`은 `No such file or directory: <폴더>`로 세지 않고 2다. 확인한 뒤에 잃었으면 그 후보는 잠근 시험을 할 수 없다. 이미 확인했으므로 다시 확인할 수도 없다.
  - 시도 33의 폴더가 없으면 두 명령이 같은 글로 거절한다. 확인하기 앞이면 33을 [save-model](#6-명령줄)로 다시 만들면 된다. 확인한 뒤에 다시 만든 것은 해시가 다르면 `holdout-prediction`이 `the incumbent is not the saved model that the confirmation compared with`로 거절한다. 그러면 33과 견준 후보는 모두 잠근 시험을 할 수 없다.
  - 바뀐 후보의 폴더는 `the model folder is not the one that was confirmed`다. 그래서 두 폴더는 따로 복사해 둔다.
- **이미 확인한 후보.** 모델을 읽어 후보 ID를 셈한 바로 뒤, 다른 검사와 준비보다 먼저([require_not_confirmed](../../../src/roboframework/experiments/confirmation_run.py#require_not_confirmed), 명령은 연구 설정과 자료를 읽기도 전에) 장부를 보아 이 후보의 기록이 있으면 `ConfirmationAlreadyUsedError`로 그렇다고 답한다. 글에 처음 적은 시각과 결과(`passed`, `failed`, `failed with an error`, 끝나지 않음)를 넣는다. 성적의 크기는 넣지 않는다.
- **장부의 폴더.** 폴더가 없거나 장부의 기록이 하나도 없으면(빈 폴더도) 새로 만든다고 따로 밝혔을 때(`create_ledger=True`, 명령의 `--new-ledger`)만 쓴다. 잘못 친 경로에 새 장부를 만들어 횟수를 처음부터 세는 것을 막는다. 폴더에 장부의 기록(`<64자리 16진수>.json`), 잠금 파일 `.lock`, 수익 폴더 `returns/`(안에는 `<64자리 16진수>.json`만) 밖의 파일이 있거나, 이 후보의 `returns/<후보 ID>.json`이 이미 있으면 거절한다([ConfirmationLedger.require_known_files](../../../src/roboframework/experiments/confirmation.py#ConfirmationLedger)). `returns/`를 만들어 파일 하나를 써 보고 지우며, 쓸 수 없으면 거절한다. 준비가 끝나고 장부에 적기 바로 앞에서 한 번 더 본다.
  - **남은 `.tmp`.** 장부와 수익 파일은 `.<이름>.tmp`에 쓴 뒤 이름을 바꾸므로, 쓰다가 죽으면 `.tmp`가 남아 위의 검사에 걸린다(글이 그 까닭과 푸는 법을 말한다). 푸는 법: 확인 명령이 돌고 있지 않은 것을 본 뒤 `.tmp`를 지운다. `.tmp`는 다 쓰이지 않았을 수 있으므로 이름을 바꿔 기록으로 살리지 않는다. 장부의 기록(`<후보 ID>.json`)이 없으면 그 확인은 적히기 전에 멈춘 것이라 세지 않았고(재기 전이다), 있으면 결과를 적다 멈춘 것이라 끝나지 않은 한 번으로 남는다. `returns/`의 `.tmp`면 수익 파일이 없는 것이라 관문 5는 "잴 수 없음"이다.
- `confirm(folder, *, incumbent=None) -> ConfirmationVerdict`의 차례:
  1. [require_merged](../../../src/roboframework/experiments/confirmation_run.py#require_merged)`(status, first_day)`: 채우기 표시가 없거나, 살아남은 종목뿐이거나, 폐지 목록이 일부이거나 해시가 없거나, 채우기가 `first_day`보다 늦게 시작하면 [ConfirmationDataError](../../../src/roboframework/experiments/confirmation_run.py#ConfirmationDataError)(세지 않는다). 확인 명령은 `first_day`로 2016년의 첫 거래일 [CONFIRMATION_FIRST_DAY](../../../src/roboframework/experiments/confirmation_run.py#CONFIRMATION_FIRST_DAY)(2016-01-04. 1월 1일은 휴장, 2·3일은 주말)를 준다. 실제 채우기의 첫날이 이날이다.
  2. 모델 검사와 시도 33의 검사, 장부의 폴더 검사, 장부의 한도 검사(`require_open`). 세지 않는다.
  3. **준비**(새 프로세스, [prepare_confirmation](../../../src/roboframework/experiments/confirmation_run.py#prepare_confirmation)): 2016년부터의 시세를 열고, 확인 구간의 첫 거래일이 2016-01-04가 아니면(그 앞의 자료가 빠짐), [confirmation_days](../../../src/roboframework/experiments/confirmation_run.py#confirmation_days)가 본다), 2019년의 마지막 거래일 [CONFIRMATION_LAST_DAY](../../../src/roboframework/experiments/confirmation_run.py#CONFIRMATION_LAST_DAY)(2019-12-30. 12월 31일은 휴장)이 날들에 없으면(뒤의 날이 있어도) `ConfirmationDataError`다. 확인 구간([CONFIRMATION_PERIOD](../../../src/roboframework/experiments/confirmation_run.py#CONFIRMATION_PERIOD))의 거래일마다 후보를 예측하고 견줄 대상 다섯의 값을 매겨, **후보와 다섯이 모두 값을 가진 첫날**을 잰 구간의 첫날로 정한다. 그날 매매를 시작하는 몫마다의 고르는 날(그 앞의 거래일)도 확인 구간 안이고 모두 값을 가져야 하며, 아니면 다음 날을 본다. 2016년 앞의 자료는 없으므로 첫날은 통계량의 창(기본 지표는 약 120거래일)이 찬 뒤다. 첫날은 정답이나 수익을 보기 전에 자료와 창만으로 정해진다. 견줄 대상의 표는 첫날부터 다시 만든다(늘 같은 순위가 첫날의 순위를 쓰도록). 시도 33을 주면 시도 33도 확인 구간과 초기 몫에 필요한 앞선 날을 예측한다. **시도 33의 예측 기간으로 짠 고르는 날**까지 값이 있어야 첫날이 된다. 예측 기간이 후보와 달라도(5일과 20일) 같은 첫날부터 재고, 시도 33의 표는 그 첫날과 시도 33의 고르는 날로 고른다. 여기서 **값을 가진다**는 것은 그 표가 그날 `min_value_stocks`(100)종목 이상을 가진 것이다. 첫날을 정한 뒤 [measured_coverage](../../../src/roboframework/experiments/confirmation_run.py#measured_coverage)가 9.3의 ⑥(잰 날 수, 값이 있는 날의 몫, [CONFIRMATION_REQUIRED_YEARS](../../../src/roboframework/experiments/confirmation_run.py#CONFIRMATION_REQUIRED_YEARS)의 2019년)을 후보, 다섯 대상, 시도 33이 **모두 함께** 값을 가진 날로 보고, 못 채우면 `ConfirmationDataError`다. 해마다의 공동 관측일 수와 빠진 해는 `years`와 `missing_years`에 적는다. 견딤의 예측도 여기서 하고, 그 결과를 [PreparedConfirmation](../../../src/roboframework/experiments/confirmation_run.py#PreparedConfirmation)에 담아 둔다. 준비가 실패하거나 프로세스가 결과 없이 죽으면 장부에 적지 않고 `ValueError`(명령은 2)다.
  4. 후보 ID([confirmation_candidate](../../../src/roboframework/experiments/confirmation_run.py#confirmation_candidate)), 연구 설정, 기준 판, 모델 폴더의 해시([folder_sha256](../../../src/roboframework/experiments/confirmation_run.py#folder_sha256)), 채우기 표시와 정답의 판, 폐지 목록의 해시, 시도 33의 실험 ID와 모델 해시(`incumbent`)로 장부에 **먼저 적는다**. 분기 3번과 모두 10번은 장부가 막는다. 죽었다가 다시 시작해도 같은 후보는 `ConfirmationAlreadyUsedError`라 한 번으로 센다.
  5. 같은 프로세스가 이어서 [measure_confirmation](../../../src/roboframework/experiments/confirmation_run.py#measure_confirmation): 정한 첫날부터 2019년 마지막 거래일까지 후보, 견줄 대상 다섯, 시도 33을 같은 정책과 같은 날로 잰다. IC의 정답은 2019년 마지막 거래일 안에서 나오는 날만 쓴다. 다만 기존 폐지 검사에서는 실제 폐지와 거래정지를 가리는 데 쓸 이후 상장 이력을 확인한다. 견딤([STRESS_PERIOD](../../../src/roboframework/experiments/confirmation_run.py#STRESS_PERIOD))은 학습이 2021-01-04 뒤에 시작했을 때만 재고, 정답이 학습 구간에 드는 날은 뺀다.
  6. 부른 쪽에서 판정한다: 관문 2(9.3. ③의 2019년 IC가 없으면 `years`로 떨어진다. 9.6의 폐지 검사: 정리매매 손익의 몫 ≤ 5%, 정답을 바꿔도 ②·③이 뒤집히지 않음. 수정주가가 없는 몫이나 버린 봉의 몫이 1%를 넘으면 보류), 관문 3. 잰 구간(첫날, 끝날, 잰 거래일 수, 모든 표가 함께 값을 가진 날의 수와 몫(`joint_value_day_count`, `joint_value_day_share`), 표마다 값이 있는 날의 몫, 해마다 값이 있는 날 수, 없는 해)을 장부의 `confirmation.coverage`에 적는다. 견줄 대상마다 날마다 값을 매긴 종목 수를, 수가 바뀐 날만 `[날, 수]`로 장부의 `reference_stock_counts`에 적는다([stock_counts](../../../src/roboframework/experiments/confirmation_run.py#stock_counts)). 늘 같은 순위는 폐지로만 준다. 시도 33을 주면 그 Sharpe, 후보와의 날마다 차이의 t값(`difference_t`), 그리고 9.8의 ②·③에 쓸 시도 33의 IC t값(`ic_t`, 배율 `null_scale`)과 다섯 대상 각각에 대한 날마다 차이(시도 33 − 대상)의 깎은 t값(`reference_difference_t`)을 장부의 `gates.incumbent`에 남긴다. 확인 구간은 다시 잴 수 없으므로 이때 함께 적는다. 후보의 확인 구간의 날마다의 수익을 `<폴더>/returns/<후보 ID>.json`에 원자적으로 쓴 **뒤에** 장부에 결과를 적는다. 그래도 파일을 쓰지 못하면(디스크가 참 등) 잰 결과는 그대로 적고, 장부의 `gates.returns_saved`와 돌려주는 값의 `returns_saved`를 거짓으로 한다(관문 5는 "잴 수 없음"이다). 장부에 적을 수 없는 값(무한대 등)이 나오면 7의 실패로 적는다.
  7. 실패하면 장부에 오류의 글만 적고 [ConfirmationRunError](../../../src/roboframework/experiments/counted_run.py#ConfirmationRunError)를 낸다. 장부에 적은 뒤에 결과 없이 죽은 것도 한 번이다.
- **2층과 함께 쓰는 것**([counted_run](../../../src/roboframework/experiments/counted_run.py)). 새 프로세스의 준비와 재기([ProcessSession](../../../src/roboframework/experiments/counted_run.py#ProcessSession), 같은 프로세스에서 하는 [LocalSession](../../../src/roboframework/experiments/counted_run.py#LocalSession)), 폴더와 쓰기 확인([prepare_folder](../../../src/roboframework/experiments/counted_run.py#prepare_folder)), 먼저 적고 재고 결과나 오류를 적는 차례([run_counted](../../../src/roboframework/experiments/counted_run.py#run_counted))는 두 층이 같은 코드를 쓴다.
- **보이는 것과 숨기는 것.** 돌려주는 [ConfirmationVerdict](../../../src/roboframework/experiments/confirmation_run.py#ConfirmationVerdict)와 명령의 출력은 후보 ID, 결과(`passed`, `failed`, `held`), 재기 시작한 첫날과 잰 거래일 수(`measured`: `start`, `day_count`. 성적이 아니다), 수익 파일을 남겼는지(`returns_saved`), 관문 2와 3의 통과 여부, 지키지 못한 조건의 이름(`sharpe`, `m`, `quarters`, `years`, `references`, `delisting`, `stress`), 확인 구간을 본 알파와 표본을 모르는 알파의 이름, 장부의 전체 횟수, 그 횟수로 다시 셈한 "우연이 하나라도 지났을 확률"의 범위뿐이다. S, m, IC, 견줄 대상의 성적, 날마다의 수익은 장부(`gates`)와 수익 파일에만 있다. 확인 구간의 크기를 보고 다음 후보를 고치는 일을 막기 위해서다. 사람은 장부의 폴더에서 자세한 값을 본다.
- **확인 구간을 본 알파.** `alpha_samples`(통계량의 **열 이름** → 출처 연구의 표본 기간)에서 표본이 2016~2019와 겹치는 통계량을 `seen_alphas`로 적는다. 열 이름([feature_columns](../../../src/roboframework/experiments/confirmation_run.py#feature_columns))이라 식(`formula`)은 식마다 `formula_<해시>`로 가린다. 통과 여부는 바꾸지 않는다(9.6). 표본을 모르는 통계량은 `unknown_alphas`다.
- **정답의 판** [ANSWER_VERSION](../../../src/roboframework/experiments/confirmation_run.py#ANSWER_VERSION): 예측 대상의 이름은 같은데 재는 방법이 바뀌면(예: 데이터 배당을 넣음) 올린다. 1이 아니면 후보 ID가 판을 넣은 해시가 되어 같은 실험도 새 후보로 센다. 장부의 `early_data.answer_version`에 적는다.
- **잠근 시험의 판정** [holdout_gate_judge](../../../src/roboframework/experiments/confirmation_run.py#holdout_gate_judge)`(answer_days, criteria)`: [Backtest.md 7.4](Backtest.md#74-관문의-값으로-판정하기)의 `judge_measure`로 주거나 [9.20](#920-1층의-잠근-시험과-비용-견딤)의 명령이 쓴다. 씨앗 평균 S, IC t, 배율, m과 관문 4를 낸다.
- **관문 5** [pooled_cost_gate](../../../src/roboframework/experiments/confirmation_run.py#pooled_cost_gate)`(confirmation, holdout, *, criteria)`: 두 수익 파일을 모아(겹치는 날은 거부) 씨앗 평균의 연 α와 날 수로 가중한 한 해 비용으로 잰다. 파일 하나라도 없으면 "잴 수 없음"이라 지나지 못한다.
- **장부에는 적혔는데 파일이 없을 때.** 파일을 쓴 뒤에 장부에 결과를 적으므로, 그 사이에 죽으면 장부의 기록은 끝나지 않은 채(한 번으로 센다) 파일만 남는다. 결과가 있는데 파일이 없거나, 끝나지 않은 기록이라 파일이 없으면 관문 5는 "잴 수 없음"이라 지나지 못한다. 같은 후보는 다시 확인하지 않으므로 다시 만들 길은 없다.
- **시간과 메모리의 어림.** 예측이 모델마다 15~20분(후보, 견딤, 시도 33으로 셋이면 약 1시간), 백테스트가 표 일곱 × 씨앗 다섯(약 1,000일)에 20~30분, 가짜 예측 배율이 50개 × 약 1,000일 × 200종목에 몇 분이다. 모두 약 1.5시간이다. 메모리는 2016년부터의 시세가 2020년부터의 약 1.6배이고 모델 하나를 더 올린다.

### 9.14 관문 1의 값을 보는 명령

[Models.md 17.3](Models.md#173-갈림-무엇을-보고-확인에-올리고-그치나)이 확인에 올릴 후보를 고르는 값이다(M10-T3의 10). [roboframework.experiments.choosing](../../../src/roboframework/experiments/choosing.py)에 있고, 명령은 `choosing-values`다.

- [measure_choosing](../../../src/roboframework/experiments/choosing.py#measure_choosing)`(journal, number, data, settings, *, open_end, criteria=CRITERIA, null_scale_count)`: 시도의 결과에 적힌 검증 구간 전체(`whole`의 처음과 끝)를 저장한 예측 파일로 다시 돌려 [ChoosingValues](../../../src/roboframework/experiments/choosing.py#ChoosingValues)(S, `t_IC`, `null_scale`, m, 검증 날 수, 관문 1의 통과와 지키지 못한 조건, 기록에 적힌 S)를 낸다. 날마다 IC는 예측 파일의 실제 수익률로, 배율은 [estimate_null_scale](../../../src/roboframework/backtest/gate_measure.py#estimate_null_scale)로 잰다. 열린 구간의 시세만 읽는다.
  - 2020년 앞의 날을 쓴 시도, 끝나지 않거나 실패한 시도, 다른 연구 설정의 시도, 전략·운용 시도, 열린 구간 뒤에 끝나는 시도는 `ValueError`다. 합친 시도는 예측 기간과 정답의 날 수를 첫 구성 시도에서 읽는다.
- [choosing_report](../../../src/roboframework/experiments/choosing.py#choosing_report)`(journal, numbers, data, settings, *, open_end, reference=33, …)`: 시도마다의 값과, 견줄 시도([DEFAULT_REFERENCE](../../../src/roboframework/experiments/choosing.py#DEFAULT_REFERENCE), 시도 33)를 넣은 모든 짝의 **초과수익 상관**([Backtest.md 3.6](Backtest.md#36-채택-전략과의-상관): 씨앗 평균의 날마다 수익 − 지수 수익률, 둘 다 있는 날의 피어슨)과 그 날 수. 예측 기간이 달라도, 합친 표여도 같은 값으로 견준다. 쓸 수 없는 시도는 `errors`에 까닭만 적고 나머지는 잰다.
- **세지 않는다.** 시도 기록, 검사 기록, 확인 장부에 아무것도 적지 않는다. 고르기 구간의 값만 보이므로 9.4의 셈에 들지 않는다. 다시 돌려도 같은 값이다(배율의 씨앗이 정해져 있다).
- 다시 셈한 S는 시도의 기록(`whole.adjusted_sharpe`)과 같아야 한다. 시험이 그것을 본다. 출력에 둘 다 적어 다르면 보인다.
- 시간: 시도마다 백테스트를 씨앗 수만큼 한 번과 가짜 예측 50개(약 500일 × 200종목에 1분 안팎)다. 시도 열에 몇 분이다.

### 9.15 에이전트가 읽는 1단계의 값

[roboframework.experiments.gate1](../../../src/roboframework/experiments/gate1.py)에 있다. 모델 에이전트(EngineAgents.md 17.9, 17.10)가 시도끼리 견줄 때 읽는 두 파일과, 휴장일(17.11)에 다시 재는 셋이다. 어느 것도 시도, 순위, 한 주의 몫에 들지 않는다.

**기간.** [common_period](../../../src/roboframework/experiments/gate1.py#common_period): 열린 구간의 끝까지의 마지막 [GATE1_DAYS](../../../src/roboframework/experiments/gate1.py#GATE1_DAYS)(504)거래일이다. 모든 시도가 같은 날들이라 서로 견줄 수 있다. 첫날이 그 시도의 첫 검증일이나 [FIRST_OPEN_DAY](../../../src/roboframework/experiments/gate1.py#FIRST_OPEN_DAY)(2021-01-04)보다 앞이면 파일을 쓰지 않는다. 그래서 확인 구간(2016~2019)의 날은 들지 않고, 시세는 열린 구간의 끝까지만 보이는 `PastMarketData`로 읽으므로 홀드아웃의 날도 들지 않는다.

**[GATE1_FILE](../../../src/roboframework/experiments/gate1.py#GATE1_FILE)**(`<기록 폴더>/<여섯 자리>/gate1_common.json`, [gate1_common](../../../src/roboframework/experiments/gate1.py#gate1_common)). 칸은 `format`(`roboframework.gate1-common`), `format_version`(1), `first_day`, `last_day`, `day_count`, `sharpe`, `t_ic`, `t_money`, `m`, `annual_cost`, `excess_returns`(이른 날부터의 초과수익 504개)다.

- 저장할 예측으로 그 첫날에 새 현금으로 시작해 연구 설정의 체결 씨앗마다 돌린다([measure_table](Backtest.md#617-관문의-값을-재는-실행)). 셈은 [관문 1](#914-관문-1의-값을-보는-명령)과 같다: `sharpe`는 씨앗 평균의 S, `m`은 `t_ic`와 `t_money`의 평균이다.
- 실험이 성공하면 새 프로세스에서 함께 재고, 예측을 적은 뒤 결과를 적기 앞에 쓴다. 결과(`result.json`)와 예측 파일은 이 값이 있으나 없으나 같다. 재거나 쓰다가 어떤 오류가 나도(값이 유한하지 않은 것도) 실험은 성공으로 끝나고 경고만 남는다. 2020년 앞의 날을 쓴 실험과, 매매할 수 없는 실험은 만들지 않는다. 합친 시도와 전략 시도도 만들지 않는다.
- 이 파일이 생기기 전의 시도는 [fill_gate1](../../../src/roboframework/experiments/gate1.py#fill_gate1)(명령 `gate1-common`)이 저장한 예측으로 만든다. 같은 시도면 바이트까지 같다.

**[FEATURE_CORRELATION_FILE](../../../src/roboframework/experiments/gate1.py#FEATURE_CORRELATION_FILE)**(`<기록 폴더>/feature_correlations.json`, [feature_correlations](../../../src/roboframework/experiments/gate1.py#feature_correlations), [read_feature_correlations](../../../src/roboframework/experiments/gate1.py#read_feature_correlations), [write_feature_correlations](../../../src/roboframework/experiments/gate1.py#write_feature_correlations)). 칸은 `format`(`roboframework.feature-correlations`), `format_version`(1), `first_day`, `last_day`, `pairs`(`first`, `second`, `rank_correlation`)다.

- `first`와 `second`는 실험 파일의 통계량과 같은 객체 `{"name": <부품 이름>, "params": {…}}`이다. 읽는 쪽(모델 에이전트의 `correlation_lookup`)이 실험 파일의 통계량으로 바로 찾는다. 열 이름의 글자 순서로 앞이 `first`다. 두 칸이 이 모양이 아니거나 상관이 유한한 수가 아닌 파일은 쓰지 않고 모두 새로 잰다.
- 통계량은 성공한 실험들의 것([journal_features](../../../src/roboframework/experiments/gate1.py#journal_features))과 방금 돈 실험의 것이다. 같은 기간의 파일이 있으면 그 값을 두고 없는 짝만 재어 더한다. 분기가 바뀌어 기간이 달라지면 모두 새로 잰다. 재는 법은 [Backtest.md 6.18](Backtest.md#618-통계량끼리의-순위-상관)이다.
- 두 실험이 함께 끝나면 뒤에 쓴 쪽이 남는다. 빠진 짝은 다음 실험이나 명령 `gate1-common`이 채운다.

**휴장일의 셋**([REMEASURES](../../../src/roboframework/experiments/gate1.py#REMEASURES), [remeasure](../../../src/roboframework/experiments/gate1.py#remeasure), 명령 `remeasure`). 시도 하나씩, 결과는 시도 폴더의 `remeasure/<이름>-<열쇠>.json`(형식 `roboframework.remeasure`)에 새로 더한다. 앞에 적은 것은 고치지 않고, 같은 열쇠가 이미 있으면 다시 재지 않는다. 첫 검증일이 2021-01-04 앞인 시도는 앞의 둘을 재지 않는다.

| 이름 | 재는 것 | 열쇠 |
| --- | --- | --- |
| `fill_seeds` | 시도가 쓰지 않은 다음 체결 씨앗 [MORE_SEEDS](../../../src/roboframework/experiments/gate1.py#MORE_SEEDS)(5)개로 검증 구간 전체를 다시 돌린 S(`sharpe`), 앞의 값(`recorded_sharpe`), 합친 평균과 표본 표준편차(`mean`, `spread`). 시가로만 돌린 시도는 삼각 분포의 씨앗 0부터이고 앞의 값과 섞지 않는다 | 검증 마지막 날, 씨앗 수 |
| `yearly_m` | 검증 구간 전체를 한 번 돌리고 해마다의 날로 나눈 `sharpe`, `t_ic`, `t_money`, `m`. 날이 적어 잴 수 없는 해는 `null` | 검증 마지막 날 |
| `cscv` | 연구 설정(`settings_id`)이 같고 같은 504일의 `gate1_common.json`이 있는 시도 모두로 고르기의 과최적화를 잰다. 시세를 읽지 않는다 | 504일의 끝, 시도 수 |

CSCV([backtest_overfitting](../../../src/roboframework/experiments/gate1.py#backtest_overfitting), 결과 [Overfitting](../../../src/roboframework/experiments/gate1.py#Overfitting))는 504일의 초과수익을 이어진 묶음 [CSCV_BLOCKS](../../../src/roboframework/experiments/gate1.py#CSCV_BLOCKS)(16)개로 나눈다. 8묶음을 고르는 12,870가지마다 그 반에서 Sharpe가 가장 높은 시도를 고르고, 나머지 반에서의 순위 ω = 순위 ÷ (시도 수 + 1)을 본다. `probability`는 ω ≤ 0.5인 몫이다(0.5쯤이면 고르기가 운이다). `chosen_share`는 물은 시도가 골라진 몫, `below_median_when_chosen`은 그때 가운데 이하인 몫(골라진 적이 없으면 `null`)이다. 보고용이고 관문이 아니다([9.4](#94-시험한-횟수의-셈)).

모든 파일은 임시 파일에 다 쓴 뒤 이름을 바꾸므로 도중에 죽어도 반쯤 쓴 파일이 남지 않는다.

### 9.16 강화학습을 시작해도 되는지의 표시

강화학습은 1층과 2층에 모두 **최종 시험까지 합격한 것**(관문 5)이 생긴 뒤에만 배운다(S64, R79). [roboframework.experiments.trade_gate](../../../src/roboframework/experiments/trade_gate.py)의 [refresh_from_ledgers](../../../src/roboframework/experiments/trade_gate.py#refresh_from_ledgers)`(layer1, layer2, holdout, *, checked_at) -> bool`이 그 표시 [TRADE_GATE_FILE](../../../src/roboframework/experiments/confirmation.py#TRADE_GATE_FILE)(`trade_gate.json`)을 **1층 확인 장부의 폴더**에 둔다. 모양은 EngineAgents.md 18.9의 것이다: `format`(`roboframework.trade-gate`), `format_version`(1), `layer1`과 `layer2`(`passed`, `evidence`), `checked_at`(시간대가 있는 시각).

- **합격한 후보**는 층마다 다음을 모두 지난 후보 ID다. 두 층의 확인 장부와, 세 층이 함께 쓰는 [홀드아웃 장부](Backtest.md#71-시도-장부)를 읽어 정한다.
  - 확인 장부에 `passed`가 참이고 지금 기준의 판(1층 `CRITERIA.version`, 2층 `PORTFOLIO_CRITERIA.version`)인 확인이 있다. 2층의 다시 보기는 세지 않는다.
  - 홀드아웃 장부에 같은 ID의 기록이 있고, `passed`(관문 4)가 참, `measures`의 `layer`가 그 층, `criteria_version`이 지금 판, `cost`의 `passed`(관문 5)가 참, `failed_conditions`가 빈 목록이다. 같은 ID의 기록이 여럿이면 모두 그래야 한다. 하나라도 어긋나거나 칸이 없으면 합격이 아니다. 끝나지 않은 것, 오류, 옛 기록, 3층의 시험도 그렇다.
- **확인만 지난 때에는 표시가 없다.** `layer`가 1인 기록은 [holdout-prediction](#920-1층의-잠근-시험과-비용-견딤)만, 2인 기록은 `holdout-portfolio`만 적는다. 1층에서 시도 33을 바꾸는 조건은 보지 않는다.
- 2층에서 `provisional`(`1층 미합격`)이 적힌 합격도 [9.18](#918-2층의-잠근-시험과-비용-견딤)의 2층 합격이라 센다. 1층의 합격은 따로 있어야 한다.
- 두 층에 모두 하나 이상이면 새 파일을 다 쓴 뒤 이름을 바꿔 쓰고 참을, 아니면 있던 표시를 지우고 거짓을 돌려준다. `evidence`는 합격한 후보 ID를 쉼표로 이은 글이다. 세 장부 가운데 하나라도 읽을 수 없으면 표시를 지우고 그 오류를 낸다.
- 사람이나 에이전트가 손으로 쓰지 않는다. 확인으로 세지 않는다.
- **배우는 명령은 이 표시를 본다.** `allocate`의 `grpo`, `policy-test`(`--early-only`도), `deploy-policy`는 배우기 앞에 [require_trade_gate](../../../src/roboframework/experiments/trade_gate.py#require_trade_gate)`(directory, *, now=None)`를 부른다. 표시가 없거나, 깨졌거나(모양, 판, 시간대 없는 시각, 5분 넘게 앞날의 `checked_at`), 링크이거나, 한 층이라도 통과가 아니면(빈 `evidence`도) [TrainingNotAllowed](../../../src/roboframework/experiments/trade_gate.py#TrainingNotAllowed)로 까닭을 말하고 2로 끝난다. 시도와 홀드아웃 장부에 적지 않고, 두 시험 명령은 시세도 읽지 않는다.
  - 폴더는 `--trade-gate-dir`, 없으면 환경 변수 [TRADE_GATE_DIR_VARIABLE](../../../src/roboframework/experiments/trade_gate.py#TRADE_GATE_DIR_VARIABLE)(`ROBOFRAMEWORK_TRADE_GATE_DIR`)다. 둘 다 없으면 거절한다.
  - 막지 않는 것: 이미 끝난 시도나 시험을 보여 주는 것, 배우지 않는 규칙의 `allocate`, 이미 배운 정책으로 내는 `targets`, 숙제, 진단.
- **표시를 새로 하는 곳**은 `confirm`(`--portfolio-confirmation-dir`을 준 때), `holdout-prediction`, `confirm-portfolio`, `holdout-portfolio`이고 모두 같은 함수 `refresh_mark`(portfolio_cli.py)를 부른다. 그래서 같은 장부면 어느 길로 불러도 같다. 끝날 때뿐 아니라 **거절하거나, 실패하거나, 뜻밖의 예외나 멈춤으로 끝날 때도** 부르므로, 적은 뒤 표시를 하기 앞에 죽었으면 같은 명령을 다시 부르면 되고(다시 재지 않는다), 장부가 깨져 거절할 때는 표시도 지워진다.
  - 네 명령은 홀드아웃 장부의 폴더(`--holdout-dir`)를 꼭 받는다. 없이 돌리면 있는 합격을 못 보고 표시를 지우게 되기 때문이다. 세 폴더 가운데 없는 것이 있으면 빈 장부로 보아 표시를 지우고, 잘못 친 경로일 수 있어 표준 오류에 한 줄로 알린다. 맞는 경로로 다시 부르면 돌아온다.
  - 표시를 하지 못한 것은 확인이나 시험의 결과를 바꾸지 않고, 출력의 `trade_gate`가 `null`이고 표준 오류에 까닭이 나온다.
- **옛 코드가 쓴 표시.** 모양이 같아, 확인만 보고 쓴 옛 표시도 읽는 쪽에서는 가를 수 없다. 새 코드의 네 명령 가운데 하나를 부르면 지워진다. 이 명령들을 도는 이미지는 새 코드로 먼저 올린다.
- 합격한 후보를 읽는 것은 [accepted_candidates](../../../src/roboframework/experiments/trade_gate.py#accepted_candidates)이고, [모든 날로 다시 배우기](#562-모든-날로-다시-배운-모델)의 자격도 이것을 쓴다. 그래서 판을 올리면 그 목표도 거절된다.
- **기준의 판을 올린 뒤**에는 네 명령 가운데 하나를 바로 한 번 부른다(이미 시험한 후보로 불러도 된다. 다시 재지 않고 2로 끝난다). 읽는 쪽은 판을 보지 않으므로, 그때까지는 옛 판의 표시가 남아 강화학습이 열려 있다.

#### 9.16.1 완화 심사의 연구용 강화학습

`research-allocate NUMBER SETTING --research-dir DIR --baseline-allocation-dir DIR --baseline-allocation NUMBER --candidate NAME`은 사람이 명시적으로 부르는 열린 구간 전용 명령이다. [run_research_allocation](../../../src/roboframework/experiments/research_gate.py#run_research_allocation)은 예측 기록, 시세, 연구 설정과 실행 이유도 `allocate`와 같이 받는다. 기존 운용 시도의 성공 기록을 읽고, 그 시도의 포트폴리오 구성을 그대로 둔 채 이름을 지정한 후보 하나를 더한 GRPO 설정만 받는다. 기준 시도와 연구 설정 및 리밸런싱 주기가 같아야 한다.

- 1층은 이 학습에 실제 쓰는 예측 시도를 `measure_choosing`으로 다시 재서 현행 관문 1을 확인한다. 2층도 같은 예측과 연구 설정으로 열린 구간의 마지막 비교 기간을 재서 `S > 0`, `m₂ ≥ 0.5`, 기존 전략 각각과 초과수익 상관 `< 0.9`를 확인한다. 미매수와 상대 거래비용은 판정을 바꾸지 않는다. 통과 주장만 담은 파일은 입력으로 받지 않는다.
- 입출력과 겹치지 않는 명시적 `--research-dir`만 쓴다. `$DIR/gate1.json`에 실제 측정, 기준 운용 시도, 두 층의 식별자, 예측 파일과 연구 설정의 지문을 남긴다. `$DIR/allocations`에는 `roboframework.research-allocation-trial` 형식과 그 증거의 지문을 적는다. 같은 폴더에 다시 실행하면 증거를 다시 계산하여 값이 맞고 해당 시도의 장부만 있을 때 잇는다. 같은 저장 파일에서 실험할 씨앗은 폴더를 나눈다.
- 연구용 결과는 표준 `allocate`와 정식 관문에서 분리한다. [is_research_allocation_document](../../../src/roboframework/experiments/allocation.py#is_research_allocation_document)로 형식을 가른다. 자동학습, `replay`, `policy-test`, `deploy-policy`, 일반 목표·운용 정책 읽기, 탐색 자리, 정식 후보 심사에서 연구용 시도를 운용 시도로 받아들이지 않는다. 정식 확인·잠근 시험·`trade_gate.json`은 건드리지 않는다. 모의투자 시험과 실전 전환은 별도로 확인한다.
- [verify_research_policy](../../../src/roboframework/experiments/research_gate.py#verify_research_policy)는 마친 연구의 동결 입력과 증거, 마지막 열린 시험에 쓰인 정책을 읽고 각각 대조한다. 결과는 두 내역을 잇는 지문이고 계좌의 권한은 여기서 만들지 않는다.
- `research-paper-targets TRIAL --research-dir DIR --settings FILE --data-dir DIR --date DAY --roll-start DAY --market-holidays FILE`의 [run_research_paper_targets](../../../src/roboframework/experiments/research_gate.py#run_research_paper_targets)는 증거를 확인한 연구 정책으로 모의용 목표를 같은 연구 폴더의 `paper-targets/DAY.json`에 만든다. 학습에 쓰인 예측의 동결된 기록을 읽고, 저장 시세에서 새 목표를 계산한다. `account`는 `paper`이고, `allocation.paper_research_gate`와 `allocation.fingerprint`가 연구 증거와 정책을 가리킨다. 평가 구간이 끝난 뒤의 굴리기만 받는다. 원본 형식 `roboframework.paper-research-targets`는 일반 목표 읽기에서 거절한다. 지정된 전용 모의 계좌에서만 운영자가 [paper-pilot admit](../../../src/roboframework/trading/paper_import.py#admit)으로 그날 파일의 정확한 SHA-256을 지정해 받아들인다. 연구용 목표를 받아들이는 실전 명령은 없다.
- [완화 심사 시험](../../../tests/unit/roboframework/experiments/test_research_gate.py)은 두 관문의 계산, 분리한 장부, 바뀐 증거·정책, 모의용 목표와 일반 주문 경로의 경계를 검증한다.

### 9.17 2층의 확인 명령

[Portfolio.md 12.9](Portfolio.md#129-만드는-단계와-걸리는-시간)의 단계 3이다(M10-T3). 관문과 구간은 [Portfolio.md 12.1~12.6](Portfolio.md#121-무엇을-합격으로-보나)이 정했고, 여기는 재는 법과 적는 법이다. [portfolio_confirmation](../../../src/roboframework/experiments/portfolio_confirmation.py)에 있고 명령은 [6절](#6-명령줄)의 `confirm-portfolio`다. 가짜 시세로만 시험했고 실제 자료로는 돌리지 않았다.

- **신청** [PortfolioRequest](../../../src/roboframework/experiments/portfolio_confirmation.py#PortfolioRequest), [make_request](../../../src/roboframework/experiments/portfolio_confirmation.py#make_request): 후보의 이름과 전략 파일, 관문 1에서 고른 날(`chosen_on`), 그때 시도 기록의 시도 수(`trial_count`), 그리고 E다. E는 신청하는 날의 운용 설정, 곧 탐색 자리의 장부가 있으면 그 `running`, 없으면 배포된 운용 시도의 설정의 포트폴리오다. 넷이면 [recent_shares](#58-탐색-자리)로 정한 나갈 하나를 뺀다. 관문 1과 이미 쓰는 포트폴리오와의 닮음(12.1)은 사람이 보고 신청한다(명령은 다시 재지 않는다). 분기의 세 번 가운데 탐색의 자리(12.3)도 사람이 지킨다.
- **후보 ID** [portfolio_candidate](../../../src/roboframework/experiments/portfolio_confirmation.py#portfolio_candidate): 전략, 처음 값까지 채운 만들 때의 값과 하이퍼파라미터, 예측 기간, 2층 규칙의 판, 그리고 예측을 쓰는 전략이면 예측의 실험 ID의 SHA-256이다. `slots`를 적지 않은 것과 20으로 적은 것은 같은 후보이고, 이름은 들지 않는다.
- **기준** [PORTFOLIO_CRITERIA](../../../src/roboframework/experiments/acceptance.py#PORTFOLIO_CRITERIA): 2층 기준 판 2. 값은 1층의 객체와 같은 필드에 두고(`confirmation_m`은 `m₂`, `stress_ic_t_floor`는 `t_더함`의 문턱), 한도 10번과 분기 3번, 잰 구간의 문턱(R77)도 같다.
- **적기 전에 거절하는 것**(세지 않음): 1층과 같은 것(이미 확인한 후보, 합치지 않은 자료, 설정, 모델, 폴더, 한도, 준비의 실패)에 더해, 모델이 시도 33이 아님(다시 보기면 1층을 지금 판으로 통과한 실험이 아님), 시도 33과 다른 연구 설정, 이미 쓰는 포트폴리오와 같은 전략, 이미 쓴 이름, 크기를 맞춘 예측이 필요한데 모델이 맞추지 않음, 전략이 쓰는 지수의 빠진 종가, 1층의 폴더와 같은 폴더, `chosen_on`이 앞날.
- **준비** [prepare_portfolio](../../../src/roboframework/experiments/portfolio_confirmation.py#prepare_portfolio): 시도 33의 모델로 2019년 확인과 2020년 견딤을 예측한다. 예측을 쓰지 않는 전략도 종목군은 이 표의 종목이다. 잰 구간의 첫날은 1층의 규칙(표가 100종목 이상, 몫마다의 고르는 날)에 **모든 전략(후보와 E)의 통계량의 창이 고르는 날까지 찼고 100종목 이상을 셀 수 있음**을 더한 첫날이다. 창이 긴 전략(베타 253일, 최소분산 273일)은 2019년 전의 시세로 창을 채운다. 공통 예측표에 적용하는 잰 구간의 문턱(9.3의 ⑥)은 1층과 같다.
- **재기** [measure_portfolio](../../../src/roboframework/experiments/portfolio_confirmation.py#measure_portfolio). 모두 같은 날, 같은 예측, 체결 씨앗마다다.

| 값 | 재는 법 |
| --- | --- |
| S, `t_돈` | 후보를 혼자(연구 설정의 현금과 건너뛰기) 돌린 것. 1층과 같다 |
| `t_더함` | [added_t](../../../src/roboframework/experiments/acceptance.py#added_t): 후보와 E의 날마다 수익(씨앗 평균)에서 저마다 시장 몫을 뺀 것([market_adjusted](Backtest.md#617-관문의-값을-재는-실행))을 최소제곱으로 회귀한 절편의 t값. 표준오차는 보통의 것이다(12.5의 모의와 같음) |
| E | 포트폴리오들을 `InverseVolatilityRule`로 합쳐 [OUR_ACCOUNT_CASH](../../../src/roboframework/backtest/gate_measure.py#OUR_ACCOUNT_CASH)(1,000만 원)와 연구 설정의 건너뛰기로 돌린 계좌([measure_account](../../../src/roboframework/backtest/gate_measure.py#measure_account)). 결정 주기는 운용 설정의 것이다 |
| ④ | E와 후보를 **포트폴리오마다 같은 몫**(`EqualWeightRule`)으로 같은 계좌에서 돌린 S가 E의 S보다 높음. 후보가 사지 못한 몫(12.1의 식)을 함께 적는다 |
| 분기, 해 | 시장 몫을 뺀 후보의 날마다 수익(씨앗 평균)으로 63일 묶음의 평균이 양수인 비율, 해마다의 평균의 t값(보통의 표준오차). 2019년의 값이 있어야 한다 |
| 폐지 | 정리매매 손익의 몫 ≤ 5%. 수정주가가 없는 몫이나 버린 봉의 몫이 1%를 넘으면 보류(`held`). 정답을 바꿔 IC를 다시 재는 검사는 2층에 IC가 없어 하지 않는다 |
| 견딤 | 2020년에 새로 시작한 후보와 E의 S와 `t_더함`. 모델의 학습이 2021-01-04 앞에 시작했으면 잴 수 없어 지나지 못한다 |
| 적기만 하는 것 | 12.4의 기준의 S(거래대금 상위 200 같은 비중 `equal_weight`, 역변동성 200 `inverse_volatility`, 지금의 전략마다 `portfolio:<이름>`. 앞의 둘과 `market_wide`는 종목마다의 목표가 작아 10조 원과 건너뛰기 0으로, 나머지는 후보와 같은 현금과 건너뛰기로), 한 해 비용, 가장 큰 하락, 현금 비중, 그리고 **E의 포트폴리오를 같은 몫으로 합친 계좌의 S**(`existing_equal_sharpe`). ④는 후보를 더하면서 E 안의 나누는 법도 바뀌므로, 어느 쪽 때문인지 뒤에 볼 수 있게 한다. 확인 구간은 다시 잴 수 없다 |

- **실행 시간**: 같은 시세 원본·거래일·창의 시세 열과 같은 특성 설정의 결과를 한 확인 작업 안에서 [재사용한다](../../../src/roboframework/backtest/model_strategy.py#reuse_portfolio_inputs). 확인 명령은 시작할 때 시세 파일의 임시 사본과 지문을 확인해 준비와 모든 씨앗에 같은 사본을 준다. 서로 다른 체결 씨앗은 계좌와 체결 난수를 독립적으로 유지하며, 별도 프로세스로 나누어 돌린 뒤 원래 씨앗 순서로 합친다. 폐지 검사와 상세 거래 기록은 첫 씨앗을 사용한다. 실행 속도를 검증할 때는 열린 구간의 일별 결과와 확인 판정을 함께 대조한다.

- **적기와 판정**: 1층과 같은 [run_counted](#913-확인-명령과-잠근-시험의-관문)다. 준비가 끝나면 적고, 재고, 후보의 날마다의 수익을 `returns/<후보 ID>.json`에 쓰고, 결과를 적는다. 그래서 어디서 죽어도 준비 앞이면 0번, 적은 뒤면 1번이다. 기록의 `portfolio`에 신청(종류, 이름, 전략, E, 나간 것, 운용 시도 번호, 예측의 실험 ID, `chosen_on`, `trial_count`, `provisional`)을 적는다. 분기의 셈과 후보 ID는 다시 부른 때의 E와 관계없다.
- **보이는 것** [PortfolioVerdict](../../../src/roboframework/experiments/portfolio_confirmation.py#PortfolioVerdict): 1층처럼 통과 여부, 지키지 못한 조건의 이름(`sharpe`, `m`, `quarters`, `years`, `account`, `delisting`, `stress`, 다시 보기의 `cost`), 잰 첫날과 날 수, 횟수뿐이다. 1년 기준으로 우연이 하나라도 지날 확률을 따로 산정하기 전에는 가능한 범위만 표시한다. 1.5~4.1%는 12.5의 판 2 모의에서 한 후보가 관문 5까지 지날 확률이다.
- **끝난 뒤**: [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)를 새로 하고(`trade_gate`), 통과했으면 [줄에 세운다](#58-탐색-자리)(`queued`). 둘 다 확인의 결과를 바꾸지 않고, 못 하면 `null`이나 거짓과 표준 오류의 까닭이다. 이미 확인한 후보로 다시 부르면 이 둘만 다시 하고 2로 끝난다.
- **판을 올리기 전에 줄에 선 후보**의 확인과 다시 보기는 줄에 적힌 판으로 읽는다. 새로 줄에 세울 때는 지금 판을 쓴다. 잠근 시험을 치르기 전인 후보의 표시와 필요한 승인은 유지한다.
- **다시 보기**(`--review`, [12.6](Portfolio.md#126-1층이-바뀌거나-아직-합격하지-못했을-때)): 1층의 예측이 바뀐 뒤, 시도 33으로 통과한 기록이 있는 예측을 쓰는 전략을 새 예측의 모델로 본다. 조건은 S > 0, ④, 견딤이고, 이미 운용 설정에 있는 전략이면 확인 구간의 날만으로 잰 관문 5(`cost`)를 더한다(그때 E에서 그 전략을 뺀다). 장부에 적되 세지 않고, 같은 전략과 같은 새 예측으로는 한 번만이다. 줄에 세우지 않는다.

### 9.18 2층의 잠근 시험과 비용 견딤

[Portfolio.md 12.3](Portfolio.md#123-관문)의 관문 4와 5다(M10-T3, 12.9의 단계 4). [portfolio_holdout](../../../src/roboframework/experiments/portfolio_holdout.py)에 있고 명령은 [6절](#6-명령줄)의 `holdout-portfolio`다. 가짜 시세로만 시험했고 실제 자료로는 돌리지 않았다.

- 거절, 먼저 적고 재기, 관문 5, 장부의 칸은 [1층의 잠근 시험](#920-1층의-잠근-시험과-비용-견딤)과 같은 코드([LockedRun](../../../src/roboframework/experiments/locked_run.py#LockedRun))다.
- **무엇을 재나.** 2층 확인 장부의 후보 ID 하나를 준다. 후보, 전략의 값, E는 **그 확인 기록에 적힌 것 그대로**다(12.8의 6: E는 확인을 신청한 날에 정하고 바꾸지 않는다). 경계는 명령이 도는 날의 [split_holdout](Backtest.md#61-홀드아웃-경계)이다.
- **관문 4**: 홀드아웃에서 ① S(씨앗 평균) > 0, ② `m₂ = (t_돈 + t_더함) ÷ 2` > 0. S와 `t_더함`은 [9.17](#917-2층의-확인-명령)과 같은 코드([PortfolioMeter](../../../src/roboframework/experiments/portfolio_confirmation.py#PortfolioMeter))로 후보를 혼자, E를 우리 계좌로 돌려 잰다. 견줄 기준은 돌리지 않는다.
- **관문 5**: 확인 구간의 날마다의 수익 파일과 방금 쓴 홀드아웃의 파일을 1층과 같은 [pooled_cost_gate](../../../src/roboframework/experiments/confirmation_run.py#pooled_cost_gate)로 모아 잰다(비용 1.5배). 관문 4를 지나지 못하면 재지 않는다(`cost`가 `null`).
- **어느 예측으로** ([12.6](Portfolio.md#126-1층이-바뀌거나-아직-합격하지-못했을-때)): `--allocation`의 운용 시도가 쓰는 예측이 1층을 지금 판으로 통과한 실험이면 1층이 바뀐 것이라 **그 예측**으로, 아니면 확인에 쓴 예측(시도 33)으로 시험한다. 다른 모델이면 거절한다. 새 예측일 때 예측을 쓰는 후보는 새 예측의 [다시 보기](#917-2층의-확인-명령)를 통과한 기록이 있어야 하고 관문 5의 확인 구간도 그 다시 보기의 수익이다. 예측을 쓰지 않는 후보는 처음 확인의 수익을 쓴다.
- **장부**는 1층, 3층과 함께 쓰는 [홀드아웃 장부](Backtest.md#71-시도-장부)이고 분기마다 모두 합쳐 `holdout_limit`(3)번이다. `experiment_id` 자리에 2층의 후보 ID를 쓴다. 후보 하나는 **분기가 바뀌어도 한 번만** 시험한다([require_not_tested](../../../src/roboframework/experiments/locked_run.py#require_not_tested)). 떨어진 후보를 분기마다 다시 보면 지날 때까지 되풀이하게 되기 때문이다.
- **적기 전에 거절하는 것**(세지 않음): 관문 2·3을 지금 판으로 통과한 확인 기록이 없음(다시 보기만 있는 것도), 이미 시험한 후보, 확인 때와 다른 연구 설정, 맞지 않는 모델(위, 열린 구간 뒤를 배움), 확인 뒤에 바뀐 전략의 규칙, 끝난 뒤 결과를 탐색 자리에 옮길 수 없음(아래), 확인 구간의 수익 파일이 없거나 깨짐(관문 5를 잴 수 없음), 기록이 하나도 없는 장부의 폴더(`--new-ledger`를 줄 때만 씀), 분기의 한도, 쓸 수 없는 폴더, 같은 후보의 시험이 다른 프로세스에서 돌고 있음, 준비의 실패, 준비하는 사이 바뀐 분기.
  - **옮길 수 있는지는 미리 해 본다**([require_line](../../../src/roboframework/experiments/exploration_run.py#require_line)). 지난 결과와 떨어진 결과를 저마다 탐색 자리에 옮긴 장부를 끝난 뒤와 같은 코드로 만들어, 쓰고 다시 읽을 수 있는지 본다. 적지는 않는다. 그래서 확인이나 다시 보기의 기록에 칸이 없거나 형식이 틀림, UTF-8로 쓸 수 없는 글(확인 기록의 어느 칸이든), 같은 이름의 다른 후보가 줄이나 자리에 있음, 탐색 자리에는 그 이름의 시험 결과가 있는데 홀드아웃 장부에는 없음(다른 폴더를 준 때), 쓸 수 없는 폴더를 모두 세기 앞에 안다.
- **차례**([run_recorded](../../../src/roboframework/experiments/counted_run.py#run_recorded), 확인과 같은 코드): 새 프로세스의 **준비**([prepare_locked](../../../src/roboframework/experiments/portfolio_holdout.py#prepare_locked))는 시세와 모델을 열고 거래일, 전략의 창, 지수의 종가가 있는지만 본다. 홀드아웃의 날을 예측하지도 돌리지도 않는다. 그다음 **장부에 적고**, 재고([measure_locked](../../../src/roboframework/experiments/portfolio_holdout.py#measure_locked)), 날마다의 수익을 쓰고, 두 관문을 판정해 결과를 적는다. 어디서 죽어도 준비까지는 0번, 적은 뒤에는 1번이다. 적은 뒤의 실패와 죽음은 지나지 못한 것이고 다시 시험하지 않는다.
- **적는 것**: `passed`는 1층처럼 관문 4의 결과이고, `measures`에 층(`layer` 2), 이름, 예측의 실험 ID, 관문 5에 쓴 확인의 ID(`confirmed_with`), 모델의 해시, 기준 판, `provisional`, 관문 4의 값(`holdout`), 관문 5의 값(`cost`), 지키지 못한 조건의 이름(`failed_conditions`), 판정한 날(`judged_on`)이 있다. 2층 합격은 `failed_conditions`가 빈 것이다.
- **보이는 것** [PortfolioHoldoutVerdict](../../../src/roboframework/experiments/portfolio_holdout.py#PortfolioHoldoutVerdict): 후보 ID, 이름, 결과(`passed`, `failed`), 잰 첫날과 날 수, 두 관문의 통과 여부, 지키지 못한 조건의 이름(`sharpe`, `m`, `cost`), 장부의 전체 횟수(`holdout_count`), [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)(`trade_gate`), 탐색 자리에서의 지금(`slot`)뿐이다. 값은 장부와 수익 파일에만 있고, 실패의 까닭도 장부에만 적는다.
- **끝난 뒤** [탐색 자리](#58-탐색-자리)를 고친다(`slot`: `waiting` 줄에 있음, `removed` 줄에 없음, `testing` 시험 중, `kept` 남기로 한 뒤). 장부를 다시 읽어 옮기므로([read_tested](../../../src/roboframework/experiments/locked_run.py#read_tested)), 그 앞에 죽었으면 같은 명령을 다시 부르면 다시 재지 않고 이것만 하고 2로 끝난다. 끝나지 않은 기록은 시험이 도는 동안 쥐는 잠금 파일([hold_test](../../../src/roboframework/experiments/locked_run.py#hold_test))로 죽은 것과 도는 것을 가른다. `--accept-provisional`로 이미 들어온 후보가 떨어지면 자리는 그대로 두고 표준 오류로 알린다. 매일의 모의투자를 바꾸는 일은 사람이 `exploration withdraw`로 한다. 그 후보는 `settle`이 남기지 않고, `exploration show`의 `rejected`(이름과 까닭)에 뺄 때까지 보인다. 남기로 한 뒤에 떨어진 것은 `withdraw`로 뺄 수 없어 새 운용 시도로 뺀다.
- **배포의 차례.** 줄에 `accepted`나 `rejected`가 적히면 그것을 모르는 옛 이미지의 목표 컨테이너는 `exploration.json`을 읽지 못해 목표를 `no_policy`로 거부한다. 그래서 **목표 컨테이너를 새 이미지로 먼저 올린 뒤** `holdout-portfolio`를 돌린다.

### 9.19 새어 나간 횟수의 장부와 확인 명령의 시간

확인의 결과는 에이전트에게 보이지 않지만, 합격하면 무엇인가 바뀌고 떨어지면 조용해서 조금씩 짐작할 수 있다. 그래서 확인을 한 번 돌릴 때마다 한 번으로 세어 적고, **10번**에서 사람에게 알린다(R78의 추천 값, EngineEvolution.md 3.4). 알리기만 하고 확인을 막지 않는다.

**장부**([leak_ledger](../../../src/roboframework/experiments/leak_ledger.py))는 1층 확인 장부의 폴더에 둔다. 에이전트에게 주지 않는 자리가 이미 그곳이다.

- `leaks.jsonl`([LEAKS_FILE](../../../src/roboframework/experiments/confirmation.py#LEAKS_FILE)): 한 줄이 `{"day": "<한국 날짜>", "key": "<열쇠>"}`다. 있는 줄은 고치거나 지우지 않고 없는 열쇠만 더한다. 그래서 몇 번 돌려도 같고, 이 파일이 없던 때의 확인도 다음에 돌릴 때 채워진다. 바꿔치기로 쓰므로 도중에 죽어도 앞의 것 아니면 새것이다. 폴더의 잠금을 쥐고 쓴다.

| 열쇠 | 줄이 생기는 것 | `day` |
| --- | --- | --- |
| `confirmation:<층>:<후보 ID>` | 두 층의 확인 장부의 기록마다. 떨어진 것, 오류, 끝나지 않은 것, 2층의 다시 보기도 같은 구간을 본 것이라 한 번이다. 합격 뒤 바뀐 것은 따로 세지 않는다 | 확인을 시작한 날 |
| `after_review:experiment:<실험 ID>`, `after_review:prompt:<판>` | 확인이나 잠근 시험을 한 번이라도 한 **뒤에** 사람이 쓴 것이 에이전트의 보기(`bases`)나 판에 처음 든 것 | 처음 든 날 |
| `seat:<후보 ID>:<날>` | [탐색 자리](#58-탐색-자리)에서 나간 것(`untested`, `dropped`, `withdrawn`) | 나간 날 |

- **`after_review`는 코드가 붙인다**([leak_lines](../../../src/roboframework/experiments/leak_ledger.py#leak_lines)). 설계의 "세 장부(1층·2층 확인, 홀드아웃)의 가장 늦은 기록보다 뒤"를 **만든 때**에 견준다. 곧 만든 때에 장부에 기록이 하나라도 있었으면 붙는다. 돌리는 때의 가장 늦은 기록과 견주면 그 뒤에 확인이 하나 더 생겼을 때 붙을 것이 빠져, 언제 돌렸는지에 따라 달라진다. 사람의 실험은 그 실험 ID의 첫 시도가 에이전트(`agent.…`)나 숙제(`homework`)의 것이 아닌 것이고, 만든 때는 그 시도를 시작한 때다. 판은 날짜만 있으므로 첫 기록과 같은 날이면 붙인다. 사람이 쓴 카드는 지금 없어 세지 않는다.
- **에이전트 쪽이 남길 것**(engine). `<에이전트 폴더>/runs/model/shown.jsonl`([SHOWN_FILE](../../../src/roboframework/experiments/leak_ledger.py#SHOWN_FILE))에 회차마다 한 줄을 더한다: `{"at": "<시간대가 있는 시각>", "bases": ["<실험 ID>", …], "prompt": {"version": 1, "written_at": "2026-12-26"}}`. 아직 없으면 `after_review`는 0이 아니라 "재지 못함"이다. 쓰다 만 마지막 줄은 건너뛰고, 그 밖의 틀린 줄이나 시도 기록에 없는 실험 ID는 오류다.
- `leaks_summary.json`([LEAKS_SUMMARY_FILE](../../../src/roboframework/experiments/confirmation.py#LEAKS_SUMMARY_FILE)): engine의 주간 요약이 읽는 파일이다. **수만 있다.** 후보의 이름, 값, 합격은 없다.

```json
{"after_review": 2, "confirmations": 11, "format": "roboframework.leaks-summary", "format_version": 1, "threshold": 10}
```

  `confirmations`는 `confirmation:` 줄의 수이고, 이것이 `threshold` 이상이면 알린다. `after_review`는 그 줄의 수이고, 한 번도 재지 못했으면 `null`이다. `seat` 줄은 요약에 넣지 않는다. 탐색 자리에 섰다는 것이 합격했다는 말이기 때문이다. 문턱과 견주는 것은 `confirmations`뿐이다.

- **언제 적나.** `confirm`과 `confirm-portfolio`가 장부에 적은 뒤(떨어짐, 실패, 이미 확인한 후보라고 답할 때도) 확인의 줄을 더한다. 이때 죽거나 못 적으면 표준 오류에 한 줄로 알리고 확인의 결과는 바꾸지 않으며, 다음에 돌릴 때 채워진다. `confirm`은 `--portfolio-confirmation-dir`을 줄 때만 2층의 줄도 본다. 문턱에 이르렀으면 표준 오류에 알린다. `after_review`와 `seat`의 줄은 사람이 명령 `leak-ledger`로 더한다. 준 폴더의 것만 본다. **`--holdout-dir` 없이 돌리면 `after_review`가 실제보다 적을 수 있다.** 잠근 시험이 첫 확인보다 먼저였으면 그 사이에 사람이 쓴 것이 붙지 않기 때문이다. 명령이 표준 오류에 그렇게 알리고 0으로 끝나며, 다음에 그 폴더를 주어 돌리면 빠진 줄이 채워진다. 장부를 읽을 수 없거나 있는 `leaks.jsonl`이 깨졌으면 아무것도 쓰지 않고 2다.
- **다른 곳이 두 파일을 보는 법.** 확인 장부는 두 이름과 그 `.tmp`를 아는 파일로 받고 확인으로 세지 않는다. 표시(9.16), 1층의 합격을 읽는 2층의 확인과 잠근 시험은 모두 그 장부로 읽는다. 에이전트의 회차는 64자리 16진수 이름만 본다. 홀드아웃 장부, 후보의 수익 폴더, 2층 확인 장부의 폴더에는 이 파일이 없다.
- **옛 코드가 이 폴더를 읽으면.** 두 파일을 모르는 코드의 `confirm`, `confirm-portfolio`, `holdout-portfolio`는 `leaks_summary.json`을 깨진 기록으로 보아 세지 않고 2로 거절한다. 옛 `confirm`이 "이미 확인한 후보"라고 답하는 길에서 표시를 새로 하면 `trade_gate.json`을 **지운다**(강화학습이 닫힌다). 통과로 잘못 보는 길은 없다. 새 코드로 같은 확인 명령을 다시 부르면 표시가 돌아온다. 기록의 수만 세는 옛 코드는 하나를 더 센다. 그래서 이 명령들을 도는 이미지가 있으면 먼저 새 코드로 올린다.

**확인 명령을 시작하지 않는 시간**([agent_window](../../../src/roboframework/experiments/agent_window.py)). `confirm`, `holdout-prediction`, `confirm-portfolio`, `holdout-portfolio`는 모델 에이전트의 계산 창(개장일 21:00~다음 날 01:00, 휴장일 10:00~22:00)에 시작하지 않는다. 창에 돌리면 그날 돈 실험의 수가 줄어 확인을 돌렸다는 것이 드러난다. 거절은 세지 않고 2다.

- 창은 engine의 `agents/schedule.py`의 `compute_window`로 셈한다(EngineAgents.md 16.6). 시각을 여기에 적지 않고, `agents.toml`이 창을 줄였으면 준 창이다.
- **꺼져 있으면 막지 않는다.** 에이전트 폴더는 `--agents-dir`, 없으면 `ROBOFRAMEWORK_AGENTS_DIR`이다. 그 폴더의 `agents.toml`에서 `model_agent`가 꺼져 있으면(파일이 없으면 처음 값이라 꺼짐) 언제나 시작한다.
- **켜졌는지 모르면 켜진 것으로 본다.** 폴더를 주지 않았거나, 없는 폴더이거나, `agents.toml`이 깨졌으면 창 안에서는 거절하고 까닭과 `--agents-dir`을 말한다. 창 밖이면 그냥 시작한다. 확인은 되돌릴 수 없어, 꺼짐을 밝히는 쪽이 싸다.
- 휴장일은 `--market-holidays`, 없으면 `ROBOFRAMEWORK_MARKET_HOLIDAYS`의 파일이다. 파일을 정하지 않았거나 파일에 그해가 없으면, 그해의 평일은 개장일의 창과 휴장일의 창을 모두 창으로 본다. **정한 파일이 없거나 깨졌으면 창 밖에서도 거절한다**(세지 않고 2). 창을 셈할 수 없는데 시작하면 되돌릴 수 없기 때문이다. 에이전트가 꺼져 있으면 이 파일을 읽지 않으므로 막지 않는다.
- 창 밖이지만 끝날 어림([ESTIMATED_TIME](../../../src/roboframework/experiments/agent_window.py#ESTIMATED_TIME): 1층의 확인 90분, 2층의 확인 60분, 두 층의 잠근 시험 30분. 실제 자료로 재지 않은 어림이다)이 창에 걸치면 그렇다고 표준 오류에 말하고 시작한다.
- 이미 확인했거나 시험한 후보라고 답하는 길은 재지 않으므로 창 안에서도 된다.

### 9.20 1층의 잠근 시험과 비용 견딤

[EngineEvolution.md](EngineEvolution.md) 7.3의 1층의 끝맺음이다(M6-T3). 1층의 확인을 지난 후보 하나를 홀드아웃에서 한 번 재어 관문 4와 5([9.3](#93-관문))를 판정하고, 시도 33을 바꾸는 조건([9.5](#95-견줄-대상))도 함께 본다. [prediction_holdout](../../../src/roboframework/experiments/prediction_holdout.py)에 있고 명령은 [6절](#6-명령줄)의 `holdout-prediction`이다. 가짜 시세로만 시험했고 실제 자료로는 돌리지 않았다.

- **2층과 함께 쓰는 것**: [locked_run](../../../src/roboframework/experiments/locked_run.py)의 [LockedRun](../../../src/roboframework/experiments/locked_run.py#LockedRun). 적기 전의 거절, 잠금 파일, 새 프로세스의 준비, 먼저 적고 재기, 수익 파일, 관문 5, 장부에 적는 칸이 두 층에 같다. 층마다 다른 것은 확인 기록과 모델의 검사, 재는 것, 관문 4의 값이다.
- **무엇을 재나.** 확인한 **그 저장 모델**([9.2](#92-구간과-쓰임))이다. 폴더의 해시가 확인 기록과 다르면 거절한다. 후보 ID는 모델의 실험에서 나온다([confirmation_candidate](../../../src/roboframework/experiments/confirmation_run.py#confirmation_candidate)).
- **관문 4**: S(씨앗 평균) > 0, `m` > 0. 값은 [holdout_gate_judge](../../../src/roboframework/experiments/confirmation_run.py#holdout_gate_judge)의 것이고 IC의 정답은 홀드아웃 안에서 나오는 날만 쓴다. **관문 5**: [pooled_cost_gate](../../../src/roboframework/experiments/confirmation_run.py#pooled_cost_gate). 관문 4를 지나지 못하면 재지 않는다.
- **시도 33과의 차이는 늘 잰다.** `--incumbent`(시도 33의 저장 모델)는 꼭 있어야 하고, 시도 기록의 33과 실험 ID가 같아야 한다. 확인 때 33을 함께 쟀으면 그때의 모델과 해시도 같아야 한다(두 구간의 차이가 같은 모델의 것이어야 한다). 홀드아웃에서 날마다의 시장 영향을 뺀 수익의 차이(후보 − 33)의 평균과 깎은 t값을, 후보가 떨어져도 장부에 적는다. 후보를 먼저 재어 수익 파일을 쓰고 두 관문을 판정한 뒤에 33을 잰다. 그래서 33을 재다 실패하거나, 새 프로세스가 죽거나, Ctrl+C로 멈춰도 후보의 판정은 장부에 남고, 까닭을 `incumbent.error`에 적고, 바꾸는 조건은 지키지 못한 것으로 본다. 33을 다시 재지는 않는다. 명령을 돌린 프로세스 자체가 그 사이에 강제로 끝나면(kill -9, 정전) 수익 파일만 남고 기록은 끝나지 않은 한 번이다.
- **바꾸는 조건** [replacement_failures](../../../src/roboframework/experiments/acceptance.py#replacement_failures): 확인의 차이의 t ≥ 1(`confirmation_difference`), 잠근 시험의 차이의 평균 ≥ 0(`holdout_difference`). 재지 않은 값은 지키지 못한 것이다. 확인은 한 번뿐이라 그때 33과 견주지 않으면 자격을 얻을 길이 없다. 그래서 `confirm`은 `--incumbent`를 꼭 받는다.
- **모의 계좌에 들어갈 자격**(`eligible`)은 [may_enter](../../../src/roboframework/experiments/acceptance.py#may_enter) **한 곳**에서 정한다. 지금은 1층 합격이고 바꾸는 조건도 지킨 것이다(S68). 사용자가 합격만으로 충분하다고 답하면 이 함수만 고친다. 장부에는 자격을 적지 않고 재료(합격, 두 차이, 지키지 못한 조건)만 적으므로, 이미 시험한 후보도 다시 재지 않고 새 규칙으로 읽을 수 있다. 자격은 1층 합격이나 강화학습의 표시를 바꾸지 않는다.
- **적기 전에 거절하는 것**(세지 않음): 이미 시험한 후보(옛 평가로 홀드아웃을 본 실험도), 확인 기록이 없거나 지금 판으로 통과하지 못함, 확인 때와 다른 연구 설정이나 모델, 시도 33 자신이 후보임, 맞지 않는 시도 33, 열린 구간 뒤를 배운 모델, 그리고 [9.18](#918-2층의-잠근-시험과-비용-견딤)과 같은 것(확인의 수익 파일, 기록이 없는 장부, 분기의 한도, 쓸 수 없는 폴더, 돌고 있는 시험, 준비의 실패, 바뀐 분기).
- **준비**([prepare_prediction](../../../src/roboframework/experiments/prediction_holdout.py#prepare_prediction))는 홀드아웃의 날을 예측하지 않는다. 두 모델을 열어 거래일, 통계량의 창, 지수의 종가를 보고, 열린 구간의 마지막 날 하루를 예측해 모델이 도는지만 본다. 홀드아웃 안에서 정답이 나오는 날이 하루도 없으면 여기서 거절한다(세지 않음). 그다음 장부에 적고 [measure_prediction](../../../src/roboframework/experiments/prediction_holdout.py#measure_prediction)이 후보를, [measure_incumbent](../../../src/roboframework/experiments/prediction_holdout.py#measure_incumbent)가 33을 잰다.
- **읽는 사이에 바뀐 폴더.** 새 프로세스가 두 모델을 읽은 뒤 폴더의 해시를 다시 본다. 부른 쪽이 검사한 것과 하나라도 다르면 장부에 적기 앞이므로 거절한다(세지 않음). 장부에 적을 해시와 다른 모델을 재지 않기 위해서다. 적은 뒤에는 이미 읽은 모델로 재므로 폴더가 바뀌어도 결과가 달라지지 않고, 그 뒤에 드러난 실패만 한 번으로 센다.
- **적는 것**은 9.18과 같은 칸에 `layer` 1, 그리고 `incumbent`(실험 ID, 모델의 해시, `sharpe`, `difference_mean`, `difference_t`, 확인의 `confirmation_t`, `error`)와 `replacement`(`passed`, `failed_conditions`)다. 1층 합격은 2층처럼 `failed_conditions`가 빈 것이고, 바꾸는 조건은 거기에 넣지 않는다.
- **보이는 것** [PredictionHoldoutVerdict](../../../src/roboframework/experiments/prediction_holdout.py#PredictionHoldoutVerdict): 후보 ID, 결과(`passed`, `failed`), 잰 첫날과 날 수, 두 관문의 통과 여부와 지키지 못한 조건의 이름(`sharpe`, `m`, `cost`), 장부의 전체 횟수, `replacement`(통과 여부와 조건의 이름. 합격하지 못했으면 `null`), `eligible`, [강화학습의 표시](#916-강화학습을-시작해도-되는지의-표시)(`trade_gate`)뿐이다. 모델 관리 자료([5.7](#57-모델-관리-화면이-읽을-자료))도 이 시험의 성적을 내지 않는다.
- 합격해도 아무것도 저절로 바뀌지 않는다. [모든 날로 다시 배우기](#562-모든-날로-다시-배운-모델)와 1층의 번호를 바꾸는 일은 사람이 `targets`의 인자로 한다. 합격했지만 자격이 없는 후보는 다시 시험하지 않는다.

### 9.11 출처

- Bailey, López de Prado (2014), The Deflated Sharpe Ratio. <https://papers.ssrn.com/abstract=2460551>
- Bailey, Borwein, López de Prado, Zhu (2017), The Probability of Backtest Overfitting. <https://papers.ssrn.com/abstract=2326253>
- Harvey, Liu, Zhu (2016), …and the Cross-Section of Expected Returns, Review of Financial Studies 29(1). <https://doi.org/10.1093/rfs/hhv059>
- Novy-Marx, Velikov (2016), A Taxonomy of Anomalies and Their Trading Costs, Review of Financial Studies 29(1). <https://doi.org/10.1093/rfs/hhv063>
- McLean, Pontiff (2016), Does Academic Research Destroy Stock Return Predictability?, Journal of Finance 71(1). 표본 밖에서 26%, 발표 뒤 58% 줄었다. <https://doi.org/10.1111/jofi.12365>
- Holm (1979), A Simple Sequentially Rejective Multiple Test Procedure, Scandinavian Journal of Statistics 6(2). <https://www.jstor.org/stable/4615733>
- Newey, West (1987), A Simple, Positive Semi-Definite, Heteroskedasticity and Autocorrelation Consistent Covariance Matrix, Econometrica 55(3). <https://doi.org/10.2307/1913610>
- Grinold (1989), The Fundamental Law of Active Management, Journal of Portfolio Management 15(3). <https://doi.org/10.3905/jpm.1989.409211>
- 2019-06-03의 증권거래세 인하(코스피 0.15%→0.10%, 농어촌특별세 0.15% 그대로, 코스닥 0.30%→0.25%): PwC 삼일 코멘터리 2019년 6월. <https://www.pwc.com/kr/ko/publications/samil-commentary/samilcommentary_jun2019_kr.pdf>
- 공매도 금지와 재개(2020-03 전면 금지, 2021-05 코스피200·코스닥150만 허용, 2023-11-06 전면 금지, 2025-03-31 전면 재개): 경향신문 2025-02-24 <https://www.khan.co.kr/article/202502241631011>, 금융위원회 보도자료 <https://www.fsc.go.kr/po010101/84216?curPage=51>
- 가격제한폭 ±30% 확대(2015-06-15): 이투데이 <https://www.etoday.co.kr/news/view/1127429>
- 안의 자료: [공개 알파 목록 1.4, C2](../../../reference/research/공개알파목록.md#14-worldquant-brain의-평가-기준), [상장폐지 손실의 조사](../../../reference/research/상장폐지손실조사.md), [투자 모델 설계 11.7, 13, 16](Models.md#117-시도-기록과-결과).
