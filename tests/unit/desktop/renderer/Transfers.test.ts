// 입출금 칸을 검사한다. 입력 검사, 확인 칸, 두 번 누름, 결과 글, [자동보정] 표시, 가짜 HTTP 엔진과 이은 계좌 화면.
// @doc: knowledge/semantic/design/Desktop.md#92-입출금-기록

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { TradingAccount } from "../../../../src/desktop/main/accounts";
import type { HistoryResponse, TransferResult } from "../../../../src/desktop/main/contract";
import { createEngineSource } from "../../../../src/desktop/main/engine";
import { sampleDashboard } from "../../../../src/desktop/main/sample";
import App from "../../../../src/desktop/renderer/App.vue";
import TransfersPanel from "../../../../src/desktop/renderer/TransfersPanel.vue";
import { checkTransferInput, transferOutcomeLine, transferRows } from "../../../../src/desktop/renderer/transfers";

const HISTORY: HistoryResponse = {
  status: "ok",
  as_of: "2027-01-01T09:00:00+00:00",
  problem: null,
  from: "2026-10-03",
  to: "2027-01-01",
  baseline_equity: "10000000",
  days: [],
  transfers: [
    { day: "2026-12-20", amount: "1000000", note: "월급" },
    { day: "2026-12-30", amount: "-1200", note: "[자동보정] 저녁 조회 차액" },
    { day: "2026-12-30", amount: "-500000", note: "" },
  ],
};

function result(outcome: TransferResult["outcome"], extra: Partial<TransferResult> = {}): TransferResult {
  return { outcome, account: "paper", amount: "1000000", note: "", recordedAt: null, code: null, message: null, ...extra };
}

describe("입출금의 글과 검사", () => {
  it("목록은 최근 날부터, 같은 날은 나중 기록이 위이고 [자동보정]을 표시로 바꾼다", () => {
    const rows = transferRows(HISTORY.transfers);
    expect(rows.map((row) => [row.day, row.direction, row.amount, row.automatic, row.note])).toEqual([
      ["2026-12-30", "출금", "−500,000원", false, ""],
      ["2026-12-30", "출금", "−1,200원", true, "저녁 조회 차액"],
      ["2026-12-20", "입금", "+1,000,000원", false, "월급"],
    ]);
    expect(transferRows(null)).toEqual([]);
  });

  it("금액은 원 단위 양의 정수만 받고 출금이면 -를 붙인다", () => {
    expect(checkTransferInput("deposit", " 1,000,000 ", "  월급 ")).toEqual({ ok: true, amount: "1000000", note: "월급", won: "1,000,000원", compact: "100만원" });
    expect(checkTransferInput("withdrawal", "500000", "")).toMatchObject({ ok: true, amount: "-500000" });
    for (const [text, problem] of [
      ["", "금액을 적는다."],
      ["0", "0원은 기록하지 않는다."],
      ["-5000", "금액은 원 단위 숫자로만 적는다(쉼표는 세 자리마다)."],
      ["10.5", "금액은 원 단위 숫자로만 적는다(쉼표는 세 자리마다)."],
      ["1,00,000", "금액은 원 단위 숫자로만 적는다(쉼표는 세 자리마다)."],
      ["1".repeat(16), "금액은 15자리까지 적는다."],
    ]) {
      expect(checkTransferInput("deposit", text, "")).toMatchObject({ ok: false, amount: problem });
    }
    expect(checkTransferInput(null, "1000", "")).toMatchObject({ ok: false, direction: "입금인지 출금인지 고른다." });
  });

  it("메모는 200자, 제어 문자, [자동보정] 머리를 받지 않는다", () => {
    expect(checkTransferInput("deposit", "1000", "가".repeat(201))).toMatchObject({ ok: false, note: "메모는 200자까지 적는다." });
    expect(checkTransferInput("deposit", "1000", "줄\n바꿈")).toMatchObject({ ok: false, note: "메모에는 줄바꿈이나 제어 문자를 넣지 않는다." });
    expect(checkTransferInput("deposit", "1000", "[자동보정] 흉내")).toMatchObject({ ok: false });
  });

  it("결과 글은 늘 계좌를 적고, 모르면 다시 보내기 전에 목록을 확인하라고 한다", () => {
    expect(transferOutcomeLine(result("recorded", { account: "live", amount: "-500000", recordedAt: "2027-01-01T09:00:00+00:00" }))).toBe(
      "실전 계좌에 출금 500,000원을 기록했다(1월 1일 18:00).",
    );
    expect(transferOutcomeLine(result("refused", { code: "journal_locked" }))).toBe("모의 계좌에 기록하지 않았다. 다른 프로그램이 주문 기록을 쓰는 중이다. 잠시 뒤 다시 보낸다.");
    expect(transferOutcomeLine(result("refused", { code: "invalid_request", message: "note too long" }))).toBe(
      "모의 계좌에 기록하지 않았다. 엔진이 금액이나 메모를 받지 않았다(엔진의 글: note too long).",
    );
    expect(transferOutcomeLine(result("unknown", { code: "timeout" }))).toContain("그대로 다시 보내면 두 번 기록될 수 있다.");
  });
});

