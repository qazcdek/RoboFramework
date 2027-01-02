<script setup lang="ts">
// 전략 카드 화면(Desktop.md 5.11): 에이전트 상태와 멈춤, 카드 목록, 카드 기록, 거절·보류·되돌리기.
// 엔진 API의 /v1/agents/...만 부른다. 카드의 글과 링크는 밖에서 왔으므로 글로만 보이고 HTML로 풀지 않는다.
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import type {
  AgentCardList,
  AgentChange,
  AgentChoice,
  AgentJournal,
  AgentLinkOpener,
  AgentResult,
  AgentSource,
  AgentStatus,
} from "../main/contract";
import { AGENT_STATUSES, MAX_AGENT_NOTE_LENGTH, isAllowedLink } from "../main/contract";
import {
  AGENTS_NOTE,
  REJECT_CONFIRM,
  RESUME_CONFIRM,
  activityView,
  cardRows,
  changeText,
  cleanLink,
  reloadNote,
  failureText,
  journalView,
  listNotes,
  statusLabel,
  statusView,
} from "./agents";
import { repeatedFailure } from "./dashboard";
import { useEngineConnection } from "./engineConnection";
import AgentScoreboardPanel from "./AgentScoreboardPanel.vue";

const props = withDefaults(
  // active: 메뉴에서 이 화면이 보이는지. 다시 보이면 새로 읽고, 보이는 동안만 상태를 30초마다 읽는다.
  // shownFailure: 위의 연결 실패 알림에 이미 보이는 글. 같은 글은 다시 쓰지 않는다(5.6).
  defineProps<{ source: AgentSource; opener?: AgentLinkOpener | null; active?: boolean; pollMs?: number; now?: () => Date; shownFailure?: string | null }>(),
  { opener: null, active: true, pollMs: 30000, now: () => new Date(), shownFailure: null },
);

const status = ref<AgentResult<AgentStatus> | null>(null);
const list = ref<AgentResult<AgentCardList> | null>(null);
const journal = ref<AgentJournal | null>(null);
const journalFailure = ref<string | null>(null);
const selected = ref<string | null>(null);
const filterStatus = ref<string>("");
const filterSource = ref<string>("");
const filterTitle = ref("");
const note = ref("");
const asking = ref<"resume" | "reject" | null>(null);
const busy = ref(false);
const result = ref<{ text: string; failed: boolean } | null>(null);
const linkOut = ref<string | null>(null);
let statusSeq = 0;
let listSeq = 0;
let journalSeq = 0;
let timer: ReturnType<typeof setInterval> | undefined;
let unmounted = false;
type ChangeRequest = { action: "stop" | "resume" | AgentChoice; title: string | null; cardId: string | null };
let changing: ChangeRequest | null = null;
let uncertain: ChangeRequest | null = null;
const engine = useEngineConnection(disconnect, () => {
  if (props.active) {
    void reloadAll();
    startPoll();
  }
});

const sview = computed(() => statusView(status.value));
// 에이전트가 한 일(5.11). 상태를 읽지 못했으면 없다.
const activity = computed(() => (status.value?.data ? activityView(status.value.data) : null));
const statusFailure = computed(() => repeatedFailure(sview.value.failure, [props.shownFailure]));
const listFailure = computed(() =>
  list.value?.data === null ? repeatedFailure(failureText(list.value.failure), [props.shownFailure, sview.value.failure]) : null,
);
const rows = computed(() =>
  list.value?.data == null
    ? []
    : cardRows(
        list.value.data,
        { status: null, source: filterSource.value === "" ? null : filterSource.value, title: filterTitle.value },
        props.now(),
      ),
);
const notes = computed(() =>
  list.value?.data == null
    ? null
    : listNotes(list.value.data, filterStatus.value !== "" || filterSource.value !== "" || filterTitle.value.trim() !== "", rows.value.length),
);
// 일지의 모양이 틀려 글로 만들지 못하면 읽지 못한 것으로 보인다.
const jread = computed(() => {
  if (journal.value === null) {
    return { view: null, broken: false };
  }
  try {
    return { view: journalView(journal.value), broken: false };
  } catch {
    return { view: null, broken: true };
  }
});
const jview = computed(() => jread.value.view);
const canUndo = computed(() => journal.value?.status === "held" || journal.value?.status === "rejected_by_human");

