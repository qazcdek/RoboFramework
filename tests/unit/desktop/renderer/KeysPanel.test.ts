// 키 관리 화면과 메뉴를 검사한다. 키 값이 남지 않음, 실패의 까닭, 지우기 확인, 메뉴를 옮겨도 긴급 정지.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { KeyChangeResult, KeySource } from "../../../../src/desktop/main/contract";
import { createSampleSource } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import KeysPanel from "../../../../src/desktop/renderer/KeysPanel.vue";

const VALUE = "key-value-should-never-leak-9876";
const NOW = () => new Date("2026-12-28T03:00:00Z");

async function panel(keys: KeySource) {
  const wrapper = mount(KeysPanel, { props: { keys } });
  await flushPromises();
  return wrapper;
}

function failing(code: string): KeySource {
  const base = createSampleSource();
  const fail = async (name: string): Promise<KeyChangeResult> => ({
    ok: false,
    code,
    name,
    created: null,
    existed: null,
    updatedAt: null,
    reaches: [],
  });
  return { ...base, setKey: vi.fn(fail), deleteKey: vi.fn(fail) };
}

afterEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe("KeysPanel", () => {
  it("키마다 쓰임, 들어 있는지, 바꾼 날, 쓰는 서비스를 보이고 모의와 실전을 나눈다", async () => {
    const wrapper = await panel(createSampleSource());
    const live = wrapper.get("[data-test=key-section-live]");
    expect(live.classes()).toContain("key-section--live");
    expect(live.text()).toContain("실전 키 · 시세에만 씀");
    expect(live.text()).toContain("주문에 쓰지 않는다");
    expect(wrapper.get("[data-test=key-section-paper]").classes()).toContain("key-section--paper");
    const row = wrapper.get("[data-test=key-row-KIS_APP_KEY]").text();
    expect(row).toContain("들어 있음");
    expect(row).toContain("12월 20일 12:00");
    expect(row).toContain("수집, 실시간 시세");
    expect(wrapper.get("[data-test=key-row-DART_API_KEY]").text()).toContain("넣기");
    expect(wrapper.find("[data-test=key-delete-DART_API_KEY]").exists()).toBe(false);
    // 실전 주문을 켜는 단추는 없다.
    expect(wrapper.findAll("button").filter((node) => /실전|주문/.test(node.text()))).toHaveLength(0);
  });

  it("Gemini 무료 등급 키는 쉬운 경고와 함께 보이고, 넣을 때 무료 등급 프로젝트의 키만 넣으라고 적는다", async () => {
    const wrapper = await panel(createSampleSource());
    const row = wrapper.get("[data-test=key-row-GEMINI_FREE_API_KEY]");
    expect(row.text()).toContain("GEMINI_FREE_API_KEY");
    expect(wrapper.get("[data-test=key-note-GEMINI_FREE_API_KEY]").text()).toContain(
      "무료 등급: 보낸 내용이 구글의 제품 개선에 쓰일 수 있음",
    );
    expect(wrapper.find("[data-test=key-note-GEMINI_API_KEY]").exists()).toBe(false);
    await wrapper.get("[data-test=key-set-GEMINI_FREE_API_KEY]").trigger("click");
    expect(wrapper.get("[data-test=key-input-note]").text()).toContain("무료 등급");
  });

  it("넣기는 값을 한 번만 받고 보내기 전에 지우며, 값은 화면·저장소·콘솔·결과에 남지 않는다", async () => {
    const base = createSampleSource();
    let seenWhileSending: string | null = null;
    let returned: KeyChangeResult | null = null;
    const wrapper = await panel({
      ...base,
      setKey: vi.fn(async (name: string, value: string) => {
        seenWhileSending = (wrapper.get("[data-test=key-value]").element as HTMLInputElement).value;
        returned = await base.setKey(name, value);
        return returned;
      }),
    });
    const log = vi.spyOn(console, "log");
    const error = vi.spyOn(console, "error");
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    expect(wrapper.get("[data-test=key-value]").attributes("type")).toBe("password");
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(seenWhileSending).toBe("");
    expect(wrapper.get("[data-test=key-result]").text()).toBe("GEMINI_API_KEY를 넣었다.");
    expect(wrapper.find("[data-test=key-form]").exists()).toBe(false);
    expect(wrapper.get("[data-test=key-row-GEMINI_API_KEY]").text()).toContain("들어 있음");
    expect(wrapper.html()).not.toContain(VALUE);
    expect(JSON.stringify(returned)).not.toContain(VALUE);
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(VALUE);
    for (const call of [...log.mock.calls, ...error.mock.calls]) {
      expect(JSON.stringify(call)).not.toContain(VALUE);
    }
  });

  it("매매에 닿는 키를 바꿀 때는 무엇이 일어나는지 보이고 한 번 더 확인받은 뒤 값을 받는다", async () => {
    const keys = createSampleSource();
    const setKey = vi.spyOn(keys, "setKey");
    const wrapper = await panel(keys);
    await wrapper.get("[data-test=key-set-KIS_PAPER_APP_KEY]").trigger("click");
    expect(wrapper.get("[data-test=key-impact]").text()).toContain("매매에 쓰는 키다");
    expect(wrapper.find("[data-test=key-value]").exists()).toBe(false);
    await wrapper.get("[data-test=key-cancel]").trigger("click");
    expect(wrapper.find("[data-test=key-action]").exists()).toBe(false);

    await wrapper.get("[data-test=key-set-KIS_PAPER_APP_KEY]").trigger("click");
    await wrapper.get("[data-test=key-continue]").trigger("click");
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(setKey).toHaveBeenCalledExactlyOnceWith("KIS_PAPER_APP_KEY", VALUE);
    expect(wrapper.get("[data-test=key-result]").text()).toBe("KIS_PAPER_APP_KEY를 바꿨다.");
    const reaches = wrapper.get("[data-test=key-reaches]").text();
    expect(reaches).toContain("매매: secrets-trading.json를 다시 만들고 컨테이너를 다시 띄운 뒤에 닿는다");
    expect(reaches).toContain("split-secrets");
  });

  it("지우기는 확인을 눌러야만 부르고, 취소하면 부르지 않는다", async () => {
    const keys = createSampleSource();
    const deleteKey = vi.spyOn(keys, "deleteKey");
    const wrapper = await panel(keys);
    await wrapper.get("[data-test=key-delete-DATA_GO_KR_API_KEY]").trigger("click");
    expect(wrapper.get("[data-test=key-impact]").text()).toContain("되돌릴 수 없고");
    expect(wrapper.get("[data-test=key-impact]").text()).toContain("이 키를 쓰는 서비스: 수집");
    await wrapper.get("[data-test=key-cancel]").trigger("click");
    expect(deleteKey).not.toHaveBeenCalled();

    await wrapper.get("[data-test=key-delete-DATA_GO_KR_API_KEY]").trigger("click");
    await wrapper.get("[data-test=key-delete-confirm]").trigger("click");
    await flushPromises();
    expect(deleteKey).toHaveBeenCalledExactlyOnceWith("DATA_GO_KR_API_KEY");
    expect(wrapper.get("[data-test=key-result]").text()).toBe("DATA_GO_KR_API_KEY를 지웠다.");
    expect(wrapper.get("[data-test=key-row-DATA_GO_KR_API_KEY]").text()).toContain("없음");
  });

  it.each([
    ["bad_value", "값의 모양이 틀렸다"],
    ["trading_running", "매매 회차가 도는 중이라"],
    ["trading_interrupted", "roboframework.trading adopt"],
    ["account_in_use", "이미 계좌를 받아들여서"],
    ["store_broken", "키 보관소 파일을 읽지 못했다"],
    ["key_file_problem", "열쇠 파일이"],
    ["journal_broken", "주문 기록이 깨져"],
    ["unknown_key", "엔진이 모르는 키 이름이다"],
    ["unreachable", "엔진에 닿지 못했다"],
    ["timeout", "요청 결과는 모른다. 다시 읽어 보니"],
  ])("실패 %s를 쉬운 글로 알린다", async (code, text) => {
    const wrapper = await panel(failing(code));
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.get("[data-test=key-result]").text()).toContain(text);
    expect(wrapper.get("[data-test=key-result]").classes().includes("key-outcome__fail")).toBe(code !== "timeout");
    expect(wrapper.html()).not.toContain(VALUE);
  });

  it.each(["timeout", "dropped"])("%s 뒤 다시 읽는 동안 옛 목록에 읽는 중 표시를 하고, 다 읽으면 지운다", async (code) => {
    const base = failing(code);
    let release: () => void = () => undefined;
    const wrapper = await panel(base);
    const loadKeys = base.loadKeys.bind(base);
    base.loadKeys = vi.fn(() => new Promise<Awaited<ReturnType<KeySource["loadKeys"]>>>((done) => (release = () => void loadKeys().then(done))));
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.get("[data-test=keys-rechecking]").text()).toContain("목록을 다시 읽는 중이다");
    expect(wrapper.get("[data-test=key-section-live]").classes()).toContain("key-section--stale");
    release();
    await flushPromises();
    expect(wrapper.find("[data-test=keys-rechecking]").exists()).toBe(false);
    expect(wrapper.get("[data-test=key-section-live]").classes()).not.toContain("key-section--stale");
  });

  it("예시 자료의 recheck 장면은 넣기 뒤 다시 읽는 중으로 남는다", async () => {
    const wrapper = await panel(createSampleSource(NOW, null, null, null, null, null, "recheck"));
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.find("[data-test=keys-rechecking]").exists()).toBe(true);
    expect(wrapper.get("[data-test=key-result]").text()).toContain("바뀌었는지 모르니");
  });

  it("바뀐 것이 확실한 실패 뒤에는 읽는 중 표시를 하지 않는다", async () => {
    const base = failing("bad_value");
    const wrapper = await panel(base);
    base.loadKeys = vi.fn(() => new Promise<Awaited<ReturnType<KeySource["loadKeys"]>>>(() => undefined));
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.find("[data-test=keys-rechecking]").exists()).toBe(false);
  });

  it("호출이 예외를 내면 키 값 없이 다시 읽은 상태를 알린다", async () => {
    const keys = { ...createSampleSource(), setKey: vi.fn(async () => Promise.reject(new Error(`ipc ${VALUE}`))) };
    const wrapper = await panel(keys);
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    expect(wrapper.get("[data-test=key-result]").text()).toContain("요청 결과는 모른다. 다시 읽어 보니 보관소에 없다.");
    expect(wrapper.html()).not.toContain(VALUE);
  });

  it("보관소가 깨졌거나 목록을 읽지 못하면 그렇게 보인다", async () => {
    const base = createSampleSource();
    const listed = await base.loadKeys();
    const broken = await panel({
      ...base,
      loadKeys: vi.fn(async () => ({
        keys: { ...listed.keys!, status: "broken" as const, problem: "secrets.json: JSON이 아님", keys: listed.keys!.keys.map((row) => ({ ...row, stored: null, updated_at: null })) },
        failure: null,
      })),
    });
    expect(broken.get("[data-test=keys-state]").text()).toBe("키 보관소를 읽지 못했다: secrets.json: JSON이 아님");
    expect(broken.get("[data-test=key-row-KIS_APP_KEY]").text()).toContain("모름");
    const offline = await panel({ ...base, loadKeys: vi.fn(async () => ({ keys: null, failure: { kind: "unreachable" as const, message: "엔진에 닿지 못했다." } })) });
    expect(offline.get("[data-test=keys-state]").text()).toContain("엔진에 닿지 못했다.");
  });
});

