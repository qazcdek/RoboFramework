<script setup lang="ts">
// 시작 화면: 엔진 API의 상태와 컴퓨터 준비(setup.sh --json). 사람이 할 명령은 복사하게만 하고 앱이 돌리지 않는다.
import { computed, onMounted, ref } from "vue";

import type { EngineStatus, LauncherSource, SetupResult } from "../main/contract";
import EngineBanner from "./EngineBanner.vue";
import {
  containerLabel,
  FILL_COMMAND,
  groupChecks,
  INSTALL_COMMAND,
  recheckLine,
  restartLine,
  setupFailure,
  setupStatusLabel,
  settingLabel,
  STOP_ATTACHED_COMMAND,
  STOP_ATTACHED_FIND,
} from "./setup";

const props = defineProps<{ launcher: LauncherSource; status: EngineStatus | null; busy?: boolean }>();
const emit = defineEmits<{ restart: [] }>();

const setup = ref<SetupResult | null>(null);
const checking = ref(false);
const copied = ref<string | null>(null);

const groups = computed(() => (setup.value?.report ? groupChecks(setup.value.report.checks) : []));
const fillLines = computed(() => setup.value?.report?.fill?.lines ?? []);
const settings = computed(() => Object.entries(props.status?.check?.settings ?? {}));

async function check(): Promise<void> {
  if (checking.value) {
    return;
  }
  checking.value = true;
  try {
    setup.value = await props.launcher.checkSetup();
  } catch {
    setup.value = { report: null, failure: { code: "bad_response", message: "" } };
  } finally {
    checking.value = false;
  }
}

async function copy(id: string, text: string): Promise<void> {
  // 복사만 한다. 앱은 이 명령을 돌리지 않는다.
  try {
    await navigator.clipboard.writeText(text);
    copied.value = `${id}:copied`;
  } catch {
    copied.value = `${id}:failed`;
  }
}

function copyNote(id: string): string | null {
  if (copied.value === `${id}:copied`) {
    return "복사했다. 터미널에 붙여 넣어 직접 돌린다.";
  }
  if (copied.value === `${id}:failed`) {
    return "복사하지 못했다. 위의 명령을 골라 직접 복사한다.";
  }
  return null;
}

onMounted(() => {
  void check();
});
</script>

