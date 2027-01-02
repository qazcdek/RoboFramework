<script setup lang="ts">
// Docker 정리 화면(Desktop.md 5.10): 상태, 설정, 미리 보기, 지금 정리하기. 앱은 docker를 부르지 않고 엔진 API만 부른다.
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import type {
  DockerCleanupChange,
  DockerCleanupPatch,
  DockerCleanupPreview,
  DockerCleanupResult,
  DockerCleanupSource,
  DockerCleanupStatus,
} from "../main/contract";
import {
  CACHE_CONFIRM,
  CLEANUP_NOTE,
  DEFAULT_SETTINGS,
  OFF_CONFIRM,
  ON_CONFIRM,
  REWRITE_CONFIRM,
  RUN_CONFIRM,
  WEEKDAYS,
  changeLines,
  cleanupView,
  daysProblem,
  finishedLine,
  previewLines,
  runBlocked,
  runLine,
  scheduleLabel,
  timeProblem,
  type ChangeLines,
} from "./dockerCleanup";
import { repeatedFailure } from "./dashboard";
import { useEngineConnection } from "./engineConnection";

const props = withDefaults(
  // active: 메뉴에서 이 화면이 보이는지. 숨겨졌다 다시 보이면 상태를 다시 읽는다(App이 화면을 지우지 않고 숨긴다).
  // shownFailure: 위의 연결 실패 알림에 이미 보이는 글. 같은 글은 다시 쓰지 않는다(5.6).
  defineProps<{ source: DockerCleanupSource; pollMs?: number; active?: boolean; shownFailure?: string | null }>(),
  { pollMs: 3000, active: true, shownFailure: null },
);

const status = ref<DockerCleanupResult<DockerCleanupStatus> | null>(null);
const preview = ref<DockerCleanupResult<DockerCleanupPreview> | null>(null);
const previewing = ref(false);
const asking = ref<"on" | "off" | "cache" | "run" | "rewrite" | null>(null);
const busy = ref(false);
const changeOut = ref<ChangeLines | null>(null);
const runOut = ref<{ text: string; failed: boolean } | null>(null);
// 이 화면에서 시작한 정리가 끝나기를 기다리는지. 시작 앞의 마지막 기록과 앞 요청의 시각, 도는 것을 보았는지를 둔다.
const waitingRun = ref(false);
let lastAtBefore: string | null = null;
let requestAtBefore: string | null = null;
let runSeen = false;
const form = ref({ schedule: "weekly", weekday: "sun", time: "04:30", days: 14 });
const formDirty = ref(false);
let seq = 0;
let pollTimer: ReturnType<typeof setTimeout> | undefined;
// 도는 정리를 보고 다시 읽는 중인지.
let polling = false;
let unmounted = false;

type SaveRequest = { before: boolean | null; turningOff: boolean; change: DockerCleanupChange; patch: DockerCleanupPatch };
let saving: SaveRequest | null = null;
let uncertain: SaveRequest | null = null;
let operationSeq = 0;
let previewSeq = 0;
let requestingRun = false;
const offline = { data: null, failure: { code: "unreachable", message: "엔진 연결을 기다린다." } };
const engine = useEngineConnection(disconnect, () => {
  if (props.active) void load();
});

const view = computed(() => cleanupView(engine.connected.value ? status.value : offline));
const settings = computed(() => status.value?.data?.settings ?? null);
const broken = computed(() => view.value.tone === "broken");
const blocked = computed(() => runBlocked(view.value, busy.value));
const previewText = computed(() => (preview.value === null ? null : previewLines(preview.value)));
const formProblem = computed(() => timeProblem(form.value.time) ?? daysProblem(Number(form.value.days)));
const patch = computed<DockerCleanupPatch>(() => {
  const now = settings.value;
  if (now === null) {
    return {};
  }
  const next: DockerCleanupPatch = {};
  if (form.value.schedule !== now.schedule) next.schedule = form.value.schedule;
  if (form.value.weekday !== now.weekday) next.weekday = form.value.weekday;
  if (form.value.time !== now.time) next.time = form.value.time;
  if (Number(form.value.days) !== now.build_cache.older_than_days) next.build_cache = { older_than_days: Number(form.value.days) };
  return next;
});
const canSave = computed(() => !busy.value && formProblem.value === null && Object.keys(patch.value).length > 0);

