// 모델 관리 화면의 글과 셈을 검사한다. 수익률이 기간과 견준 값 없이 나오지 않음, 상태, 홀드아웃, 설정 불일치.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { describe, expect, it } from "vitest";

import type { AttemptDetail, AttemptItem, HoldoutInfo } from "../../../../src/desktop/main/contract";
import {
  attemptSortKey,
  chosenWhy,
  nextAttemptSort,
  sortAttempts,
  currentView,
  EARLY_DATA_UNREADABLE,
  EARLY_DATA_WARNING,
  earlyDataLines,
  SURVIVORS_WARNING,
  foldRows,
  formatRate,
  holdoutDetail,
  holdoutLabel,
  itemReturn,
  formatDrawdown,
  formatNumber,
  formatShare,
  engineText,
  kindLabel,
  metricGroups,
  metricLines,
  modelFailure,
  modelLabel,
  multipleTestingLine,
  referenceLines,
  readableItems,
  referenceRows,
  returnLine,
  rewardLine,
  scoreLine,
  statusLabel,
  strategyLabel,
  strategyLines,
  targetsReason,
  unreadNote,
  utilityLine,
} from "../../../../src/desktop/renderer/models";
import {
  ALLOCATION_DETAIL,
  ALLOCATION_ENTRY,
  CURRENT_NO_FOLDER,
  CURRENT_WITH_ALLOCATION,
  EXPERIMENT_DETAIL,
  STRATEGY_DETAIL,
  STRATEGY_ENTRY,
} from "./catalogOutput";

const FIGURE = { value: 0.118, start: "2023-01-02", end: "2025-05-22", after_costs: true, benchmark: { name: "KOSPI", value: 0.083 } };

describe("returnLine", () => {
  it("수익률을 기간, 비용, 같은 기간의 지수와 한 줄로 보인다", () => {
    expect(returnLine(FIGURE)).toBe("+11.8% (2023-01-02~2025-05-22, 비용 뺌) · 같은 기간 KOSPI +8.3%");
    expect(returnLine({ ...FIGURE, value: "-0.05", after_costs: false })).toBe(
      "−5.0% (2023-01-02~2025-05-22, 비용 빼기 전) · 같은 기간 KOSPI +8.3%",
    );
    expect(returnLine({ ...FIGURE, after_costs: null })).toContain("비용 모름");
  });

  it("기간이나 견준 지수가 없으면 숫자를 보이지 않는다", () => {
    for (const figure of [
      { ...FIGURE, start: null },
      { ...FIGURE, end: undefined },
      { ...FIGURE, benchmark: null },
      { value: 0.2, start: "2023-01-02", end: "2025-05-22", after_costs: true },
    ]) {
      const line = returnLine(figure);
      expect(line).toBe("수익률을 보이지 않음(기간이나 견준 지수를 모름)");
      expect(line).not.toMatch(/\d+\.\d%/);
    }
    expect(returnLine(null)).toBe("—");
    expect(returnLine({ ...FIGURE, value: null })).toBe("—");
  });

  it("운용 시도의 net_return은 비용과 무위험 수익률을 뺀 하루 평균으로 보이고 숨기지 않는다", () => {
    const net = {
      mean: 0.00034,
      error: 0.00012,
      deflated: 0.00018,
      unit: "return",
      per: "day",
      start: "2023-01-02",
      end: "2025-05-22",
      after_costs: true,
      benchmark: { name: "risk_free", already_subtracted: true },
    };
    expect(returnLine(net)).toBe("비용과 무위험 수익률을 뺀 하루 평균 +0.034% ± 0.012% (2023-01-02~2025-05-22)");
    // 기간이 없으면 여전히 숫자를 보이지 않는다.
    expect(returnLine({ ...net, start: null })).toBe("수익률을 보이지 않음(기간이나 견준 지수를 모름)");
  });

  it("비교 지수 값이 없으면 모른다고 까닭과 함께 적는다", () => {
    expect(returnLine({ ...FIGURE, benchmark: { name: "KOSPI", value: null, why: "장부에 없다" } })).toBe(
      "+11.8% (2023-01-02~2025-05-22, 비용 뺌) · 같은 기간 KOSPI 모름(장부에 없다)",
    );
  });

  it("reward는 효용이라 %로 보이지 않고 수익률 칸에 넣지 않는다", () => {
    const reward = { mean: 0.0002, error: 0.0001, deflated: 0.00011, unit: "utility", per: "day", start: "2023-01-02", end: "2025-05-22" };
    expect(utilityLine(reward)).toBe("보상(효용, 수익률 아님) 하루 평균 0.00020 ± 0.00010, 시도 수로 깎으면 0.00011 (2023-01-02~2025-05-22)");
    expect(utilityLine(reward)).not.toContain("%");
    const item: AttemptItem = {
      number: 3,
      kind: "allocation",
      status: "succeeded",
      validation: {
        start: "2023-01-02",
        end: "2025-05-22",
        day_count: 580,
        reward,
        net_return: { mean: 0.00034, error: 0.00012, unit: "return", per: "day", after_costs: true, benchmark: { name: "risk_free", already_subtracted: true } },
      },
    };
    expect(scoreLine(item)).toBe("580일, 비용과 무위험 수익률을 뺀 하루 평균 +0.034% ± 0.012% (2023-01-02~2025-05-22)");
    expect(scoreLine(item)).not.toContain("보상");
    expect(itemReturn(item)).toBe("—");
    expect(rewardLine(item)).toContain("보상(효용, 수익률 아님)");
    expect(rewardLine({ ...item, kind: "experiment" })).toBeNull();
  });
});

