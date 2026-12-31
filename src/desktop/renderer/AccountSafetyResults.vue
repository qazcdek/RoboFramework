<!-- @doc: knowledge/semantic/design/Desktop.md#9-모의와-실전-계좌 -->
<script setup lang="ts">
import type { AccountOutcomes, AccountReachReport, TradingAccount } from "../main/accounts";
import type { AutoTradingChange, StopResult } from "../main/contract";

const props = defineProps<{
  stop?: StopResult;
  off?: AutoTradingChange;
  reach: AccountReachReport | null;
  reread?: AccountOutcomes<boolean | null>;
  previous?: boolean;
}>();
const names = { paper: "모의", live: "실전" };
const accounts: TradingAccount[] = ["paper", "live"];

function result(account: TradingAccount): boolean | null {
  if (props.stop) {
    if (props.stop.accounts) return props.stop.accounts[account]?.stopped ?? null;
    return account === "paper" && props.stop.outcome === "stopped" ? true : null;
  }
  if (props.off?.accounts) return props.off.accounts[account]?.enabled ?? null;
  return account === "paper" && props.off?.outcome === "changed" ? props.off.state?.enabled ?? null : null;
}

function resultLabel(account: TradingAccount): string {
  const value = result(account);
  if (props.stop) {
    if (released(account)) return "정지 해제 확인";
    if (value === true) return props.stop.accounts?.[account]?.already_halted ? "이미 정지 중" : "정지 확인";
    return value === false ? "정지 요청 실패" : "정지 여부 모름";
  }
  return value === false ? "꺼짐 확인" : value === true ? "아직 켜짐" : "자동 투자 상태 모름";
}

function released(account: TradingAccount): boolean {
  return props.stop !== undefined && !props.previous && result(account) === true && props.reread?.[account] === false;
}

function sharedLabel(account: TradingAccount): string {
  const state = props.reach?.accounts[account]?.[props.stop ? "halt" : "auto_trading"]?.status;
  return state === "same" ? "매매 서비스와 같은 파일" : state === "different" ? "매매 서비스와 다른 파일" : "매매 서비스와 같은 파일인지 확인 못함";
}

function needsFallback(account: TradingAccount): boolean {
  const expected = props.stop !== undefined;
  const kind = expected ? "halt" : "auto_trading";
  return props.previous || released(account) || result(account) !== expected || props.reach?.accounts[account]?.[kind]?.status !== "same";
}
</script>

<template>
  <section class="account-result" :data-test="stop ? 'account-stop-results' : 'account-off-results'" role="status">
    <h2>{{ stop ? "긴급 정지 결과" : "자동 투자 끄기 결과" }}</h2>
    <p v-if="previous">이전 연결에서 보낸 요청입니다.</p>
    <ul>
      <li v-for="account in accounts" :key="account" :data-test="`account-result-${account}`">
        <strong>{{ names[account] }} · {{ resultLabel(account) }}</strong>
        <span v-if="stop?.accounts?.[account]?.code === 'halt_file_shared'"> · 모의와 정지 파일이 같습니다.</span>
        <span v-else-if="(stop?.accounts ?? off?.accounts)?.[account]?.code"> · {{ (stop?.accounts ?? off?.accounts)?.[account]?.code }}</span>
        <span v-if="!previous">
          · {{ sharedLabel(account) }}<template v-if="reach?.accounts[account]?.[stop ? 'halt' : 'auto_trading']?.code">
            ({{ reach.accounts[account]?.[stop ? 'halt' : 'auto_trading'].code }})
          </template>
        </span>
        <span v-if="!stop && !previous && reread && Object.hasOwn(reread, account)"> · 다시 읽은 상태 {{ reread[account] === true ? "켜짐" : reread[account] === false ? "꺼짐" : "모름" }}</span>
        <p v-if="needsFallback(account)" class="warning">
          <template v-if="stop">매매를 멈춰야 하면 텔레그램에서 <code>/halt</code>를 보내세요.</template>
          <template v-else>자동 투자를 꺼야 하면 텔레그램에서 <code>{{ account === "live" ? "/auto off 실전" : "/auto off" }}</code>를 보내세요.</template>
        </p>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.account-result { margin-block: .8rem; padding: .75rem 1rem; border: 1px solid #cbd5e1; border-radius: .625rem; background: #fff; }
h2 { font-size: 1rem; margin: 0; }
ul { display: grid; gap: .55rem; list-style: none; padding: 0; margin: .5rem 0 0; }
.warning { color: #934414; margin: .2rem 0 0; }
</style>
