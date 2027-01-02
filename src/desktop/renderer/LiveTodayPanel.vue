<!-- @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import type { LiveToday } from "../main/accounts";
import { formatKst, formatWon } from "./dashboard";

const props = defineProps<{ today: LiveToday | null; receivedAt: number }>();
const emit = defineEmits<{ expiry: [] }>();
const current = ref(performance.now());
let timer: ReturnType<typeof setInterval> | undefined;
let requestedFor: string | null = null;

const question = {
  not_asked: "아직 묻지 않음", not_needed: "묻지 않는 날", waiting: "승인 대기",
  approved: "승인됨", rejected: "거절됨", expired: "만료됨",
};
const order = { not_yet: "아직 시작 안 함", started: "회차 종료 미확인", done: "회차 종료", skipped: "주문하지 않음" };
const lock = { open: "잠금 없음", running: "매매 도는 중", locked: "실전 잠김" };
const permit = { valid: "유효함", none: "허가 없음", not_yet: "아직 유효하지 않음", expired: "만료됨" };
const level = { read: "조회와 시험 회차", ask: "날마다 승인한 날만 주문", run: "목록 전송 후 주문", sell: "매도만" };

function label(values: Record<string, string>, state?: string | null): string {
  return state != null && Object.hasOwn(values, state) ? values[state] : "모름";
}

const remaining = computed(() => {
  if (props.today?.question.state !== "waiting") return null;
  const due = Date.parse(props.today.question.expires_at ?? "");
  const asOf = Date.parse(props.today.as_of ?? "");
  return Number.isFinite(due) && Number.isFinite(asOf) ? due - asOf - Math.max(0, current.value - props.receivedAt) : null;
});

function tick(): void {
  current.value = performance.now();
  const expires = props.today?.question.expires_at;
  if (expires && expires !== requestedFor && remaining.value !== null && remaining.value <= 0) {
    requestedFor = expires;
    emit("expiry");
  }
}

watch(() => props.today, tick);
onMounted(() => { tick(); timer = setInterval(tick, 1000); });
onUnmounted(() => { if (timer !== undefined) clearInterval(timer); });
</script>

<template>
  <section class="live-today" aria-label="실전 오늘 상태" data-test="live-today">
    <h2>실전 오늘 상태 <small v-if="today">{{ today.day }}</small></h2>
    <p v-if="today?.status === 'broken'" class="unknown">일부 자료를 읽을 수 없음<span v-if="today.problem"> · {{ today.problem }}</span></p>
    <p v-if="today?.status === 'empty'" class="unknown">오늘 기록 없음</p>
    <dl>
      <div>
        <dt>승인 요청</dt>
        <dd :class="{unknown: !today?.question.state}" data-test="live-question">
          {{ remaining !== null && remaining <= 0 ? "기한 지남 · 확인 중" : label(question, today?.question.state) }}
          <small v-if="today?.question.expires_at">
            만료 {{ formatKst(today.question.expires_at) }}
            <span v-if="remaining !== null && remaining > 0"> · {{ Math.ceil(remaining / 60000) }}분 남음</span>
          </small>
          <small>답은 텔레그램에서만 할 수 있습니다.</small>
        </dd>
      </div>
      <div>
        <dt>매매 회차</dt>
        <dd :class="{unknown: !today?.order.state}">{{ label(order, today?.order.state) }}<small v-if="today?.order.detail">{{ today.order.detail }}</small></dd>
      </div>
      <div>
        <dt>잠금</dt>
        <dd :class="{locked: today?.lock.state === 'locked', unknown: !today?.lock.state}" data-test="live-lock">
          <span v-if="today?.lock.state === 'locked'" aria-hidden="true">🔒 </span><span v-else-if="!today?.lock.state" aria-hidden="true">? </span>{{ label(lock, today?.lock.state) }}
          <template v-if="today?.lock.state === 'locked'">
            <small>{{ today.lock.since ? formatKst(today.lock.since) : "잠긴 시각 모름" }}</small>
            <small>{{ today.lock.cause === "unreadable" ? "까닭을 읽을 수 없음" : today.lock.cause ?? "까닭 모름" }}</small>
            <small v-if="today.lock.message">{{ today.lock.message }}</small>
            <small>컴퓨터의 <code>live clear</code>로만 풀립니다.</small>
          </template>
        </dd>
      </div>
      <div>
        <dt>허가</dt>
        <dd :class="{unknown: !today?.permit.state}" data-test="live-permit">
          {{ label(permit, today?.permit.state) }}
          <small v-if="today?.permit.level">{{ label(level, today.permit.level) }}</small>
          <small v-if="today?.permit.from || today?.permit.until">{{ today?.permit.from ?? "모름" }} ~ {{ today?.permit.until ?? "모름" }}</small>
          <small v-if="today?.permit.max_account_value != null">허가 총자산 한도 {{ formatWon(today.permit.max_account_value) }}</small>
        </dd>
      </div>
    </dl>
  </section>
</template>

<style scoped>
.live-today { padding: 1rem; margin-block: 1rem; border: 1px solid #d6deea; border-radius: .75rem; background: #fff; }
h2 { margin: 0 0 .6rem; font-size: 1.1rem; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(12rem, 100%), 1fr)); gap: 1rem; margin: 0; }
dt { color: #475569; font-size: .875rem; }
dd { margin: .15rem 0 0; overflow-wrap: anywhere; }
small { display: block; font-size: .875rem; font-weight: normal; }
h2 small { display: inline; color: #475569; }
.unknown { color: #535b66; }
.locked { color: #a61b1b; font-size: 1.05rem; font-weight: 700; }
</style>