describe("시도의 글", () => {
  const experiment: AttemptItem = {
    number: 33,
    kind: "experiment",
    status: "succeeded",
    model: { architecture: "lightgbm", target: "return_20d", features: ["a", "b"], calibrated: true },
    validation: { adjusted_sharpe: 0.63, sample_count: 4, spread: null, total_return: FIGURE },
  };

  it("상태와 종류마다 이름이 있다", () => {
    expect(["succeeded", "failed", "unfinished", "broken", "other"].map(statusLabel)).toEqual([
      "성공",
      "실패",
      "끝나지 않음",
      "깨진 기록",
      "other",
    ]);
    expect(["experiment", "combination", "strategy", "allocation", undefined].map(kindLabel)).toEqual([
      "실험",
      "합친 것",
      "전략 시도",
      "운용 시도",
      "—",
    ]);
  });

  it("운용 시도의 구간별 rewards와 baselines에 시험 기간과 하루 평균을 적는다", () => {
    const window = { start: "2024-01-02", end: "2025-05-22" };
    const pair = {
      reward: { mean: 0.0002, error: 0.0001, deflated: null, unit: "utility", per: "day", ...window },
      net_return: { mean: 0.0003, error: 0.0001, deflated: null, unit: "return", per: "day", ...window, after_costs: true, benchmark: { name: "risk_free", already_subtracted: true } },
    };
    const detail: AttemptDetail = {
      number: 3,
      kind: "allocation",
      status: "succeeded",
      folds: [{ training: { start: "2016-01-04", end: "2022-12-29" }, validation: { start: "2023-01-02", end: "2023-12-28" }, test: window, rewards: { grpo: pair } }],
      references: { equal_weight: pair },
    };
    const [row] = foldRows(detail);
    expect(row.extra).toBe("시험 기간(2024-01-02~2025-05-22)의 하루 평균");
    expect(row.result).toBe(
      "GRPO 정책: 비용과 무위험 수익률을 뺀 하루 평균 +0.030% ± 0.010% (2024-01-02~2025-05-22) / 보상(효용, 수익률 아님) 하루 평균 0.00020 ± 0.00010 (2024-01-02~2025-05-22)",
    );
    expect(referenceLines(detail.references)[0]).toContain("같은 비중: 비용과 무위험 수익률을 뺀 하루 평균 +0.030%");
  });

  it("모델과 성적을 표본 수, 퍼짐과 함께 보인다", () => {
    expect(modelLabel(experiment)).toBe("lightgbm → return_20d, 특성 2개, 보정함");
    expect(modelLabel({ number: 35, status: "unfinished", kind: "combination", model: { members: [31, 33] } })).toBe("합침: 31번, 33번");
    expect(modelLabel({ number: 3, status: "succeeded", kind: "allocation", model: { rule: "grpo", rules_version: 2, predictions: 33 } })).toBe(
      "GRPO 정책 판 2 · 예측 33번",
    );
    expect(modelLabel({ number: 5, status: "succeeded", kind: "allocation", model: { rule: "grpo", rules_version: 2, predictions: [31, 33] } })).toBe(
      "GRPO 정책 판 2 · 예측 31·33번",
    );
    expect(scoreLine(experiment)).toBe("조정 샤프 0.63 (고른 횟수 4, 씨앗 하나라 퍼짐을 모름)");
    expect(itemReturn(experiment)).toContain("같은 기간 KOSPI");
    expect(scoreLine({ ...experiment, validation: null })).toBe("매매할 수 없는 예측(성적 없음)");
    expect(scoreLine({ ...experiment, status: "failed", validation: null })).toBe("—");
  });

  it("최종 시험 구간을 본 적 있음, 없음, 모름", () => {
    expect([true, false, null, undefined].map((seen) => holdoutLabel(seen))).toEqual([
      "최종 시험 구간을 본 적 있음",
      "최종 시험 구간을 본 적 없음",
      "최종 시험 구간을 본 적이 있는지 모름",
      "최종 시험 구간을 본 적이 있는지 모름",
    ]);
    expect(
      holdoutDetail({
        seen: true,
        evaluated: [
          {
            quarter: "2026Q3",
            passed: false,
            start: "2025-05-23",
            end: "2026-09-30",
            after_costs: true,
            benchmark: { name: "KOSPI", value: null, why: "장부에 없다" },
            metrics: { information_ratio: -0.12 },
          },
        ],
        incomplete_count: 1,
        ledger_broken_count: 2,
      }),
    ).toEqual([
      "최종 시험 구간을 본 적 있음",
      "2026Q3 분기에 평가함: 통과 못 함 (2025-05-23~2026-09-30, 비용 뺌) · KOSPI 수익률 모름(장부에 없다) · KOSPI와 견준 정보 비율 −0.12",
      "끝나지 않거나 실패한 평가 1번",
      "장부에서 읽지 못한 파일 2개",
    ]);
    expect(holdoutDetail(null)).toEqual(["최종 시험 구간을 본 적이 있는지 모름"]);
  });

  it("시도 횟수와 우연의 기준, 구간 성적, 견줄 기준", () => {
    const detail: AttemptDetail = {
      ...experiment,
      multiple_testing: { trial_count: 5, chance_threshold: 0.48, passes: true, broken_count: 1 },
      folds: [
        {
          training_start: "2016-01-04",
          training_end: "2022-12-29",
          validation_start: "2023-01-02",
          validation_end: "2023-09-27",
          total_return: { ...FIGURE, value: 0.03 },
          rank_correlation: 0.041,
          error_ratio: 0.97,
        },
      ],
      references: {
        kospi: { start: "2023-01-02", end: "2025-05-22", after_costs: false, metrics: { sharpe: 0.22, max_drawdown: -0.21 } },
        equal_weight: { start: "2023-01-02", end: "2025-05-22", after_costs: true, total_return: FIGURE, metrics: { sharpe: 0.18 } },
        low_volatility: { adjusted_sharpe: 0.3 },
      },
    };
    expect(multipleTestingLine(detail)).toBe("시도 5번 중 고름. 우연의 기준(조정 샤프) 0.48을 넘음 · 깨진 기록 1개는 시도 수에만 듦");
    expect(foldRows(detail)).toEqual([
      {
        period: "학습 2016-01-04~2022-12-29 · 검증 2023-01-02~2023-09-27",
        result: "+3.0% (2023-01-02~2025-05-22, 비용 뺌) · 같은 기간 KOSPI +8.3%",
        extra: "순위 상관 0.041, 오차 비율 0.970",
      },
    ]);
    expect(referenceLines(detail.references)).toEqual([
      "KOSPI 지수 (2023-01-02~2025-05-22, 비용 없음(지수라 비용과 배당이 없다)): 샤프 0.22, 최대 낙폭 −21.0%",
      "같은 비중 바구니 (2023-01-02~2025-05-22, 비용 뺌): 수익률 +11.8% · 같은 기간 KOSPI +8.3% · 샤프 0.18",
      "낮은 변동성 바구니: 기간을 몰라 지표를 보이지 않음",
    ]);
    // 기간(validation의 start~end)을 모르면 수익률을 보이지 않는다.
    expect(multipleTestingLine({ ...detail, multiple_testing: { allocation_count: 3, reward: 0.0001, net_return: null } })).toBe(
      "운용 시도 3번을 반영해 깎은 하루 평균: 기간을 몰라 보이지 않음",
    );
    expect(
      multipleTestingLine({
        ...detail,
        validation: { start: "2024-01-02", end: "2025-05-22" },
        multiple_testing: { allocation_count: null, reward: 0.0001, net_return: null },
      }),
    ).toBe("운용 시도 수(모름)를 반영해 깎은 하루 평균(2024-01-02~2025-05-22): 비용과 무위험 수익률을 뺀 수익률 —, 보상(효용) 0.00010");
    expect(multipleTestingLine({ ...detail, multiple_testing: null })).toBe("시도 횟수를 반영한 값이 없다.");
  });
});

