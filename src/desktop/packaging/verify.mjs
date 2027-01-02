// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현

import { execFileSync } from "node:child_process";
import { lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, readlinkSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { isAbsolute, join, relative, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";

import { extractAll, listPackage, statFile } from "@electron/asar";

const bannedName = /(?:^|[/\\])(?:\.env(?:\.[^/\\]+)?|\.git(?:config)?|private|\.ssh|\.aws|id_(?:rsa|ed25519)|token(?:\.json)?|kis_token\.json|account_state\.json|supabase_session\.json|engine-connection\.json)(?:$|[/\\])/i;
const payloadFile = /^(?:package\.json|desktop\/main\/[\w.-]+\.(?:js|cjs)|desktop\/renderer\/(?:index\.html|assets\/[\w.-]+\.(?:js|css))|node_modules\/semver\/(?:[\w.-]+\/)*[\w.-]+)$/;

function inside(root, entry) {
  const rel = relative(root, entry);
  return rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel);
}

function checkTree(root, scanText = false, allowed = () => true) {
  const realRoot = realpathSync(root);
  const visit = (current) => {
    for (const entry of readdirSync(current, { withFileTypes: true })) {
      const path = join(current, entry.name);
      const name = relative(root, path);
      if (bannedName.test(name) || !allowed(name, entry)) throw new Error(`Forbidden package path: ${name}`);
      if (entry.isSymbolicLink()) {
        if (!inside(realRoot, realpathSync(path))) throw new Error(`Link escapes the bundle: ${name}`);
      } else if (entry.isDirectory()) {
        visit(path);
      } else if (scanText === true || (typeof scanText === "function" && scanText(name))) {
        const text = readFileSync(path, "utf8");
        const rule = findPrivateContent(text);
        if (rule !== null) throw new Error(`Package content rejected: ${name} (${rule})`);
      }
    }
  };
  visit(root);
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export function findPrivateContent(text) {
  if (/\/(?:Users|home)\/[A-Za-z0-9_.-]+\//.test(text) || /[A-Za-z]:[\\/]Users[\\/][^\\/]+[\\/]/i.test(text)) return "personal path";
  if (/BEGIN (?:[A-Z ]+ )?PRIVATE KEY|ROBOFRAMEWORK_TEST_SECRET_[A-Z0-9_]+/.test(text)) return "private key or seeded secret";
  if (/(?:account(?:_no|_number)|CANO|KIS_[A-Z_]*KEY|SUPABASE_SERVICE_ROLE_KEY|TELEGRAM_BOT_TOKEN)["']?\s*[:=]\s*["'](?:\d{8}[- ]?\d{2}|[A-Za-z0-9_.:-]{20,})["']/i.test(text)) return "account or credential";
  if (/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.(?:gmail\.com|outlook\.com|icloud\.com|naver\.com|daum\.net|yahoo\.com)\b/i.test(text)) return "personal email";
  return null;
}

function scanSecrets(path, work) {
  const report = join(work, "secrets.json");
  try {
    execFileSync("gitleaks", ["dir", "--no-banner", "--redact=100", "--report-format=json", "--report-path", report, path], { stdio: "pipe" });
  } catch (error) {
    if (error.code === "ENOENT") throw new Error("gitleaks is required to verify a package");
    try {
      for (const entry of JSON.parse(readFileSync(report, "utf8"))) {
        console.error(`Package content rejected: ${relative(path, resolve(path, entry.File))} (${entry.RuleID})`);
      }
    } catch {
      // Never include scanner output or values in the error.
    }
    throw new Error("Gitleaks did not pass");
  }
}

function verifyBundle(bundle, resources, work) {
  checkTree(bundle);
  const archive = join(resources, "app.asar");
  for (const name of readdirSync(resources)) {
    if (name === "app" || name === "app.asar.unpacked" || (name.endsWith(".asar") && name !== "app.asar")) {
      throw new Error(`Unexpected Electron app resources: ${name}`);
    }
  }
  const unpacked = join(work, "app");
  for (const entry of listPackage(archive)) {
    const name = entry.replace(/^\//, "");
    if (bannedName.test(name) || name.split("/").some((part) => part === ".." || part === "." || part === "") || name.includes("\\")) {
      throw new Error(`Forbidden ASAR path: ${name}`);
    }
    const info = statFile(archive, name, false);
    if (info.link !== undefined || info.unpacked || (!("files" in info) && !payloadFile.test(name))) {
      throw new Error(`Unexpected ASAR entry: ${name}`);
    }
  }
  extractAll(archive, unpacked);
  checkTree(unpacked, true);
  scanSecrets(unpacked, work);
}

// @doc: knowledge/semantic/design/Desktop.md#88-설치-앱-구현
export function verifyPackage(artifact) {
  const file = resolve(artifact);
  const work = mkdtempSync(join(tmpdir(), "robo-install-check-"));
  const mount = join(work, "mount");
  let attached = false;
  try {
    if (file.endsWith(".dmg")) {
      mkdirSync(mount);
      execFileSync("hdiutil", ["attach", "-readonly", "-nobrowse", "-mountpoint", mount, file], { stdio: "pipe" });
      attached = true;
      for (const item of readdirSync(mount)) {
        if (!["RoboFramework.app", "Applications", ".DS_Store", ".background", ".VolumeIcon.icns", ".Trashes", ".fseventsd"].includes(item)) {
          throw new Error(`Unexpected disk image entry: ${item}`);
        }
      }
      const app = join(mount, "RoboFramework.app");
      if (readlinkSync(join(mount, "Applications")) !== "/Applications") throw new Error("Unexpected Applications link");
      if (lstatSync(app).isSymbolicLink()) throw new Error("Unexpected application symlink");
      verifyBundle(app, join(app, "Contents/Resources"), work);
      execFileSync("codesign", ["--verify", "--deep", "--strict", app], { stdio: "inherit" });
    } else if (file.endsWith(".deb")) {
      const bundle = join(work, "data");
      const control = join(work, "control");
      execFileSync("dpkg-deb", ["--extract", file, bundle]);
      execFileSync("dpkg-deb", ["--control", file, control]);
      const linuxFiles = new Set([
        "etc/apparmor.d/opt.roboframework.roboframework-desktop",
        "usr/share/applications/roboframework.desktop",
        "usr/share/doc/roboframework-desktop/changelog.gz",
        "usr/share/doc/roboframework-desktop/changelog.Debian.gz",
      ]);
      const allowed = (name, entry) => name.startsWith("opt/roboframework/") || linuxFiles.has(name) ||
        (entry.isDirectory() && (name === "opt" || name === "opt/roboframework" || [...linuxFiles].some((file) => file.startsWith(`${name}/`))));
      checkTree(bundle, (name) => linuxFiles.has(name) && !name.endsWith(".gz"), allowed);
      checkTree(control, true);
      scanSecrets(control, work);
      const app = join(bundle, "opt/roboframework");
      if (lstatSync(join(app, "chrome-sandbox")).mode & 0o4000) throw new Error("Unexpected setuid sandbox helper");
      if (readdirSync(join(app, "resources")).join(",") !== "app.asar") throw new Error("Unexpected Linux app resources");
      verifyBundle(app, join(app, "resources"), work);
    } else {
      throw new Error("Expected a .dmg or .deb file");
    }
  } finally {
    if (attached) execFileSync("hdiutil", ["detach", mount], { stdio: "pipe" });
    rmSync(work, { recursive: true, force: true });
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  if (process.argv.length !== 3) throw new Error("Usage: npm run verify:desktop-package -- <file>");
  verifyPackage(process.argv[2]);
  console.log("Package verification passed.");
}
