<script setup lang="ts">
// 회원 계정 칸: 로그인 상태, 로그인·회원가입, 로그아웃. 비밀번호는 입력 칸과 그 요청에만 있다.
import { computed, nextTick, onMounted, ref, watch } from "vue";

import type { AuthResult, AuthSessionResult, AuthSource } from "../main/contract";
import { MAX_CREDENTIAL_LENGTH } from "../main/contract";
import { authResultLine, sessionView } from "./auth";

// active: 메뉴에서 이 화면이 보이는지. App이 화면을 지우지 않고 숨긴다(5.6).
const props = withDefaults(defineProps<{ auth: AuthSource; active?: boolean }>(), { active: true });

const session = ref<AuthSessionResult | null>(null);
const mode = ref<"sign-in" | "sign-up">("sign-in");
const email = ref("");
const password = ref("");
const busy = ref(false);
const resultLine = ref<string | null>(null);
const resultFailed = ref(false);
// 결과 줄이 말하는 로그인 상태(참 로그인, 거짓 로그아웃, null 말하지 않음). 나중에 읽은 상태와 다르면 결과 줄을 지운다.
let resultClaims: boolean | null = null;
// 로그인 상태 읽기의 차례. 늦게 온 옛 답을 버린다.
let sessionSeq = 0;

const view = computed(() => sessionView(session.value));

async function loadSession(): Promise<void> {
  const mine = ++sessionSeq;
  let next: AuthSessionResult;
  try {
    next = await props.auth.loadSession();
  } catch {
    next = { session: null, failure: { kind: "bad_response", message: "주 프로세스에서 로그인 상태를 받지 못했다." } };
  }
  if (mine !== sessionSeq) {
    return;
  }
  session.value = next;
  if (resultClaims !== null && next.session !== null && (next.session.status === "signed_in") !== resultClaims) {
    resultLine.value = null;
    resultClaims = null;
  }
}

function claimsOf(action: "sign-in" | "sign-up" | "sign-out", result: AuthResult): boolean | null {
  if (!result.ok) {
    return null;
  }
  if (action === "sign-out") {
    return false;
  }
  return result.needsConfirmation ? null : true;
}

function failed(): AuthResult {
  return { ok: false, code: "bad_response", signedIn: false, needsConfirmation: false, email: null };
}

async function submit(): Promise<void> {
  if (busy.value) {
    return;
  }
  const action = mode.value;
  const address = email.value.trim();
  // 보내기 전에 입력 칸을 비운다. 비밀번호는 이 요청의 인자로만 넘어가고 어디에도 담지 않는다.
  const secret = password.value;
  password.value = "";
  busy.value = true;
  // 입력 칸의 화면 값도 보내기 전에 비워지게 한 번 그린다.
  await nextTick();
  let result: AuthResult;
  try {
    result = action === "sign-up" ? await props.auth.signUp(address, secret) : await props.auth.signIn(address, secret);
  } catch {
    result = failed();
  } finally {
    busy.value = false;
  }
  resultLine.value = authResultLine(action, result);
  resultFailed.value = !result.ok;
  resultClaims = claimsOf(action, result);
  await loadSession();
}

async function signOut(): Promise<void> {
  if (busy.value) {
    return;
  }
  busy.value = true;
  let result: AuthResult;
  try {
    result = await props.auth.signOut();
  } catch {
    result = failed();
  } finally {
    busy.value = false;
  }
  resultLine.value = authResultLine("sign-out", result);
  resultFailed.value = !result.ok;
  resultClaims = claimsOf("sign-out", result);
  await loadSession();
}

onMounted(() => {
  void loadSession();
});

watch(
  () => props.active,
  (now) => {
    if (!now) {
      // 숨은 화면에 비밀번호가 남지 않게 떠날 때 비운다. 이메일과 결과 줄은 남긴다.
      password.value = "";
    } else if (!busy.value) {
      // 다시 보이면 실제 로그인 상태를 읽는다. 요청 중이면 끝난 뒤 늘 다시 읽는다.
      void loadSession();
    }
  },
);
</script>

