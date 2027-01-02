<script setup lang="ts">
// @doc: knowledge/semantic/design/Desktop.md#5111-에이전트-성적표
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import type { AgentScoreboard, ContestAnswer, ContestReason, ScoreboardContest } from "../main/agentScoreboard";
import type { AgentResult, AgentScoreboardSource } from "../main/contract";
import { failureText } from "./agents";
import { formatPercent } from "./dashboard";
import { useEngineConnection } from "./engineConnection";
import ScoreboardWeeks from "./ScoreboardWeeks.vue";

const props = defineProps<{ load: AgentScoreboardSource["loadAgentScoreboard"]; active: boolean }>();
const result = ref<AgentResult<AgentScoreboard> | null>(null);
const loading = ref(false);
let sequence = 0;

const engine = useEngineConnection(invalidate, () => {
  if (props.active) void refresh();
});
const board = computed(() => result.value?.data ?? null);
const unreadable = computed(() => new Set(board.value?.unreadable));
const records = computed(() => {
  const current = board.value;
  return current?.records === "ok" && !unreadable.value.has("records") ? current : null;
});
const contest = computed(() => records.value?.contest ?? null);
const week = computed(() => unreadable.value.has("week") ? null : board.value?.week ?? null);
const left = computed(() => unreadable.value.has("left") ? null : board.value?.left ?? null);
const versions = computed(() => unreadable.value.has("versions") ? null : board.value?.versions ?? null);
const readError = computed(() => {
  if (!engine.connected.value) return "성적표 상태를 모릅니다. 엔진 연결을 기다립니다.";
  return result.value?.failure ? "성적표를 읽을 수 없습니다." : null;
});
const readDetail = computed(() => failureText(result.value?.failure));

function invalidate(): void {
  sequence += 1;
  loading.value = false;
  result.value = null;
}

async function refresh(): Promise<void> {
  if (!props.active || !engine.connected.value) return;
  const mine = ++sequence;
  loading.value = true;
  let next: AgentResult<AgentScoreboard>;
  try {
    next = await props.load();
  } catch {
    next = { data: null, failure: { code: "bad_response", message: "주 프로세스에서 답을 받지 못했다.", from: "app" } };
  }
  if (mine !== sequence) return;
  result.value = next;
  loading.value = false;
  engine.reportFailure(next.failure?.from === "app" ? next.failure.code : null);
}

watch(() => props.active, (active) => {
  if (active) void refresh();
  else invalidate();
});
onMounted(refresh);
onUnmounted(invalidate);

const states = {
  open: "진행 중 · 판정 대기",
  judged: "판정 완료",
  closed: "판정 없이 종료",
} satisfies Record<ScoreboardContest["state"], string>;
const answers: Record<ContestAnswer, string> = {
  passed: "무작위 제안보다 나음",
  not_passed: "기준 미통과 · 나은지 알 수 없음",
  worse: "기준 미통과 · 무작위 제안보다 못함",
  undecided: "판정할 수 없음",
};
const decisions = { wait: "판정 대기", judged: "판정", closed: "판정 없이 종료" };
const reasons: Record<Exclude<ContestReason, null>, string> = {
  few: "자료가 모자람",
  failures_differ: "두 쪽의 실패 비율이 너무 다름",
};
const labels = new Map([
  ["model", "모델 에이전트"], ["random", "무작위 제안"], ["convert", "식으로 바꾸기"],
  ["collect", "전략 모으기"], ["trade", "운용 제안"], ["execute", "제안 시험"],
]);
const usageLabels = { model: "모델 에이전트", random: "무작위 제안", all_runs: "전체" } as const;
const time = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", year: "numeric", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const number = new Intl.NumberFormat("ko-KR", { maximumSignificantDigits: 6 });
const won = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });

function formatNumber(value: number | null): string {
  return value === null ? "—" : number.format(value);
}

function armLabel(arm: string): string {
  const [agent, version] = arm.split(":");
  const name = labels.get(agent);
  return name === undefined || version === undefined ? arm : `${name} ${version}판`;
}

