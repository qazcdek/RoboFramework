<script setup lang="ts">
// 계좌 화면의 자동 투자 칸(Desktop.md 5.9). 긴급 정지와 다른 것이라 파란색·회색만 쓰고 자리를 나눈다.
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import type { AutoTradingChange, AutoTradingResult, AutoTradingSource } from "../main/contract";
import { useEngineConnection } from "./engineConnection";
import {
  AUTO_TRADING_NOTE,
  OFF_CONFIRM,
  afterUnknownLine,
  autoTradingView,
  changeLine,
  onConfirmLines,
  type ResultLine,
} from "./autoTrading";

// 불리언 prop은 주지 않으면 거짓이 되므로 active의 기본을 참으로 둔다.
const props = withDefaults(defineProps<{
  source: AutoTradingSource;
  // 긴급 정지: 참 켜짐, 거짓 꺼짐, null 모름.
  halted: boolean | null;
  // 바뀌면 다시 읽는다(계좌 자료를 새로 읽을 때마다 App이 바꾼다).
  refreshKey: number;
  // 답을 받지 못하고 다시 읽어도 그대로일 때 한 번 더 읽기까지 기다리는 시간.
  lateMs?: number;
  // 메뉴에서 계좌 화면이 보이는지. 숨겨진 동안에는 refreshKey가 바뀌어도 읽지 않고, 다시 보이면 읽는다(5.6).
  active?: boolean;
  installed?: boolean;
  locked?: boolean;
  credentialsId?: number | null;
  paperEnableOnly?: boolean;
  readOnly?: boolean;
}>(), { active: true });
const emit = defineEmits<{ state: [result: AutoTradingResult | null] }>();

const result = ref<AutoTradingResult | null>(null);
const asking = ref<"on" | "off" | null>(null);
const reason = ref("");
const busy = ref(false);
const outcome = ref<ResultLine | null>(null);
const confirmedOn = ref(false);
let seq = 0;
// 바꾸는 요청의 차례. 끄기·켜기를 새로 누르면 늘어, 앞 요청의 늦은 답이 새 결과 글을 덮지 못한다.
let turn = 0;
let lateTimer: ReturnType<typeof setTimeout> | undefined;
let changing: boolean | null = null;
let uncertain: boolean | null = null;
const offline: AutoTradingResult = { state: null, failure: { code: "unreachable", message: "엔진 연결을 기다린다." } };
const engine = useEngineConnection(disconnect, () => {
  if (props.active) void load();
});

const view = computed(() => autoTradingView(engine.connected.value || confirmedOn.value ? result.value : offline, props.halted, props.readOnly));

// 읽은 결과와, 그 결과가 화면에 쓰였는지(더 새 읽기가 없었는지).
async function read(): Promise<{ next: AutoTradingResult; applied: boolean }> {
  if (!engine.connected.value) return { next: offline, applied: false };
  const mine = ++seq;
  let next: AutoTradingResult;
  try {
    next = await props.source.loadAutoTrading();
  } catch {
    next = { state: null, failure: { code: "bad_response", message: "자동 투자 상태를 읽다가 오류가 났다." } };
  }
  // 늦게 온 옛 답은 버린다.
  if (mine === seq) {
    if (confirmedOn.value && next.state === null) {
      engine.reportFailure(next.failure?.code);
      return { next: result.value ?? offline, applied: false };
    }
    confirmedOn.value = false;
    result.value = next;
    emit("state", next);
    if (uncertain !== null && next.state !== null) {
      outcome.value = afterUnknownLine(next, uncertain, true);
      uncertain = null;
    }
    // 결과 글이 말하는 상태와 지금 읽은 상태가 다르면 그 글을 지운다.
    if (outcome.value?.claims !== null && outcome.value !== null && next.state !== null && next.state.enabled !== outcome.value.claims) {
      outcome.value = null;
    }
    // 켜기 확인 칸은 꺼짐일 때만 둔다(켜짐이나 모름이 되었으면 닫는다). 요청 중이면 그 요청이 끝난 뒤 닫힌다.
    if (asking.value === "on" && !busy.value && next.state?.enabled !== false) {
      cancel();
    }
    engine.reportFailure(next.failure?.code);
  }
  return { next, applied: mine === seq };
}

