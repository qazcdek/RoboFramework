// Electron을 띄우기 전에 리눅스의 샌드박스 도우미(chrome-sandbox)를 확인한다. 권한이 없으면 Electron이
// 앱의 코드를 돌리기 전에 끝나 앱이 까닭을 말할 수 없으므로, 여기서 쉬운 말과 사용자가 할 두 명령을 보인다.
// 샌드박스를 끄지 않는다(--no-sandbox는 시험에서만 쓴다).
// @doc: knowledge/semantic/design/Desktop.md#413-샌드박스-확인

import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";

// 권한이 없을 때 보이는 글(Desktop.md 4.13과 같아야 한다).
// @doc: knowledge/semantic/design/Desktop.md#413-샌드박스-확인
export const SANDBOX_HELP = [
  "앱을 띄울 수 없다: Electron의 샌드박스 도우미(chrome-sandbox)에 필요한 권한이 없다.",
  "이 컴퓨터는 화면을 가두는 기능을 이 도우미로 쓰는데, 도우미가 관리자(root)의 것이 아니다.",
  "저장소 폴더에서 아래 두 명령을 한 번 돌린 뒤 다시 띄운다(관리자 비밀번호를 묻는다):",
  "  sudo chown root:root node_modules/electron/dist/chrome-sandbox",
  "  sudo chmod 4755 node_modules/electron/dist/chrome-sandbox",
  "npm install로 Electron을 다시 설치하면 이 두 명령을 다시 돌려야 한다.",
].join("\n");

// Electron을 화면 없이 --version으로 돌려 본다. 돌려준 값: "ok", "sandbox"(도우미의 권한 없음), "other".
// @doc: knowledge/semantic/design/Desktop.md#413-샌드박스-확인
export function probe(electronPath, run = spawnSync) {
  const env = { ...process.env };
  delete env.DISPLAY;
  delete env.WAYLAND_DISPLAY;
  const result = run(electronPath, ["--version"], { env, encoding: "utf8", timeout: 20000 });
  if (result.status === 0) {
    return "ok";
  }
  const text = `${result.stderr ?? ""}${result.stdout ?? ""}`;
  return /SUID sandbox helper|chrome-sandbox/.test(text) ? "sandbox" : "other";
}

function main() {
  if (process.platform !== "linux") {
    return 0;
  }
  let electronPath;
  try {
    electronPath = createRequire(import.meta.url)("electron");
  } catch {
    console.error("Electron을 찾지 못했다. 저장소 폴더에서 npm install을 한다.");
    return 0;
  }
  const state = probe(electronPath);
  if (state === "sandbox") {
    console.error(SANDBOX_HELP);
    return 1;
  }
  if (state === "other") {
    console.error("Electron을 미리 돌려 보지 못했다. 그대로 띄워 본다.");
  }
  return 0;
}

if (process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href) {
  process.exitCode = main();
}
