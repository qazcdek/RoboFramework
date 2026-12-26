<script setup lang="ts">
// @doc: knowledge/semantic/design/Desktop.md#5111-에이전트-성적표
import type { ScoreboardWeekDifference } from "../main/agentScoreboard";

defineProps<{ rows: ScoreboardWeekDifference[] }>();
const difference = new Intl.NumberFormat("ko-KR", { signDisplay: "exceptZero", maximumSignificantDigits: 6 });
</script>

<template>
  <p v-if="rows.length === 0" class="small muted">견줄 수 있는 주가 없습니다.</p>
  <table v-else class="weeks" data-test="scoreboard-weeks">
    <caption>주마다의 차이</caption>
    <thead>
      <tr><th scope="col">주</th><th scope="col">모델 잰 수</th><th scope="col">무작위 잰 수</th><th scope="col">차이(m)</th></tr>
    </thead>
    <tbody>
      <tr v-for="(row, index) in rows" :key="index">
        <th scope="row">{{ row.week }}</th>
        <td>{{ row.n }}</td><td>{{ row.n_control }}</td><td>{{ difference.format(row.difference) }}</td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.weeks {
  width: 100%;
  table-layout: fixed;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}
.weeks caption {
  padding: 8px 0;
  text-align: left;
  font-weight: 600;
}
.weeks th,
.weeks td {
  padding-inline: 6px;
}
.weeks thead th:not(:first-child),
.weeks td {
  text-align: right;
}
</style>
