// @doc: knowledge/semantic/design/Desktop.md#513-엔진-연결이-끊기고-돌아올-때
import { inject, provide, readonly, ref, watch, type InjectionKey, type Ref } from "vue";

interface EngineConnection {
  connected: Readonly<Ref<boolean>>;
  reportFailure(code: string | null | undefined): void;
}

const key: InjectionKey<EngineConnection> = Symbol("engine connection");

// @doc: knowledge/semantic/design/Desktop.md#513-엔진-연결이-끊기고-돌아올-때
export function provideEngineConnection(connected: Ref<boolean>, disconnect: () => void): EngineConnection {
  const connection: EngineConnection = {
    connected: readonly(connected),
    reportFailure(code) {
      // 한 조회의 시간 초과는 다른 요청이 엔진에 닿지 못한다는 뜻이 아니다.
      if (code === "unreachable" || code === "dropped" || code === "unauthorized") {
        disconnect();
      }
    },
  };
  provide(key, connection);
  return connection;
}

// @doc: knowledge/semantic/design/Desktop.md#513-엔진-연결이-끊기고-돌아올-때
export function useEngineConnection(disconnected: () => void, reconnected: () => void): EngineConnection {
  const connection = inject(key, { connected: readonly(ref(true)), reportFailure() {} });
  // 이전 연결의 Promise 응답이 같은 틱에 와도 먼저 무효가 되도록 한다.
  watch(connection.connected, (connected) => connected ? reconnected() : disconnected(), { flush: "sync" });
  return connection;
}
