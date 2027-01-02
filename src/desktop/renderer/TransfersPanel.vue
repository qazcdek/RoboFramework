<script setup lang="ts">
// 입출금 칸: 고른 계좌의 입출금 목록과 기록 입력(Desktop.md 9.2). 증권사의 돈은 옮기지 않는다.
import { computed, ref, shallowRef, watch } from "vue";

import type { TradingAccount } from "../main/accounts";
import type { DashboardSource, HistoryResponse, TransferResult } from "../main/contract";
import { MAX_TRANSFER_NOTE_LENGTH } from "../main/contract";
import { accountName, checkTransferInput, transferOutcomeLine, transferRows, type TransferCheck, type TransferDirection } from "./transfers";

const props = defineProps<{
  history: HistoryResponse | null;
  // 계좌를 고르는 엔진이면 고른 계좌, 기존 모의 전용 엔진이면 undefined(입력 칸 없음).
  account: TradingAccount | undefined;
  record: NonNullable<DashboardSource["recordTransfer"]> | null;
  // 엔진이 꺼졌거나 연결을 확인하지 못했으면 보내지 않는다.
  blocked: boolean;
  connectionKey?: string;
}>();
const emit = defineEmits<{ recorded: [] }>();

const direction = ref<TransferDirection | null>(null);
const amount = ref("");
const note = ref("");
const problems = ref<Extract<TransferCheck, { ok: false }> | null>(null);
const confirming = ref<Extract<TransferCheck, { ok: true }> | null>(null);
const confirmingAccount = ref<TradingAccount | null>(null);
const sending = ref(false);
const result = ref<TransferResult | null>(null);
const resultConnection = ref<string | undefined>();
const awaitingHistory = shallowRef<Partial<Record<TradingAccount, { connection: string | undefined; history: HistoryResponse | null }>>>({});
const uncertainRequests = new Map<string, string>();

const rows = computed(() => transferRows(props.history?.transfers));
const canRecord = computed(() => props.history !== null && props.account !== undefined && props.record !== null);
const period = computed(() => (props.history?.from && props.history.to ? `${props.history.from}~${props.history.to}` : ""));
const checkingHistory = computed(() => {
  const check = props.account === undefined ? undefined : awaitingHistory.value[props.account];
  return check !== undefined && check.connection === props.connectionKey &&
    (props.history?.status !== "ok" || props.history === check.history);
});
const listNote = computed(() => {
  if (props.history === null) return "입출금 목록을 확인하지 못했습니다.";
  if (props.history.status === "broken") return `자료를 읽을 수 없음: ${props.history.problem ?? "까닭 모름"}`;
  if (props.history.status === "empty") return "자료 없음";
  return rows.value.length === 0 ? "이 기간의 입출금 없음" : null;
});

// 계좌를 바꾸면 입력과 확인을 거둔다. 보낸 요청의 결과는 계좌 이름과 함께 남긴다.
watch(
  [() => props.account, () => props.connectionKey],
  () => {
    if (sending.value) return;
    reset();
  },
);
watch([() => props.blocked, canRecord], ([blocked, available]) => {
  if (blocked || !available) cancel();
});

function reset(): void {
  direction.value = null;
  amount.value = "";
  note.value = "";
  problems.value = null;
  confirming.value = null;
  confirmingAccount.value = null;
}

function ask(): void {
  if (props.account === undefined || !canRecord.value || sending.value || props.blocked || checkingHistory.value) return;
  const check = checkTransferInput(direction.value, amount.value, note.value);
  if (!check.ok) {
    problems.value = check;
    confirming.value = null;
    return;
  }
  problems.value = null;
  confirming.value = check;
  confirmingAccount.value = props.account;
}

function cancel(): void {
  if (sending.value) return;
  confirming.value = null;
  confirmingAccount.value = null;
}

async function send(): Promise<void> {
  const check = confirming.value;
  const account = confirmingAccount.value;
  const connection = props.connectionKey;
  // 두 번 눌러도 한 번만 보낸다.
  if (check === null || account === null || account !== props.account || props.record === null || !canRecord.value ||
      sending.value || props.blocked || checkingHistory.value) return;
  const payload = JSON.stringify([account, check.amount, check.note]);
  const requestId = uncertainRequests.get(payload) ?? crypto.randomUUID();
  sending.value = true;
  try {
    result.value = await props.record(account, check.amount, check.note, requestId);
  } catch {
    result.value = { outcome: "unknown", account, amount: check.amount, note: check.note, recordedAt: null, code: "bad_response", message: null };
  } finally {
    sending.value = false;
    confirming.value = null;
    confirmingAccount.value = null;
  }
  resultConnection.value = connection;
  const sameAccount = props.account === account && props.connectionKey === connection;
  if (result.value.outcome === "unknown") {
    uncertainRequests.set(payload, requestId);
    awaitingHistory.value = { ...awaitingHistory.value, [account]: { connection, history: sameAccount ? props.history : null } };
  }
  if (result.value.outcome === "recorded") uncertainRequests.delete(payload);
  if (result.value.outcome === "recorded" || !sameAccount) reset();
  emit("recorded");
}
</script>