describe("currentView", () => {
  it("설정과 목표 파일의 운용 시도가 다르면 알린다", () => {
    const view = currentView({
      targets_day: "2026-12-28",
      close_day: "2026-12-24",
      prediction: { number: 33, chosen_by: "ranking", ranking_quarter: "2026Q4", why: "the first of the ranking in 2026Q4", attempt: null },
      allocation: { trial: 3, why: "the allocation attempt set for the trading service", attempt: null },
      configured_allocation: 4,
      allocation_mismatch: true,
    });
    expect(view.prediction).toBe("예측 33번");
    expect(view.predictionWhy).toBe("2026Q4 분기 순위 1위");
    expect(view.allocation).toBe("운용 3번");
    expect(view.allocationState).toBe("used");
    expect(view.allocationWhy).toBe("매매 서비스 설정의 운용 시도");
    expect(view.allocationDeployment).toBeNull();
    expect(view.mismatch).toContain("설정의 운용 시도(4번)와 목표 파일의 운용 시도(3번)가 다르다");
    expect(view.day).toBe("2026-12-28 목표 파일(종가 2026-12-24)");
    expect(view.configuredNote).toBeNull();
  });

  it("사용자가 고른 예측은 그렇게 적는다", () => {
    expect(chosenWhy("user", null)).toBe("사용자가 고름");
    expect(chosenWhy("ranking", null)).toBe("분기 순위 1위");
    expect(chosenWhy(null, null)).toBeNull();
  });

  it("다시 배운 정책의 예측 선택과 배운 달·자료 끝·교체 시각을 표시한다", () => {
    const view = currentView({
      targets_day: "2027-01-04",
      prediction: { number: 33, chosen_by: "policy" },
      allocation: {
        source: "deployed", trial: 3, fold: null,
        deployed: { month: "2026-12", training_end: "2026-12-30", changed_at: "2026-12-31T15:05:00+00:00" },
      },
    });
    expect(view.predictionWhy).toBe("다시 배운 정책에 맞춰 고정된 예측 모델");
    expect(view.allocationState).toBe("used");
    expect(view.allocationWhy).toBe("다시 배운 정책");
    expect(view.allocationDeployment).toEqual({ month: "2026-12", trainingEnd: "2026-12-30", changedAt: "1월 1일 00:05" });
    expect(view.configuredNote).toBeNull();
    expect(view.mismatch).toBeNull();
  });

  it("다시 배운 정책은 같은 운용 시도 번호가 설정돼도 두 설정이 함께 있다고 알린다", () => {
    const view = currentView({
      targets_day: "2027-01-04",
      allocation: { source: "deployed", trial: 3, fold: null, deployed: { month: "2026-12" } },
      configured_allocation: 3,
      allocation_mismatch: true,
    });
    expect(view.mismatch).toBe("다시 배운 정책과 운용 시도 번호가 함께 설정됨");
    expect(view.allocationDeployment).toEqual({ month: "2026-12", trainingEnd: "모름", changedAt: "모름" });
  });

  it("목표 파일이 없으면 운용도 모름이고 까닭을 우리말로", () => {
    const view = currentView({ prediction: null, allocation: null, reason: "the targets folder is not known", allocation_mismatch: false });
    expect(view.prediction).toBe("모름");
    expect(view.allocationState).toBe("unknown");
    expect(view.allocation).toBe("모름(목표 파일이 없다)");
    expect(view.mismatch).toBeNull();
    expect(view.note).toBe("목표 폴더를 모른다(엔진에 목표 폴더 설정이 없다).");
    expect(targetsReason("no targets file in /srv/targets")).toBe("목표 파일이 아직 없다(/srv/targets).");
    expect(targetsReason("cannot read /srv/targets/2026-12-28.json: JSONDecodeError")).toBe(
      "목표 파일을 읽지 못했다(/srv/targets/2026-12-28.json): JSONDecodeError",
    );
    expect(currentView({ prediction: { number: 33, attempt: { number: 33, status: "broken" } } }).prediction).toBe("예측 33번 · 기록이 깨짐");
  });

  it("목표 파일에 운용이 없으면 쓰지 않음, 설정에만 있으면 설정에만 있음", () => {
    const base = { targets_day: "2026-12-28", close_day: "2026-12-24", prediction: { number: 33, chosen_by: "ranking", ranking_quarter: "2026Q4" } };
    const unused = currentView({ ...base, allocation: null, configured_allocation: null, allocation_mismatch: false });
    expect(unused.allocationState).toBe("unused");
    expect(unused.allocation).toContain("쓰지 않음");
    expect(unused.mismatch).toBeNull();
    const only = currentView({ ...base, allocation: null, configured_allocation: 3, allocation_mismatch: true });
    expect(only.allocationState).toBe("configured_only");
    expect(only.allocation).toContain("설정에만 있음");
    expect(only.mismatch).toContain("운용 시도(3번)가 목표 파일에 없다");
  });

  it("설정한 운용 번호를 모르면 견주지 못했다고 적는다", () => {
    const view = currentView({
      targets_day: "2026-12-28",
      prediction: { number: 33 },
      allocation: { trial: 3, attempt: null },
      configured_allocation: null,
      allocation_mismatch: false,
    });
    expect(view.allocationState).toBe("used");
    expect(view.configuredNote).toContain("설정한 운용 시도 번호를 모른다");
  });
});

