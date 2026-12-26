<script setup lang="ts">
// 키 관리 화면: 키마다 쓰임, 들어 있는지, 바꾼 날, 쓰는 서비스. 값은 보이지 않고 입력 칸과 그 요청에만 있다.
import { computed, nextTick, onMounted, ref, watch } from "vue";

import type { KeyChangeResult, KeyReach, KeyRow, KeySource, KeysResult } from "../main/contract";
import { MAX_KEY_VALUE_LENGTH } from "../main/contract";
import {
  changeImpact,
  RECHECKING_NOTE,
  changeResultLine,
  needsRecheck,
  keyInputNote,
  keyRowNote,
  keySections,
  keysStateLine,
  reachLine,
  servicesLabel,
  storedLabel,
  updatedLabel,
} from "./keys";

// active: 메뉴에서 이 화면이 보이는지. 화면을 떠나도 지우지 않아 요청 중에 옮겨도 결과와 명령이 남는다.
const props = withDefaults(defineProps<{ keys: KeySource; active?: boolean }>(), { active: true });

const result = ref<KeysResult | null>(null);
// 하는 일: 넣기·바꾸기의 확인(confirm)과 입력(input), 지우기의 확인(delete).
const action = ref<{ name: string; step: "confirm" | "input" | "delete" } | null>(null);
const value = ref("");
const busy = ref(false);
// 바뀌었는지 모르는 결과 뒤 목록을 다시 읽는 중인지(옛 목록을 흐리게 둔다).
const rechecking = ref(false);
const outcome = ref<{ line: string; failed: boolean; reaches: KeyReach[] } | null>(null);

const sections = computed(() => keySections(result.value?.keys?.keys ?? []));
const stateLine = computed(() => keysStateLine(result.value));
const target = computed<KeyRow | null>(
  () => result.value?.keys?.keys.find((row) => row.name === action.value?.name) ?? null,
);
const impact = computed(() => {
  if (target.value === null || action.value === null) {
    return null;
  }
  return changeImpact(target.value, action.value.step === "delete" ? "delete" : "set");
});

async function loadKeys(): Promise<void> {
  try {
    result.value = await props.keys.loadKeys();
  } catch {
    result.value = { keys: null, failure: { kind: "bad_response", message: "주 프로세스에서 키 목록을 받지 못했다." } };
  }
}

function startSet(row: KeyRow): void {
  value.value = "";
  outcome.value = null;
  // 매매에 닿는 키는 무엇이 일어나는지 먼저 보이고 한 번 더 확인받는다.
  action.value = { name: row.name, step: changeImpact(row, "set") === null ? "input" : "confirm" };
}

function startDelete(row: KeyRow): void {
  value.value = "";
  outcome.value = null;
  action.value = { name: row.name, step: "delete" };
}

function proceed(): void {
  if (action.value !== null) {
    action.value = { name: action.value.name, step: "input" };
  }
}

function cancel(): void {
  value.value = "";
  action.value = null;
}

function failed(name: string): KeyChangeResult {
  return { ok: false, code: "bad_response", name, created: null, existed: null, updatedAt: null, reaches: [] };
}

async function finish(kind: "set" | "delete", change: KeyChangeResult): Promise<void> {
  outcome.value = { line: changeResultLine(kind, change), failed: !change.ok, reaches: change.ok ? change.reaches : [] };
  action.value = null;
  rechecking.value = needsRecheck(change);
  try {
    await loadKeys();
  } finally {
    rechecking.value = false;
  }
}

async function submitValue(): Promise<void> {
  if (busy.value || action.value?.step !== "input") {
    return;
  }
  const name = action.value.name;
  // 보내기 전에 입력 칸을 비운다. 값은 이 요청의 인자로만 넘어가고 어디에도 담지 않는다.
  const secret = value.value;
  value.value = "";
  busy.value = true;
  await nextTick();
  let change: KeyChangeResult;
  try {
    change = await props.keys.setKey(name, secret);
  } catch {
    change = failed(name);
  } finally {
    busy.value = false;
  }
  await finish("set", change);
}

