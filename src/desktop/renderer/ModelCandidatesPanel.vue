<script setup lang="ts">
// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
import { computed, onMounted, onUnmounted, ref } from "vue";

import type { ModelCandidates } from "../main/modelCandidates";
import type { ModelResult } from "../main/contract";
import CandidateBundleCard from "./CandidateBundleCard.vue";
import CandidateWatchRow from "./CandidateWatchRow.vue";
import { formatKst, formatPercent } from "./dashboard";
import { useEngineConnection } from "./engineConnection";
import { candidateLabel as label, candidateText as text } from "./modelCandidates";
import { modelFailure } from "./models";

const props = defineProps<{ load: () => Promise<ModelResult<ModelCandidates>> }>();
const result = ref<ModelResult<ModelCandidates> | null>(null);
const loading = ref(false);
let sequence = 0;
const engine = useEngineConnection(disconnect, reload);
const board = computed(() => result.value?.data ?? null);
const unreadable = computed(() => new Set(board.value?.unreadable.map((item) => item.name)));
const failure = computed(() => {
  if (!engine.connected.value) return "모델 후보 상태를 모릅니다. 엔진 연결을 기다립니다.";
  const code = result.value?.failure?.code;
  if (code === "not_found" || code === "http_404") return "엔진이 낡아 모델 후보를 읽을 수 없습니다.";
  return code === undefined ? null : modelFailure(code);
});

function disconnect(): void {
  sequence += 1;
  result.value = null;
  loading.value = false;
}

async function reload(): Promise<void> {
  if (!engine.connected.value) return;
  const mine = ++sequence;
  loading.value = true;
  let next: ModelResult<ModelCandidates>;
  try {
    next = await props.load();
  } catch {
    next = { data: null, failure: { code: "bad_response", message: "주 프로세스에서 답을 받지 못했다." } };
  }
  if (mine !== sequence) return;
  result.value = next;
  loading.value = false;
  engine.reportFailure(next.failure?.code);
}

onMounted(reload);
onUnmounted(disconnect);
</script>