<template>
  <section class="panel auth" data-test="auth">
    <h2>회원 계정</h2>
    <div class="auth__state" :class="{ warn: view.warn }" data-test="auth-state">
      <p class="auth__headline">{{ view.headline }}</p>
      <p v-if="view.detail" class="auth__detail small">{{ view.detail }}</p>
    </div>
    <p class="small muted auth__purpose" data-test="auth-purpose">
      로그인은 투자 이력을 회원 계정에 올리는 데만 쓴다. 로그인하지 않아도 계좌 화면과 긴급 정지는 그대로 쓸 수 있다.
    </p>

    <div v-if="view.signedIn" class="auth__row">
      <button type="button" class="plain" data-test="auth-sign-out" :disabled="busy" @click="signOut">로그아웃</button>
      <span class="small muted">로그아웃하면 매매 서비스가 투자 이력을 올리지 않는다. 주문과 계좌 화면은 그대로다.</span>
    </div>

    <div v-else-if="session !== null" class="auth__box">
      <div class="auth__tabs" role="tablist">
        <button
          type="button"
          role="tab"
          class="auth__tab"
          :class="{ 'auth__tab--active': mode === 'sign-in' }"
          :aria-selected="mode === 'sign-in'"
          :disabled="busy"
          data-test="auth-mode-sign-in"
          @click="mode = 'sign-in'"
        >
          로그인
        </button>
        <button
          type="button"
          role="tab"
          class="auth__tab"
          :class="{ 'auth__tab--active': mode === 'sign-up' }"
          :aria-selected="mode === 'sign-up'"
          :disabled="busy"
          data-test="auth-mode-sign-up"
          @click="mode = 'sign-up'"
        >
          회원가입
        </button>
      </div>
      <form class="auth__form" data-test="auth-form" autocomplete="on" @submit.prevent="submit">
        <label class="field">
          <span class="field__label">이메일</span>
          <input v-model="email" type="email" :maxlength="MAX_CREDENTIAL_LENGTH" autocomplete="username" data-test="auth-email" />
        </label>
        <label class="field">
          <span class="field__label">비밀번호</span>
          <input
            v-model="password"
            type="password"
            :maxlength="MAX_CREDENTIAL_LENGTH"
            :autocomplete="mode === 'sign-up' ? 'new-password' : 'current-password'"
            data-test="auth-password"
          />
        </label>
        <button type="submit" class="primary auth__submit" :disabled="busy || email.trim() === '' || password === ''" data-test="auth-submit">
          {{ mode === "sign-up" ? "가입한다" : "로그인한다" }}
        </button>
      </form>
    </div>

    <p v-if="resultLine" class="small" :class="{ 'auth__fail': resultFailed }" data-test="auth-result">{{ resultLine }}</p>
  </section>
</template>

<style>
.auth__state {
  margin: 8px 0 4px;
}
.auth__headline {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
}
.auth__detail {
  margin: 6px 0 0;
}
.auth__purpose {
  margin: 12px 0;
}
.auth__row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.auth__box {
  max-width: 420px;
  border: 1px solid #d5dbe5;
  border-radius: 8px;
  background: #fff;
}
.auth__tabs {
  display: flex;
  border-bottom: 1px solid #d5dbe5;
}
.auth__tab {
  flex: 1;
  border: none;
  border-bottom: 3px solid transparent;
  border-radius: 0;
  background: transparent;
  padding: 10px 0;
  font-size: 15px;
  color: #6b7280;
}
.auth__tab--active {
  border-bottom-color: #1f5fbf;
  color: #1d2433;
  font-weight: 700;
}
.auth__form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.field__label {
  font-size: 14px;
  font-weight: 600;
}
.field input {
  padding: 8px 10px;
  font-size: 15px;
}
.primary {
  background: #1f5fbf;
  color: #fff;
  border: none;
  border-radius: 6px;
  padding: 10px 16px;
  font-size: 15px;
  font-weight: 700;
}
.primary:disabled {
  background: #9db5dc;
}
.auth__submit {
  align-self: stretch;
}
.auth__fail {
  color: #c62828;
  font-weight: 700;
}
</style>