function readFailed(): AgentResult<never> {
  return { data: null, failure: { code: "bad_response", message: "주 프로세스에서 답을 받지 못했다.", from: "app" } };
}

async function loadStatus(): Promise<void> {
  if (!engine.connected.value) return;
  const mine = ++statusSeq;
  let next: AgentResult<AgentStatus>;
  try {
    next = await props.source.loadAgentStatus();
  } catch {
    next = readFailed();
  }
  if (mine === statusSeq && !unmounted) {
    status.value = next;
    if (uncertain?.cardId === null && typeof next.data?.stopped === "boolean") {
      showReadback(uncertain, next.data.stopped ? "에이전트 멈춤" : "에이전트 도는 중");
    }
    engine.reportFailure(next.failure?.from === "app" ? next.failure.code : null);
  }
}

async function loadList(): Promise<void> {
  if (!engine.connected.value) return;
  const mine = ++listSeq;
  let next: AgentResult<AgentCardList>;
  try {
    next = await props.source.listAgentCards(filterStatus.value === "" ? null : filterStatus.value);
  } catch {
    next = readFailed();
  }
  if (mine === listSeq && !unmounted) {
    list.value = next;
    engine.reportFailure(next.failure?.from === "app" ? next.failure.code : null);
  }
}

async function loadJournal(cardId: string): Promise<void> {
  if (!engine.connected.value) return;
  const mine = ++journalSeq;
  let next: AgentResult<AgentJournal>;
  try {
    next = await props.source.showAgentCard(cardId);
  } catch {
    next = readFailed();
  }
  if (mine !== journalSeq || unmounted) {
    return;
  }
  // 기록을 읽지 못해도 목록은 그대로 둔다.
  journal.value = next.data;
  journalFailure.value = next.data === null ? failureText(next.failure) : null;
  if (uncertain?.cardId === cardId && typeof next.data?.status === "string") {
    showReadback(uncertain, statusLabel(next.data.status));
  }
  engine.reportFailure(next.failure?.from === "app" ? next.failure.code : null);
}

// 바꾸는 요청의 차례와 카드를 열 때의 차례를 따로 센다.
let changeSeq = 0;
let openSeq = 0;

function unknownLine(request: ChangeRequest) {
  return changeText(request.action, { outcome: "unknown", data: null, failure: null }, request.title);
}

function showReadback(request: ChangeRequest, observed: string): void {
  result.value = { text: `${unknownLine(request).text} 다시 읽은 상태: ${observed}.`, failed: false };
  uncertain = null;
}

function disconnect(): void {
  statusSeq += 1;
  listSeq += 1;
  journalSeq += 1;
  changeSeq += 1;
  stopPoll();
  uncertain = changing ?? uncertain;
  changing = null;
  busy.value = false;
  status.value = null;
  list.value = null;
  journal.value = null;
  journalFailure.value = null;
  asking.value = null;
  note.value = "";
  result.value = uncertain === null ? null : unknownLine(uncertain);
}

function open(cardId: string): void {
  selected.value = cardId;
  asking.value = null;
  openSeq += 1;
  uncertain = null;
  result.value = null;
  linkOut.value = null;
  note.value = "";
  journal.value = null;
  void loadJournal(cardId);
}

async function reloadAll(): Promise<void> {
  if (!engine.connected.value) return;
  const pending = uncertain;
  await Promise.all([loadStatus(), loadList(), selected.value === null ? Promise.resolve() : loadJournal(selected.value)]);
  if (pending !== null && pending === uncertain && engine.connected.value) {
    const line = unknownLine(pending);
    result.value = { ...line, text: reloadNote(line, "unknown", false) };
  }
}