<template>
  <div class="candidate-page" data-test="candidates">
    <header class="panel candidate-header">
      <div>
        <h2>모델 후보</h2>
        <p v-if="board" class="small muted">{{ board.quarter }} · 읽은 시각 <time :datetime="board.created_at">{{ formatKst(board.created_at) }}</time> (한국 시각)</p>
      </div>
      <button type="button" class="plain" :disabled="loading || !engine.connected.value" data-test="candidates-reload" @click="reload">후보 다시 읽기</button>
      <div class="candidate-read-status" aria-live="polite">
        <p v-if="failure" class="candidate-warning" data-test="candidates-error">{{ failure }}</p>
        <p v-else-if="loading" class="small muted">후보를 읽는 중입니다.</p>
      </div>
    </header>
    <template v-if="board">
      <section class="panel" aria-labelledby="candidates-tasks-heading">
        <h2 id="candidates-tasks-heading">할 일</h2>
        <div v-if="board.unreadable.length" class="candidate-warning" data-test="candidates-unreadable">
          <p><strong>읽지 못한 자료가 있어 할 일을 모두 알 수 없습니다.</strong></p>
          <ul>
            <li v-for="(item, index) in board.unreadable" :key="index">
              {{ label(text.source, item.name) }} · {{ label(text.unreadable, item.why) }}<template v-if="item.count !== null"> · {{ item.count }}개</template>
            </li>
          </ul>
        </div>
        <div v-if="board.blocked.length" data-test="candidates-blocked">
          <h3>지금 할 수 없는 일</h3>
          <ul>
            <li v-for="(item, index) in board.blocked" :key="index">
              {{ label(text.layer, item.layer) }} · {{ label(text.action, item.action) }}<template v-if="item.name"> · {{ item.name }}</template>
              <span class="candidate-warning"> · {{ label(text.blocked, item.why) }}</span>
            </li>
          </ul>
        </div>
        <p v-if="!board.next.length && !board.blocked.length && !board.unreadable.length" data-test="candidates-no-tasks">할 일 없음</p>
        <div v-if="board.next.length" class="candidate-grid" data-test="candidates-next">
          <section v-for="(item, index) in board.next" :key="index" class="candidate-box">
            <p class="small muted">{{ label(text.layer, item.layer) }}</p>
            <h3>{{ label(text.action, item.action) }} · {{ item.name }}</h3>
            <p class="small">{{ item.uses === null ? "시험 자리 사용 없음" : `${label(text.slot, item.uses)} 자리 사용` }}</p>
            <p v-if="item.guide">안내 문서 {{ item.guide }}</p>
            <details v-if="item.commands.length">
              <summary>명령과 바꿔 넣을 자리</summary>
              <pre data-test="candidates-commands"><code>{{ item.commands.join("\n") }}</code></pre>
              <dl v-if="Object.keys(item.fill_in).length" class="candidate-list">
                <div v-for="(meaning, key) in item.fill_in" :key="key"><dt>{{ key }}</dt><dd>{{ meaning }}</dd></div>
              </dl>
            </details>
          </section>
        </div>
      </section>

      <section class="panel" aria-labelledby="candidates-bundle-heading">
        <h2 id="candidates-bundle-heading">지금 쓰는 모델 묶음</h2>
        <div class="candidate-grid">
          <CandidateBundleCard :bundle="board.now.paper" mode="paper" :unreadable="unreadable.has('targets')" />
          <CandidateBundleCard :bundle="board.now.live" mode="live" :unreadable="unreadable.has('live')" />
        </div>
      </section>

      <section class="panel" aria-labelledby="candidates-slots-heading">
        <h2 id="candidates-slots-heading">남은 시험 자리</h2>
        <div class="candidate-grid candidate-grid--slots">
          <section v-for="(name, key) in text.slot" :key="key" class="candidate-box" :data-test="`candidates-slot-${key}`">
            <h3>{{ name }}</h3>
            <template v-if="board.slots[key]">
              <p>이번 분기 남은 자리 <strong>{{ board.slots[key].quarter_left }}</strong> / {{ board.slots[key].quarter_limit }}</p>
              <p class="small">이번 분기 {{ board.slots[key].quarter_used }}회 사용 · 지금까지 {{ board.slots[key].used }}회 사용</p>
              <template v-if="key !== 'locked_tests' && board.slots[key]">
                <p class="small">전체 남은 자리 {{ board.slots[key].total_left }} / {{ board.slots[key].total_limit }}</p>
                <p class="small">
                  우연히 하나라도 통과할 확률
                  {{ formatPercent(board.slots[key].chance_any_luck_passed[0], 2) }} ~ {{ formatPercent(board.slots[key].chance_any_luck_passed[1], 2) }}
                  (관문 {{ board.slots[key].chance_up_to_gate }}까지)
                </p>
              </template>
            </template>
            <p v-else>남은 자리 모름</p>
          </section>
        </div>
      </section>

      <section v-for="(name, key) in text.layer" :key="key" class="panel" :data-test="`candidates-layer-${key}`" :aria-labelledby="`candidate-layer-${key}`">
        <h2 :id="`candidate-layer-${key}`">{{ name }}</h2>
        <template v-if="board.layers[key]">
          <p>후보 <strong data-test="candidate-count">{{ board.layers[key].chosen_count }}</strong>개
            <template v-if="key !== 'portfolio'"> · 재지 않은 시도 {{ board.layers[key].unmeasured_count ?? "모름" }}</template>
            · 깨진 기록 {{ board.layers[key].broken_count }}개</p>
          <h3 v-if="key === 'policy'">강화학습 후보</h3>
          <p v-if="board.layers[key].candidates.length === 0" class="small muted">표시할 줄이 없습니다.</p>
          <CandidateWatchRow v-for="(row, index) in board.layers[key].candidates"
            :key="`${key}:${row.name}:${row.candidate_id}:${index}`" :row="row" :allocation="key === 'policy'" :targets-unknown="unreadable.has('targets')" />
          <template v-if="key === 'policy' && board.layers.policy">
            <div data-test="candidates-simple-rules">
              <h3>배우지 않는 규칙</h3>
              <p v-if="board.layers.policy.simple_rules.length === 0" class="small muted">표시할 줄이 없습니다.</p>
              <CandidateWatchRow v-for="(row, index) in board.layers.policy.simple_rules"
                :key="`simple:${row.name}:${row.candidate_id}:${index}`" :row="row" allocation :targets-unknown="unreadable.has('targets')" />
            </div>
          </template>
        </template>
        <p v-else>후보 상태 모름</p>
      </section>
    </template>
  </div>
</template>

<style>
.candidate-page {
  display: grid;
  gap: 12px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.candidate-page > .panel { margin: 0; }
.candidate-page h2 { margin: 0 0 8px; }
.candidate-page h3,
.candidate-page h4,
.candidate-page p { margin-block: 6px; }
.candidate-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0 16px;
}
.candidate-read-status { flex-basis: 100%; }
.candidate-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr));
  gap: 10px;
}
.candidate-grid--slots { grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr)); }
.candidate-box {
  padding: 12px;
  background: #f4f7fb;
  border-radius: 6px;
  min-width: 0;
}
.candidate-warning { color: #9a4208; }
.candidate-page summary { width: fit-content; cursor: pointer; }
.candidate-page summary:focus-visible {
  outline: 2px solid #1f5fbf;
  outline-offset: 2px;
}
.candidate-page pre {
  padding: 8px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: #fff;
  border-radius: 4px;
}
.candidate-page ul { padding-inline-start: 20px; }
.candidate-list {
  margin-block: 6px;
  font-size: 13px;
}
.candidate-list > div {
  display: flex;
  justify-content: flex-start;
  flex-wrap: wrap;
  gap: 0 8px;
  padding-block: 3px;
}
.candidate-list dt { font-weight: 600; }
.candidate-list dd { margin: 0; }
</style>