describe("메뉴", () => {
  it("계좌, 회원 계정, 키를 나누고 어느 화면에서나 계좌 띠와 긴급 정지가 보이고 된다", async () => {
    const bridge = createSampleSource(NOW);
    const stop = vi.spyOn(bridge, "stopTrading");
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(wrapper.findAll("[data-test=menu] button").map((node) => node.text())).toEqual(["계좌", "회원 계정", "키", "모델", "모델 후보", "체결 견줌", "전략 카드", "Docker 정리", "시작"]);
    expect(wrapper.find("[data-test=equity]").exists()).toBe(true);
    expect(wrapper.find("[data-test=keys]").exists()).toBe(false);

    await wrapper.get("[data-test=menu-auth]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=auth]").exists()).toBe(true);
    expect(wrapper.find("[data-test=equity]").exists()).toBe(false);
    expect(wrapper.get("[data-test=mode]").text()).toBe("모의매매");
    expect(wrapper.find("[data-test=stop-button]").exists()).toBe(true);

    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=keys]").exists()).toBe(true);
    expect(wrapper.get("[data-test=menu-keys]").classes()).toContain("menu__item--active");
    expect(wrapper.get("[data-test=mode]").text()).toBe("모의매매");
    await wrapper.get("[data-test=stop-button]").trigger("click");
    await wrapper.get("[data-test=stop-confirm-button]").trigger("click");
    await flushPromises();
    expect(stop).toHaveBeenCalledOnce();
    expect(wrapper.get("[data-test=stop-result]").text()).toContain("정지했다.");
    expect(wrapper.find("[data-test=halted-note]").exists()).toBe(true);
    expect(wrapper.find("[data-test=keys]").exists()).toBe(true);

    await wrapper.get("[data-test=menu-account]").trigger("click");
    expect(wrapper.get("[data-test=safety]").text()).toContain("긴급 정지 켜짐");
  });

  it("키 함수가 없는 쪽이면 메뉴에 키가 없다", async () => {
    const { loadDashboard, stopTrading, loadSession, signIn, signUp, signOut } = createSampleSource();
    const wrapper = mount(App, { props: { bridge: { loadDashboard, stopTrading, loadSession, signIn, signUp, signOut }, refreshMs: 0 } });
    await flushPromises();
    expect(wrapper.findAll("[data-test=menu] button").map((node) => node.text())).toEqual(["계좌", "회원 계정"]);
  });
});

