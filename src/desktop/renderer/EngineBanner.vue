<script setup lang="ts">
// 엔진 알림: 엔진 API가 떠 있지 않거나 폴더가 매매 컨테이너와 다를 때 붙은 칸에 보인다(Desktop.md 5.8).
import { computed } from "vue";

import type { EngineStatus } from "../main/contract";
import { engineView, TELEGRAM_STOP } from "./setup";

const props = defineProps<{ status: EngineStatus; busy?: boolean; showSetupLink?: boolean }>();
const emit = defineEmits<{ restart: []; openSetup: [] }>();

const view = computed(() => engineView(props.status));
</script>

<template>
  <section v-if="view.tone !== 'none'" class="engine" :class="`engine--${view.tone}`" data-test="engine-banner">
    <p v-if="view.stopUnreachable" class="engine__critical" data-test="engine-stop-unreachable">
      화면의 긴급 정지가 매매 서비스에 닿지 않는다.
    </p>
    <p class="engine__title" data-test="engine-title">{{ view.title }}</p>
    <ul v-if="view.problems.length" class="engine__list" data-test="engine-problems">
      <li v-for="line in view.problems" :key="line">{{ line }}</li>
    </ul>
    <ul v-if="view.warnings.length" class="engine__list engine__list--warn" data-test="engine-warnings">
      <li v-for="line in view.warnings" :key="line">{{ line }}</li>
    </ul>
    <p v-if="view.todo" class="engine__todo" data-test="engine-todo">할 일: {{ view.todo }}</p>
    <p v-if="view.stopUnreachable" class="engine__telegram" data-test="engine-telegram">지금 멈추려면: {{ TELEGRAM_STOP }}</p>
    <div v-if="view.canRestart || showSetupLink" class="engine__actions">
      <button v-if="view.canRestart" type="button" class="primary" data-test="engine-restart" :disabled="busy" @click="emit('restart')">
        다시 띄우기
      </button>
      <button v-if="showSetupLink" type="button" class="plain" data-test="engine-open-setup" @click="emit('openSetup')">시작 화면 보기</button>
    </div>
  </section>
</template>

<style>
.engine {
  margin: 8px 0 0;
  padding: 10px 14px;
  border-radius: 8px;
  border-left: 6px solid #1f5fbf;
  background: #eef3fb;
}
.engine p {
  margin: 4px 0;
}
.engine--warn {
  border-left-color: #e0a800;
  background: #fff8e1;
}
.engine--danger {
  border-left-color: #c62828;
  background: #fdecea;
}
.engine--critical {
  border: 3px solid #b71c1c;
  border-left-width: 10px;
  background: #fdecea;
}
.engine__critical {
  font-size: 20px;
  font-weight: 800;
  color: #b71c1c;
}
.engine__title {
  font-weight: 700;
}
.engine__list {
  margin: 4px 0;
  padding-left: 20px;
}
.engine__telegram {
  font-weight: 700;
}
.engine__actions {
  display: flex;
  gap: 8px;
  margin-top: 6px;
}
</style>
