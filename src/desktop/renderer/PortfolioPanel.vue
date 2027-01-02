<!-- @doc: knowledge/semantic/design/Desktop.md#57-모델-관리-화면 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";

import type { ModelResult, ModelSource } from "../main/contract";
import { isPortfolioId, type PortfolioAttempt, type PortfolioList } from "../main/portfolioModels";
import { repeatedFailure } from "./dashboard";
import { useEngineConnection } from "./engineConnection";
import { formatShare, modelFailure, nextAttemptSort, portfolioQualification, readableItems, strategyLabel, unreadNote, type AttemptSort } from "./models";

const props = defineProps<{ models: ModelSource; shownFailure?: string | null }>();
const list = ref<ModelResult<PortfolioList> | null>(null);
const detail = ref<ModelResult<PortfolioAttempt> | null>(null);
const selected = ref<PortfolioAttempt | null>(null);
let listSeq = 0;
let detailSeq = 0;
const engine = useEngineConnection(clear, reload);
const supported = computed(() => props.models.listPortfolios !== undefined && props.models.showPortfolio !== undefined);
const missingApi = computed(() => ["bad_request", "not_found", "http_404"].includes(list.value?.failure?.code ?? ""));
const entries = computed(() => readableItems<PortfolioAttempt>(list.value?.data?.attempts));
const unreadable = computed(() => readableItems<NonNullable<PortfolioList["unreadable"]>[number]>(list.value?.data?.unreadable));
const items = computed(() => entries.value.items.filter((item) => isPortfolioId(item.id)));
const unreadCount = computed(() => entries.value.skipped + entries.value.items.length - items.value.length + unreadable.value.skipped);
const COLUMNS = [
  ["name", "이름"], ["strategy", "전략"], ["rules", "규칙 판"], ["qualification", "합격 상태"],
  ["gates", "관문"], ["allocations", "연결 운용 시도"], ["current", "사용 중"],
] as const;
type SortColumn = typeof COLUMNS[number][0];
const sort = ref<AttemptSort<SortColumn> | null>(null);

function portfolioName(item: PortfolioAttempt): string {
  return item.name || (item.status === "broken" ? "깨진 기록" : "이름 모름");
}

function statusText(value: boolean | null | undefined): string {
  return value === true ? "통과" : value === false ? "실패" : "모름";
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function gateText(item: PortfolioAttempt): string {
  const failed = strings(item.gates?.failed_conditions);
  return `확인 ${statusText(item.gates?.confirmation)} · 스트레스 ${statusText(item.gates?.stress)}${failed.length ? ` · 실패 조건 ${failed.join(", ")}` : ""}`;
}

function trials(item: PortfolioAttempt): number[] {
  const numbers = item.links?.allocation_trials;
  return Array.isArray(numbers) ? numbers.filter((number) => Number.isSafeInteger(number) && number > 0) : [];
}

function fields(value: Record<string, unknown> | null | undefined): Array<[string, string]> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return [];
  return Object.entries(value).flatMap(([name, scalar]) =>
    typeof scalar === "string" || typeof scalar === "number" || typeof scalar === "boolean" ? [[name, String(scalar)]] : []);
}

function sortKey(item: PortfolioAttempt, column: SortColumn): string | number | null {
  switch (column) {
    case "name": return item.name ?? null;
    case "strategy": return item.model?.strategy ? strategyLabel(item.model.strategy) : null;
    case "rules": return typeof item.model?.rules_version === "number" ? item.model.rules_version : null;
    case "qualification": return item.qualification == null ? null : portfolioQualification(item.qualification, item.rules_changed).text;
    case "gates": return item.gates ? gateText(item) : null;
    case "allocations": return trials(item)[0] ?? null;
    case "current": return typeof item.is_current === "boolean" ? Number(item.is_current) : null;
  }
}

const rows = computed(() => {
  const active = sort.value;
  if (!active) return items.value;
  const sign = active.direction === "ascending" ? 1 : -1;
  return items.value.map((item) => ({ item, key: sortKey(item, active.column) })).sort((a, b) => {
    if (a.key === null) return b.key === null ? 0 : 1;
    if (b.key === null) return -1;
    const order = typeof a.key === "number" && typeof b.key === "number" ? a.key - b.key : String(a.key).localeCompare(String(b.key), "ko");
    return sign * order;
  }).map(({ item }) => item);
});