describe("처음 화면", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("주소의 #keys로 키 화면에서 시작하고, 모르는 이름이면 계좌다", async () => {
    window.location.hash = "#keys";
    const keys = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(keys.find("[data-test=keys]").exists()).toBe(true);
    window.location.hash = "#other";
    const other = mount(App, { props: { bridge: createSampleSource(NOW), refreshMs: 0, now: NOW } });
    await flushPromises();
    expect(other.find("[data-test=equity]").exists()).toBe(true);
  });
});

describe("키 화면 다듬기", () => {
  it("모의 앱 키를 바꿀 때 모의 키만 넣으라고 알린다", async () => {
    const wrapper = await panel(createSampleSource());
    await wrapper.get("[data-test=key-set-KIS_PAPER_APP_SECRET]").trigger("click");
    const warning = "모의투자 앱 키만 넣는다. 실전 키를 넣으면 다음 회차가 증권사 오류로 멈춘다.";
    expect(wrapper.get("[data-test=key-impact]").text()).toContain(warning);
    await wrapper.get("[data-test=key-continue]").trigger("click");
    expect(wrapper.get("[data-test=key-input-note]").text()).toBe(warning);
    await wrapper.get("[data-test=key-cancel]").trigger("click");
    await wrapper.get("[data-test=key-set-KIS_PAPER_ACCOUNT_NO]").trigger("click");
    expect(wrapper.get("[data-test=key-impact]").text()).not.toContain("앱 키만");
    await wrapper.get("[data-test=key-cancel]").trigger("click");
    await wrapper.get("[data-test=key-set-GEMINI_API_KEY]").trigger("click");
    expect(wrapper.find("[data-test=key-input-note]").exists()).toBe(false);
  });

  it("요청 중에 메뉴를 옮겨도 결과 줄과 돌릴 명령이 남는다", async () => {
    const bridge = createSampleSource(NOW);
    let release: () => void = () => undefined;
    const setKey = bridge.setKey.bind(bridge);
    bridge.setKey = vi.fn(async (name: string, value: string) => {
      await new Promise<void>((resolve) => (release = resolve));
      return setKey(name, value);
    });
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=key-set-KIS_PAPER_APP_KEY]").trigger("click");
    await wrapper.get("[data-test=key-continue]").trigger("click");
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    await wrapper.get("[data-test=menu-account]").trigger("click");
    release();
    await flushPromises();
    expect(wrapper.get("[data-test=keys]").attributes("style")).toContain("display: none");
    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=keys]").attributes("style") ?? "").not.toContain("display: none");
    expect(wrapper.get("[data-test=key-result]").text()).toBe("KIS_PAPER_APP_KEY를 바꿨다.");
    expect(wrapper.get("[data-test=key-reaches]").text()).toContain("split-secrets");
    expect(wrapper.html()).not.toContain(VALUE);
  });
});