function syncForm(): void {
  const now = settings.value ?? DEFAULT_SETTINGS;
  form.value = { schedule: now.schedule, weekday: now.weekday, time: now.time, days: now.build_cache.older_than_days };
  formDirty.value = false;
}

function stopPoll(): void {
  if (pollTimer !== undefined) {
    clearTimeout(pollTimer);
    pollTimer = undefined;
  }
}

async function load(): Promise<DockerCleanupResult<DockerCleanupStatus>> {
  if (!engine.connected.value) return offline;
  const mine = ++seq;
  let next: DockerCleanupResult<DockerCleanupStatus>;
  try {
    next = await props.source.loadDockerCleanup();
  } catch {
    next = { data: null, failure: { code: "bad_response", message: "Docker 정리 상태를 읽다가 오류가 났다." } };
  }
  if (mine === seq && !unmounted) {
    status.value = next;
    if (uncertain !== null && next.data !== null) {
      const line = changeLines(uncertain.change, uncertain.before, uncertain.turningOff, next);
      const saved = next.data.settings;
      const patch = uncertain.patch;
      if (saved && (patch.schedule !== undefined || patch.weekday !== undefined || patch.time !== undefined)) {
        line.lines.push(`다시 읽은 주기: ${scheduleLabel(saved)}.`);
      }
      if (saved && patch.build_cache !== undefined) {
        line.lines.push(`다시 읽은 빌드 캐시: ${saved.build_cache.enabled ? "지움" : "지우지 않음"}, ${saved.build_cache.older_than_days}일.`);
      }
      changeOut.value = line;
      uncertain = null;
    }
    if (!formDirty.value) {
      syncForm();
    }
    stopPoll();
    if (next.data?.running === true) {
      runSeen = waitingRun.value || runSeen;
      // 도는 동안 다시 읽는다.
      pollTimer = setTimeout(() => void load(), props.pollMs);
    } else if (next.data === null && (waitingRun.value || polling)) {
      // 도는 동안 읽기가 한 번 실패해도 다시 읽기를 멈추지 않는다.
      pollTimer = setTimeout(() => void load(), props.pollMs);
    } else if (waitingRun.value && next.data !== null) {
      const newRecord = (next.data.last?.at ?? null) !== lastAtBefore || (next.data.last_request?.at ?? null) !== requestAtBefore;
      waitingRun.value = false;
      if (runSeen || newRecord) {
        runOut.value = finishedLine(next.data, requestAtBefore);
      } else {
        // 시작의 답을 잃었고 도는 것도 새 기록도 보지 못했다. 끝났다고 하지 않는다.
        runOut.value = { text: "정리가 시작된 흔적이 없다. 상태를 다시 읽거나 다시 정리한다.", failed: true };
      }
    }
    polling = next.data?.running === true || (next.data === null && polling);
    engine.reportFailure(next.failure?.code);
  }
  return next;
}

function disconnect(): void {
  seq += 1;
  operationSeq += 1;
  previewSeq += 1;
  stopPoll();
  status.value = null;
  preview.value = null;
  previewing.value = false;
  asking.value = null;
  uncertain = saving ?? uncertain;
  if (saving !== null) formDirty.value = false;
  if (uncertain !== null) {
    changeOut.value = changeLines(uncertain.change, uncertain.before, uncertain.turningOff);
  } else {
    changeOut.value = null;
  }
  if (waitingRun.value || requestingRun) {
    waitingRun.value = true;
    runOut.value = { text: "연결이 끊겨 정리 상태를 모른다. 연결되면 다시 읽는다.", failed: true };
  } else {
    runOut.value = null;
  }
  saving = null;
  requestingRun = false;
  busy.value = false;
}

function ask(kind: NonNullable<typeof asking.value>): void {
  asking.value = kind;
  changeOut.value = null;
}

