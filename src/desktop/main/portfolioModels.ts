// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리

interface PortfolioChoiceView {
  strategy?: string | null;
  parameters?: Record<string, unknown> | null;
  settings?: Record<string, unknown> | null;
}

// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리
export interface PortfolioAttempt {
  number: null;
  id: string;
  name?: string | null;
  status: string;
  qualification?: string | null;
  model?: (PortfolioChoiceView & { rules_version?: number | null; provisional?: string | null }) | null;
  rules_changed?: boolean | null;
  is_current?: boolean | null;
  error?: string | null;
  gates?: { confirmation?: boolean | null; stress?: boolean | null; failed_conditions?: string[] | null } | null;
  links?: { prediction_experiment_id?: string | null; allocation_trials?: number[] | null; in_use?: boolean | null } | null;
  choice?: PortfolioChoiceView | null;
  resolved?: PortfolioChoiceView | null;
  existing_names?: string[] | null;
  chosen_on?: string | null;
  criteria_version?: number | string | null;
  trial_count?: number | null;
  rebalance_days?: number | null;
  left?: string | null;
  weight?: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리
export interface PortfolioList {
  kind: "portfolio";
  attempt_count: number;
  broken_count: number;
  unreadable?: Array<{ name?: string; why?: string; count?: number | null }>;
  attempts: PortfolioAttempt[];
}

// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리
export interface CurrentPortfolio {
  number?: number | null;
  source?: string | null;
  allocation_trial?: number | null;
  rules_version?: number | null;
  count?: number | null;
  strategies?: Array<{
    name?: string | null;
    id?: string | null;
    strategy?: string | null;
    qualification?: string | null;
    rules_changed?: boolean | null;
    weight?: string | null;
  }> | null;
  reason?: string | null;
}

// @doc: knowledge/semantic/design/Desktop.md#48-모델-관리
export function isPortfolioId(id: unknown): id is string {
  return typeof id === "string" && id.length === 64 && /^[a-f0-9]+$/.test(id);
}