async function load(): Promise<AutoTradingResult> {
  return (await read()).next;
}

function stopLate(): void {
  if (lateTimer !== undefined) {
    clearTimeout(lateTimer);
    lateTimer = undefined;
  }
}

function disconnect(): void {
  seq += 1;
  stopLate();
  if (props.installed && (busy.value || confirmedOn.value)) {
    if (!confirmedOn.value) {
      result.value = null;
      emit("state", null);
    }
    return;
  }
  turn += 1;
  uncertain = changing ?? uncertain;
  changing = null;
  if (asking.value !== "off" || busy.value) cancel();
  busy.value = false;
  result.value = null;
  emit("state", null);
  outcome.value = uncertain === null ? null : afterUnknownLine(offline, uncertain, true);
}

function ask(kind: "on" | "off"): void {
  if (props.locked || busy.value) return;
  confirmedOn.value = false;
  stopLate();
  turn += 1;
  changing = null;
  uncertain = null;
  asking.value = kind;
  reason.value = "";
  outcome.value = null;
}

function cancel(): void {
  asking.value = null;
  reason.value = "";
}

async function confirm(): Promise<void> {
  if (asking.value === null || busy.value || props.locked || props.readOnly) {
    return;
  }
  // "모름"이나 켜짐에서는 켜기를 보내지 않는다.
  if (asking.value === "on" && (!engine.connected.value || result.value?.state?.enabled !== false)) {
    cancel();
    return;
  }
  stopLate();
  const mine = ++turn;
  seq += 1;
  const wanted = asking.value === "on";
  const before = result.value?.state?.enabled ?? null;
  changing = wanted;
  busy.value = true;
  let change: AutoTradingChange;
  try {
    change = await props.source.setAutoTrading(wanted, reason.value);
  } catch {
    change = { outcome: "unknown", state: null, code: "bad_response", message: null };
  }
  if (mine !== turn) return;
  const line = changeLine(change, wanted, before);
  outcome.value = line;
  if (props.installed && wanted && change.outcome === "changed" && change.state?.enabled === true) {
    confirmedOn.value = true;
    result.value = { state: change.state, failure: null };
    emit("state", result.value);
  }
  if (change.outcome === "unknown" || !wanted) {
    result.value = null;
    emit("state", null);
  }
  asking.value = null;
  reason.value = "";
  busy.value = false;
  // 답이 무엇이든 다시 읽어 지금 상태를 보인다. 답을 받지 못했으면 다시 읽은 결과로 글을 고친다.
  const { next, applied } = await read();
  if (mine !== turn) return;
  const reread = applied ? next : result.value ?? offline;
  if (change.outcome === "unknown") {
    outcome.value = afterUnknownLine(reread, wanted, false);
    if (reread.state === null) uncertain = wanted;
    if (reread.state !== null && reread.state.enabled !== wanted) {
      // 엔진이 늦게 바꿀 수 있다. 몇 초 뒤 한 번 더 읽어 결과 글을 고친다.
      lateTimer = setTimeout(() => {
        lateTimer = undefined;
        void read().then(({ next: late, applied }) => {
          // 기다리는 동안 새 요청이 있었거나 더 새 읽기가 화면을 고쳤으면 이 늦은 답은 글을 바꾸지 않는다.
          if (mine === turn && applied) {
            outcome.value = afterUnknownLine(late, wanted, true);
            if (late.state === null) uncertain = wanted;
          }
        });
      }, props.lateMs ?? 3000);
    }
  } else if (!wanted) {
    if (reread.state === null) {
      uncertain = wanted;
    } else if (reread.state.enabled) {
      const warning = afterUnknownLine(reread, wanted, true);
      outcome.value = change.outcome === "refused"
        ? { ...warning, text: `${warning.text} ${line.text}` }
        : warning;
    }
  }
  changing = null;
}

onUnmounted(() => {
  seq += 1;
  turn += 1;
  stopLate();
});