describe("엔진의 모양이 틀렸을 때와 영어 글", () => {
  it("folds, evaluated, attempts가 배열이 아니거나 항목이 null이면 건너뛰고 센다", () => {
    expect(readableItems([{ a: 1 }, null, 3, { b: 2 }])).toEqual({ items: [{ a: 1 }, { b: 2 }], skipped: 2 });
    expect(readableItems("oops")).toEqual({ items: [], skipped: 1 });
    expect(readableItems(undefined)).toEqual({ items: [], skipped: 0 });
    expect(unreadNote(2)).toBe("읽지 못한 항목 2개(건너뜀)");
    expect(unreadNote(0)).toBeNull();
    const detail = { ...EXPERIMENT_DETAIL, folds: [null, ...(EXPERIMENT_DETAIL.folds ?? [])] } as unknown as AttemptDetail;
    expect(foldRows(detail)).toHaveLength(1);
    expect(foldRows({ ...EXPERIMENT_DETAIL, folds: "x" } as unknown as AttemptDetail)).toEqual([]);
    const holdout = {
      seen: true,
      evaluated: [null, { quarter: "2026Q3", passed: true, start: "a", end: "b", benchmark: { name: "KOSPI", value: null, why: 42 } }],
    } as unknown as HoldoutInfo;
    const lines = holdoutDetail(holdout);
    expect(lines[1]).toContain("KOSPI 수익률 모름(까닭 모름)");
    expect(lines).toContain("읽지 못한 평가 항목 1개(건너뜀)");
  });

  it("처음 보는 영어 까닭에는 엔진의 글이라고 붙이고, 빈칸이 있는 경로도 우리말로", () => {
    expect(engineText("something new happened")).toBe("엔진의 글: something new happened");
    expect(engineText("이미 우리말")).toBe("이미 우리말");
    expect(targetsReason("a brand new reason")).toBe("엔진의 글: a brand new reason");
    expect(targetsReason("cannot read /home/my user/targets/2026-12-28.json: JSONDecodeError: bad")).toBe(
      "목표 파일을 읽지 못했다(/home/my user/targets/2026-12-28.json): JSONDecodeError: bad",
    );
    expect(targetsReason("no targets file in /home/my user/targets")).toBe("목표 파일이 아직 없다(/home/my user/targets).");
    const odd = { ...EXPERIMENT_DETAIL.holdout, evaluated: [{ quarter: "Q", passed: false, benchmark: { name: "KOSPI", value: null, why: "brand new" } }] };
    expect(holdoutDetail(odd as HoldoutInfo)[1]).toContain("엔진의 글: brand new");
    expect(modelFailure("shutting_down")).toBe("엔진이 꺼지는 중이다. 엔진을 다시 띄운 뒤 다시 읽는다.");
  });

  it("전략 이름 넷을 우리말로, null 판과 null 수는 보이지 않는다", () => {
    expect(["market_wide", "low_volatility", "cost_aware_top_equal", "forecast_size", "new_one"].map(strategyLabel)).toEqual([
      "시장 전체",
      "낮은 변동성",
      "비용을 따진 상위 같은 비중",
      "예측 크기 비중",
      "new_one",
    ]);
    const item = { number: 9, kind: "allocation", status: "succeeded", model: { rule: "grpo", rules_version: null, predictions: 1 } } as AttemptItem;
    expect(modelLabel(item)).toBe("GRPO 정책 · 예측 1번");
    expect(modelLabel(item)).not.toContain("null");
  });
});

