// 회원 계정 칸의 로그인·가입·로그아웃과 비밀번호가 남지 않음을 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AuthResult, AuthSource } from "../../../../src/desktop/main/contract";
import { createSampleSource, SAMPLE_TAKEN_EMAIL, SAMPLE_WRONG_PASSWORD } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import AuthPanel from "../../../../src/desktop/renderer/AuthPanel.vue";

const PASSWORD = "pw-should-never-leak-1234";

async function panel(auth: AuthSource) {
  const wrapper = mount(AuthPanel, { props: { auth } });
  await flushPromises();
  return wrapper;
}

async function submit(wrapper: Awaited<ReturnType<typeof panel>>, email: string, password: string, mode: "sign-in" | "sign-up" = "sign-in") {
  await wrapper.get(`[data-test=auth-mode-${mode}]`).trigger("click");
  await wrapper.get("[data-test=auth-email]").setValue(email);
  await wrapper.get("[data-test=auth-password]").setValue(password);
  await wrapper.get("[data-test=auth-form]").trigger("submit");
  await flushPromises();
}

function failing(code: string): AuthSource {
  const source = createSampleSource();
  const fail = async (): Promise<AuthResult> => ({ ok: false, code, signedIn: false, needsConfirmation: false, email: null });
  return { ...source, signIn: vi.fn(fail), signUp: vi.fn(fail) };
}

afterEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe("AuthPanel", () => {
  it("로그인하지 않은 상태와 로그인의 쓰임을 보인다", async () => {
    const wrapper = await panel(createSampleSource());
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
    expect(wrapper.get("[data-test=auth-purpose]").text()).toContain("투자 이력을 회원 계정에 올리는 데만 쓴다");
    expect(wrapper.get("[data-test=auth-purpose]").text()).toContain("긴급 정지는 그대로 쓸 수 있다");
    expect(wrapper.get("[data-test=auth-password]").attributes("type")).toBe("password");
  });

  it("로그인에 성공하면 가린 이메일을 보이고 로그아웃할 수 있다", async () => {
    const auth = createSampleSource();
    const signIn = vi.spyOn(auth, "signIn");
    const wrapper = await panel(auth);
    await submit(wrapper, "alice@example.com", PASSWORD);
    expect(signIn).toHaveBeenCalledExactlyOnceWith("alice@example.com", PASSWORD);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그인했다.");
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인됨: a***@example.com");
    expect(wrapper.find("[data-test=auth-form]").exists()).toBe(false);

    await wrapper.get("[data-test=auth-sign-out]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그아웃했다.");
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
  });

  it("회원가입에 성공하면 로그인 상태가 된다", async () => {
    const auth = createSampleSource();
    const signUp = vi.spyOn(auth, "signUp");
    const wrapper = await panel(auth);
    await submit(wrapper, "new@example.com", PASSWORD, "sign-up");
    expect(signUp).toHaveBeenCalledExactlyOnceWith("new@example.com", PASSWORD);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("가입하고 로그인했다.");
  });

  it.each([
    ["틀린 비밀번호", "a@example.com", SAMPLE_WRONG_PASSWORD, "sign-in", "이메일이나 비밀번호가 틀렸다."],
    ["이미 있는 이메일", SAMPLE_TAKEN_EMAIL, PASSWORD, "sign-up", "이미 가입한 이메일이다. 로그인을 누른다."],
  ] as const)("%s는 쉬운 글로 알린다", async (_name, email, password, mode, text) => {
    const wrapper = await panel(createSampleSource());
    await submit(wrapper, email, password, mode);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe(text);
    expect(wrapper.get("[data-test=auth-result]").classes()).toContain("auth__fail");
    expect(wrapper.find("[data-test=auth-form]").exists()).toBe(true);
  });

  it.each([
    ["supabase_unreachable", "회원 서버에 닿지 못했다. 인터넷 연결을 본다."],
    ["unreachable", "엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다."],
    ["not_configured", "회원 서버 설정이 없다. 저장소 맨 위의 설정 파일 .env에 SUPABASE_URL을 적고 앱을 다시 켠 뒤, 키 관리 화면에서 SUPABASE_PUBLISHABLE_KEY를 넣는다."],
  ])("연결 안 됨과 설정 없음(%s)을 알린다", async (code, text) => {
    const wrapper = await panel(failing(code));
    await submit(wrapper, "a@example.com", PASSWORD);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe(text);
  });

  it("엔진에 닿지 못해 상태를 읽지 못하면 그렇게 보인다", async () => {
    const auth = { ...createSampleSource(), loadSession: vi.fn(async () => ({ session: null, failure: { kind: "unreachable" as const, message: "엔진에 닿지 못했다." } })) };
    const wrapper = await panel(auth);
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인 상태를 알 수 없다");
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("엔진에 닿지 못했다.");
  });

  it("호출이 예외를 내도 비밀번호 없이 실패로 보인다", async () => {
    const auth = { ...createSampleSource(), signIn: vi.fn(async () => Promise.reject(new Error(`ipc ${PASSWORD}`))) };
    const wrapper = await panel(auth);
    await submit(wrapper, "a@example.com", PASSWORD);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("엔진의 답을 읽을 수 없다.");
    expect(wrapper.html()).not.toContain(PASSWORD);
  });

  it("비밀번호는 보낸 뒤 바로 지우고 화면, 상태, 저장소에 남지 않는다", async () => {
    let seenWhileSending: string | null = null;
    const base = createSampleSource();
    const wrapper = await panel({
      ...base,
      signIn: vi.fn(async (email: string, password: string) => {
        seenWhileSending = (wrapper.get("[data-test=auth-password]").element as HTMLInputElement).value;
        return base.signIn(email, password === PASSWORD ? SAMPLE_WRONG_PASSWORD : password);
      }),
    });
    const log = vi.spyOn(console, "log");
    const error = vi.spyOn(console, "error");
    await submit(wrapper, "a@example.com", PASSWORD);
    expect(seenWhileSending).toBe("");
    expect((wrapper.get("[data-test=auth-password]").element as HTMLInputElement).value).toBe("");
    expect(wrapper.html()).not.toContain(PASSWORD);
    expect(JSON.stringify(wrapper.vm.$data ?? {})).not.toContain(PASSWORD);
    expect(JSON.stringify({ ...localStorage })).not.toContain(PASSWORD);
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(PASSWORD);
    expect(document.cookie).not.toContain(PASSWORD);
    for (const call of [...log.mock.calls, ...error.mock.calls]) {
      expect(JSON.stringify(call)).not.toContain(PASSWORD);
    }
  });
});

