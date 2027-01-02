// 샌드박스 preload는 화면에 정해진 IPC 함수만 내놓으며 다른 파일을 가져오지 않는다.
// 채널 이름은 contract.ts의 CHANNELS와 같아야 한다(테스트가 본다). 토큰은 여기 오지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기

import electron = require("electron");

electron.contextBridge.exposeInMainWorld("roboframework", {
  loadDashboard: (account?: string) => electron.ipcRenderer.invoke("dashboard:load", account),
  loadAccounts: () => electron.ipcRenderer.invoke("accounts:list"),
  loadAccountHalted: (account: string) => electron.ipcRenderer.invoke("safety:account", account),
  loadLiveToday: () => electron.ipcRenderer.invoke("accounts:today"),
  loadAccountReach: (notBefore?: number | null) => electron.ipcRenderer.invoke("accounts:reach", notBefore),
  stopTrading: (reason: string) => electron.ipcRenderer.invoke("safety:stop", reason),
  recordTransfer: (account: string, amount: string, note: string, requestId: string) => electron.ipcRenderer.invoke("accounts:transfer", account, amount, note, requestId),
  loadSession: () => electron.ipcRenderer.invoke("auth:session"),
  signIn: (email: string, password: string) => electron.ipcRenderer.invoke("auth:sign-in", email, password),
  signUp: (email: string, password: string) => electron.ipcRenderer.invoke("auth:sign-up", email, password),
  signOut: () => electron.ipcRenderer.invoke("auth:sign-out"),
  loadKeys: () => electron.ipcRenderer.invoke("keys:list"),
  setKey: (name: string, value: string) => electron.ipcRenderer.invoke("keys:set", name, value),
  deleteKey: (name: string) => electron.ipcRenderer.invoke("keys:delete", name),
  loadCurrentModels: () => electron.ipcRenderer.invoke("models:current"),
  loadModelCandidates: () => electron.ipcRenderer.invoke("models:candidates"),
  listAttempts: (kind: string) => electron.ipcRenderer.invoke("models:list", kind),
  showAttempt: (kind: string, number: number) => electron.ipcRenderer.invoke("models:show", kind, number),
  listPortfolios: () => electron.ipcRenderer.invoke("models:list", "portfolio"),
  showPortfolio: (id: string) => electron.ipcRenderer.invoke("models:show", "portfolio", id),
  // 시작 화면의 함수는 인자를 받지 않는다. 앱이 돌리는 명령을 화면이 바꾸지 못하게 하기 위해서다.
  engineStatus: () => electron.ipcRenderer.invoke("engine:status"),
  startEngine: () => electron.ipcRenderer.invoke("engine:start"),
  recheckEngine: () => electron.ipcRenderer.invoke("engine:recheck"),
  checkSetup: () => electron.ipcRenderer.invoke("setup:check"),
  loadAutoTrading: (account?: string) => electron.ipcRenderer.invoke("auto-trading:load", account),
  setAutoTrading: (enabled: boolean, reason: string) => electron.ipcRenderer.invoke("auto-trading:set", enabled, reason),
  loadDockerCleanup: () => electron.ipcRenderer.invoke("docker-cleanup:load"),
  previewDockerCleanup: () => electron.ipcRenderer.invoke("docker-cleanup:preview"),
  setDockerCleanup: (patch: unknown) => electron.ipcRenderer.invoke("docker-cleanup:set", patch),
  runDockerCleanup: () => electron.ipcRenderer.invoke("docker-cleanup:run"),
  loadAgentStatus: () => electron.ipcRenderer.invoke("agents:status"),
  loadAgentScoreboard: () => electron.ipcRenderer.invoke("agents:scoreboard"),
  listAgentCards: (status: string | null) => electron.ipcRenderer.invoke("agents:cards", status),
  showAgentCard: (cardId: string) => electron.ipcRenderer.invoke("agents:card", cardId),
  decideAgentCard: (cardId: string, choice: string, note: string) => electron.ipcRenderer.invoke("agents:decide", cardId, choice, note),
  stopAgents: () => electron.ipcRenderer.invoke("agents:stop"),
  resumeAgents: () => electron.ipcRenderer.invoke("agents:resume"),
  openAgentLink: (url: string) => electron.ipcRenderer.invoke("agents:open-link", url),
  // 체결 견줌은 읽기만 한다. 날짜와 달은 주 프로세스가 다시 본다.
  loadFillDay: (day: string | null, account?: string) => electron.ipcRenderer.invoke("fill-compare:day", day, account),
  loadFillMonth: (month: string | null, account?: string) => electron.ipcRenderer.invoke("fill-compare:month", month, account),
});

if (process.argv.includes("--roboframework-installed")) {
  electron.contextBridge.exposeInMainWorld("roboframeworkInstalled", {
    status: () => electron.ipcRenderer.invoke("installed:status"),
    saveEndpoint: (endpoint: string) => electron.ipcRenderer.invoke("installed:endpoint", endpoint),
    chooseTokenFile: () => electron.ipcRenderer.invoke("installed:token"),
    reconnect: () => electron.ipcRenderer.invoke("installed:reconnect"),
    folders: (connectionId: number, notBefore?: number | null) => electron.ipcRenderer.invoke("installed:folders", connectionId, notBefore),
    release: (manual: boolean) => electron.ipcRenderer.invoke("installed:release", manual),
    openRelease: () => electron.ipcRenderer.invoke("installed:open-release"),
  });
}