describe("실제 catalog 출력의 모양", () => {
  it("운용 시도: 빌려 온 예측 번호, 규칙 이름, 깎은 값, 최종 시험 구간", () => {
    expect(modelLabel(ALLOCATION_ENTRY as AttemptItem)).toBe("같은 비중 판 2 · 예측 1번");
    expect(scoreLine(ALLOCATION_ENTRY as AttemptItem)).toContain("140일, 비용과 무위험 수익률을 뺀 하루 평균 +0.050%");
    expect(holdoutLabel(true, ALLOCATION_ENTRY as AttemptItem)).toBe("예측 1번이 최종 시험 구간을 본 적 있음");
    expect(multipleTestingLine(ALLOCATION_DETAIL)).toBe(
      "운용 시도 1번을 반영해 깎은 하루 평균(2025-06-02~2025-12-30): 비용과 무위험 수익률을 뺀 수익률 +0.030%, 보상(효용) 0.00025",
    );
    const [row] = foldRows(ALLOCATION_DETAIL);
    expect(row.result).toContain("GRPO 정책: 비용과 무위험 수익률을 뺀 하루 평균 +0.040%");
    expect(referenceLines(ALLOCATION_DETAIL.references)[0]).toContain("B_hold: 비용과 무위험 수익률을 뺀 하루 평균 +0.020%");
  });

  it("전략 시도: 비교 기간과 전체의 전략, 지금 정책을 각각 한 줄로", () => {
    expect(modelLabel(STRATEGY_ENTRY as AttemptItem)).toBe("시장 전체 · 예측 1번");
    expect(scoreLine(STRATEGY_ENTRY as AttemptItem)).toBe("조정 샤프: 전략 0.50, 지금 정책 0.60");
    expect(itemReturn(STRATEGY_ENTRY as AttemptItem)).toContain("+12.0%");
    expect(strategyLines(STRATEGY_DETAIL.validation, "비교 기간")).toEqual([
      "비교 기간 전략: +12.0% (2025-01-02~2025-12-30, 비용 뺌) · 같은 기간 KOSPI +8.0% · 조정 샤프 0.50",
      "비교 기간 지금 정책: +12.0% (2025-01-02~2025-12-30, 비용 뺌) · 같은 기간 KOSPI +8.0% · 조정 샤프 0.60",
    ]);
    expect(strategyLines(STRATEGY_DETAIL.whole, "검증 구간 전체")).toHaveLength(2);
    expect(strategyLines({ start: "a", end: "b", strategy: null, policy: null }, "비교 기간")).toEqual([
      "비교 기간 전략: 성적 없음",
      "비교 기간 지금 정책: 성적 없음",
    ]);
    expect(multipleTestingLine(STRATEGY_DETAIL)).toBe("시도 3번 중 고름. 우연의 기준을 잴 수 없어 넘었는지 모름 · 깨진 기록 1개는 시도 수에만 듦");
    expect(holdoutLabel(false, STRATEGY_ENTRY as AttemptItem)).toBe("예측 1번이 최종 시험 구간을 본 적 없음");
  });

  it("실험: 견줄 기준의 metrics, 구간 날짜, 홀드아웃의 까닭과 지표", () => {
    expect(referenceLines(EXPERIMENT_DETAIL.references)).toEqual([
      "KOSPI 지수 (2025-01-02~2025-12-30, 비용 없음(지수라 비용과 배당이 없다)): 수익률 +8.0% · 샤프 0.50",
      "같은 비중 바구니 (2025-01-02~2025-12-30, 비용 뺌): 수익률 +10.0% · 같은 기간 KOSPI +8.0% · 샤프 0.40, 최대 낙폭 −20.0%",
    ]);
    expect(referenceLines(EXPERIMENT_DETAIL.references).join("")).not.toContain("비용 빼기 전");
    expect(foldRows(EXPERIMENT_DETAIL)[0].period).toBe("학습 2023-01-02~2024-06-28 · 검증 2024-12-02~2025-12-30");
    const lines = holdoutDetail(EXPERIMENT_DETAIL.holdout, EXPERIMENT_DETAIL);
    expect(lines.join("\n")).toContain("장부에 그 기간의 KOSPI 수익률이 없다");
    expect(lines.join("\n")).not.toMatch(/the ledger/);
  });

  it("지금 쓰는 모델과 목표 폴더를 모를 때", () => {
    const view = currentView(CURRENT_WITH_ALLOCATION);
    expect(view.predictionWhy).toBe("2026Q4 분기 순위 1위");
    expect(view.allocation).toBe("운용 1번 · 같은 비중 판 2 · 예측 1번");
    expect(JSON.stringify(view)).not.toMatch(/the |chosen by/);
    const none = currentView(CURRENT_NO_FOLDER);
    expect(none.allocationState).toBe("unknown");
    expect(none.note).toBe("목표 폴더를 모른다(엔진에 목표 폴더 설정이 없다).");
  });

  it("성과 지표의 우리말 이름", () => {
    expect(metricLines({ sharpe: 1, max_drawdown: -0.1, fitness: null, odd: 2 })).toEqual(["샤프 1.00", "최대 낙폭 −10.0%", "odd 2.00"]);
    expect(metricLines(null)).toEqual([]);
  });

  it("최대 낙폭은 양수로 와도 빼기, 회전율과 비중에는 +가 없고, 음수는 − 글자", () => {
    expect(formatDrawdown(0.146)).toBe("−14.6%");
    expect(formatDrawdown(-0.146)).toBe("−14.6%");
    expect(formatShare(0.4)).toBe("40.0%");
    expect(formatNumber(-0.12)).toBe("−0.12");
    expect(formatNumber(-0.001)).toBe("0.00");
    const groups = metricGroups({
      turnover: 0.4, max_weight: 0.08, max_drawdown: 0.146, sharpe: -0.3, information_ratio: -0.2, excess_correlation: -0.15,
      blocked_buy_count: 3, blocked_sell_count: 0, annual_return: -0.02, average_cash_ratio: 0.05, adjusted_sharpe: 0.1, new_metric: 1.5,
    });
    expect(groups.main).toEqual(["샤프 −0.30", "조정 샤프 0.10", "연 수익률 −2.0%", "최대 낙폭 −14.6%", "평균 현금 비중 5.0%", "이 실험과의 초과수익 상관(1에 가까우면 거의 같은 전략) −0.15"]);
    expect(groups.more).toEqual([
      "회전율 40.0%",
      "최대 비중 8.0%",
      "정보 비율 −0.20",
      "상한가 등으로 사지 못한 횟수 3",
      "하한가 등으로 팔지 못한 횟수 0",
      "new_metric 1.50",
    ]);
    expect(groups.more.join(" ")).not.toMatch(/blocked|excess_correlation|\+/);
    expect(groups.main.join(" ")).not.toContain("KOSPI와의 상관");
  });

  it("견줄 기준은 주요 지표 다섯만 한 줄에, 나머지는 접는 칸에", () => {
    const [row] = referenceRows({
      equal_weight: {
        start: "2025-01-02", end: "2025-12-30", after_costs: true,
        metrics: { sharpe: 0.4, max_drawdown: 0.146, turnover: 0.3, blocked_buy_count: 2 },
      },
    });
    expect(row.text).toBe("같은 비중 바구니 (2025-01-02~2025-12-30, 비용 뺌): 샤프 0.40, 최대 낙폭 −14.6%");
    expect(row.more).toEqual(["회전율 30.0%", "상한가 등으로 사지 못한 횟수 2"]);
  });
});