function answerLine(current: ScoreboardContest, arm: string): string {
  const answer = current.answers?.[arm];
  if (answer === undefined) return "판정 기록을 읽을 수 없음";
  const reason = current.checks.at(-1)?.reasons[arm];
  return answer === "undecided" && reason ? `${answers[answer]} · ${reasons[reason]}` : answers[answer];
}
</script>

<template>
  <section class="panel scoreboard" aria-labelledby="scoreboard-title" data-test="scoreboard">
    <header class="scoreboard__header">
      <div>
        <h2 id="scoreboard-title">에이전트 성적표</h2>
        <p v-if="board" class="small muted">읽은 시각 <time :datetime="board.now">{{ time.format(new Date(board.now)) }}</time> (한국 시각)</p>
      </div>
      <button type="button" class="plain" :disabled="loading || !engine.connected.value" data-test="scoreboard-reload" @click="refresh">성적표 다시 읽기</button>
    </header>

    <div aria-live="polite">
      <p v-if="readError" class="scoreboard__warning" data-test="scoreboard-error">{{ readError }} <span v-if="readDetail">{{ readDetail }}</span></p>
      <p v-else-if="loading" class="small muted">성적표를 읽는 중입니다.</p>
    </div>

    <template v-if="board">
      <p v-if="!board.enabled" class="scoreboard__off" data-test="scoreboard-off">모델 에이전트 꺼져 있음</p>
      <div class="scoreboard__grid">
        <section aria-labelledby="scoreboard-usage">
          <h3 id="scoreboard-usage">이번 주에 쓴 몫</h3>
          <template v-if="week">
            <p class="small muted">{{ week.week }}</p>
            <dl class="scoreboard__data" data-test="scoreboard-usage">
              <div v-for="(name, key) in usageLabels" :key="key">
                <dt>{{ name }}</dt><dd>{{ week[key].used }} / {{ week[key].cap }}회</dd>
              </div>
            </dl>
          </template>
          <p v-else class="scoreboard__warning">이번 주에 쓴 몫을 읽을 수 없습니다.</p>
        </section>
        <section aria-labelledby="scoreboard-left">
          <h3 id="scoreboard-left">끊겨 남은 제안</h3>
          <p v-if="left === null" class="scoreboard__warning">남은 제안을 읽을 수 없습니다.</p>
          <p v-else-if="Object.keys(left).length === 0" class="small muted" data-test="scoreboard-left">남은 제안 없음</p>
          <ul v-else data-test="scoreboard-left">
            <li v-for="(count, agent) in left" :key="agent">{{ labels.get(agent) ?? agent }} {{ count }}개</li>
          </ul>
        </section>
        <section aria-labelledby="scoreboard-versions">
          <h3 id="scoreboard-versions">지시문 판</h3>
          <template v-if="versions">
            <p>현재 {{ versions.current }}판</p>
            <p v-if="versions.alternating_from" class="small">{{ versions.alternating_from }}부터 {{ versions.running.join('·') }}판 번갈아 사용</p>
          </template>
          <p v-else class="scoreboard__warning">지시문 판 정보를 읽을 수 없습니다.</p>
        </section>
      </div>

      <div class="scoreboard__block">
        <h3>모델 에이전트와 무작위 제안의 겨룸</h3>
        <p v-if="board.records === 'broken' || unreadable.has('records')" class="scoreboard__warning" data-test="scoreboard-records">성적표 기록을 읽을 수 없습니다.</p>
        <p v-else-if="board.records === 'none'" class="small muted" data-test="scoreboard-records">아직 성적표 기록이 없습니다.</p>
        <template v-else-if="records">
          <p v-if="!contest" class="small muted">아직 겨룸 기록이 없습니다.</p>
          <div v-else data-test="scoreboard-contest">
            <p class="scoreboard__contest-title" data-test="scoreboard-contest-state">{{ contest.number }}번째 겨룸 · {{ states[contest.state] }}</p>
            <p class="small muted">
              시작 주 {{ contest.start_week }} · 연 때 <time :datetime="contest.opened_at">{{ time.format(new Date(contest.opened_at)) }}</time>
              <template v-if="contest.ended_at"> · 끝난 때 <time :datetime="contest.ended_at">{{ time.format(new Date(contest.ended_at)) }}</time></template>
              <template v-if="contest.closed_by === 'person'"> · 사람이 닫음</template>
            </p>
            <p>견줄 기준 {{ armLabel(contest.control) }}</p>
            <p v-if="contest.state === 'judged' && contest.recommended !== null">엔진 추천 {{ contest.recommended }}판</p>
            <p v-if="contest.chosen !== null">선택된 판 {{ contest.chosen }}판</p>

            <div v-for="arm in contest.arms" :key="arm" class="scoreboard__comparison">
              <h4>{{ armLabel(arm) }}</h4>
              <p v-if="contest.state === 'judged'" class="scoreboard__answer" data-test="scoreboard-answer">{{ answerLine(contest, arm) }}</p>
              <template v-if="contest.comparison[arm]">
                <p class="small">
                  모델 {{ contest.comparison[arm].ran }}회 · 값 없음 {{ formatPercent(contest.comparison[arm].missing) }}<br />
                  무작위 {{ contest.comparison[arm].ran_control }}회 · 값 없음 {{ formatPercent(contest.comparison[arm].missing_control) }}
                </p>
                <p class="small">
                  차이(m) {{ formatNumber(contest.comparison[arm].difference) }} · 견준 주 {{ contest.comparison[arm].weeks }}개 · 바탕 {{ contest.comparison[arm].effective_bases }}개
                </p>
                <details class="scoreboard__detail">
                  <summary>이 겨룸의 주마다 차이</summary>
                  <ScoreboardWeeks :rows="contest.comparison[arm].by_week" />
                </details>
              </template>
              <p v-else class="small muted">이 판의 견줌 기록이 없습니다.</p>
              <p v-if="contest.novelty[arm]" class="small">
                이 겨룸에서 새것 {{ contest.novelty[arm].new }}개 / {{ contest.novelty[arm].n }}회 ({{ formatPercent(contest.novelty[arm].new_share) }})
              </p>
            </div>

            <details v-if="contest.checks.length" class="scoreboard__detail">
              <summary>분기마다 확인한 기록</summary>
              <ul>
                <li v-for="check in contest.checks" :key="check.check">
                  {{ check.check }}차 · <time :datetime="check.at">{{ time.format(new Date(check.at)) }}</time> · {{ decisions[check.decision] }}
                  <ul v-if="Object.values(check.reasons).some(Boolean)">
                    <template v-for="(reason, arm) in check.reasons" :key="arm">
                      <li v-if="reason">{{ armLabel(arm) }} · {{ reasons[reason] }}</li>
                    </template>
                  </ul>
                </li>
              </ul>
            </details>
          </div>
          <p v-if="records.contests" class="small muted">
            전체 겨룸 · 진행 {{ records.contests.open }} · 마감 전 판정 {{ records.contests.judged_early }} · 마감 때 판정 {{ records.contests.judged_at_end }} · 판정 없이 종료 {{ records.contests.closed }}
          </p>
        </template>
      </div>

      <div v-if="records" class="scoreboard__block">
        <h3>판마다의 기록</h3>
        <p v-if="records.arms.length === 0" class="small muted">아직 판마다의 기록이 없습니다.</p>
        <div v-else class="scoreboard__grid scoreboard__grid--arms">
          <section v-for="arm in records.arms" :key="arm.arm" class="scoreboard__arm" data-test="scoreboard-arm">
            <h4>{{ armLabel(arm.arm) }}</h4>
            <dl class="scoreboard__data">
              <div><dt>실험</dt><dd>{{ arm.n }}회 · 값 없음 {{ arm.without_value }}회</dd></div>
              <div><dt>관문 1 통과</dt><dd>{{ arm.passed }}회 · {{ formatPercent(arm.pass_rate) }}</dd></div>
              <div><dt>새것</dt><dd>{{ arm.new }}개 · {{ formatPercent(arm.new_share) }}</dd></div>
              <template v-if="board.costs === undefined">
                <template v-if="arm.agent === 'model'">
                  <div><dt>쓴 돈</dt><dd>{{ arm.spent_krw === null ? "확인할 수 없음" : `${won.format(arm.spent_krw)}원` }}</dd></div>
                  <div><dt>버린 비율</dt><dd>{{ arm.drop_rate === null ? "확인할 수 없음" : formatPercent(arm.drop_rate) }}</dd></div>
                  <div v-if="arm.checked !== null || arm.dropped !== null">
                    <dt>검사·폐기</dt><dd>{{ formatNumber(arm.checked) }}개 검사 · {{ formatNumber(arm.dropped) }}개 폐기</dd>
                  </div>
                </template>
                <div v-else><dt>LLM 비용</dt><dd>해당 없음</dd></div>
              </template>
            </dl>
            <p v-if="arm.unscored" class="scoreboard__warning">성적표 줄이 아직 없는 실험 {{ arm.unscored }}회</p>
            <details v-if="records.weekly[arm.arm]?.length" class="scoreboard__detail">
              <summary>전체 기간의 주마다 차이</summary>
              <ScoreboardWeeks :rows="records.weekly[arm.arm]" />
            </details>
          </section>
        </div>
      </div>

      <div v-if="board.costs !== undefined" class="scoreboard__block" data-test="scoreboard-costs">
        <h3>모델 지시문 판별 비용</h3>
        <p v-if="board.costs.length === 0" class="small muted">기록 없음</p>
        <div v-else class="scoreboard__grid scoreboard__grid--arms">
          <section v-for="cost in board.costs" :key="cost.arm" data-test="scoreboard-cost">
            <h4>{{ cost.version }}판</h4>
            <p v-if="cost.state === 'none'" class="small muted">기록 없음</p>
            <p v-else-if="cost.state === 'broken'" class="scoreboard__warning">읽지 못함</p>
            <template v-else-if="cost.state === 'ok'">
              <dl class="scoreboard__data">
                <div><dt>쓴 돈</dt><dd>{{ won.format(cost.spent_krw) }}원</dd></div>
                <div><dt>버린 비율</dt><dd>{{ cost.drop_rate === null ? "검사한 제안 없음" : formatPercent(cost.drop_rate) }}</dd></div>
                <div><dt>검사·폐기</dt><dd>{{ cost.checked }}개 검사 · {{ cost.dropped }}개 폐기</dd></div>
              </dl>
              <p v-if="cost.unknown_calls" class="scoreboard__warning">값을 모르는 호출 {{ cost.unknown_calls }}번</p>
            </template>
          </section>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.scoreboard {
  min-width: 0;
  overflow-wrap: anywhere;
}
.scoreboard__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
}
.scoreboard__header h2,
.scoreboard__header p,
.scoreboard h3,
.scoreboard h4 {
  margin: 0;
}
.scoreboard p {
  margin-block: 6px;
}
.scoreboard__warning {
  color: #9a4208;
}
.scoreboard__off {
  font-weight: 600;
  color: #505e72;
}
.scoreboard__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
  gap: 10px;
  margin-top: 12px;
}
.scoreboard__grid > section {
  min-width: 0;
  padding: 12px;
  background: #f4f7fb;
  border-radius: 6px;
}
.scoreboard__grid--arms {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 330px), 1fr));
}
.scoreboard__block {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #dce4ee;
}
.scoreboard__contest-title,
.scoreboard__answer {
  font-weight: 700;
}
.scoreboard__comparison {
  margin: 10px 0;
  padding: 10px 12px;
  border-inline-start: 3px solid #a7b7cb;
  background: #f4f7fb;
}
.scoreboard__data {
  margin: 8px 0 0;
}
.scoreboard__data > div {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0 12px;
  padding: 4px 0;
}
.scoreboard__data dd {
  margin: 0;
  font-variant-numeric: tabular-nums;
}
.scoreboard__detail {
  margin-top: 8px;
}
.scoreboard__detail summary {
  width: fit-content;
  padding: 2px;
  cursor: pointer;
}
.scoreboard__detail summary:focus-visible {
  outline: 2px solid #1f5fbf;
  outline-offset: 2px;
}
.scoreboard ul {
  margin: 6px 0;
  padding-inline-start: 20px;
}
</style>
