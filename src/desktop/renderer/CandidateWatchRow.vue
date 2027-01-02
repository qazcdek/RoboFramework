<script setup lang="ts">
// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
import type { CandidateRow } from "../main/modelCandidates";
import { candidateLabel as label, candidateText as text, choosingMetrics } from "./modelCandidates";

defineProps<{ row: CandidateRow; allocation?: boolean; targetsUnknown: boolean }>();
</script>

<template>
  <details class="candidate-row" data-test="candidate-row">
    <summary>
      <strong data-test="candidate-name">{{ row.name }}</strong> · {{ label(text.stage, row.stage) }}
      <span v-if="row.next_gate !== null" class="small"> · 다음 {{ label(text.gate, row.next_gate) }}</span>
    </summary>
    <div class="candidate-row__body">
      <p v-if="allocation">
        표시된 시도 {{ row.number ?? "모름" }} · 모의에서 쓰는 시도
        <span data-test="candidate-in-use">{{ row.in_use_number ?? (targetsUnknown ? "모름" : "없음") }}</span>
      </p>
      <p v-if="row.proposed_by">제안 {{ row.proposed_by }}</p>
      <dl class="candidate-list" data-test="candidate-gates">
        <div v-for="(gate, index) in row.gates" :key="index">
          <dt>{{ label(text.gate, gate.name) }}</dt>
          <dd>
            {{ label(text.gateStatus, gate.status) }}
            <template v-if="gate.failed_conditions.length"> · {{ gate.failed_conditions.map((item) => label(text.condition, item)).join(", ") }}</template>
          </dd>
        </div>
      </dl>
      <p v-if="row.replacement">
        시도 33 교체 조건 {{ row.replacement.passed ? "충족" : "미충족" }}
        <template v-if="row.replacement.failed_conditions.length"> · {{ row.replacement.failed_conditions.map((item) => label(text.condition, item)).join(", ") }}</template>
      </p>

      <h4>고르기 구간</h4>
      <p v-if="row.choosing.period">{{ row.choosing.period.first_day }} ~ {{ row.choosing.period.last_day }} · {{ row.choosing.period.day_count }}일</p>
      <p v-if="row.choosing.value">{{ choosingMetrics(row.choosing.value).join(" · ") }}</p>
      <p>기록의 시도 수 {{ row.choosing.trial_count ?? "모름" }} · {{ label(text.note, row.choosing.note) }}</p>
    </div>
  </details>
</template>

<style scoped>
.candidate-row {
  margin: 6px 0;
  padding: 8px;
  border: 1px solid #dce4ee;
  border-radius: 6px;
}
.candidate-row summary { cursor: pointer; }
.candidate-row__body { padding: 0 6px; }
</style>
