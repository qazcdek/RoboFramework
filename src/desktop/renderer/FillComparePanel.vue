<script setup lang="ts">
// 체결 견줌 화면: 선택한 계좌의 체결과 백테스트의 가정을 하루와 한 달로 본다. 읽기만 하고 바꾸는 단추는 없다.
import { computed, onMounted, onUnmounted, ref } from "vue";

import type { FillCompareDay, FillCompareMonth, FillCompareResult, FillCompareSource } from "../main/contract";
import { repeatedFailure } from "./dashboard";
import { useEngineConnection } from "./engineConnection";
import { dayView, FILL_INTRO, fillFailureText, isAbsentFeature, MOCK_SERVER_NOTE, monthView } from "./fillCompare";

// shownFailure: 위의 연결 실패 알림에 이미 보이는 글. 같은 글은 다시 쓰지 않는다(5.6).
const props = withDefaults(defineProps<{ source: FillCompareSource; shownFailure?: string | null; live?: boolean }>(), { shownFailure: null });

const dayInput = ref("");
const monthInput = ref("");
const day = ref<FillCompareResult<FillCompareDay> | null>(null);
const month = ref<FillCompareResult<FillCompareMonth> | null>(null);
// 늦게 온 옛 응답을 버리려고 읽기마다 번호를 매긴다.
let daySeq = 0;
let monthSeq = 0;
const engine = useEngineConnection(disconnect, reload);

const dayShown = computed(() => (day.value?.data ? dayView(day.value.data, props.live) : null));
const monthShown = computed(() => (month.value?.data ? monthView(month.value.data) : null));
const sample = computed(() => day.value?.source === "sample" || month.value?.source === "sample");
const dayFailure = computed(() =>
  day.value?.failure ? repeatedFailure(fillFailureText(day.value.failure.code), [props.shownFailure]) : null,
);
// 한 달 칸은 하루 칸과 같은 실패 글을 되풀이하지 않는다. "아직 없는 기능"은 고장이 아니므로 두 칸 모두 그대로 쓴다.
const monthFailure = computed(() => {
  const failure = month.value?.failure;
  if (!failure) {
    return null;
  }
  const text = fillFailureText(failure.code);
  if (isAbsentFeature(failure.code)) {
    return text;
  }
  const dayCode = day.value?.failure?.code;
  return repeatedFailure(text, [props.shownFailure, dayCode === undefined ? null : fillFailureText(dayCode)]);
});

function failed<T>(): FillCompareResult<T> {
  return { source: "app", data: null, failure: { code: "bad_response", message: "주 프로세스에서 답을 받지 못했다." } };
}

async function loadDay(): Promise<void> {
  if (!engine.connected.value) return;
  const seq = ++daySeq;
  day.value = null;
  let result: FillCompareResult<FillCompareDay>;
  try {
    result = await props.source.loadFillDay(dayInput.value === "" ? null : dayInput.value);
  } catch {
    result = failed();
  }
  if (seq === daySeq) {
    day.value = result;
    engine.reportFailure(result.failure?.code);
  }
}

async function loadMonth(): Promise<void> {
  if (!engine.connected.value) return;
  const seq = ++monthSeq;
  month.value = null;
  let result: FillCompareResult<FillCompareMonth>;
  try {
    result = await props.source.loadFillMonth(monthInput.value === "" ? null : monthInput.value);
  } catch {
    result = failed();
  }
  if (seq === monthSeq) {
    month.value = result;
    engine.reportFailure(result.failure?.code);
  }
}

function disconnect(): void {
  daySeq += 1;
  monthSeq += 1;
  day.value = null;
  month.value = null;
}

function reload(): void {
  void loadDay();
  void loadMonth();
}

onMounted(reload);
onUnmounted(disconnect);
</script>