function failed<T>(): ModelResult<T> {
  return { data: null, failure: { code: "bad_response", message: "2층 자료를 읽을 수 없다." } };
}

async function loadList(): Promise<void> {
  if (!engine.connected.value || !props.models.listPortfolios) return;
  const seq = ++listSeq;
  const reply = await props.models.listPortfolios().catch(() => failed<PortfolioList>());
  if (seq !== listSeq) return;
  list.value = reply;
  engine.reportFailure(reply.failure?.code);
}

async function open(item: PortfolioAttempt): Promise<void> {
  if (!engine.connected.value || !props.models.showPortfolio) return;
  const seq = ++detailSeq;
  detail.value = null;
  selected.value = item;
  const reply = await props.models.showPortfolio(item.id).catch(() => failed<PortfolioAttempt>());
  if (seq !== detailSeq) return;
  detail.value = reply;
  engine.reportFailure(reply.failure?.code);
}

function clear(): void {
  listSeq += 1;
  detailSeq += 1;
  list.value = null;
  detail.value = null;
}

function reload(): void {
  if (!supported.value) return;
  void loadList();
  if (selected.value !== null) void open(selected.value);
}

onMounted(reload);
onUnmounted(clear);
</script>

<template>
  <div data-test="portfolio-panel">
    <p v-if="!supported || missingApi" data-test="portfolio-unsupported">이 엔진은 2층 포트폴리오 목록을 제공하지 않습니다.</p>
    <p v-else-if="!engine.connected.value || list === null" class="muted">{{ engine.connected.value ? "2층 목록을 읽는 중" : "연결되면 2층 목록을 다시 읽습니다." }}</p>
    <p v-else-if="list.failure" class="warn" data-test="portfolio-failure">{{ repeatedFailure(modelFailure(list.failure.code), [shownFailure]) }}</p>
    <template v-else-if="list.data">
      <p v-if="unreadable.items.length || unreadCount" class="models-mismatch" data-test="portfolio-unreadable">
        읽지 못한 자료가 있습니다.
        <span v-for="(source, index) in unreadable.items" :key="index">
          {{ source.name ?? "자료 이름 모름" }} ({{ source.why ?? "까닭 모름" }}<template v-if="source.count != null"> · {{ source.count }}개</template>)
        </span>
        <span v-if="unreadCount">{{ unreadNote(unreadCount) }}</span>
      </p>
      <p v-if="items.length" class="small">
        전략 기록 {{ list.data.attempt_count ?? items.length }}개<span v-if="list.data.broken_count > 0" class="warn"> · 깨진 기록 {{ list.data.broken_count }}개</span>
      </p>
      <p v-else-if="unreadable.items.length || unreadCount" class="muted">표시할 수 있는 2층 기록이 없습니다.</p>
      <p v-else class="muted" data-test="portfolio-empty">2층 포트폴리오 기록이 없습니다.</p>
      <div v-if="rows.length" class="portfolio-table-wrap" tabindex="0" role="region" aria-label="2층 포트폴리오 목록">
        <table data-test="portfolio-list">
          <thead>
            <tr>
              <th v-for="[column, label] in COLUMNS" :key="column" scope="col" :aria-sort="sort?.column === column ? sort.direction : undefined">
                <button type="button" class="models-sort" :data-test="`portfolio-sort-${column}`" @click="sort = nextAttemptSort(sort, column)">
                  {{ label }}<span v-if="sort?.column === column" aria-hidden="true"> {{ sort.direction === "ascending" ? "↑" : "↓" }}</span>
                </button>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(item, index) in rows" :key="`${item.id}:${index}`" :class="{ 'models-row--bad': item.status === 'broken', 'models-row--selected': selected?.id === item.id }" data-test="portfolio-row">
              <td><button type="button" class="plain" :aria-label="`${portfolioName(item)} 자세히 보기`" :aria-pressed="selected?.id === item.id" @click="open(item)">{{ portfolioName(item) }}</button></td>
              <td v-if="item.status === 'broken'" colspan="6">{{ item.error ?? "까닭 모름" }}</td>
              <template v-else>
                <td>{{ item.model?.strategy ? strategyLabel(item.model.strategy) : "모름" }}</td>
                <td>{{ item.model?.rules_version ?? "모름" }}</td>
                <td :class="{ warn: portfolioQualification(item.qualification, item.rules_changed).warning }">
                  {{ portfolioQualification(item.qualification, item.rules_changed).text }}
                  <small v-if="item.model?.provisional"> · {{ item.model.provisional }}</small>
                </td>
                <td>{{ gateText(item) }}</td>
                <td>{{ trials(item).join(", ") || "—" }}</td>
                <td>{{ item.is_current === true ? "사용 중" : item.is_current === false ? "사용 안 함" : "모름" }}</td>
              </template>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <section v-if="selected && engine.connected.value" class="models-detail" data-test="portfolio-detail">
      <h3>{{ portfolioName(selected) }} 자세히</h3>
      <p v-if="detail === null" class="muted">읽는 중</p>
      <p v-else-if="detail.failure" class="warn">{{ detail.failure.code === "attempt_not_found" ? "이 ID의 2층 기록이 없습니다." : modelFailure(detail.failure.code) }}</p>
      <template v-else-if="detail.data">
        <p v-if="detail.data.status === 'broken'" class="warn">깨진 기록이라 읽지 못했습니다. {{ detail.data.error ?? "까닭 모름" }}</p>
        <template v-else>
          <p :class="{ warn: portfolioQualification(detail.data.qualification, detail.data.rules_changed).warning }">{{ portfolioQualification(detail.data.qualification, detail.data.rules_changed).text }}</p>
          <p>{{ gateText(detail.data) }}</p>
          <dl class="portfolio-fields">
            <dt>기존 전략 이름</dt><dd>{{ strings(detail.data.existing_names).join(", ") || "—" }}</dd>
            <dt>선택한 날</dt><dd>{{ detail.data.chosen_on ?? "모름" }}</dd>
            <dt>심사 기준 판</dt><dd>{{ detail.data.criteria_version ?? "모름" }}</dd>
            <dt>예측 실험 ID</dt><dd>{{ detail.data.links?.prediction_experiment_id ?? "—" }}</dd>
            <dt>연결 운용 시도</dt><dd>{{ trials(detail.data).join(", ") || "—" }}</dd>
            <dt>사용 중</dt><dd>{{ detail.data.links?.in_use === true ? "사용 중" : detail.data.links?.in_use === false ? "사용 안 함" : "모름" }}</dd>
            <template v-if="detail.data.weight != null"><dt>현재 비중</dt><dd>{{ formatShare(detail.data.weight) }}</dd></template>
            <template v-if="detail.data.trial_count != null"><dt>시도 횟수</dt><dd>{{ detail.data.trial_count }}</dd></template>
            <template v-if="detail.data.rebalance_days != null"><dt>리밸런싱 간격</dt><dd>{{ detail.data.rebalance_days }}일</dd></template>
            <template v-if="detail.data.left != null"><dt>빠진 전략</dt><dd>{{ detail.data.left }}</dd></template>
          </dl>
          <section v-for="[label, choice] in [['선택한 전략', detail.data.choice], ['기본값을 채운 전략', detail.data.resolved]] as const" :key="label">
            <h4>{{ label }}</h4>
            <template v-if="choice">
              <p>{{ choice.strategy ? strategyLabel(choice.strategy) : "전략 모름" }}</p>
              <template v-for="[title, values] in [['파라미터', choice.parameters], ['설정', choice.settings]] as const" :key="title">
                <h5>{{ title }}</h5>
                <dl v-if="fields(values).length" class="portfolio-fields">
                  <template v-for="[name, value] in fields(values)" :key="name"><dt>{{ name }}</dt><dd>{{ value }}</dd></template>
                </dl>
                <p v-else class="muted">표시할 값 없음</p>
              </template>
            </template>
            <p v-else class="muted">자료 없음</p>
          </section>
        </template>
      </template>
    </section>
  </div>
</template>

<style scoped>
.portfolio-table-wrap { overflow-x: auto; }
.portfolio-fields { display: grid; grid-template-columns: minmax(7rem, auto) minmax(0, 1fr); gap: 4px 12px; }
.portfolio-fields dt, .portfolio-fields dd { overflow-wrap: anywhere; }
.portfolio-fields dd { margin: 0; }
.portfolio-fields dt { font-weight: 600; }
.portfolio-table-wrap th { white-space: nowrap; }
.portfolio-table-wrap td { overflow-wrap: anywhere; }
</style>