async function confirmDelete(): Promise<void> {
  if (busy.value || action.value?.step !== "delete") {
    return;
  }
  const name = action.value.name;
  busy.value = true;
  let change: KeyChangeResult;
  try {
    change = await props.keys.deleteKey(name);
  } catch {
    change = failed(name);
  } finally {
    busy.value = false;
  }
  await finish("delete", change);
}

onMounted(() => {
  void loadKeys();
});

// 화면을 떠나면 보내지 않은 값과 입력 단계를 지우고 결과와 돌릴 명령만 남긴다(요청 중이면 값은 이미 비었고 끝나면 단계가 닫힌다).
// 다시 보일 때 목록을 새로 읽는다. 요청 중이면 끝난 뒤 읽으므로 건너뛴다.
watch(
  () => props.active,
  (active, before) => {
    if (!active && before) {
      value.value = "";
      if (!busy.value) {
        cancel();
      }
      return;
    }
    if (active && !before && !busy.value) {
      void loadKeys();
    }
  },
);
</script>

<template>
  <section class="panel keys" data-test="keys">
    <h2>키 관리</h2>
    <p class="small muted" data-test="keys-purpose">
      증권사, 데이터, LLM, 알림, 회원 계정의 키를 넣고 바꾸고 지운다. 키 값은 화면에 보이지 않는다. 넣은 값은 엔진의 암호화 보관소에만 있다.
    </p>
    <p v-if="stateLine" :class="{ warn: stateLine.warn }" data-test="keys-state">{{ stateLine.text }}</p>

    <div v-if="action && target" class="key-action" data-test="key-action">
      <template v-if="action.step === 'confirm'">
        <p class="key-action__impact" data-test="key-impact">{{ impact }}</p>
        <div class="key-action__buttons">
          <button type="button" class="primary" data-test="key-continue" @click="proceed">이해했다. 값을 넣는다</button>
          <button type="button" class="plain" data-test="key-cancel" @click="cancel">취소</button>
        </div>
      </template>
      <form v-else-if="action.step === 'input'" class="key-action__form" data-test="key-form" @submit.prevent="submitValue">
        <label class="field">
          <span class="field__label">{{ target.name }}의 새 값</span>
          <span v-if="keyInputNote(target)" class="field__note" data-test="key-input-note">{{ keyInputNote(target) }}</span>
          <input
            v-model="value"
            type="password"
            :maxlength="MAX_KEY_VALUE_LENGTH"
            autocomplete="off"
            spellcheck="false"
            data-test="key-value"
          />
        </label>
        <p class="small muted">값은 한 번만 받고 보내기 전에 입력 칸을 비운다. 다시 보이지 않는다.</p>
        <div class="key-action__buttons">
          <button type="submit" class="primary" :disabled="busy || value === ''" data-test="key-submit">
            {{ target.stored ? "바꾼다" : "넣는다" }}
          </button>
          <button type="button" class="plain" data-test="key-cancel" @click="cancel">취소</button>
        </div>
      </form>
      <template v-else>
        <p class="key-action__impact" data-test="key-impact">{{ impact }}</p>
        <div class="key-action__buttons">
          <button type="button" class="danger" :disabled="busy" data-test="key-delete-confirm" @click="confirmDelete">정말 지운다</button>
          <button type="button" class="plain" data-test="key-cancel" @click="cancel">취소</button>
        </div>
      </template>
    </div>

    <div v-if="outcome" class="key-outcome" data-test="key-outcome">
      <p :class="{ 'key-outcome__fail': outcome.failed }" data-test="key-result">{{ outcome.line }}</p>
      <ul v-if="outcome.reaches.length" class="key-reaches" data-test="key-reaches">
        <li v-for="reach in outcome.reaches" :key="reach.service">
          {{ reachLine(reach) }}
          <code>{{ reach.command }}</code>
        </li>
      </ul>
    </div>

    <p v-if="rechecking" class="warn" data-test="keys-rechecking">{{ RECHECKING_NOTE }}</p>
    <div
      v-for="section in sections"
      :key="section.title"
      class="key-section"
      :class="[`key-section--${section.tone}`, { 'key-section--stale': rechecking }]"
      :data-test="`key-section-${section.id}`"
    >
      <h3>
        <span v-if="section.tone !== 'plain'" class="key-badge" :class="`key-badge--${section.tone}`">{{ section.tone === "live" ? "실전" : "모의" }}</span>
        {{ section.title }}
      </h3>
      <p v-if="section.note" class="small">{{ section.note }}</p>
      <table>
        <thead>
          <tr><th>이름</th><th>쓰임</th><th>들어 있음</th><th>바꾼 날</th><th>쓰는 서비스</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="row in section.rows" :key="row.name" :data-test="`key-row-${row.name}`">
            <td><code>{{ row.name }}</code></td>
            <td>
              {{ row.purpose }}
              <span v-if="keyRowNote(row)" class="key-row-note" :data-test="`key-note-${row.name}`">{{ keyRowNote(row) }}</span>
            </td>
            <td :class="{ muted: !row.stored }">{{ storedLabel(row) }}</td>
            <td>{{ updatedLabel(row) }}</td>
            <td>{{ servicesLabel(row) }}</td>
            <td class="key-buttons">
              <button type="button" class="plain" :disabled="busy" :data-test="`key-set-${row.name}`" @click="startSet(row)">
                {{ row.stored ? "바꾸기" : "넣기" }}
              </button>
              <button
                v-if="row.stored !== false"
                type="button"
                class="plain"
                :disabled="busy"
                :data-test="`key-delete-${row.name}`"
                @click="startDelete(row)"
              >
                지우기
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="small muted">
      바꾼 키는 엔진의 보관소에 바로 들어가지만, 서비스는 나눈 키 파일을 읽으므로 그 파일을 다시 만들고 컨테이너를 다시 띄운 뒤에 닿는다. 바꾸고 나면 돌릴 명령을 보인다.
    </p>
  </section>