async function change(
  action: "stop" | "resume" | AgentChoice,
  run: () => Promise<AgentChange>,
  title: string | null = null,
): Promise<void> {
  if (busy.value || (action !== "stop" && !engine.connected.value)) {
    return;
  }
  busy.value = true;
  asking.value = null;
  changeSeq += 1;
  const mine = changeSeq;
  const openedAt = openSeq;
  uncertain = null;
  result.value = null;
  changing = { action, title, cardId: action === "stop" || action === "resume" ? null : selected.value };
  let out: AgentChange;
  try {
    out = await run();
  } catch {
    out = { outcome: "unknown", data: null, failure: null };
  }
  if (mine !== changeSeq || unmounted) {
    return;
  }
  const line = changeText(action, out, title);
  if (out.outcome === "unknown") {
    uncertain = changing;
    if (action === "stop" || action === "resume") {
      status.value = null;
    } else {
      list.value = null;
      journal.value = null;
    }
  }
  changing = null;
  busy.value = false;
  // 멈춤과 다시 돎의 결과는 늘 보인다. 카드의 결정은 그사이 다른 카드를 열었으면 실패나 모름일 때만 보인다(글에 카드 제목이 있다).
  const cardAction = action !== "stop" && action !== "resume";
  const moved = openSeq !== openedAt;
  if (mine === changeSeq && !(cardAction && moved && out.outcome === "done")) {
    result.value = line;
  }
  // 답이 온 뒤의 다시 읽기는 늘 한다.
  await reloadAll();
}

function stop(): void {
  // 멈춤은 한 번에 보낸다.
  void change("stop", () => props.source.stopAgents());
}

function resume(): void {
  void change("resume", () => props.source.resumeAgents());
}

function decide(choice: AgentChoice): void {
  const cardId = selected.value;
  if (cardId === null) {
    return;
  }
  const text = note.value.slice(0, MAX_AGENT_NOTE_LENGTH);
  const title = typeof journal.value?.title === "string" ? journal.value.title : null;
  void change(choice, () => props.source.decideAgentCard(cardId, choice, text), title);
}

async function openLink(url: string): Promise<void> {
  const href = cleanLink(url);
  if (props.opener === null || href === null || !isAllowedLink(href)) {
    return;
  }
  let opened = false;
  try {
    opened = await props.opener.openAgentLink(href);
  } catch {
    opened = false;
  }
  linkOut.value = opened ? null : "브라우저를 열지 못했다. 주소를 복사해 연다.";
}

function startPoll(): void {
  stopPoll();
  if (props.pollMs > 0 && engine.connected.value) {
    timer = setInterval(() => void loadStatus(), props.pollMs);
  }
}

function stopPoll(): void {
  if (timer !== undefined) {
    clearInterval(timer);
    timer = undefined;
  }
}

watch(filterStatus, () => void loadList());
watch(
  () => props.active,
  (active) => {
    if (active) {
      void reloadAll();
      startPoll();
    } else {
      stopPoll();
    }
  },
);

onMounted(() => {
  void reloadAll();
  if (props.active) {
    startPoll();
  }
});

onUnmounted(() => {
  unmounted = true;
  stopPoll();
});
</script>

