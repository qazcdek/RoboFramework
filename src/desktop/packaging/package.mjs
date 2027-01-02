// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { execFileSync } from "node:child_process";
import { chmodSync, cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync, copyFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { valid, prerelease } from "semver";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const out = join(root, "out/install");
const tools = join(root, "node_modules/.bin");
const metadata = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const electronVersion = JSON.parse(readFileSync(join(root, "node_modules/electron/package.json"), "utf8")).version;
const { platform, arch } = process;
const mac = platform === "darwin";

function run(file, args, cwd = root) {
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => !name.startsWith("VITE_")));
  execFileSync(file, args, { cwd, env, stdio: "inherit" });
}

function prepare(stage) {
  const browser = join(stage, "desktop/renderer");
  const electron = join(stage, "desktop/main");
  run("npm", ["run", "typecheck"]);
  run(join(tools, "vite"), ["build", "--config", "src/desktop/vite.config.ts", "--outDir", browser]);
  run(join(tools, "tsc"), ["-p", "src/desktop/tsconfig.main.json", "--outDir", electron]);
  cpSync(join(root, "node_modules/semver"), join(stage, "node_modules/semver"), { recursive: true, dereference: true });
  const forge = {
    packagerConfig: { asar: true, electronVersion, executableName: metadata.name, prune: false },
  };
  writeFileSync(join(stage, "package.json"), JSON.stringify({
    name: metadata.name,
    productName: "RoboFramework",
    version: metadata.version,
    description: metadata.description,
    private: true,
    type: "module",
    main: "desktop/main/main.js",
    dependencies: { semver: metadata.dependencies.semver },
    devDependencies: { electron: electronVersion },
    config: { forge },
  }));
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
function make(stage, work) {
  const forge = join(tools, "electron-forge");
  const target = ["--platform", platform, "--arch", arch];
  const packaged = join(stage, "out", `RoboFramework-${platform}-${arch}`);
  run(forge, ["package", ...target], stage);
  if (mac) {
    const contents = join(work, "dmg-contents");
    mkdirSync(contents);
    const app = join(contents, "RoboFramework.app");
    run("ditto", [join(packaged, "RoboFramework.app"), app]);
    run("codesign", ["--force", "--deep", "--sign", "-", app]);
    symlinkSync("/Applications", join(contents, "Applications"));
    const name = `RoboFramework-${metadata.version}-macos-${arch}.dmg`;
    const source = join(work, name);
    run("hdiutil", ["create", "-volname", "RoboFramework", "-srcfolder", contents, "-format", "UDZO", source]);
    return { source, name };
  }

  const debRoot = join(work, "deb-source");
  mkdirSync(debRoot);
  cpSync(join(root, "src/desktop/packaging/debian"), join(debRoot, "debian"), { recursive: true });
  chmodSync(join(debRoot, "debian/rules"), 0o755);
  cpSync(packaged, join(debRoot, "electron-bundle"), { recursive: true });
  writeFileSync(join(debRoot, "debian/changelog"),
    `${metadata.name} (${metadata.version}) noble; urgency=medium\n\n  * Package the RoboFramework desktop app.\n\n -- RoboFramework maintainers <packages@roboframework.invalid>  ${new Date().toUTCString().replace("GMT", "+0000")}\n`);
  run("dpkg-buildpackage", ["-b", "-us", "-uc", "-aamd64"], debRoot);
  const name = `${metadata.name}_${metadata.version}_amd64.deb`;
  return { source: join(work, name), name };
}

if (!(mac && ["arm64", "x64"].includes(arch)) && !(platform === "linux" && arch === "x64")) {
  throw new Error("Build on Apple Silicon/Intel macOS or Ubuntu amd64.");
}
if (valid(metadata.version) !== metadata.version || prerelease(metadata.version) !== null || !/^\d+\.\d+\.\d+$/.test(metadata.version)) {
  throw new Error("Package version must be MAJOR.MINOR.PATCH.");
}

mkdirSync(out, { recursive: true });
const work = mkdtempSync(join(out, ".build-"));
try {
  const stage = join(work, "app");
  mkdirSync(stage);
  prepare(stage);
  const artifact = make(stage, work);
  run(process.execPath, [join(root, "src/desktop/packaging/verify.mjs"), artifact.source]);
  const target = join(out, artifact.name);
  copyFileSync(artifact.source, target);
  console.log(`Verified install package: ${target}`);
} finally {
  rmSync(work, { recursive: true, force: true });
}