describe("App의 회원 계정", () => {
  it("로그인하지 않아도 계좌 화면과 긴급 정지를 쓴다", async () => {
    const bridge = createSampleSource(() => new Date("2026-12-28T03:00:00Z"));
    const stop = vi.spyOn(bridge, "stopTrading");
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: () => new Date("2026-12-28T03:00:00Z") } });
    await flushPromises();
    expect(wrapper.get("[data-test=equity]").text()).toContain("9,899,550원");
    await wrapper.get("[data-test=menu-auth]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(stop).toHaveBeenCalledOnce();
    expect(wrapper.get("[data-test=stop-result]").text()).toContain("정지했다.");
    expect(wrapper.find("[data-test=halted-note]").exists()).toBe(true);
  });

  it("계정 함수가 없는 쪽이면 계정 칸을 그리지 않는다", async () => {
    const { loadDashboard, stopTrading } = createSampleSource();
    const wrapper = mount(App, { props: { bridge: { loadDashboard, stopTrading }, refreshMs: 0 } });
    await flushPromises();
    expect(wrapper.find("[data-test=auth]").exists()).toBe(false);
    expect(wrapper.find("[data-test=menu]").exists()).toBe(false);
  });
});

describe("AuthPanel 다듬기", () => {
  it("로그인했는데 엔진이 문제를 함께 알리면 그 까닭을 보인다", async () => {
    const base = createSampleSource();
    const wrapper = await panel({
      ...base,
      loadSession: vi.fn(async () => ({
        session: {
          status: "signed_in" as const,
          problem: "회원 파일을 읽지 못함: owner.json",
          email: "a***@example.com",
          email_confirmed: true,
          owner_bound: null,
          owner_matches: null,
          uploads: "off" as const,
        },
        failure: null,
      })),
    });
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("문제: 회원 파일을 읽지 못함: owner.json");
    expect(wrapper.get("[data-test=auth-state]").classes()).toContain("warn");
  });

  it("요청 중에는 로그인과 회원가입 탭도 막는다", async () => {
    let release: (value: AuthResult) => void = () => undefined;
    const base = createSampleSource();
    const wrapper = await panel({
      ...base,
      signIn: vi.fn(() => new Promise<AuthResult>((resolve) => (release = resolve))),
    });
    await wrapper.get("[data-test=auth-email]").setValue("a@example.com");
    await wrapper.get("[data-test=auth-password]").setValue(PASSWORD);
    await wrapper.get("[data-test=auth-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-mode-sign-in]").attributes("disabled")).toBeDefined();
    expect(wrapper.get("[data-test=auth-mode-sign-up]").attributes("disabled")).toBeDefined();
    await wrapper.get("[data-test=auth-mode-sign-up]").trigger("click");
    expect(wrapper.get("[data-test=auth-submit]").text()).toBe("로그인한다");
    release({ ok: false, code: "invalid_credentials", signedIn: false, needsConfirmation: false, email: null });
    await flushPromises();
    expect(wrapper.get("[data-test=auth-mode-sign-up]").attributes("disabled")).toBeUndefined();
  });

  it("탭은 위에, 이메일과 비밀번호는 이름표와 함께, 보내는 단추는 하나다", async () => {
    const wrapper = await panel(createSampleSource());
    const labels = wrapper.findAll("[data-test=auth-form] .field__label").map((node) => node.text());
    expect(labels).toEqual(["이메일", "비밀번호"]);
    expect(wrapper.findAll("[data-test=auth-form] button")).toHaveLength(1);
    expect(wrapper.findAll("[role=tab]")).toHaveLength(2);
  });
});

