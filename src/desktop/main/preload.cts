// 화면에 계좌 화면의 함수 둘, 회원 계정의 함수 넷, 키 관리의 함수 셋만 내놓는 preload다. 샌드박스 preload라 CommonJS이고 다른 파일을 가져오지 않는다.
// 채널 이름은 contract.ts의 CHANNELS와 같아야 한다(테스트가 본다). 토큰은 여기 오지 않는다.
// @doc: knowledge/semantic/design/Desktop.md#45-ipc와-그림-남기기

import electron = require("electron");

electron.contextBridge.exposeInMainWorld("roboframework", {
  loadDashboard: () => electron.ipcRenderer.invoke("dashboard:load"),
  stopTrading: (reason: string) => electron.ipcRenderer.invoke("safety:stop", reason),
  loadSession: () => electron.ipcRenderer.invoke("auth:session"),
  signIn: (email: string, password: string) => electron.ipcRenderer.invoke("auth:sign-in", email, password),
  signUp: (email: string, password: string) => electron.ipcRenderer.invoke("auth:sign-up", email, password),
  signOut: () => electron.ipcRenderer.invoke("auth:sign-out"),
  loadKeys: () => electron.ipcRenderer.invoke("keys:list"),
  setKey: (name: string, value: string) => electron.ipcRenderer.invoke("keys:set", name, value),
  deleteKey: (name: string) => electron.ipcRenderer.invoke("keys:delete", name),
});
