<script setup lang="ts">
// 모델 관리 화면: 지금 쓰는 모델, 시도 목록, 자세히. 읽기만 하고 모델을 바꾸는 단추는 없다.
import { computed, onMounted, onUnmounted, ref } from "vue";

import type { AttemptDetail, AttemptItem, AttemptList, CurrentModels, ModelKind, ModelResult, ModelSource } from "../main/contract";
import type { AttemptSort, AttemptSortColumn } from "./models";
import {
  currentView,
  earlyDataLines,
  foldRows,
  holdoutDetail,
  holdoutLabel,
  HOW_TO_CHANGE,
  itemReturn,
  kindLabel,
  modelFailure,
  modelLabel,
  multipleTestingLine,
  nextAttemptSort,
  sortAttempts,
  referenceRows,
  returnLine,
  rewardLine,
  scoreLine,
  SELECTION_WARNING,
  strategyLines,
  readableItems,
  unreadNote,
  statusLabel,
} from "./models";
import { repeatedFailure } from "./dashboard";
import { formatKst } from "./dashboard";
import { useEngineConnection } from "./engineConnection";

// shownFailure: 위의 연결 실패 알림에 이미 보이는 글. 같은 글은 다시 쓰지 않는다(5.6).
const props = withDefaults(defineProps<{ models: ModelSource; shownFailure?: string | null }>(), { shownFailure: null });

const current = ref<ModelResult<CurrentModels> | null>(null);
const kind = ref<ModelKind>("prediction");
const list = ref<ModelResult<AttemptList> | null>(null);
const detail = ref<ModelResult<AttemptDetail> | null>(null);
const selected = ref<number | null>(null);
const sort = ref<AttemptSort | null>(null);
const COLUMNS: Array<{ column: AttemptSortColumn; label: string; numeric?: boolean }> = [
  { column: "number", label: "번호", numeric: true },
  { column: "kind", label: "종류" },
  { column: "model", label: "모델" },
  { column: "created_at", label: "날짜" },
  { column: "status", label: "상태" },
  { column: "score", label: "성적" },
  { column: "return", label: "수익률(비교 기간)" },
  { column: "holdout", label: "최종 시험 구간" },
];
// 늦게 온 옛 응답을 버리려고 읽기마다 번호를 매긴다.
let currentSeq = 0;
let listSeq = 0;
let detailSeq = 0;
const engine = useEngineConnection(disconnect, reload);

const now = computed(() => (current.value?.data ? currentView(current.value.data) : null));
const folds = computed(() => (detail.value?.data ? foldRows(detail.value.data) : []));
// 배열이 아니거나 null인 항목은 건너뛰고 그 수를 알린다.
const attempts = computed(() => readableItems<AttemptItem>(list.value?.data?.attempts));
const rows = computed(() => sortAttempts(attempts.value.items, sort.value));
const foldsSkipped = computed(() => readableItems(detail.value?.data?.folds).skipped);
const references = computed(() => referenceRows(detail.value?.data?.references));

function failed<T>(): ModelResult<T> {
  return { data: null, failure: { code: "bad_response", message: "주 프로세스에서 답을 받지 못했다." } };
}

async function loadCurrent(): Promise<void> {
  if (!engine.connected.value) return;
  const seq = ++currentSeq;
  let result: ModelResult<CurrentModels>;
  try {
    result = await props.models.loadCurrentModels();
  } catch {
    result = failed();
  }
  if (seq === currentSeq) {
    current.value = result;
    engine.reportFailure(result.failure?.code);
  }
}

async function loadList(): Promise<void> {
  if (!engine.connected.value) return;
  const seq = ++listSeq;
  list.value = null;
  let result: ModelResult<AttemptList>;
  try {
    result = await props.models.listAttempts(kind.value);
  } catch {
    result = failed();
  }
  if (seq === listSeq) {
    list.value = result;
    engine.reportFailure(result.failure?.code);
  }
}

async function choose(next: ModelKind): Promise<void> {
  if (kind.value === next) {
    return;
  }
  kind.value = next;
  sort.value = null;
  detailSeq += 1;
  selected.value = null;
  detail.value = null;
  await loadList();
}