<template>
  <section class="panel fills" data-test="fills">
    <h2>
      {{ live ? "실전 체결 견줌" : "체결 견줌" }}
      <span v-if="sample" class="fills-sample" data-test="fills-sample">예시 자료</span>
    </h2>
    <p class="small">{{ live ? "실전 계좌의 기록된 체결을 당일 시가 근처에서 체결된다는 백테스트 가정과 견줍니다." : FILL_INTRO }}</p>
    <p v-if="!live" class="fills-mock" data-test="fills-mock-note">{{ MOCK_SERVER_NOTE }}</p>

    <div class="fills-block" data-test="fills-day">
      <div class="fills-head">
        <h3>하루<span v-if="dayShown">: {{ dayShown.title }}</span></h3>
        <label class="small">
          날짜
          <input v-model="dayInput" type="date" data-test="fills-day-input" @change="loadDay" />
        </label>
      </div>
      <p v-if="day === null" class="muted" data-test="fills-day-pending">{{ engine.connected.value ? "읽는 중" : "체결 내역 모름 · 엔진 연결을 기다린다." }}</p>
      <p
        v-else-if="day.failure"
        :class="isAbsentFeature(day.failure.code) ? 'fills-absent' : 'warn'"
        data-test="fills-day-failure"
      >{{ dayFailure }}</p>
      <template v-else-if="dayShown">
        <p v-if="dayShown.version" class="warn small" data-test="fills-day-version">{{ dayShown.version }}</p>
        <p v-if="dayShown.missing" class="fills-missing" data-test="fills-day-missing">{{ dayShown.missing }}</p>
        <p v-else-if="dayShown.empty" class="muted" data-test="fills-day-empty">{{ dayShown.empty }}</p>
        <template v-else>
          <p class="small" data-test="fills-day-counts">{{ dayShown.counts }}</p>
          <table class="fills-table" data-test="fills-day-table">
            <thead>
              <tr>
                <th>종목</th><th>주문</th><th>상태</th><th class="num">시가</th><th class="num">체결가</th><th>시가와의 차이</th><th>백테스트라면</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="row in dayShown.rows" :key="row.key">
                <tr :data-test="`fills-row-${row.key}`">
                  <td class="fills-stock">{{ row.stock }}</td>
                  <td>{{ row.order }}</td>
                  <td>{{ row.status }}</td>
                  <td class="num">{{ row.open }}</td>
                  <td class="num">{{ row.price }}</td>
                  <td>
                    <span v-if="row.gap.tone !== null || row.gap.text !== '—'">{{ row.gap.text }}</span>
                    <span v-else class="muted">— ({{ row.gap.word }})</span>
                    <span v-if="row.gap.tone === 'bad' || row.gap.tone === 'good'" class="fills-tone" :class="`fills-tone--${row.gap.tone}`" data-test="fills-row-tone">{{ row.gap.word }}</span>
                  </td>
                  <td>{{ row.backtest }}</td>
                </tr>
                <tr class="fills-sub">
                  <td colspan="7">
                    <span v-if="row.reason" class="fills-reason" data-test="fills-row-reason">{{ row.reason }}</span>
                    <details class="small fills-details">
                      <summary>자세히 보기</summary>
                      <dl class="fills-dl">
                        <template v-for="[label, value] in row.details" :key="label">
                          <dt>{{ label }}</dt>
                          <dd>{{ value }}</dd>
                        </template>
                      </dl>
                    </details>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
          <p v-if="dayShown.skipped" class="small warn" data-test="fills-day-skipped">{{ dayShown.skipped }}</p>
        </template>
      </template>
    </div>

    <div class="fills-block" data-test="fills-month">
      <div class="fills-head">
        <h3>한 달<span v-if="monthShown">: {{ monthShown.title }}</span></h3>
        <label class="small">
          달
          <input v-model="monthInput" type="month" data-test="fills-month-input" @change="loadMonth" />
        </label>
      </div>
      <p v-if="month === null" class="muted">{{ engine.connected.value ? "읽는 중" : "연결되면 다시 읽는다." }}</p>
      <p
        v-else-if="month.failure"
        :class="isAbsentFeature(month.failure.code) ? 'fills-absent' : 'warn'"
        data-test="fills-month-failure"
      >{{ monthFailure }}</p>
      <template v-else-if="monthShown">
        <p v-if="monthShown.version" class="warn small" data-test="fills-month-version">{{ monthShown.version }}</p>
        <p v-if="monthShown.missing" class="fills-missing" data-test="fills-month-missing">{{ monthShown.missing }}</p>
        <template v-else>
          <p class="fills-conclusion" data-test="fills-month-conclusion">{{ monthShown.conclusion }}</p>
          <div v-if="monthShown.enough" :class="monthShown.enough.enough ? 'fills-enough' : 'fills-few'" data-test="fills-month-enough">
            <strong>{{ monthShown.enough.title }}</strong>
            <p v-for="line in monthShown.enough.lines" :key="line" class="small">{{ line }}</p>
            <p v-if="monthShown.enough.recommend" class="small" data-test="fills-month-recommend">{{ monthShown.enough.recommend }}</p>
          </div>
          <table class="fills-table" data-test="fills-month-table">
            <thead>
              <tr><th>무엇</th><th class="num">백테스트의 가정</th><th class="num">평균</th><th class="num">오차</th><th class="num">날</th><th class="num">주문</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in monthShown.estimates" :key="item.key" :data-test="`fills-estimate-${item.key}`">
                <td>{{ item.label }}</td>
                <td class="num">{{ item.assumed }}</td>
                <td class="num">{{ item.mean }}</td>
                <td class="num">{{ item.error }}</td>
                <td class="num">{{ item.days }}</td>
                <td class="num">{{ item.orders }}</td>
              </tr>
            </tbody>
          </table>
          <p v-for="line in monthShown.extra" :key="line" class="small" data-test="fills-month-extra">{{ line }}</p>
          <details class="small fills-details">
            <summary>자세히 보기</summary>
            <dl class="fills-dl">
              <template v-for="[label, value] in monthShown.details" :key="label">
                <dt>{{ label }}</dt>
                <dd>{{ value }}</dd>
              </template>
            </dl>
          </details>
        </template>
        <template v-if="monthShown.missingDays.length">
          <h4>견주지 못한 날</h4>
          <ul class="small" data-test="fills-month-missing-days">
            <li v-for="line in monthShown.missingDays" :key="line">{{ line }}</li>
          </ul>
        </template>
      </template>
    </div>
  </section>
