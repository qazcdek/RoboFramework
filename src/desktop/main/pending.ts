// 돈과 관계된 바꾸는 요청(긴급 정지, 자동 투자, 키)이 답을 기다리는 동안 창을 닫으면 닫기를 미룬다(4.1).
// Electron 없이 시험하려고 창은 필요한 것만 받는다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명

import type { AutoTradingChange, AutoTradingSource, DashboardSource, KeyChangeResult, KeySource, StopResult } from "./contract.js";
import { keyChangeUnsure } from "./contract.js";

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export type PendingKind = "stop" | "auto" | "key";

// 끝난 요청의 가름. done: 성공, unsure: 확실하지 않음, failed: 바뀌지 않은 것이 확실함.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export type PendingOutcome = "done" | "unsure" | "failed";

// 닫기 전에 알릴 것. 종류마다 하나다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface PendingNotice {
  kind: PendingKind;
  outcome: "unsure" | "failed";
}

// 닫기를 미루는 한도. 요청마다의 제한 시간(5초)보다 길다. 그래서 답이 늦으면 요청이 먼저 `timeout`으로 끝나고,
// 그때는 한도를 기다리지 않고 알린다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export const CLOSE_WAIT_MS = 8000;

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface PendingTracker {
  // judge(결과)로 가른다. work가 거부되거나 judge가 던지면 확실하지 않은 것이다.
  track<T>(kind: PendingKind, work: Promise<T>, judge: (value: T) => PendingOutcome): Promise<T>;
  // 안전 상태를 읽기 시작할 때 부르고, 돌려받은 함수에 읽은 `정지됨`(모르거나 실패면 null)을 준다.
  // 정지의 성공이 온 뒤에 시작한 읽기가 거짓이면 앱 밖에서 푼 것이라 그 성공을 잊는다.
  // 그 읽기보다 먼저 끝난 모름도 함께 잊는다.
  startSafetyRead(): (halted: boolean | null) => void;
  // 지금 답을 기다리는 요청의 종류(같은 것은 한 번).
  kinds(): PendingKind[];
  // 모든 요청이 끝나거나 한도가 지날 때까지 기다려, 알릴 것을 준다: 한도까지 답이 없는 것(unsure)과
  // 기다리는 동안 성공하지 못하고 끝난 것. 종류마다 하나이고 unsure가 failed보다 앞선다.
  // 긴급 정지는 보낸 것 모두(기다리기 전에 끝난 것도)를 보고, 잊지 않은 성공이 하나라도 있으면 알리지 않는다.
  // 비었으면 알릴 것이 없다.
  settled(limitMs: number): Promise<PendingNotice[]>;
}

// 긴급 정지의 결과. `maybe`는 요청이 닿았는지, 엔진이 무엇을 했는지 모르는 것이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function stopOutcome(result: StopResult): PendingOutcome {
  return result.outcome === "stopped" ? "done" : result.outcome === "not_stopped" ? "failed" : "unsure";
}

// 자동 투자를 바꾼 결과. `unknown`은 보낸 뒤 답을 받지 못했거나 읽을 수 없는 것이다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function autoOutcome(result: AutoTradingChange): PendingOutcome {
  return result.outcome === "changed" ? "done" : result.outcome === "refused" ? "failed" : "unsure";
}

