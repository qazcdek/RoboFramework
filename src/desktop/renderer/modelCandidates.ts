// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면

// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
export const candidateText = {
  layer: { prediction: "1층 · 예측", portfolio: "2층 · 포트폴리오", policy: "3층 · 운용 정책" },
  slot: { prediction_confirmations: "예측 확인", portfolio_confirmations: "포트폴리오 확인", locked_tests: "잠근 시험" },
  stage: { chosen: "관문 1 통과", confirmed: "확인 통과", accepted: "합격", waiting: "대기 중", trying: "시험 중", in_use: "모의에서 사용 중", failed: "탈락" },
  gate: {
    choosing: "고르기", confirmation: "확인", stress: "스트레스 점검", locked_test: "잠근 시험",
    cost: "비용 점검", trial: "탐색 자리 시험", two_period_test: "두 구간 시험",
  },
  gateStatus: { passed: "통과", failed: "미통과", held: "보류", not_yet: "아직", not_needed: "시험 불필요" },
  condition: {
    not_measured: "재지 않음", error: "실행 오류", not_finished: "끝난 기록 없음", old_criteria: "이전 기준으로 평가됨",
    older_evaluation: "관문을 두기 전에 홀드아웃을 봄", early: "앞 구간", late: "뒤 구간",
    removed: "탐색 자리에서 제외", dropped: "탐색 자리에서 탈락", withdrawn: "탐색 자리에서 철회",
    untested: "시험하지 않음", rules: "단순한 규칙보다 나은지 확인되지 않음",
  },
  action: {
    use_prediction: "합격한 예측 사용", locked_test: "잠근 시험", confirm: "후보 확인", record_locked_test: "끝난 잠근 시험 기록 옮기기",
    withdraw_trial: "탐색 자리에서 철회", settle_trial: "탐색 시험 정리", enter_trial: "탐색 자리 진입",
    deploy_policy: "정책 다시 배우기", two_period_test: "두 구간 시험",
  },
  blocked: {
    no_room: "확인이나 잠근 시험 자리가 없습니다.",
    other_settings: "시도나 확인이 지정한 연구 설정으로 만들어지지 않았습니다.",
    no_attempt: "시도 기록에 해당 실험이 없습니다.", no_reference: "견줄 시도 33이 없거나 연구 설정이 다릅니다.",
    no_returns: "관문 5에 필요한 날마다의 수익 파일이 없습니다.",
    needs_review: "이 작업을 하려면 바뀐 예측으로 다시 보기를 먼저 지나야 합니다.",
    rules_changed: "확인 뒤 전략의 규칙이 바뀌어 이 작업을 진행할 수 없습니다.",
    no_days: "시험 중인 후보의 두 계좌에 아직 거래일 기록이 없습니다.",
    not_finished: "잠근 시험이 끝나기를 기다리는 중입니다.", no_trade_gate: "강화학습을 시작할 수 있다는 표시가 없습니다.",
  },
  unqualified: {
    none: "현재 묶음에 이 층의 모델이나 전략이 없습니다.", not_accepted: "실제 돈으로 운용하기 위한 합격 기록이 없습니다.",
    may_not_replace_33: "시도 33을 교체하기 위한 조건을 충족하지 못했습니다.",
    not_full_history: "모든 날로 다시 배운 모델을 사용하도록 설정되지 않았습니다.",
    needs_review: "현재 예측으로는 이 합격 전략이 확인이나 다시 보기를 통과한 기록이 없습니다.",
    rules_changed: "합격한 뒤 전략의 규칙이나 값이 바뀌어 현재 전략에는 그 합격을 적용할 수 없습니다.",
    not_tested: "현재 정책이 필요한 두 구간 시험을 통과한 기록이 없습니다.",
    other_predictions: "현재 정책은 지금의 예측과 다른 예측으로 학습했거나 시험했습니다.",
    unknown: "장부나 시험 완료 기록을 읽을 수 없어 자격을 모릅니다.",
  },
  source: {
    settings: "연구 설정", journal: "시도 기록", allocations: "운용 시도 기록", targets: "목표 파일",
    prediction_confirmations: "예측 확인 장부", portfolio_confirmations: "포트폴리오 확인 장부", locked_tests: "홀드아웃 장부",
    exploration: "탐색 자리 장부", exploration_days: "두 계좌의 거래일", policy_tests: "정책 시험",
    allocation_trial: "운용 시도 번호", live: "실전 장부",
  },
  unreadable: {
    not_given: "자리나 번호가 설정되지 않음", missing: "지정한 자리가 없음", broken: "읽을 수 없음",
    broken_records: "깨진 기록이 있음", unmatched_records: "어느 정책의 시험인지 알 수 없는 기록이 있음",
  },
  portfolio: { initial: "처음부터 사용", trying: "시험 중", kept: "유지하기로 함" },
  rule: { equal_weight: "같은 몫", inverse_volatility: "변동성 역수", grpo: "강화학습" },
  note: {
    "the value of selected candidates, so it is inflated": "고르기에 뽑힌 값이라 부풀어 있을 수 있습니다.",
    "not measured: the attempt has no saved values of the first gate": "시도에 첫 관문의 값이 저장되어 있지 않습니다.",
    "not measured: this strategy has no confirmation record": "이 전략의 확인 기록이 없습니다.",
    "not measured: the attempt has no saved differences": "시도에 비교한 차이가 저장되어 있지 않습니다.",
  },
} as const;

// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
export function candidateLabel(labels: Readonly<Record<string, string>>, value: string | null): string {
  return value === null ? "모름" : Object.hasOwn(labels, value) ? labels[value] : value;
}

const metrics: Readonly<Record<string, string>> = {
  m: "m", sharpe: "샤프 비율", rules_t: "단순 규칙과 비교한 t값", cash_t: "현금과 비교한 t값", index_t: "지수와 비교한 t값",
};
const number = new Intl.NumberFormat("ko-KR", { maximumSignificantDigits: 6 });

// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
export function choosingMetrics(value: Record<string, unknown>): string[] {
  const result: string[] = [];
  for (const [key, label] of Object.entries(metrics)) {
    const metric = value[key];
    if (metric === null) result.push(`${label} 모름`);
    else if (typeof metric === "number" && Number.isFinite(metric)) result.push(`${label} ${number.format(metric)}`);
  }
  if (typeof value.harder_rule === "string") {
    result.push(`견주기 어려운 규칙 ${candidateLabel(candidateText.rule, value.harder_rule)}`);
  }
  for (const [key, label] of [["reward", "하루 보상"], ["net_return", "하루 순수익"]]) {
    const figure = value[key];
    if (typeof figure !== "object" || figure === null) continue;
    const { mean } = figure as { mean?: unknown };
    if (typeof mean === "number" && Number.isFinite(mean)) {
      result.push(`${label} 평균 ${key === "net_return" ? number.format(mean * 100) + "%" : number.format(mean)}`);
    }
  }
  return result;
}