async function send(body: DockerCleanupPatch, turningOff: boolean): Promise<void> {
  if (busy.value) {
    return;
  }
  if (!engine.connected.value) return;
  const before = view.value.enabled;
  const mine = ++operationSeq;
  const lost: DockerCleanupChange = { outcome: "unknown", status: null, state: null, code: "dropped", message: null };
  saving = { before, turningOff, change: lost, patch: body };
  uncertain = null;
  busy.value = true;
  asking.value = null;
  changeOut.value = null;
  let change: DockerCleanupChange;
  try {
    change = await props.source.setDockerCleanup(body);
  } catch {
    change = { outcome: "unknown", status: null, state: null, code: "bad_response", message: null };
  }
  if (mine !== operationSeq || unmounted) return;
  saving = null;
  changeOut.value = changeLines(change, before, turningOff);
  formDirty.value = false;
  if (change.outcome === "unknown" || (change.outcome === "refused" && change.state === null && change.code === "internal")) {
    uncertain = { before, turningOff, change, patch: body };
    status.value = null;
    preview.value = null;
    previewSeq += 1;
    previewing.value = false;
  }
  const reread = await load();
  if (mine !== operationSeq || unmounted) return;
  if (uncertain !== null && reread.data === null) {
    changeOut.value = changeLines(change, before, turningOff, reread);
  }
  busy.value = false;
}

function save(): void {
  if (canSave.value) {
    void send(patch.value, false);
  }
}

function rewrite(): void {
  void send(
    {
      enabled: false,
      schedule: form.value.schedule,
      weekday: form.value.weekday,
      time: form.value.time,
      build_cache: { enabled: false, older_than_days: Number(form.value.days) },
    },
    false,
  );
}

async function loadPreview(): Promise<void> {
  if (!engine.connected.value) return;
  const mine = ++previewSeq;
  previewing.value = true;
  let next: DockerCleanupResult<DockerCleanupPreview>;
  try {
    next = await props.source.previewDockerCleanup();
  } catch {
    next = { data: null, failure: { code: "bad_response", message: "미리 보기를 읽다가 오류가 났다." } };
  }
  if (mine === previewSeq && !unmounted) {
    preview.value = next;
    previewing.value = false;
    engine.reportFailure(next.failure?.code);
  }
}

async function run(): Promise<void> {
  if (busy.value || !engine.connected.value) {
    return;
  }
  const mine = ++operationSeq;
  busy.value = true;
  asking.value = null;
  lastAtBefore = status.value?.data?.last?.at ?? null;
  requestAtBefore = status.value?.data?.last_request?.at ?? null;
  runSeen = false;
  requestingRun = true;
  try {
    const result = await props.source.runDockerCleanup();
    if (mine !== operationSeq || unmounted) return;
    runOut.value = runLine(result);
    waitingRun.value = result.outcome !== "refused";
  } catch {
    if (mine !== operationSeq || unmounted) return;
    runOut.value = { text: "답을 받지 못해 정리가 시작됐는지 모른다. 상태를 다시 읽는다.", failed: true };
    waitingRun.value = true;
  }
  requestingRun = false;
  await load();
  if (mine === operationSeq) busy.value = false;
}

function touch(): void {
  formDirty.value = true;
}

onMounted(() => {
  void load();
});

watch(
  () => props.active,
  (now) => {
    // 다시 보이면 실제 상태를 읽는다. 요청 중이면 끝난 뒤에 읽는다(요청이 끝나면 늘 다시 읽는다).
    if (now && !busy.value) {
      void load();
    }
  },
);

onUnmounted(() => {
  unmounted = true;
  stopPoll();
});
</script>

