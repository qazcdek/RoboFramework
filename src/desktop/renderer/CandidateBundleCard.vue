<script setup lang="ts">
// @doc: knowledge/semantic/design/Desktop.md#571-모델-후보-화면
import type { CandidateBundle } from "../main/modelCandidates";
import { candidateLabel as label, candidateText as text } from "./modelCandidates";

defineProps<{ bundle: CandidateBundle | null; mode: "paper" | "live"; unreadable: boolean }>();
</script>

<template>
  <section class="candidate-box" :data-test="`candidates-${mode}`">
    <h3>{{ mode === "paper" ? "모의 매매 묶음" : "실전 매매 묶음" }}</h3>
    <p v-if="bundle === null">
      {{ unreadable ? "현재 묶음 모름" : mode === "paper" ? "아직 목표 파일이 없습니다." : "아직 실전 묶음이 없습니다." }}
    </p>
    <template v-else>
      <p>사용 시작 <time v-if="bundle.since" :datetime="bundle.since">{{ bundle.since }}</time><template v-else>모름</template></p>
      <p v-if="mode === 'paper'">목표 파일 날짜 <time v-if="bundle.targets_day" :datetime="bundle.targets_day">{{ bundle.targets_day }}</time><template v-else>모름</template></p>
      <p v-if="bundle.prediction">
        예측 시도 {{ bundle.prediction.number ?? "모름" }}
        · {{ bundle.prediction.is_full_history === null ? "배운 기간 모름" : bundle.prediction.is_full_history ? "모든 날로 다시 배움" : "시험한 기간 사용" }}
      </p>
      <p v-else>사용 중인 예측 없음</p>
      <ul v-if="bundle.portfolios.length">
        <li v-for="(item, index) in bundle.portfolios" :key="index">
          {{ item.name ?? item.strategy ?? "이름 모름" }}
          <template v-if="item.name"> · {{ item.strategy ?? "전략 모름" }}</template>
          <template v-if="mode === 'paper'"> · {{ label(text.portfolio, item.status) }}</template>
        </li>
      </ul>
      <p v-else>사용 중인 포트폴리오 없음</p>
      <p v-if="bundle.policy">운용 시도 {{ bundle.policy.trial ?? "모름" }} · {{ label(text.rule, bundle.policy.rule) }}</p>
      <p v-else>사용 중인 운용 정책 없음</p>

      <template v-if="bundle.unqualified !== null">
        <p v-if="bundle.unqualified.length === 0">실제 돈으로 운용하기 위한 자격 조건 충족</p>
        <div v-else class="candidate-warning" data-test="candidates-unqualified">
          <p><strong>현재 묶음에 실제 돈의 자격이 없습니다.</strong></p>
          <ul>
            <li v-for="(item, index) in bundle.unqualified" :key="index">
              {{ label(text.layer, item.layer) }}<template v-if="item.name"> · {{ item.name }}</template> · {{ label(text.unqualified, item.reason) }}
            </li>
          </ul>
        </div>
      </template>
    </template>
  </section>
</template>