<template>
  <section class="panel setup" data-test="setup">
    <h2>시작</h2>

    <div class="setup-box" data-test="setup-engine">
      <h3>엔진 API</h3>
      <template v-if="status">
        <EngineBanner :status="status" :busy="busy" @restart="emit('restart')" />
        <p v-if="status.phase === 'ready' || status.phase === 'attached' || status.phase === 'external'" class="ok-line" data-test="setup-engine-ok">
          엔진 API가 떠 있다{{ status.phase === "attached" ? "(이미 떠 있던 것)" : status.phase === "external" ? "(따로 띄운 것)" : "" }}.
        </p>
        <div v-if="status.phase === 'attached'" class="setup-attached" data-test="setup-attached">
          <p class="small">
            이 엔진은 이번에 앱이 띄운 것이 아니다(전에 앱이 갑자기 꺼져 남은 것일 수 있다). 앱을 닫아도 끄지 않는다. 끄려면 터미널에서 첫 줄로 엔진의 번호를 찾아 그 줄이 엔진 API인지 눈으로 본 뒤, 둘째 줄의 &lt;번호&gt;를 그 번호로 바꿔 돌린다. 엔진은 끝날 때 토큰 파일을 지운다.
          </p>
          <pre data-test="setup-stop-attached-command">{{ STOP_ATTACHED_COMMAND }}</pre>
          <button type="button" class="plain" data-test="setup-copy-stop-attached" @click="copy('stop-attached', STOP_ATTACHED_FIND)">첫 줄 복사</button>
          <span v-if="copyNote('stop-attached')" class="small">{{ copyNote("stop-attached") }}</span>
        </div>
        <p v-if="status.check" class="small" data-test="setup-container">매매 컨테이너: {{ containerLabel(status.check.container) }}</p>
        <p v-if="recheckLine(status)" class="small" :class="{ warn: status.recheck?.exitCode === 5 }" data-test="setup-recheck">{{ recheckLine(status) }}</p>
        <dl v-if="settings.length" class="setup-settings">
          <template v-for="[name, value] in settings" :key="name">
            <dt>{{ settingLabel(name) }}</dt>
            <dd>{{ value ?? "정하지 않음" }}</dd>
          </template>
        </dl>
      </template>
      <p v-else class="muted">엔진 상태를 읽는 중</p>
    </div>

    <div class="setup-box" data-test="setup-machine">
      <div class="setup-head">
        <h3>컴퓨터 준비</h3>
        <button type="button" class="ghost" data-test="setup-recheck-button" :disabled="checking" @click="check">
          {{ checking ? "확인하는 중(1~2분 걸릴 수 있다)" : "다시 확인" }}
        </button>
      </div>
      <p v-if="setup === null" class="muted">확인하는 중</p>
      <p v-else-if="setup.failure" class="warn" data-test="setup-failure">{{ setupFailure(setup.failure.code) }}</p>
      <template v-else-if="setup.report">
        <p :class="setup.report.ready ? 'ok-line' : 'warn'" data-test="setup-ready">
          {{ setup.report.ready ? "준비됨" : "할 일이 있다" }}
        </p>
        <p v-if="restartLine(setup.report.restart)" class="warn" data-test="setup-restart">{{ restartLine(setup.report.restart) }}</p>

        <div v-for="group in groups" :key="group.group" class="setup-group" :data-test="`setup-group-${group.group}`">
          <h4>{{ group.label }} {{ group.items.length }}</h4>
          <ul>
            <li v-for="item in group.items" :key="item.id" :class="`setup-item setup-item--${group.group}`" :data-test="`setup-item-${item.id}`">
              <strong>{{ item.title || item.id }}</strong>
              <span class="setup-status">{{ setupStatusLabel(item.status) }}</span>
              <span v-if="item.detail" class="small"> — {{ item.detail }}</span>
              <p v-if="item.action" class="small">{{ item.action }}</p>
            </li>
          </ul>
        </div>

        <div v-if="setup.report.steps.length" class="setup-group" data-test="setup-steps">
          <h4>설치할 차례</h4>
          <p class="small">앱은 설치하지 않는다. 저장소 루트의 터미널에서 <code>{{ INSTALL_COMMAND }}</code>을 돌리면 묻고 차례로 한다.</p>
          <div v-for="step in setup.report.steps" :key="step.id" class="setup-step">
            <strong>{{ step.title || step.id }}</strong><span v-if="step.needs_admin" class="small"> (관리자 권한)</span>
            <p v-if="step.warning" class="small">{{ step.warning }}</p>
            <pre>{{ step.commands.join("\n") }}</pre>
          </div>
        </div>

        <div v-if="setup.report.manual_steps.length" class="setup-group" data-test="setup-manual">
          <h4>사람이 할 관리자 명령</h4>
          <p class="small">앱은 이 명령을 돌리지 않는다. 복사해서 터미널에서 직접 한다.</p>
          <div v-for="step in setup.report.manual_steps" :key="step.id" class="setup-step" :data-test="`setup-manual-${step.id}`">
            <strong>{{ step.title || step.id }}</strong><span v-if="step.needs_admin" class="small"> (관리자 권한)</span>
            <p v-if="step.warning" class="small">{{ step.warning }}</p>
            <pre>{{ step.commands.join("\n") }}</pre>
            <button type="button" class="plain" :data-test="`setup-copy-${step.id}`" @click="copy(step.id, step.commands.join('\n'))">복사</button>
            <span v-if="copyNote(step.id)" class="small" :data-test="`setup-copied-${step.id}`">{{ copyNote(step.id) }}</span>
          </div>
        </div>

        <div v-if="fillLines.length" class="setup-group" data-test="setup-fill">
          <h4>.env 채우기</h4>
          <p class="small">
            파일: <code>{{ setup.report.fill?.env_file || "모름" }}</code><span v-if="setup.report.fill?.create_file"> (없어서 .env.example을 복사해 만든다)</span>
          </p>
          <table>
            <thead><tr><th>이름</th><th>지금</th><th>적을 줄</th><th>폴더</th></tr></thead>
            <tbody>
              <tr v-for="line in fillLines" :key="line.name" :data-test="`setup-fill-${line.name}`">
                <td>{{ line.name }}</td>
                <td>{{ line.now ?? "—" }}</td>
                <td><code>{{ line.line }}</code></td>
                <td>{{ line.make_dir ? "만든다" : "—" }}</td>
              </tr>
            </tbody>
          </table>
          <p class="small">앱은 .env를 쓰지 않는다. 저장소 루트의 터미널에서 아래 명령을 돌리면 이것을 보여 주고 y로 동의할 때 쓴다.</p>
          <pre data-test="setup-fill-command">{{ FILL_COMMAND }}</pre>
          <button type="button" class="plain" data-test="setup-copy-fill" @click="copy('fill', FILL_COMMAND)">복사</button>
          <span v-if="copyNote('fill')" class="small">{{ copyNote("fill") }}</span>
        </div>
      </template>
    </div>
  </section>
</template>

<style>
.setup-box {
  padding: 12px 16px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
  margin-bottom: 16px;
}
.setup-box h3 {
  margin: 0 0 8px;
}
.setup-box code {
  overflow-wrap: anywhere;
}
.setup-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.setup-settings {
  display: grid;
  grid-template-columns: 140px 1fr;
  gap: 2px 12px;
  font-size: 13px;
}
.setup-settings dd {
  margin: 0;
  word-break: break-all;
}
.setup-group ul {
  list-style: none;
  padding: 0;
  margin: 0;
}
.setup-item {
  padding: 6px 8px;
  border-left: 4px solid #d5dbe5;
  margin-bottom: 4px;
}
.setup-item p {
  margin: 2px 0 0;
}
.setup-item--todo {
  border-left-color: #c62828;
  background: #fdecea;
}
.setup-item--warning {
  border-left-color: #e0a800;
  background: #fff8e1;
}
.setup-item--ok {
  border-left-color: #2e7d32;
}
.setup-item--unknown {
  border-left-color: #888;
  background: #f4f4f4;
}
.setup-status {
  margin-left: 8px;
  font-size: 12px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eef0f4;
}
.setup-step {
  margin: 8px 0;
}
.setup-step pre,
.setup-attached pre,
.setup-group pre {
  background: #1e1e1e;
  color: #f0f0f0;
  padding: 8px 10px;
  border-radius: 6px;
  white-space: pre-wrap;
  word-break: break-all;
  user-select: all;
}
.ok-line {
  color: #2e7d32;
  font-weight: 700;
}
</style>