</template>

<style>
.key-section {
  margin-top: 16px;
  padding: 8px 12px;
  border-radius: 8px;
}
.key-section h3 {
  margin: 4px 0;
  font-size: 16px;
  display: flex;
  gap: 8px;
  align-items: center;
}
.key-section--paper {
  border-left: 6px solid #1f5fbf;
  background: #f0f5fd;
}
.key-section--live {
  border-left: 6px solid #c62828;
  background: #fdf1f1;
}
.key-badge {
  color: #fff;
  font-size: 13px;
  padding: 2px 8px;
  border-radius: 999px;
}
.key-badge--paper {
  background: #1f5fbf;
}
.key-badge--live {
  background: #c62828;
}
.key-buttons {
  white-space: nowrap;
}
.key-buttons button + button {
  margin-left: 4px;
}
.key-action {
  margin: 12px 0;
  padding: 12px;
  border: 2px solid #e0b400;
  border-radius: 8px;
  background: #fffbea;
}
.key-row-note {
  display: block;
  margin-top: 4px;
  padding: 2px 6px;
  border-radius: 4px;
  background: #fff4c2;
  color: #6b4f00;
  font-size: 13px;
}
.field__note {
  font-size: 13px;
  color: #c62828;
  font-weight: 600;
}
.key-action__impact {
  margin: 0 0 8px;
}
.key-action__buttons {
  display: flex;
  gap: 8px;
}
.key-outcome__fail {
  color: #c62828;
  font-weight: 700;
}
.key-section--stale {
  opacity: 0.5;
}
.key-reaches code {
  display: block;
  margin: 4px 0 8px;
  padding: 6px 8px;
  background: #1d2433;
  color: #f4f6fa;
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