describe("modelFailure와 formatRate", () => {
  it("설정 없음과 모르는 code", () => {
    expect(modelFailure("not_configured")).toContain("실험 기록 폴더 설정이 없다");
    expect(modelFailure("weird")).toBe("모델 기록을 읽지 못했다(weird).");
    // 엔진 API 2.18의 code마다 우리말 글이 있다.
    for (const code of ["bad_request", "attempt_not_found", "models_unreadable", "models_failed", "not_configured", "models_timeout"]) {
      expect(modelFailure(code)).not.toContain(code);
    }
    expect(modelFailure("models_timeout")).toContain("60초");
    expect(formatRate("abc")).toBe("—");
    expect(formatRate(0)).toBe("0.0%");
  });
});

describe("옛 자료 경고(early_data)", () => {
  const base: AttemptItem = { number: 7, status: "succeeded", kind: "experiment" };
  const mark = { start: "2016-01-04", backfill_first_day: "2016-01-04", survivors_only: true, accepted_survivors_only: true, delisted_count: 0 };

  it("키가 없거나 null이면 아무것도 보이지 않는다(옛 엔진)", () => {
    expect(earlyDataLines(base)).toEqual([]);
    expect(earlyDataLines({ ...base, early_data: null })).toEqual([]);
    expect(earlyDataLines(null)).toEqual([]);
  });

  it("표시가 있으면 시작일을 넣은 경고, 살아남은 종목뿐이면 한 줄 더", () => {
    expect(EARLY_DATA_WARNING).toContain("다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다");
    expect(earlyDataLines({ ...base, early_data: mark })).toEqual([
      "2020년 앞의 자료를 썼다(2016-01-04부터). 다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다.",
      SURVIVORS_WARNING,
    ]);
    expect(SURVIVORS_WARNING).toBe("상장폐지된 종목이 빠져 있어 성적이 실제보다 좋게 보일 수 있다.");
    const full = earlyDataLines({ ...base, early_data: { ...mark, start: "2018-01-02", survivors_only: false, accepted_survivors_only: false, delisted_count: 41 } });
    expect(full).toEqual(["2020년 앞의 자료를 썼다(2018-01-02부터). 다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다."]);
  });

  it("모양이 틀리면 숨기지 않고 읽지 못했다고 보인다", () => {
    const wrong: unknown[] = [
      true,
      "2016-01-04",
      [],
      {},
      { ...mark, start: "2016/01/04" },
      { ...mark, start: null },
      { ...mark, backfill_first_day: 20160104 },
      { ...mark, survivors_only: "true" },
      { ...mark, accepted_survivors_only: null },
      { ...mark, delisted_count: -1 },
      { ...mark, delisted_count: 1.5 },
      { ...mark, delisted_count: "0" },
    ];
    for (const early of wrong) {
      expect(earlyDataLines({ ...base, early_data: early } as unknown as AttemptItem)).toEqual([EARLY_DATA_UNREADABLE]);
    }
  });

  it("깨진 기록에는 보이지 않는다", () => {
    expect(earlyDataLines({ number: 8, status: "broken", early_data: mark })).toEqual([]);
  });

  it("지금 쓰는 모델의 예측·운용 줄에도 보인다", () => {
    const view = currentView({
      targets_day: "2026-12-28",
      prediction: { number: 7, chosen_by: "user", attempt: { ...base, early_data: mark } },
      allocation: { trial: 2, attempt: { number: 2, status: "succeeded", kind: "allocation", early_data: { ...mark, survivors_only: false } } },
    });
    expect(view.predictionEarly).toHaveLength(2);
    expect(view.allocationEarly).toEqual(["2020년 앞의 자료를 썼다(2016-01-04부터). 다른 시도와 성적을 견줄 수 없고 매매에 쓰지 않는다."]);
    const plain = currentView({ targets_day: "2026-12-28", prediction: { number: 7, attempt: base }, allocation: null });
    expect(plain.predictionEarly).toEqual([]);
    expect(plain.allocationEarly).toEqual([]);
  });
});