describe("키 화면을 떠날 때", () => {
  async function openKeys() {
    const bridge = createSampleSource(NOW);
    const wrapper = mount(App, { props: { bridge, refreshMs: 0, now: NOW } });
    await flushPromises();
    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
    return wrapper;
  }

  async function startInput(wrapper: Awaited<ReturnType<typeof openKeys>>, name: string) {
    await wrapper.get(`[data-test=key-set-${name}]`).trigger("click");
    if (wrapper.find("[data-test=key-continue]").exists()) {
      await wrapper.get("[data-test=key-continue]").trigger("click");
    }
  }

  async function leaveAndReturn(wrapper: Awaited<ReturnType<typeof openKeys>>) {
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
  }

  it("보내지 않은 값과 입력 단계를 지운다", async () => {
    const wrapper = await openKeys();
    await startInput(wrapper, "DART_API_KEY");
    const left = "typed-but-not-sent-5555";
    await wrapper.get("[data-test=key-value]").setValue(left);
    await wrapper.get("[data-test=menu-account]").trigger("click");
    await flushPromises();
    expect(wrapper.html()).not.toContain(left);
    await wrapper.get("[data-test=menu-keys]").trigger("click");
    await flushPromises();
    expect(wrapper.find("[data-test=key-action]").exists()).toBe(false);
    expect(wrapper.html()).not.toContain(left);
  });

  it("결과 줄과 돌릴 명령은 남긴다", async () => {
    const wrapper = await openKeys();
    await startInput(wrapper, "KIS_PAPER_APP_KEY");
    await wrapper.get("[data-test=key-value]").setValue(VALUE);
    await wrapper.get("[data-test=key-form]").trigger("submit");
    await flushPromises();
    await leaveAndReturn(wrapper);
    expect(wrapper.get("[data-test=key-result]").text()).toBe("KIS_PAPER_APP_KEY를 바꿨다.");
    expect(wrapper.get("[data-test=key-reaches]").text()).toContain("split-secrets");
    expect(wrapper.html()).not.toContain(VALUE);
  });
});