<template>
  <section v-if="history || result || sending" class="panel transfers" data-test="transfers">
    <h2>입출금 <span class="small">{{ period }}</span></h2>
    <table v-if="rows.length && history?.status === 'ok'" data-test="transfers-list">
      <thead>
        <tr><th>날짜</th><th>구분</th><th class="num">금액</th><th>메모</th></tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.key" data-test="transfers-row">
          <td>{{ row.day }}</td>
          <td>{{ row.direction }}</td>
          <td class="num">{{ row.amount }}</td>
          <td>
            <span v-if="row.automatic" class="transfers__auto" data-test="transfers-auto">자동보정</span>
            {{ row.note }}
          </td>
        </tr>
      </tbody>
    </table>
    <p v-else class="muted" data-test="transfers-empty">{{ listNote }}</p>

    <p v-if="result" class="transfers__result" :class="{ 'transfers__result--warn': result.outcome !== 'recorded' }" role="status" data-test="transfers-result">
      <span v-if="resultConnection !== connectionKey">이전 엔진 연결에서 보낸 요청입니다. </span>
      {{ transferOutcomeLine(result) }}
    </p>
    <p v-if="checkingHistory" class="warn small" data-test="transfers-recheck">
      새 이력을 확인할 때까지 기록을 기다려 주세요. 목록이 비었거나 읽을 수 없으면 장부에서 확인해 주세요.
    </p>

    <form v-if="canRecord" class="transfers__form" data-test="transfers-form" @submit.prevent="ask">
      <p class="small">증권사 앱에서 입금이나 출금을 한 뒤 그 금액을 여기에 적는다. 엔진이 손익과 손실 한도를 셀 때 뺀다.</p>
      <fieldset class="transfers__direction" :disabled="sending || confirming !== null">
        <legend>구분</legend>
        <label><input v-model="direction" type="radio" name="transfer-direction" value="deposit" data-test="transfers-deposit" /> 입금</label>
        <label><input v-model="direction" type="radio" name="transfer-direction" value="withdrawal" data-test="transfers-withdrawal" /> 출금</label>
      </fieldset>
      <p v-if="problems?.direction" class="warn small" data-test="transfers-direction-problem">{{ problems.direction }}</p>
      <label class="transfers__field">
        금액(원)
        <input v-model="amount" inputmode="numeric" autocomplete="off" placeholder="1,000,000" :disabled="sending || confirming !== null" data-test="transfers-amount" />
      </label>
      <p v-if="problems?.amount" class="warn small" data-test="transfers-amount-problem">{{ problems.amount }}</p>
      <label class="transfers__field">
        메모(선택)
        <input v-model="note" :maxlength="MAX_TRANSFER_NOTE_LENGTH + 20" autocomplete="off" :disabled="sending || confirming !== null" data-test="transfers-note" />
      </label>
      <p v-if="problems?.note" class="warn small" data-test="transfers-note-problem">{{ problems.note }}</p>
      <button v-if="confirming === null" type="submit" :disabled="sending || blocked || checkingHistory" data-test="transfers-ask">기록하기</button>
    </form>

    <div v-if="confirming && confirmingAccount" class="confirm transfers__confirm" data-test="transfers-confirm">
      <p>
        <strong :class="confirmingAccount === 'live' ? 'transfers__live' : 'transfers__paper'" data-test="transfers-confirm-account">{{ confirmingAccount === "live" ? "실전 계좌 · 실제 돈" : accountName(confirmingAccount) }}</strong>에 이렇게 기록할까요?
      </p>
      <dl class="transfers__summary">
        <dt>구분</dt><dd data-test="transfers-confirm-direction">{{ confirming.amount.startsWith("-") ? "출금" : "입금" }}</dd>
        <dt>금액</dt><dd data-test="transfers-confirm-amount">{{ confirming.won }} ({{ confirming.compact }})</dd>
        <dt>메모</dt><dd data-test="transfers-confirm-note">{{ confirming.note === "" ? "메모 없음" : confirming.note }}</dd>
      </dl>
      <p class="small">증권사의 돈은 옮기지 않고 엔진의 기록에만 남긴다.</p>
      <button type="button" class="danger" :disabled="sending || blocked || !canRecord || checkingHistory" data-test="transfers-send" @click="send">정말 기록한다</button>
      <button type="button" class="plain" :disabled="sending" data-test="transfers-cancel" @click="cancel">취소</button>
    </div>
  </section>
</template>

<style scoped>
.transfers__form {
  display: grid;
  gap: 6px;
  max-width: 420px;
  margin-top: 12px;
}
.transfers__direction {
  display: flex;
  gap: 16px;
  border: none;
  padding: 0;
  margin: 0;
}
.transfers__direction legend {
  padding: 0;
  margin-bottom: 4px;
}
.transfers__field {
  display: grid;
  gap: 2px;
}
.transfers__auto {
  display: inline-block;
  margin-right: 4px;
  padding: 0 6px;
  border-radius: 4px;
  background: #eef0f4;
  color: #384152;
  font-size: 12px;
  font-weight: 700;
}
.transfers__result {
  margin: 8px 0;
}
.transfers__result--warn {
  color: #a33;
  font-weight: 700;
}
.transfers__confirm {
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
}
.transfers__summary {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 12px;
  margin: 0;
  width: 100%;
}
.transfers__summary dd {
  margin: 0;
}
.transfers__live {
  color: #c62828;
}
.transfers__paper {
  color: #1f5fbf;
}
</style>