describe("로그인 시간 초과", () => {
  it("시간 초과 뒤에는 로그인 상태를 다시 읽어 보인다", async () => {
    const base = createSampleSource();
    const loadSession = vi.fn(base.loadSession);
    const wrapper = await panel({
      ...base,
      loadSession,
      // 엔진은 로그인했지만 답이 늦어 앱이 시간 초과로 본 경우.
      signIn: vi.fn(async (email: string, password: string) => {
        await base.signIn(email, password);
        return { ok: false, code: "timeout", signedIn: false, needsConfirmation: false, email: null };
      }),
    });
    expect(loadSession).toHaveBeenCalledOnce();
    await wrapper.get("[data-test=auth-email]").setValue("alice@example.com");
    await wrapper.get("[data-test=auth-password]").setValue(PASSWORD);
    await wrapper.get("[data-test=auth-form]").trigger("submit");
    await flushPromises();
    expect(loadSession).toHaveBeenCalledTimes(2);
    expect(wrapper.get("[data-test=auth-result]").text()).toContain("로그인됐는지 모르니 로그인 상태를 다시 읽었다");
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인됨: a***@example.com");
  });

  it("App: 로그인 중에 메뉴를 옮겼다 와도 결과 줄이 남고, 떠나면 비밀번호 칸을 비운다", async () => {
    const base = createSampleSource(() => new Date("2026-12-28T03:00:00Z"));
    let finish: () => void = () => undefined;
    // 예시 계정으로 로그인하되 답은 메뉴를 옮긴 뒤에 온다.
    const signIn = vi.fn(
      (email: string, password: string) => new Promise<AuthResult>((done) => (finish = () => void base.signIn(email, password).then(done))),
    );
    window.location.hash = "#auth";
    const wrapper = mount(App, { props: { bridge: { ...base, signIn }, refreshMs: 0, now: () => new Date("2026-12-28T03:00:00Z") } });
    await flushPromises();
    await wrapper.get("[data-test=auth-email]").setValue("me@example.com");
    await wrapper.get("[data-test=auth-password]").setValue(PASSWORD);
    await wrapper.get("[data-test=auth-form]").trigger("submit");
    await flushPromises();
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    finish();
    await flushPromises();
    await wrapper.get("[data-test=menu-auth]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그인했다.");

    // 로그아웃한 뒤 비밀번호를 쓰다가 떠나면 숨은 화면의 칸이 빈다. 이메일은 남는다.
    await wrapper.get("[data-test=auth-sign-out]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=auth-password]").setValue(PASSWORD);
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    const hidden = wrapper.get("[data-test=auth-password]").element as HTMLInputElement;
    expect(hidden.value).toBe("");
    expect(wrapper.html()).not.toContain(PASSWORD);
    await wrapper.get("[data-test=menu-auth]").trigger("click");
    await flushPromises();
    expect((wrapper.get("[data-test=auth-password]").element as HTMLInputElement).value).toBe("");
    expect((wrapper.get("[data-test=auth-email]").element as HTMLInputElement).value).toBe("me@example.com");
    window.location.hash = "";
    wrapper.unmount();
  });

  it("App: 다른 화면에 있는 동안 세션이 끊기면 돌아왔을 때 \"로그인했다.\"를 지운다", async () => {
    const base = createSampleSource(() => new Date("2026-12-28T03:00:00Z"));
    window.location.hash = "#auth";
    const wrapper = mount(App, { props: { bridge: base, refreshMs: 0, now: () => new Date("2026-12-28T03:00:00Z") } });
    await flushPromises();
    await submit(wrapper as never, "me@example.com", PASSWORD);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그인했다.");
    await wrapper.get("[data-test=menu-account]").trigger("click");
    // 다른 곳에서 로그아웃되었다.
    await base.signOut();
    await wrapper.get("[data-test=menu-auth]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
    expect(wrapper.find("[data-test=auth-result]").exists()).toBe(false);
    window.location.hash = "";
    wrapper.unmount();
  });

  it("상태를 읽지 못하면 결과 줄을 지우지 않는다", async () => {
    const base = createSampleSource();
    let calls = 0;
    const loadSession = vi.fn(async () => {
      calls += 1;
      return calls >= 3 ? { session: null, failure: { kind: "unreachable", message: "x" } } : base.loadSession();
    });
    const wrapper = mount(AuthPanel, { props: { auth: { ...base, loadSession } as AuthSource } });
    await flushPromises();
    await submit(wrapper, "me@example.com", PASSWORD);
    await wrapper.setProps({ active: false });
    await wrapper.setProps({ active: true });
    await flushPromises();
    expect(loadSession).toHaveBeenCalledTimes(3);
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그인했다.");
  });

  it("로그인 상태의 늦게 온 옛 답은 로그아웃 뒤의 상태를 덮지 않는다", async () => {
    const base = createSampleSource();
    await base.signIn("me@example.com", PASSWORD);
    const signedIn = await base.loadSession();
    let releaseOld: () => void = () => undefined;
    let calls = 0;
    const loadSession = vi.fn(async () => {
      calls += 1;
      if (calls === 2) {
        // 다시 보일 때의 읽기: 로그인된 옛 상태를 늦게 돌려준다.
        await new Promise<void>((done) => (releaseOld = done));
        return signedIn;
      }
      return base.loadSession();
    });
    const wrapper = mount(AuthPanel, { props: { auth: { ...base, loadSession } as AuthSource } });
    await flushPromises();
    await wrapper.setProps({ active: false });
    await wrapper.setProps({ active: true });
    await flushPromises();
    await wrapper.get("[data-test=auth-sign-out]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
    releaseOld();
    await flushPromises();
    expect(wrapper.get("[data-test=auth-state]").text()).toContain("로그인하지 않았다");
    expect(wrapper.get("[data-test=auth-result]").text()).toBe("로그아웃했다.");
  });
});