async function open(number: number): Promise<void> {
  if (!engine.connected.value) return;
  const seq = ++detailSeq;
  selected.value = number;
  detail.value = null;
  let result: ModelResult<AttemptDetail>;
  try {
    result = await props.models.showAttempt(kind.value, number);
  } catch {
    result = failed();
  }
  if (seq === detailSeq) {
    detail.value = result;
    engine.reportFailure(result.failure?.code);
  }
}

function sortBy(column: AttemptSortColumn): void {
  sort.value = nextAttemptSort(sort.value, column);
}

function ariaSort(column: AttemptSortColumn): "ascending" | "descending" | "none" {
  return sort.value?.column === column ? sort.value.direction : "none";
}

function disconnect(): void {
  currentSeq += 1;
  listSeq += 1;
  detailSeq += 1;
  current.value = null;
  list.value = null;
  detail.value = null;
}

function reload(): void {
  void loadCurrent();
  void loadList();
  if (selected.value !== null) void open(selected.value);
}

onMounted(reload);
onUnmounted(disconnect);
</script>

<template>
  <section class="panel models" data-test="models">
    <h2>모델 관리</h2>

    <div class="models-current" data-test="models-current">
      <h3>지금 매매에 쓰는 모델</h3>
      <p v-if="current === null" class="muted" data-test="models-current-pending">{{ engine.connected.value ? "읽는 중" : "현재 모델 모름 · 엔진 연결을 기다린다." }}</p>
      <p v-else-if="current.failure" class="warn" data-test="models-current-failure">{{ repeatedFailure(modelFailure(current.failure.code), [props.shownFailure]) }}</p>
      <template v-else-if="now">
        <p v-if="now.mismatch" class="models-mismatch" data-test="models-mismatch">{{ now.mismatch }}</p>
        <p v-if="now.note" class="warn" data-test="models-current-note">{{ now.note }}</p>
        <p v-if="now.configuredNote" class="warn small" data-test="models-configured-note">{{ now.configuredNote }}</p>
        <dl class="models-current__grid">
          <dt>예측 모델</dt>
          <dd data-test="models-current-prediction">
            {{ now.prediction }}<span v-if="now.predictionWhy" class="small muted"> — {{ now.predictionWhy }}</span>
            <span v-for="line in now.predictionEarly" :key="line" class="models-early" data-test="models-current-prediction-early">{{ line }}</span>
          </dd>
          <dt>운용 모델</dt>
          <dd data-test="models-current-allocation">
            {{ now.allocation }}<span v-if="now.allocationWhy" class="small muted"> — {{ now.allocationWhy }}</span>
            <span v-if="now.allocationDeployment" class="models-current__deployment small muted" data-test="models-current-deployment">
              배운 달 {{ now.allocationDeployment.month }} · 배운 자료의 끝 {{ now.allocationDeployment.trainingEnd }} · 바꾼 때 {{ now.allocationDeployment.changedAt }}
            </span>
            <span v-for="line in now.allocationEarly" :key="line" class="models-early" data-test="models-current-allocation-early">{{ line }}</span>
          </dd>
        </dl>
        <p v-if="now.day" class="small muted">{{ now.day }}</p>
      </template>
      <details class="models-how" data-test="models-how">
        <summary>모델을 바꾸는 방법</summary>
        <p v-for="line in HOW_TO_CHANGE" :key="line" class="small">{{ line }}</p>
      </details>
    </div>

    <div class="models-tabs" role="group" aria-label="시도 종류">
      <button type="button" class="models-tab" :aria-pressed="kind === 'prediction'" :class="{ 'models-tab--active': kind === 'prediction' }" data-test="models-kind-prediction" @click="choose('prediction')">
        예측 시도
      </button>
      <button type="button" class="models-tab" :aria-pressed="kind === 'allocation'" :class="{ 'models-tab--active': kind === 'allocation' }" data-test="models-kind-allocation" @click="choose('allocation')">
        운용 시도
      </button>
    </div>

    <p class="small models-warning" data-test="models-warning">{{ SELECTION_WARNING }}</p>
    <p v-if="list === null" class="muted">{{ engine.connected.value ? "시도 목록을 읽는 중" : "연결되면 시도 목록을 다시 읽는다." }}</p>
    <p v-else-if="list.failure" class="warn" data-test="models-list-failure">{{ repeatedFailure(modelFailure(list.failure.code), [props.shownFailure, current?.failure ? modelFailure(current.failure.code) : null]) }}</p>
    <template v-else-if="list.data">
      <p class="small" data-test="models-count">
        시도 {{ list.data.attempt_count }}번<span v-if="list.data.broken_count > 0" class="warn"> · 깨진 기록 {{ list.data.broken_count }}개(보기만 하고 건너뜀)</span>
      </p>
      <p v-if="unreadNote(attempts.skipped)" class="small warn" data-test="models-list-unread">{{ unreadNote(attempts.skipped) }}</p>
      <table data-test="models-list">
        <thead>
          <tr>
            <th v-for="col in COLUMNS" :key="col.column" :class="{ num: col.numeric }" :aria-sort="ariaSort(col.column)" :data-test="`models-head-${col.column}`">
              <button type="button" class="models-sort" :data-test="`models-sort-${col.column}`" @click="sortBy(col.column)">
                {{ col.label }}<span class="models-sort__mark" aria-hidden="true">{{ ariaSort(col.column) === "ascending" ? " ▲" : ariaSort(col.column) === "descending" ? " ▼" : "" }}</span>
              </button>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="item in rows"
            :key="item.number"
            class="models-row"
            :class="{ 'models-row--selected': selected === item.number, 'models-row--bad': item.status === 'broken' || item.status === 'failed' }"
            :data-test="`models-row-${item.number}`"
            @click="open(item.number)"
          >
            <td class="num">
              <button type="button" class="plain" :aria-label="'시도 ' + item.number + ' 자세히 보기'" :aria-pressed="selected === item.number" @click.stop="open(item.number)">{{ item.number }}</button>
            </td>
            <td>{{ kindLabel(item.kind) }}</td>
            <td>
              {{ item.status === "broken" ? "—" : modelLabel(item) }}
              <span v-for="line in earlyDataLines(item)" :key="line" class="models-early" :data-test="`models-row-early-${item.number}`">{{ line }}</span>
            </td>
            <td>{{ formatKst(item.created_at ?? null) }}</td>
            <td>{{ statusLabel(item.status) }}</td>
            <td>{{ item.status === "broken" || item.status === "failed" ? item.error ?? "—" : scoreLine(item) }}</td>
            <td>{{ itemReturn(item) }}</td>
            <td>{{ item.status === "broken" ? "—" : holdoutLabel(item.holdout_seen, item) }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <div v-if="selected !== null" class="models-detail" data-test="models-detail">
      <h3>{{ kind === "allocation" ? "운용" : "예측" }} {{ selected }}번 자세히</h3>
      <p v-if="detail === null" class="muted">읽는 중</p>
      <p v-else-if="detail.failure" class="warn" data-test="models-detail-failure">{{ modelFailure(detail.failure.code) }}</p>
      <template v-else-if="detail.data">
        <template v-if="detail.data.status === 'broken'">
          <p class="warn" data-test="models-detail-broken">깨진 기록이라 읽지 못했다: {{ detail.data.error ?? "까닭 모름" }}</p>
        </template>
        <template v-else>
          <p>{{ kindLabel(detail.data.kind) }} · {{ modelLabel(detail.data) }} · {{ statusLabel(detail.data.status) }}</p>
          <p v-for="line in earlyDataLines(detail.data)" :key="line" class="models-early" data-test="models-detail-early">{{ line }}</p>
          <p v-if="detail.data.reason" class="small muted">{{ detail.data.reason }}</p>
          <p v-if="detail.data.error" class="warn">{{ detail.data.error }}</p>
          <p class="small models-warning">{{ SELECTION_WARNING }}</p>
          <p data-test="models-multiple">{{ multipleTestingLine(detail.data) }}</p>
          <p v-if="detail.data.validation" data-test="models-score">성적: {{ scoreLine(detail.data) }}</p>
          <p v-if="rewardLine(detail.data)" class="small" data-test="models-reward">
            {{ rewardLine(detail.data) }}. 정책이 배운 목표 값이라 수익률과 견주지 않는다.
          </p>
          <template v-if="detail.data.kind === 'strategy'">
            <p v-for="line in [...strategyLines(detail.data.validation, '비교 기간'), ...strategyLines(detail.data.whole, '검증 구간 전체')]" :key="line" data-test="models-strategy">
              {{ line }}
            </p>
          </template>
          <p v-else-if="detail.data.kind !== 'allocation' && detail.data.validation" data-test="models-comparison">
            비교 기간: {{ returnLine(detail.data.validation.total_return as never) }}
          </p>
          <p v-if="detail.data.kind !== 'strategy' && detail.data.whole" data-test="models-whole">
            검증 구간 전체: {{ returnLine(detail.data.whole.total_return as never) }}
          </p>
          <h4>구간마다의 성적</h4>
          <p v-if="unreadNote(foldsSkipped)" class="small warn" data-test="models-folds-unread">{{ unreadNote(foldsSkipped) }}</p>
          <table v-if="folds.length" data-test="models-folds">
            <thead><tr><th>구간</th><th>성적</th><th>그 밖</th></tr></thead>
            <tbody>
              <tr v-for="(fold, i) in folds" :key="i"><td>{{ fold.period }}</td><td>{{ fold.result }}</td><td>{{ fold.extra }}</td></tr>
            </tbody>
          </table>
          <p v-else class="muted">구간 성적이 없다.</p>
          <h4>견줄 기준</h4>
          <ul v-if="references.length" data-test="models-references">
            <li v-for="row in references" :key="row.text">
              {{ row.text }}
              <details v-if="row.more.length" class="small" data-test="models-reference-more">
                <summary>다른 지표 {{ row.more.length }}개</summary>
                {{ row.more.join(", ") }}
              </details>
            </li>
          </ul>
          <p v-else class="muted">견줄 기준이 없다.</p>
          <h4>최종 시험 구간</h4>
          <ul data-test="models-holdout">
            <li v-for="line in holdoutDetail(detail.data.holdout, detail.data)" :key="line">{{ line }}</li>
          </ul>
        </template>
      </template>
    </div>
  </section>
</template>

<style>
.models-current {
  padding: 12px 16px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
  margin-bottom: 16px;
}
.models-current h3 {
  margin: 0 0 8px;
}
.models-current__grid {
  display: grid;
  grid-template-columns: 90px 1fr;
  gap: 4px 12px;
  margin: 0;
}
.models-current__grid dt {
  font-weight: 700;
}
.models-current__grid dd {
  margin: 0;
}
.models-current__deployment {
  display: block;
  margin-top: 3px;
}
.models-mismatch {
  background: #fff4e5;
  border-left: 6px solid #e07b00;
  padding: 8px 12px;
  font-weight: 700;
}
.models-how {
  margin-top: 8px;
}
.models-tabs {
  display: flex;
  border-bottom: 1px solid #d5dbe5;
  margin-bottom: 8px;
}
.models-tab {
  border: none;
  border-bottom: 3px solid transparent;
  border-radius: 0;
  background: transparent;
  padding: 8px 16px;
}
.models-tab--active {
  border-bottom-color: #1f5fbf;
  font-weight: 700;
}
.models-warning {
  color: #8a5a00;
}
.models-row {
  cursor: pointer;
}
.models-sort {
  border: none;
  background: transparent;
  padding: 0;
  font: inherit;
  font-weight: 700;
  color: inherit;
  text-align: inherit;
  cursor: pointer;
}
.models-sort__mark {
  white-space: pre;
}
.models-early {
  display: block;
  color: #8a4b00;
  font-size: 13px;
  font-weight: 700;
}
.models-row--selected {
  background: #eef3fb;
}
.models-row--bad td {
  color: #a33;
}
.models-detail {
  margin-top: 16px;
  padding: 12px 16px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
}
</style>