</template>

<style>
.fills-sample {
  margin-left: 8px;
  padding: 1px 8px;
  border: 2px solid #1f5fbf;
  border-radius: 999px;
  color: #1f5fbf;
  font-size: 12px;
}
.fills-mock {
  background: #eef3fb;
  border-left: 6px solid #1f5fbf;
  padding: 8px 12px;
  font-size: 14px;
}
.fills-block {
  margin-top: 16px;
  padding: 12px 16px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
}
.fills-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.fills-head h3 {
  margin: 0;
}
.fills-absent {
  background: #eceff3;
  color: #374151;
  padding: 8px 12px;
  border-radius: 6px;
}
.fills-missing {
  background: #f4f6fa;
  border-left: 6px solid #6b7280;
  padding: 8px 12px;
}
.fills-table {
  margin-top: 8px;
}
.fills-stock {
  overflow-wrap: anywhere;
}
.fills-sub td {
  border-top: none;
  padding-top: 0;
}
.fills-reason {
  display: block;
  color: #8a4b00;
  font-size: 13px;
}
.fills-tone {
  margin-left: 6px;
  font-weight: 700;
}
.fills-tone--bad {
  color: #b45309;
}
.fills-tone--good {
  color: #1f7a3a;
}
.fills-tone--same {
  color: #4b5563;
}
.fills-details {
  margin-top: 2px;
}
.fills-dl {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 2px 12px;
  margin: 4px 0;
}
.fills-dl dt {
  color: #4b5563;
}
.fills-dl dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.fills-conclusion {
  font-size: 16px;
  font-weight: 700;
}
.fills-few {
  background: #fff4e5;
  border-left: 6px solid #e07b00;
  padding: 8px 12px;
}
.fills-enough {
  background: #eef7ee;
  border-left: 6px solid #2e7d32;
  padding: 8px 12px;
}
.fills-few p,
.fills-enough p {
  margin: 4px 0 0;
}
</style>