<template>
  <section class="panel cleanup" :class="`cleanup--${view.tone}`" data-test="cleanup">
    <h2>Docker 정리</h2>
    <p class="small muted" data-test="cleanup-note">{{ CLEANUP_NOTE }}</p>

    <div class="cleanup__box" data-test="cleanup-status">
      <p class="cleanup__headline" data-test="cleanup-headline">{{ view.headline }}</p>
      <p v-if="view.failure" class="warn" data-test="cleanup-failure">{{ repeatedFailure(view.failure, [props.shownFailure]) }}</p>
      <p v-for="line in view.lines" :key="line" class="small" data-test="cleanup-line">{{ line }}</p>
      <p v-for="line in view.warnings" :key="line" class="small cleanup__warn" data-test="cleanup-warning">{{ line }}</p>
      <p v-if="status?.data?.settings_file" class="small muted" data-test="cleanup-files">
        설정 파일 {{ status.data.settings_file }} · 기록 파일 {{ status.data.log_file ?? "모름" }}
      </p>
      <button type="button" class="plain" :disabled="busy" data-test="cleanup-reload" @click="load">다시 읽기</button>
    </div>

    <p v-if="busy" class="small muted" data-test="cleanup-busy">바꾸는 중(엔진이 예약을 거는 데 몇 분 걸릴 수 있다)</p>
    <div v-if="changeOut" class="cleanup__result" data-test="cleanup-change">
      <p v-if="changeOut.alert" class="cleanup__alert" data-test="cleanup-alert">{{ changeOut.alert }}</p>
      <p v-for="line in changeOut.lines" :key="line" class="small" :class="{ cleanup__warn: changeOut.failed }" data-test="cleanup-change-line">{{ line }}</p>
    </div>

    <template v-if="view.tone !== 'unknown'">
      <div class="cleanup__box" data-test="cleanup-settings">
        <h3>설정</h3>
        <div v-if="asking === null" class="cleanup__buttons">
          <button v-if="view.enabled === false" type="button" class="cleanup__button" :disabled="busy" data-test="cleanup-on" @click="ask('on')">정리 켜기</button>
          <button v-if="view.enabled === true || broken" type="button" class="cleanup__button" :disabled="busy" data-test="cleanup-off" @click="ask('off')">정리 끄기</button>
          <template v-if="!broken && settings">
            <button v-if="!settings.build_cache.enabled" type="button" class="plain" :disabled="busy" data-test="cleanup-cache-on" @click="ask('cache')">빌드 캐시도 지우기</button>
            <button v-else type="button" class="plain" :disabled="busy" data-test="cleanup-cache-off" @click="send({ build_cache: { enabled: false } }, false)">빌드 캐시 지우지 않기</button>
          </template>
        </div>
        <div v-else-if="asking === 'on' || asking === 'off' || asking === 'cache' || asking === 'rewrite'" class="cleanup__confirm" data-test="cleanup-confirm">
          <template v-if="asking === 'on'">
            <p v-for="line in ON_CONFIRM(settings?.build_cache.enabled === true)" :key="line" data-test="cleanup-confirm-text">{{ line }}</p>
          </template>
          <p v-else-if="asking === 'off'" data-test="cleanup-confirm-text">{{ OFF_CONFIRM }}</p>
          <p v-else-if="asking === 'cache'" data-test="cleanup-confirm-text">{{ CACHE_CONFIRM(settings?.build_cache.older_than_days ?? 14) }}</p>
          <p v-else data-test="cleanup-confirm-text">{{ REWRITE_CONFIRM }}</p>
          <button
            type="button"
            class="cleanup__button"
            :disabled="busy"
            data-test="cleanup-confirm-button"
            @click="
              asking === 'on'
                ? send({ enabled: true }, false)
                : asking === 'off'
                  ? send({ enabled: false }, true)
                  : asking === 'cache'
                    ? send({ build_cache: { enabled: true } }, false)
                    : rewrite()
            "
          >
            {{ asking === "on" ? "켠다" : asking === "off" ? "끈다" : asking === "cache" ? "빌드 캐시도 지운다" : "새로 쓴다" }}
          </button>
          <button type="button" class="plain" :disabled="busy" data-test="cleanup-cancel" @click="asking = null">취소</button>
        </div>

        <div class="cleanup__form" data-test="cleanup-form">
          <label>주기
            <select v-model="form.schedule" :disabled="busy" data-test="cleanup-schedule" @change="touch">
              <option value="daily">매일</option>
              <option value="weekly">매주</option>
            </select>
          </label>
          <label v-if="form.schedule === 'weekly'">요일
            <select v-model="form.weekday" :disabled="busy" data-test="cleanup-weekday" @change="touch">
              <option v-for="[code, label] in WEEKDAYS" :key="code" :value="code">{{ label }}</option>
            </select>
          </label>
          <label>시각 <input v-model="form.time" :disabled="busy" maxlength="5" size="5" data-test="cleanup-time" @input="touch" /></label>
          <label>빌드 캐시 날수 <input v-model.number="form.days" :disabled="busy" type="number" min="1" max="3650" data-test="cleanup-days" @input="touch" /></label>
          <button v-if="!broken" type="button" :disabled="!canSave" data-test="cleanup-save" @click="save">저장</button>
          <button v-else type="button" :disabled="busy || formProblem !== null || asking !== null" data-test="cleanup-rewrite" @click="ask('rewrite')">이 설정으로 새로 쓰기(꺼진 채)</button>
        </div>
        <p v-if="formProblem" class="small cleanup__warn" data-test="cleanup-form-problem">{{ formProblem }}</p>
      </div>

      <div class="cleanup__box" data-test="cleanup-preview">
        <h3>미리 보기</h3>
        <button type="button" class="plain" :disabled="previewing" data-test="cleanup-preview-button" @click="loadPreview">미리 보기</button>
        <p v-if="previewing" class="small muted" data-test="cleanup-previewing">지울 것을 세는 중(최대 2분)</p>
        <template v-if="previewText && !previewing">
          <p v-for="line in previewText.warnings" :key="line" class="small cleanup__warn" data-test="cleanup-preview-warning">{{ line }}</p>
          <p v-for="line in previewText.lines" :key="line" class="small" data-test="cleanup-preview-line">{{ line }}</p>
        </template>
      </div>

      <div class="cleanup__box" data-test="cleanup-run">
        <h3>지금 정리하기</h3>
        <div v-if="asking !== 'run'">
          <button type="button" class="cleanup__button" :disabled="blocked !== null" data-test="cleanup-run-button" @click="ask('run')">지금 정리하기</button>
          <p v-if="blocked" class="small muted" data-test="cleanup-run-blocked">{{ blocked }}</p>
        </div>
        <div v-else class="cleanup__confirm" data-test="cleanup-run-confirm">
          <p v-for="line in RUN_CONFIRM(settings?.build_cache ?? null)" :key="line" data-test="cleanup-run-confirm-text">{{ line }}</p>
          <button type="button" class="cleanup__button" :disabled="busy" data-test="cleanup-run-confirm-button" @click="run">정리한다</button>
          <button type="button" class="plain" :disabled="busy" data-test="cleanup-run-cancel" @click="asking = null">취소</button>
        </div>
        <p v-if="runOut" class="small" :class="{ cleanup__warn: runOut.failed }" data-test="cleanup-run-result">{{ runOut.text }}</p>
      </div>
    </template>
  </section>