describe("시도 목록의 칸 정렬", () => {
  const period = { start: "2023-01-02", end: "2025-05-22", after_costs: true, benchmark: { name: "kospi", value: 0.08 } };

  it("같은 칸은 오름, 내림, 정렬 없음 차례이고 다른 칸은 오름부터다", () => {
    const up = nextAttemptSort(null, "score");
    expect(up).toEqual({ column: "score", direction: "ascending" });
    const down = nextAttemptSort(up, "score");
    expect(down).toEqual({ column: "score", direction: "descending" });
    expect(nextAttemptSort(down, "score")).toBeNull();
    expect(nextAttemptSort(down, "number")).toEqual({ column: "number", direction: "ascending" });
  });

  it("성적은 종류마다 보이는 값을 쓴다", () => {
    const strategy: AttemptItem = { number: 1, status: "succeeded", kind: "strategy", validation: { strategy: { adjusted_sharpe: 0.52 }, policy: { adjusted_sharpe: 0.63 } } };
    const allocation: AttemptItem = {
      number: 2,
      status: "succeeded",
      kind: "allocation",
      validation: { start: "2024-01-02", end: "2025-05-22", net_return: { mean: 0.0003, per: "day", benchmark: { name: "risk_free", already_subtracted: true } } },
    };
    const combination: AttemptItem = { number: 3, status: "succeeded", kind: "combination", validation: { adjusted_sharpe: "0.7" } };
    expect(attemptSortKey(strategy, "score")).toBe(0.52);
    expect(attemptSortKey(allocation, "score")).toBe(0.0003);
    expect(attemptSortKey(combination, "score")).toBe(0.7);
    // 운용 시도는 수익률 칸이 늘 비어 있다.
    expect(attemptSortKey(allocation, "return")).toBeNull();
  });

  it("화면이 숨긴 수익률, 실패, 깨진 기록, 읽지 못하는 시각은 값이 없다", () => {
    const hidden: AttemptItem = { number: 1, status: "succeeded", kind: "experiment", validation: { adjusted_sharpe: 0.3, total_return: { value: 0.2, start: "2023-01-02", end: "2025-05-22" } } };
    expect(itemReturn(hidden)).toBe("수익률을 보이지 않음(기간이나 견준 지수를 모름)");
    expect(attemptSortKey(hidden, "return")).toBeNull();
    const shown: AttemptItem = { ...hidden, validation: { total_return: { ...period, value: 0.2 } } };
    expect(attemptSortKey(shown, "return")).toBe(0.2);
    const failed: AttemptItem = { number: 2, status: "failed", kind: "experiment", validation: { adjusted_sharpe: 9 } };
    expect(attemptSortKey(failed, "score")).toBeNull();
    const broken: AttemptItem = { number: 3, status: "broken", created_at: "nope" };
    expect(attemptSortKey(broken, "model")).toBeNull();
    expect(attemptSortKey(broken, "holdout")).toBeNull();
    expect(attemptSortKey(broken, "created_at")).toBeNull();
    expect(attemptSortKey(broken, "status")).toBe("깨진 기록");
  });

  it("정렬하지 않으면 엔진의 차례를 그대로 두고, 같은 값은 방향과 상관없이 번호 차례다", () => {
    const items: AttemptItem[] = [
      { number: 9, status: "succeeded", kind: "experiment" },
      { number: 2, status: "succeeded", kind: "experiment" },
      { number: 5, status: "succeeded" },
    ];
    expect(sortAttempts(items, null).map((item) => item.number)).toEqual([9, 2, 5]);
    expect(sortAttempts(items, { column: "kind", direction: "ascending" }).map((item) => item.number)).toEqual([2, 9, 5]);
    expect(sortAttempts(items, { column: "kind", direction: "descending" }).map((item) => item.number)).toEqual([2, 9, 5]);
    // 원래 배열은 바꾸지 않는다.
    expect(items.map((item) => item.number)).toEqual([9, 2, 5]);
  });
});