function panel(record: ((account: TradingAccount, amount: string, note: string) => Promise<TransferResult>) | null, account: TradingAccount | "legacy" = "paper") {
  return mount(TransfersPanel, { props: { history: HISTORY, account: account === "legacy" ? undefined : account, record, blocked: false } });
}

describe("TransfersPanel", () => {
  it("목록에 자동보정 표시를 보이고, 맞지 않는 입력은 확인 칸을 열지 않는다", async () => {
    const record = vi.fn(async () => result("recorded"));
    const wrapper = panel(record);
    expect(wrapper.findAll("[data-test=transfers-row]")).toHaveLength(3);
    expect(wrapper.findAll("[data-test=transfers-auto]")).toHaveLength(1);
    expect(wrapper.text()).toContain("2026-10-03~2027-01-01");
    await wrapper.get("[data-test=transfers-amount]").setValue("1,0000");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    expect(wrapper.get("[data-test=transfers-direction-problem]").text()).toBe("입금인지 출금인지 고른다.");
    expect(wrapper.find("[data-test=transfers-amount-problem]").exists()).toBe(true);
    expect(wrapper.find("[data-test=transfers-confirm]").exists()).toBe(false);
    expect(record).not.toHaveBeenCalled();
  });

  it("확인 칸에 계좌, 구분, 금액, 메모를 다시 보이고 두 번 눌러도 한 번만 보낸다", async () => {
    let answer: (value: TransferResult) => void = () => undefined;
    const record = vi.fn(() => new Promise<TransferResult>((resolve) => (answer = resolve)));
    const wrapper = panel(record, "live");
    await wrapper.get("[data-test=transfers-withdrawal]").setValue(true);
    await wrapper.get("[data-test=transfers-amount]").setValue("500,000");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    expect(wrapper.get("[data-test=transfers-confirm-account]").text()).toBe("실전 계좌 · 실제 돈");
    expect(wrapper.get("[data-test=transfers-confirm-direction]").text()).toBe("출금");
    expect(wrapper.get("[data-test=transfers-confirm-amount]").text()).toBe("500,000원 (50만원)");
    expect(wrapper.get("[data-test=transfers-confirm-note]").text()).toBe("메모 없음");
    expect(wrapper.get("[data-test=transfers-confirm]").text()).toContain("증권사의 돈은 옮기지 않고 엔진의 기록에만 남긴다.");
    const send = wrapper.get("[data-test=transfers-send]");
    await send.trigger("click");
    await send.trigger("click");
    expect(record).toHaveBeenCalledExactlyOnceWith("live", "-500000", "", expect.any(String));
    expect(wrapper.get("[data-test=transfers-send]").attributes("disabled")).toBeDefined();
    expect(wrapper.get("[data-test=transfers-cancel]").attributes("disabled")).toBeDefined();
    answer(result("recorded", { account: "live", amount: "-500000" }));
    await flushPromises();
    expect(wrapper.get("[data-test=transfers-result]").text()).toBe("실전 계좌에 출금 500,000원을 기록했다.");
    expect((wrapper.get("[data-test=transfers-amount]").element as HTMLInputElement).value).toBe("");
    expect(wrapper.emitted("recorded")).toHaveLength(1);
  });

  it("취소하면 보내지 않고, 모르는 결과는 입력을 남기고 경고로 보인다", async () => {
    const record = vi.fn(async () => result("unknown", { code: "timeout" }));
    const wrapper = panel(record);
    await wrapper.get("[data-test=transfers-deposit]").setValue(true);
    await wrapper.get("[data-test=transfers-amount]").setValue("1000000");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    await wrapper.get("[data-test=transfers-cancel]").trigger("click");
    expect(wrapper.find("[data-test=transfers-confirm]").exists()).toBe(false);
    expect(record).not.toHaveBeenCalled();
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    await wrapper.get("[data-test=transfers-send]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-test=transfers-result]").classes()).toContain("transfers__result--warn");
    expect(wrapper.get("[data-test=transfers-result]").text()).toContain("모의 계좌에 기록됐는지 모른다.");
    expect((wrapper.get("[data-test=transfers-amount]").element as HTMLInputElement).value).toBe("1000000");
  });

  it.each([{ blocked: true }, { connectionKey: "new-connection" }])("연결 상태가 바뀌면 열어 둔 확인을 다시 쓸 수 없다 (%j)", async (change) => {
    const record = vi.fn(async () => result("recorded"));
    const wrapper = panel(record);
    await wrapper.get("[data-test=transfers-deposit]").setValue(true);
    await wrapper.get("[data-test=transfers-amount]").setValue("1000");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    await wrapper.setProps(change);
    await wrapper.setProps({ blocked: false });
    expect(wrapper.find("[data-test=transfers-send]").exists()).toBe(false);
    expect(record).not.toHaveBeenCalled();
  });

  it("보내는 도중 계좌를 바꾸어도 결과 글은 보낸 계좌를 적고, 옛 엔진에는 입력 칸이 없다", async () => {
    let answer: (value: TransferResult) => void = () => undefined;
    const record = vi.fn(() => new Promise<TransferResult>((resolve) => (answer = resolve)));
    const wrapper = panel(record, "paper");
    await wrapper.get("[data-test=transfers-deposit]").setValue(true);
    await wrapper.get("[data-test=transfers-amount]").setValue("1000");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    await wrapper.get("[data-test=transfers-send]").trigger("click");
    await wrapper.setProps({ account: "live" });
    answer(result("recorded", { amount: "1000" }));
    await flushPromises();
    expect(wrapper.get("[data-test=transfers-result]").text()).toBe("모의 계좌에 입금 1,000원을 기록했다.");
    expect(panel(null, "legacy").find("[data-test=transfers-form]").exists()).toBe(false);
    expect(panel(record, "legacy").find("[data-test=transfers-form]").exists()).toBe(false);
  });
});