<template>
  <div class="agents" data-test="agents">
    <p class="agents__note">{{ AGENTS_NOTE }}</p>

    <section class="panel" data-test="agents-status">
      <h2>에이전트</h2>
      <p class="agents__headline" :class="`agents__headline--${sview.tone}`" data-test="agents-headline">{{ sview.headline }}</p>
      <p v-if="!engine.connected.value" class="small muted">엔진 연결을 기다린다.</p>
      <p v-if="statusFailure" class="notice notice--warn" data-test="agents-status-failure">{{ statusFailure }}</p>
      <details v-if="status?.failure" class="small">
        <summary>자세히 보기</summary>
        <p class="agents__text">{{ status.failure.from === "engine" ? "엔진" : "앱" }} · {{ status.failure.code }} · {{ status.failure.message }}</p>
      </details>
      <p v-for="line in sview.lines" :key="line" class="agents__line" data-test="agents-status-line">{{ line }}</p>
      <p v-for="line in sview.warnings" :key="line" class="agents__warn" data-test="agents-status-warning">{{ line }}</p>
      <p v-for="line in sview.alarms" :key="line" class="agents__alarm" data-test="agents-status-alarm">{{ line }}</p>
      <div v-if="sview.stops.length > 0" class="agents__stops" data-test="agents-stops">
        <h3>멈춘 까닭과 다시 돌리는 방법</h3>
        <p
          v-for="line in sview.stops"
          :key="line.text"
          class="agents__text"
          :class="{ agents__alarm: line.alarm }"
          data-test="agents-stop-note"
        >{{ line.text }}</p>
      </div>
      <details
        v-if="activity"
        class="agents__activity"
        :class="{ 'agents__activity--attention': activity.attention }"
        :open="activity.attention"
        data-test="agents-activity"
      >
        <summary data-test="agents-activity-title">{{ activity.title }}</summary>
        <p v-for="line in activity.alarms" :key="line" class="agents__alarm" data-test="agents-activity-alarm">{{ line }}</p>
        <h3>그만둔 일</h3>
        <div v-for="(line, index) in activity.givenUp" :key="index" class="agents__given-up" data-test="agents-given-up">
          <p class="agents__alarm">{{ line.text }}</p>
          <code v-if="line.command" data-test="agents-given-up-command">{{ line.command }}</code>
        </div>
        <p v-for="line in activity.unknowns" :key="line" class="agents__warn" data-test="agents-activity-unknown">{{ line }}</p>
        <p v-if="activity.givenUpNote" class="agents__text" data-test="agents-given-up-note">{{ activity.givenUpNote }}</p>
        <template v-if="activity.trade">
          <h3>운용 시도와 강화학습</h3>
          <p v-for="line in activity.trade.alarms" :key="line" class="agents__alarm" data-test="agents-trade-alarm">{{ line }}</p>
          <p v-for="line in activity.trade.lines" :key="line" class="agents__text" data-test="agents-trade-line">{{ line }}</p>
        </template>
        <template v-if="activity.closed">
          <h3>시험 계산을 시작하지 못한 날(지난 7일)</h3>
          <p
            v-for="(line, index) in activity.closed.lines"
            :key="index"
            class="agents__text"
            :class="{ agents__alarm: line.alarm }"
            data-test="agents-closed-line"
          >{{ line.text }}</p>
        </template>
        <h3>쓴 돈</h3>
        <p v-for="line in activity.money" :key="line" class="agents__text" data-test="agents-activity-money">{{ line }}</p>
        <h3>이번 주에 쓴 몫</h3>
        <p v-for="line in activity.week" :key="line" class="agents__text" data-test="agents-activity-week">{{ line }}</p>
        <h3>실행마다</h3>
        <div v-for="run in activity.runs" :key="run.label" class="agents__run" data-test="agents-activity-run">
          <p class="agents__run-name" :class="{ agents__alarm: run.broken }">{{ run.label }}</p>
          <p class="agents__text">{{ run.lines.join(" · ") }}</p>
        </div>
      </details>
      <details v-if="sview.details.length > 0" class="small" data-test="agents-status-details">
        <summary>자세히 보기</summary>
        <p v-for="[name, reason] in sview.details" :key="name" class="agents__text">{{ name }} · {{ reason }}</p>
      </details>
      <div class="agents__actions">
        <button v-if="sview.tone !== 'stopped'" type="button" class="danger" data-test="agents-stop" :disabled="busy" @click="stop">모두 멈춤</button>
        <button v-if="sview.tone === 'stopped'" type="button" data-test="agents-resume" :disabled="busy" @click="asking = 'resume'">다시 돌리기</button>
        <button type="button" class="plain" data-test="agents-reload" @click="reloadAll">새로 고침</button>
      </div>
      <div v-if="asking === 'resume'" class="confirm" data-test="agents-resume-confirm">
        <p>{{ RESUME_CONFIRM }}</p>
        <button type="button" data-test="agents-resume-yes" :disabled="busy" @click="resume">다시 돌린다</button>
        <button type="button" class="plain" data-test="agents-resume-no" @click="asking = null">취소</button>
      </div>
      <p v-if="result" class="agents__result" :class="{ 'agents__result--fail': result.failed }" data-test="agents-result">{{ result.text }}</p>
    </section>

    <AgentScoreboardPanel v-if="source.loadAgentScoreboard" :load="source.loadAgentScoreboard" :active="active" />

    <div class="agents__columns">
      <section class="panel" data-test="agents-list">
        <h2>전략 카드</h2>
        <div class="agents__filters">
          <label>상태
            <select v-model="filterStatus" data-test="agents-filter-status">
              <option value="">전체</option>
              <option v-for="item in AGENT_STATUSES" :key="item" :value="item">{{ statusLabel(item) }}</option>
            </select>
          </label>
          <label>출처
            <select v-model="filterSource" data-test="agents-filter-source">
              <option value="">전체</option>
              <option value="arxiv">arXiv 논문</option>
              <option value="alpha_list">공개 알파 목록</option>
              <option value="other">그 밖</option>
            </select>
          </label>
          <label>제목
            <input v-model="filterTitle" maxlength="100" placeholder="제목의 글자" data-test="agents-filter-title" />
          </label>
        </div>
        <p v-if="listFailure" class="notice notice--warn" data-test="agents-list-failure">{{ listFailure }}</p>
        <details v-if="list?.failure" class="small">
          <summary>자세히 보기</summary>
          <p class="agents__text">{{ list.failure.from === "engine" ? "엔진" : "앱" }} · {{ list.failure.code }} · {{ list.failure.message }}</p>
        </details>
        <template v-if="notes">
          <p v-for="line in notes.warnings" :key="line" class="agents__warn" data-test="agents-list-warning">{{ line }}</p>
          <p v-if="notes.empty" class="muted" data-test="agents-empty">{{ notes.empty }}</p>
          <details v-if="list?.data && (list.data.broken.length > 0 || list.data.broken_decisions.length > 0)" class="small" data-test="agents-list-details">
            <summary>자세히 보기</summary>
            <p v-for="name in list.data.broken" :key="`f${name}`" class="agents__text">읽을 수 없는 파일: {{ name }}</p>
            <p v-for="name in list.data.broken_decisions" :key="`d${name}`" class="agents__text">결정이 깨진 카드: {{ name }}</p>
          </details>
        </template>
        <ul class="agents__rows">
          <li v-for="row in rows" :key="row.cardId">
            <button
              type="button"
              class="agents__row"
              :class="{ 'agents__row--selected': selected === row.cardId }"
              :data-test="`agents-row-${row.cardId}`"
              @click="open(row.cardId)"
            >
              <span class="agents__title">{{ row.title }}</span>
              <span class="small">{{ row.status }} · {{ row.source }} · {{ row.since }}</span>
              <span v-if="row.stale" class="agents__stale">{{ row.stale }}</span>
            </button>
          </li>
        </ul>
      </section>

      <section class="panel agents__journal" data-test="agents-journal">
        <h2>카드 기록</h2>
        <p v-if="selected === null" class="muted">왼쪽에서 카드를 고르면 무엇을 했는지 보인다.</p>
        <p v-if="journalFailure" class="notice notice--warn" data-test="agents-journal-failure">{{ journalFailure }}</p>
        <p v-else-if="jread.broken" class="notice notice--warn" data-test="agents-journal-failure">엔진의 답을 읽을 수 없다.</p>
        <template v-if="jview">
          <h3 class="agents__jtitle" data-test="agents-journal-title">{{ jview.title }}</h3>
          <p class="small">{{ jview.status }}</p>
          <p v-for="line in jview.warnings" :key="line" class="agents__warn">{{ line }}</p>
          <h4>무슨 생각인가</h4>
          <p class="agents__text" data-test="agents-journal-idea">{{ jview.idea ?? "설명이 없다." }}</p>
          <h4>어디서 왔나</h4>
          <p>{{ jview.source }}<span v-if="jview.sourceTitle"> · {{ jview.sourceTitle }}</span></p>
          <p v-if="jview.link" class="agents__text">
            <span data-test="agents-journal-link">{{ jview.link.url }}</span>
            <button
              v-if="jview.link.allowed && opener !== null"
              type="button"
              class="plain"
              data-test="agents-open-link"
              @click="openLink(jview.link.url)"
            >브라우저로 열기</button>
            <span v-else-if="!jview.link.allowed" class="agents__warn" data-test="agents-link-refused"> 정해진 곳이 아니라 열지 않는다.</span>
          </p>
          <p v-if="linkOut" class="agents__warn">{{ linkOut }}</p>
          <h4>식</h4>
          <p class="agents__text agents__formula" data-test="agents-journal-formula">{{ jview.formula }}</p>
          <p v-if="jview.horizon" class="small">{{ jview.horizon }}</p>
          <h4>지나온 상태</h4>
          <ul><li v-for="line in jview.history" :key="line" class="agents__text">{{ line }}</li></ul>
          <h4>사람의 결정</h4>
          <ul><li v-for="line in jview.decisions" :key="line" class="agents__text">{{ line }}</li></ul>
          <h4>시험 결과</h4>
          <ul><li v-for="line in jview.tests" :key="line" class="agents__text">{{ line }}</li></ul>
          <p data-test="agents-journal-cost">{{ jview.cost }}</p>

          <div class="agents__decide">
            <input v-model="note" :maxlength="MAX_AGENT_NOTE_LENGTH" placeholder="메모(선택, 400자까지)" data-test="agents-note" />
            <button type="button" class="danger" data-test="agents-reject" :disabled="busy" @click="asking = 'reject'">거절</button>
            <button type="button" data-test="agents-hold" :disabled="busy" @click="decide('hold')">보류</button>
            <button v-if="canUndo" type="button" data-test="agents-approve" :disabled="busy" @click="decide('approve')">되돌리기(허락)</button>
          </div>
          <div v-if="asking === 'reject'" class="confirm" data-test="agents-reject-confirm">
            <p>{{ REJECT_CONFIRM }}</p>
            <button type="button" class="danger" data-test="agents-reject-yes" :disabled="busy" @click="decide('reject')">거절한다</button>
            <button type="button" class="plain" data-test="agents-reject-no" @click="asking = null">취소</button>
          </div>

          <details data-test="agents-details">
            <summary>자세히 보기</summary>
            <table>
              <tbody>
                <tr v-for="[key, value] in jview.details" :key="key"><th>{{ key }}</th><td class="agents__text">{{ value }}</td></tr>
              </tbody>
            </table>
          </details>
        </template>
      </section>
    </div>
  </div>