</template>

<style>
.cleanup {
  border-left: 6px solid #1f5fbf;
}
.cleanup--off {
  border-left-color: #6b7280;
}
.cleanup--broken {
  border-left-color: #e07b00;
}
.cleanup--unknown {
  border-left-color: #9ca3af;
  background: #f3f4f6;
}
.cleanup__headline {
  font-size: 22px;
  font-weight: 700;
  margin: 4px 0;
}
.cleanup__box {
  margin-top: 12px;
  padding-top: 8px;
  border-top: 1px solid #e5e7eb;
}
.cleanup__box h3 {
  margin: 0 0 6px;
}
/* 앱 전체의 .small(회색)보다 앞서게 한다. */
.cleanup .cleanup__warn {
  color: #b45309;
}
.cleanup__alert {
  background: #fde8e8;
  border-left: 6px solid #b91c1c;
  color: #7f1d1d;
  font-weight: 700;
  padding: 8px 12px;
}
.cleanup__buttons,
.cleanup__confirm,
.cleanup__form {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin: 8px 0;
}
.cleanup__confirm p {
  width: 100%;
  margin: 0;
}
.cleanup__button {
  background: #e8f0fb;
  border-color: #1f5fbf;
  color: #1f5fbf;
  font-weight: 700;
}
/* 누를 수 없을 때는 "저장"처럼 흐리게 한다. */
.cleanup__button:disabled {
  background: #f3f4f6;
  border-color: #d1d5db;
  color: #9ca3af;
  font-weight: 400;
  cursor: not-allowed;
}
</style>