// 키를 넣거나 지운 결과. 확실하지 않은 실패는 keyChangeUnsure가 가린다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function keyOutcome(result: KeyChangeResult): PendingOutcome {
  if (result.ok) {
    return "done";
  }
  return keyChangeUnsure(result) ? "unsure" : "failed";
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function createPendingTracker(): PendingTracker {
  const open = new Map<number, PendingKind>();
  let next = 0;
  // settled()로 기다리는 쪽마다 하나: 기다리는 동안 성공하지 못한 종류를 모으고, 모두 끝나면 깨운다.
  interface Waiter {
    // 기다리는 동안 긴급 정지가 성공하지 못하고 끝났는지. 없으면 앞서 끝난 정지는 화면이 이미 보였으므로 알리지 않는다.
    stopMissed: boolean;
    notices: Map<PendingKind, PendingNotice["outcome"]>;
    done: () => void;
  }
  let waiters: Waiter[] = [];
  // 끝난 긴급 정지 가운데 확실하지 않은 것과 성공이 마지막으로 온 차례(잊었거나 없으면 null).
  // 앱은 정지를 풀지 못하므로 성공이 하나라도 있으면 정지가 걸린 것이다.
  let stopUnsureAt: number | null = null;
  let stoppedAt: number | null = null;
  let tick = 0;
  const note = (waiter: Waiter, kind: PendingKind, outcome: PendingNotice["outcome"]): void => {
    // 하나라도 모르면 "바뀌지 않았다"고 말할 수 없다.
    if (waiter.notices.get(kind) !== "unsure") {
      waiter.notices.set(kind, outcome);
    }
  };
  const list = (waiter: Waiter): PendingNotice[] => {
    // 한도까지 답이 없는 것은 모르는 것이다.
    open.forEach((kind) => note(waiter, kind, "unsure"));
    // 긴급 정지는 지금까지 아는 것으로 정한다. 기다리는 동안의 읽기가 앞의 성공과 모름을 잊게 했을 수 있다.
    if (stoppedAt !== null) {
      waiter.notices.delete("stop");
    } else if (waiter.stopMissed && !waiter.notices.has("stop")) {
      note(waiter, "stop", stopUnsureAt === null ? "failed" : "unsure");
    }
    return [...waiter.notices].map(([kind, outcome]) => ({ kind, outcome }));
  };
  const finish = (id: number, kind: PendingKind, outcome: PendingOutcome): void => {
    open.delete(id);
    if (kind === "stop") {
      if (outcome === "done") {
        stoppedAt = tick++;
      }
      if (outcome === "unsure") {
        stopUnsureAt = tick++;
      }
      if (outcome !== "done") {
        waiters.forEach((waiter) => (waiter.stopMissed = true));
      }
    } else if (outcome !== "done") {
      waiters.forEach((waiter) => note(waiter, kind, outcome));
    }
    if (open.size === 0) {
      const done = waiters;
      waiters = [];
      done.forEach((waiter) => waiter.done());
    }
  };
  return {
    track<T>(kind: PendingKind, work: Promise<T>, judge: (value: T) => PendingOutcome): Promise<T> {
      const id = next++;
      open.set(id, kind);
      work.then(
        (value) => {
          let outcome: PendingOutcome = "unsure";
          try {
            outcome = judge(value);
          } catch {
            // 결과를 읽지 못하면 확실하지 않은 것이다.
          }
          finish(id, kind, outcome);
        },
        () => finish(id, kind, "unsure"),
      );
      return work;
    },
    startSafetyRead(): (halted: boolean | null) => void {
      const startedAt = tick++;
      return (halted) => {
        if (halted !== false) {
          return;
        }
        if (stoppedAt !== null && stoppedAt < startedAt) {
          stoppedAt = null;
        }
        if (stopUnsureAt !== null && stopUnsureAt < startedAt) {
          stopUnsureAt = null;
        }
      };
    },
    kinds(): PendingKind[] {
      return [...new Set(open.values())];
    },
    settled(limitMs: number): Promise<PendingNotice[]> {
      if (open.size === 0) {
        return Promise.resolve([]);
      }
      return new Promise((resolve) => {
        const waiter: Waiter = {
          stopMissed: false,
          notices: new Map(),
          done: () => {
            clearTimeout(timer);
            resolve(list(waiter));
          },
        };
        const timer = setTimeout(() => {
          waiters = waiters.filter((item) => item !== waiter);
          resolve(list(waiter));
        }, limitMs);
        waiters.push(waiter);
      });
    },
  };
}