describe("계좌 화면의 입출금", () => {
  it.each(["정상 응답", "기록 후 연결 끊김"] as const)("가짜 엔진의 %s 뒤 올바른 계좌에서 기록 한 줄을 다시 읽는다", async (scenario) => {
    const stored: Array<{ day: string; amount: string; note: string }> = [];
    const keys: string[] = [];
    let finishPost: (() => void) | undefined;
    let historyStatus: HistoryResponse["status"] = "ok";
    const fetch = vi.fn<typeof globalThis.fetch>(async (input, init) => {
      const path = new URL(String(input)).pathname;
      const reply = (value: unknown, status = 200) => Response.json(value, { status });
      if (path === "/v1/accounts") return reply({ accounts: [{ account: "paper", setup: "ready", missing: [] }, { account: "live", setup: "ready", missing: [] }] });
      if (path === "/v1/accounts/paper/transfers") {
        const body = JSON.parse(String(init?.body)) as { amount: string; note?: string };
        const key = new Headers(init?.headers).get("Idempotency-Key")!;
        const duplicate = keys.includes(key);
        keys.push(key);
        const recorded = { status: "ok", account: "paper", amount: body.amount, note: body.note ?? "", recorded_at: "2027-01-01T09:00:00+00:00", request_id: key };
        if (duplicate) return reply({ ...recorded, duplicate: true }, 200);
        stored.push({ day: "2027-01-01", amount: body.amount, note: body.note ?? "" });
        if (scenario === "기록 후 연결 끊김" && keys.length === 1) {
          return await new Promise<Response>((_resolve, reject) => {
            finishPost = () => reject(new TypeError("fixture dropped the reply after writing"));
          });
        }
        return reply(recorded, 201);
      }
      const scope = /^\/v1\/accounts\/(paper|live)\//.exec(path)?.[1];
      const resource = scope === undefined ? path.slice(4) : path.split("/").slice(4).join("/");
      const dash = sampleDashboard();
      const data: Record<string, object> = {
        balance: dash.account, "targets/latest": dash.targets, orders: dash.orders, safety: dash.safety,
        history: { ...dash.history, status: scope === "paper" ? historyStatus : "ok", transfers: scope === "paper" && historyStatus === "ok" ? [...stored] : [] },
        "auto-trading": { enabled: false, changed_at: null, changed_by: null, reason: null, problem: null },
      };
      if (data[resource]) return reply({ ...data[resource], ...(scope ? { account: scope } : {}) });
      return reply({ error: { code: "not_found", message: "no route" } }, 404);
    });
    const bridge = createEngineSource({ ROBOFRAMEWORK_ENGINE_TOKEN_FILE: "/fake/token" }, { fetch, readFile: async () => "sample", now: () => new Date("2027-01-01T09:00:00Z") });
    const wrapper = mount(App, { props: { bridge, refreshMs: 0 } });
    await flushPromises();
    expect(wrapper.get("[data-test=transfers-empty]").text()).toBe("이 기간의 입출금 없음");
    await wrapper.get("[data-test=transfers-deposit]").setValue(true);
    await wrapper.get("[data-test=transfers-amount]").setValue("1,000,000");
    await wrapper.get("[data-test=transfers-note]").setValue("월급");
    await wrapper.get("[data-test=transfers-form]").trigger("submit");
    expect(wrapper.get("[data-test=transfers-confirm-account]").text()).toBe("모의 계좌");
    await wrapper.get("[data-test=transfers-send]").trigger("click");
    await flushPromises();
    if (scenario === "기록 후 연결 끊김") {
      await wrapper.get("[data-test=account-live]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=transfers-send]").attributes("disabled")).toBeDefined();
      historyStatus = "broken";
      expect(finishPost).toBeDefined();
      finishPost?.();
      await flushPromises();
      expect(wrapper.get("[data-test=transfers-result]").text()).toContain("모의 계좌에 기록됐는지 모른다");
      expect(wrapper.findAll("[data-test=transfers-row]")).toHaveLength(0);
      expect((wrapper.get("[data-test=transfers-amount]").element as HTMLInputElement).value).toBe("");
      await wrapper.get("[data-test=account-paper]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=transfers-ask]").attributes("disabled")).toBeDefined();
      expect(wrapper.get("[data-test=transfers-recheck]").text()).toContain("새 이력");
      historyStatus = "empty";
      await wrapper.get("[data-test=refresh]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=transfers-ask]").attributes("disabled")).toBeDefined();
      historyStatus = "ok";
      await wrapper.get("[data-test=refresh]").trigger("click");
      await flushPromises();
      expect(wrapper.get("[data-test=transfers-ask]").attributes("disabled")).toBeUndefined();
    } else {
      expect(wrapper.get("[data-test=transfers-result]").text()).toBe("모의 계좌에 입금 1,000,000원을 기록했다(1월 1일 18:00).");
    }
    expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    const sent = fetch.mock.calls.find(([url]) => String(url).endsWith("/transfers"));
    expect(sent?.[1]?.method).toBe("POST");
    expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ amount: "1000000", note: "월급" });
    expect(wrapper.findAll("[data-test=transfers-row]").map((row) => row.text())).toEqual(["2027-01-01입금+1,000,000원 월급"]);
    if (scenario === "기록 후 연결 끊김") {
      const sendAnother = async () => {
        await wrapper.get("[data-test=transfers-deposit]").setValue(true);
        await wrapper.get("[data-test=transfers-amount]").setValue("1000000");
        await wrapper.get("[data-test=transfers-note]").setValue("월급");
        await wrapper.get("[data-test=transfers-form]").trigger("submit");
        await wrapper.get("[data-test=transfers-send]").trigger("click");
        await flushPromises();
      };
      // 같은 내용으로 다시 확인한 요청은 기존 기록을 받고, 그 다음 새 기록은 새 번호를 쓴다.
      await sendAnother();
      expect(keys).toEqual([keys[0], keys[0]]);
      expect(keys[0]).toMatch(/^[a-f0-9-]{36}$/);
      expect(stored).toHaveLength(1);
      expect(wrapper.get("[data-test=transfers-result]").text()).toContain("이미 기록되어 있습니다");
      await sendAnother();
      expect(keys[2]).not.toBe(keys[0]);
      expect(stored).toHaveLength(2);
    }
    wrapper.unmount();
  });
});