</template>

<style>
.agents__note {
  color: #4b5563;
}
.agents__headline {
  font-size: 20px;
  font-weight: 700;
  margin: 0 0 6px;
}
.agents__headline--stopped {
  color: #c62828;
}
.agents__headline--unknown {
  color: #6b7280;
}
.agents__line {
  margin: 2px 0;
}
.agents__warn,
.agents__stale {
  color: #b45309;
  font-weight: 600;
}
.agents__actions,
.agents__decide,
.agents__filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
  margin-top: 8px;
}
.agents__result {
  margin: 8px 0 0;
}
.agents__result--fail {
  color: #c62828;
  font-weight: 700;
}
.agents__alarm {
  color: #c62828;
  font-weight: 700;
}
.agents__activity {
  margin-top: 8px;
  padding: 6px 12px;
  border: 1px solid #d0d7de;
  border-radius: 6px;
}
.agents__activity summary {
  cursor: pointer;
  font-weight: 600;
}
.agents__activity--attention {
  border-color: #c62828;
  border-left-width: 4px;
}
.agents__activity--attention summary {
  color: #c62828;
}
.agents__activity p {
  margin: 2px 0;
}
.agents__activity h3 {
  margin: 10px 0 4px;
  font-size: 14px;
}
.agents__given-up code {
  display: block;
  overflow-wrap: anywhere;
  font-size: 12px;
  margin-bottom: 6px;
}
.agents__run {
  margin-bottom: 6px;
}
.agents__run-name {
  margin: 4px 0 0;
  font-weight: 600;
}
.agents__stops {
  margin-top: 8px;
  padding: 8px 12px;
  border-left: 4px solid #b45309;
  background: #fff8e1;
}
.agents__stops h3 {
  font-size: 14px;
  margin: 0 0 4px;
}
.agents__columns {
  display: grid;
  grid-template-columns: 2fr 3fr;
  gap: 12px;
}
.agents__rows {
  list-style: none;
  padding: 0;
  margin: 8px 0 0;
}
.agents__row {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  width: 100%;
  text-align: left;
  margin-bottom: 4px;
}
.agents__row--selected {
  border-color: #1f5fbf;
  background: #eef4ff;
}
.agents__title,
.agents__text,
.agents__jtitle {
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.agents__formula {
  font-family: monospace;
}
.agents__decide input {
  flex: 1;
  padding: 6px;
}
</style>