onMounted(() => {
  void load();
});

let lastCredentialsId: number | null = null;
watch(() => props.credentialsId, (id) => {
  if (id == null || id === lastCredentialsId) return;
  lastCredentialsId = id;
  if (confirmedOn.value) {
    confirmedOn.value = false;
    result.value = null;
    outcome.value = null;
    emit("state", null);
  }
}, { immediate: true });

watch(
  () => props.refreshKey,
  () => {
    if (!busy.value && props.active) {
      void load();
    }
  },
);

watch(
  () => props.active,
  (now) => {
    if (!now) {
      // 떠날 때 요청 중이 아니면 확인 칸과 까닭을 닫는다(키 화면처럼).
      if (!busy.value) {
        cancel();
      }
    } else if (!busy.value) {
      // 다시 보이면 실제 상태를 읽는다. 요청 중이면 요청이 끝난 뒤 늘 다시 읽는다.
      void load();
    }
  },
);
</script>

<template>
  <section class="panel auto" :class="`auto--${view.tone}`" data-test="auto">
    <h2>자동 투자</h2>
    <p class="small muted" data-test="auto-note">{{ AUTO_TRADING_NOTE }}</p>
    <p class="auto__headline" data-test="auto-headline">{{ view.headline }}</p>
    <p v-for="line in view.lines" :key="line" class="small" data-test="auto-line">{{ line }}</p>
    <p v-for="line in view.warnings" :key="line" class="small auto__warn" data-test="auto-warning">{{ line }}</p>

    <div v-if="asking === null" class="auto__buttons">
      <button v-if="view.canTurnOff && !paperEnableOnly && !readOnly" type="button" class="auto__button" :disabled="busy || locked" data-test="auto-off" @click="ask('off')">자동 투자 끄기</button>
      <button v-if="view.canTurnOn && !readOnly" type="button" class="auto__button" :disabled="busy || locked" data-test="auto-on" @click="ask('on')">{{ paperEnableOnly ? "모의 자동 투자 켜기" : "자동 투자 켜기" }}</button>
      <button type="button" class="plain" :disabled="busy || locked" data-test="auto-reload" @click="load">다시 읽기</button>
    </div>
    <div v-else class="auto__confirm" data-test="auto-confirm">
      <template v-if="asking === 'off'">
        <p data-test="auto-confirm-text">{{ OFF_CONFIRM }}</p>
      </template>
      <template v-else>
        <p v-for="line in onConfirmLines(halted)" :key="line" data-test="auto-confirm-text">{{ line }}</p>
      </template>
      <input v-model="reason" maxlength="200" placeholder="까닭(선택)" data-test="auto-reason" />
      <button type="button" class="auto__button" :disabled="busy || locked" data-test="auto-confirm-button" @click="confirm">
        {{ asking === "off" ? "끈다" : "켠다" }}
      </button>
      <button type="button" class="plain" :disabled="busy" data-test="auto-cancel" @click="cancel">취소</button>
    </div>
    <p v-if="busy" class="small muted" data-test="auto-busy">바꾸는 중</p>
    <div aria-live="polite">
      <p v-if="outcome" class="small" :class="{ auto__warn: outcome.failed }" data-test="auto-result">{{ outcome.text }}</p>
    </div>
  </section>
</template>

<style>
.auto {
  border-left: 6px solid #1f5fbf;
}
.auto--off {
  border-left-color: #6b7280;
}
.auto--unknown {
  border-left-color: #9ca3af;
  background: #f3f4f6;
}
.auto__headline {
  font-size: 22px;
  font-weight: 700;
  margin: 4px 0;
}
/* 앱 전체의 .small(회색)보다 앞서게 한다. */
.auto .auto__warn {
  color: #b45309;
}
.auto__buttons,
.auto__confirm {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin-top: 8px;
}
.auto__confirm p {
  width: 100%;
  margin: 0;
}
.auto__confirm input {
  flex: 1;
  padding: 6px;
}
.auto__button {
  background: #e8f0fb;
  border-color: #1f5fbf;
  color: #1f5fbf;
  font-weight: 700;
}
</style>
