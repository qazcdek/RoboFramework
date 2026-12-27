<!-- @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현 -->
<script setup lang="ts">
import { ref, watch } from "vue";

import { SUPPORTED_API_VERSION, type EngineFolders, type InstalledStatus, type ReleaseStatus } from "../main/installedTypes";

const props = defineProps<{
  status: InstalledStatus | null;
  healthText: string;
  saveError: string;
  folders: EngineFolders | "checking";
  release: ReleaseStatus | null;
  busy: boolean;
  checkingRelease: boolean;
}>();
const emit = defineEmits<{ save: [endpoint: string]; choose: []; reconnect: []; release: []; open: [] }>();
const endpoint = ref("http://127.0.0.1:8731");
watch(() => props.status?.endpoint, (value) => { if (value !== undefined) endpoint.value = value; }, { immediate: true });

const releaseText = {
  disabled: "공개 배포가 승인되면 새 버전을 확인할 수 있습니다.",
  current: "현재 버전이 최신입니다.",
  none: "설치할 수 있는 공개 릴리스가 아직 없습니다.",
  unavailable: "새 버전을 확인하지 못했습니다.",
  rate_limited: "요청 한도에 도달했습니다. 잠시 뒤 다시 확인해 주세요.",
};
</script>

<template>
  <section class="installed" data-test="installed-panel">
    <h2>엔진 API 연결</h2>
    <p role="status" data-test="installed-health">{{ healthText }}</p>
    <p v-if="saveError" role="alert" data-test="installed-save-error">{{ saveError }}</p>
    <form @submit.prevent="emit('save', endpoint)">
      <label for="engine-endpoint">로컬 주소</label>
      <div class="actions">
        <input id="engine-endpoint" v-model="endpoint" type="url" required maxlength="250" spellcheck="false" />
        <button :disabled="busy">주소 저장</button>
      </div>
    </form>
    <div class="actions">
      <button type="button" :disabled="busy" @click="emit('choose')">토큰 파일 선택</button>
      <span>{{ status?.hasTokenFile ? '토큰 파일 선택됨' : '토큰 파일을 선택해 주세요.' }}</span>
      <button type="button" :disabled="busy" @click="emit('reconnect')">다시 연결</button>
    </div>
    <p v-if="status?.health.tokenReadableByOthers" role="status" data-test="installed-token-permissions">
      토큰 파일에 그룹 또는 다른 사용자의 읽기 권한이 있습니다. 파일 권한을 확인하세요.
    </p>
    <p data-test="installed-folders" role="status">
      <template v-if="folders === 'same'">엔진 API와 매매 서비스가 같은 폴더를 씁니다.</template>
      <template v-else-if="folders === 'different'">엔진 API와 매매 서비스가 다른 폴더를 씁니다. 앱의 정지가 매매 서비스에 닿지 않을 수 있습니다. 텔레그램에서 <code>/halt</code>를 보내세요.</template>
      <template v-else-if="folders === 'checking'">매매 서비스와 같은 폴더를 쓰는지 확인하는 중입니다.</template>
      <template v-else>매매 서비스와 같은 폴더를 쓰는지 확인하지 못했습니다. 매매를 멈춰야 하면 텔레그램에서 <code>/halt</code>를 보내세요.</template>
    </p>
    <p>Mac에서 실제 계좌를 보거나 긴급 정지하려면 SSH로 Ubuntu의 엔진 API에 연결하세요. Mac에서 직접 띄운 API의 정지는 Ubuntu 매매에 닿지 않습니다.</p>

    <h2>버전 정보</h2>
    <p v-if="status">
      앱 {{ status.appVersion }} · 엔진 {{ status.health.engineVersion ?? '모름' }} · 받은 API {{ status.health.apiVersion ?? '모름' }} · 지원 API {{ SUPPORTED_API_VERSION }}
    </p>
    <div class="actions">
      <button type="button" :disabled="checkingRelease || release === null || release.state === 'disabled'" @click="emit('release')">새 버전 확인</button>
      <span v-if="checkingRelease" role="status">확인 중</span>
      <template v-else-if="release?.state === 'available'">
        <span role="status">새 앱 버전 {{ release.version }} 사용 가능</span>
        <button type="button" @click="emit('open')">릴리스 보기</button>
      </template>
      <span v-else-if="release" role="status">{{ releaseText[release.state] }}</span>
    </div>
  </section>
</template>

<style scoped>
.installed { max-width: 52rem; }
.installed form, .installed p { margin-block: 0.75rem; }
.installed h2 { margin-block: 1.25rem 0.5rem; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 0.75rem; }
input { min-width: min(100%, 15rem); max-width: 100%; }
</style>