// 자료를 주는 쪽의 바꾸는 함수를 감싸 세고, 안전 상태의 읽기를 듣는다(watchSafety가 없으면 계좌 읽기의 결과에서). 결과와 다른 함수는 그대로다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function trackMoneySources<S extends Partial<DashboardSource & AutoTradingSource & KeySource>>(source: S, tracker: PendingTracker): S {
  const wrapped: Partial<DashboardSource & AutoTradingSource & KeySource> = {};
  if (typeof source.stopTrading === "function") {
    const stop = source.stopTrading.bind(source);
    wrapped.stopTrading = (reason) => tracker.track("stop", stop(reason), stopOutcome);
  }
  if (typeof source.watchSafety === "function") {
    source.watchSafety(() => tracker.startSafetyRead());
  } else if (typeof source.loadDashboard === "function") {
    const load = source.loadDashboard.bind(source);
    wrapped.loadDashboard = async (...args) => {
      const heard = tracker.startSafetyRead();
      const result = await load(...args);
      const safety = result?.data?.safety;
      heard(safety?.settings_ok === true ? safety.halted : null);
      return result;
    };
  }
  if (typeof source.setAutoTrading === "function") {
    const set = source.setAutoTrading.bind(source);
    wrapped.setAutoTrading = (enabled, reason) => tracker.track("auto", set(enabled, reason), autoOutcome);
  }
  if (typeof source.setKey === "function") {
    const set = source.setKey.bind(source);
    wrapped.setKey = (name, value) => tracker.track("key", set(name, value), keyOutcome);
  }
  if (typeof source.deleteKey === "function") {
    const remove = source.deleteKey.bind(source);
    wrapped.deleteKey = (name) => tracker.track("key", remove(name), keyOutcome);
  }
  // 원래 객체의 다른 함수(읽기 등)는 그대로 쓴다.
  return new Proxy(source, {
    get(target, property, receiver) {
      if (typeof property === "string" && property in wrapped) {
        return wrapped[property as keyof typeof wrapped];
      }
      const value = Reflect.get(target, property, receiver) as unknown;
      return typeof value === "function" ? (value as (...args: unknown[]) => unknown).bind(target) : value;
    },
  });
}

const CLOSE_LINES: Record<PendingNotice["outcome"], Record<PendingKind, string>> = {
  unsure: {
    stop: "긴급 정지의 답을 받기 전에 앱을 닫는다. 정지가 걸리지 않았을 수 있다. 증권사 앱에서 주문을 확인하거나 텔레그램에서 /halt를 보낸다.",
    auto: "자동 투자를 바꾸는 요청의 답을 받기 전에 앱을 닫는다. 바뀌었는지 모른다. 앱을 다시 켜서 자동 투자 칸을 확인한다.",
    key: "키를 넣거나 지우는 요청의 답을 받기 전에 앱을 닫는다. 바뀌었는지 모른다. 앱을 다시 켜서 키 화면을 확인한다.",
  },
  failed: {
    stop: "긴급 정지가 걸리지 않았다. 주문이 계속 나갈 수 있다. 증권사 앱에서 주문을 확인하고, 텔레그램에서 /halt를 보내거나 앱을 다시 켜서 긴급 정지를 다시 누른다.",
    auto: "자동 투자가 바뀌지 않았다. 앱을 다시 켜서 자동 투자 칸을 확인한다.",
    key: "키를 넣거나 지우지 못했다. 키는 바뀌지 않았다. 앱을 다시 켜서 키 화면에서 다시 한다.",
  },
};

// 한도가 지나도 답이 없거나, 닫기를 미루는 동안 성공하지 못하고 끝났을 때 보일 글. 긴급 정지를 먼저 쓴다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function pendingCloseMessage(notices: readonly PendingNotice[]): string {
  return (["stop", "auto", "key"] as const)
    .flatMap((kind) => notices.filter((notice) => notice.kind === kind))
    .map((notice) => CLOSE_LINES[notice.outcome][notice.kind])
    .join("\n");
}

// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export interface ClosableWindow {
  on(event: "close", listener: (event: { preventDefault: () => void }) => void): unknown;
  close(): void;
}

// 창의 close를 잡아, 답을 기다리는 요청이 있으면 끝나거나 한도가 지날 때까지 미룬다.
// 한도가 지났거나 그동안 끝난 요청이 성공하지 못했으면 warn(글)을 부른 뒤 닫는다. warn이 던져도 닫는다.
// 기다리는 동안의 닫기(여러 번 누름, 끝내라는 신호)는 한 번만 기다린다.
// @doc: knowledge/semantic/design/Desktop.md#41-창과-앱-수명
export function holdClose(
  window: ClosableWindow,
  tracker: PendingTracker,
  warn: (message: string) => void,
  limitMs = CLOSE_WAIT_MS,
  finishClose = () => window.close(),
): void {
  let allowed = false;
  let waiting = false;
  window.on("close", (event) => {
    if (allowed || tracker.kinds().length === 0) {
      return;
    }
    event.preventDefault();
    if (waiting) {
      return;
    }
    waiting = true;
    void tracker.settled(limitMs).then((notices) => {
      const message = pendingCloseMessage(notices);
      if (message !== "") {
        try {
          warn(message);
        } catch {
          // 알리지 못해도 창은 닫는다.
        }
      }
      allowed = true;
      finishClose();
    });
  });
}
