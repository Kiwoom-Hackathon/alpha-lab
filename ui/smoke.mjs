// Built assets and a disposable database only. Never runs the active user's drafts.
import { chromium } from "playwright";
import { spawn } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as pause } from "node:timers/promises";
import assert from "node:assert/strict";
const dir = await mkdtemp(join(tmpdir(), "alpha-ui-"));
const serve = `
import sys,uvicorn
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from translator.server import create_app
app=create_app(Path(sys.argv[1])/"test.db", auto_prepare=False)
app.router.routes.pop()
app.mount("/", StaticFiles(directory="ui/dist",html=True))
uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]),log_level="error")
`;
const port = 19500 + Math.floor(Math.random() * 500);
const url = "http://127.0.0.1:" + port;
const python =
  process.platform === "win32"
    ? join(".venv", "Scripts", "python.exe")
    : join(".venv", "bin", "python");
const server = spawn(python, ["-c", serve, dir, String(port)], {
  stdio: "inherit",
  env: { ...process.env, ALPHA_DATA_MODE: "off" },
});
let browser;
try {
  for (let i = 0; i < 60; i++) {
    if (server.exitCode !== null) throw Error("server exited");
    if (await fetch(url + "/health").catch(() => null)) break;
    await pause(250);
  }
  browser = await chromium.launch({ channel: "chrome", headless: true });
  const page = await browser.newPage({
    viewport: { width: 1330, height: 850 },
  });
  page.on("pageerror", (e) => console.error(e.message));
  page.on("response", (r) => {
    if (r.status() >= 400) console.error(r.url(), r.status());
  });
  await page.goto(url);
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 10000 });
  await page.getByText("저장된 초안이 없습니다").waitFor();
  await page.screenshot({ path: join(tmpdir(), "alpha-home.png") });
  await click("데이터 준비");
  await page.getByText("KRX 일별 시세").waitFor();
  await page.getByText("데이터 모드 설정 오류", { exact: false }).waitFor();
  assert.equal(
    await page.getByText("로컬 전용 모드입니다.", { exact: false }).count(),
    0,
  );
  assert.equal(await page.locator("input").count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  await page.setViewportSize({ width: 1330, height: 850 });
  await click("시뮬레이션");
  await click("예제 열기");
  await click("검증 후 초안 저장");
  await click("조건 확인 및 승인");
  await click("IS 실행");
  await page.getByText("IS 결과", { exact: true }).waitFor({ timeout: 90000 });
  await page.getByText("2015-01-01 – 2021-12-31").waitFor({ timeout: 15000 });
  await click("Test 제출 0/3");
  await page
    .getByText("Test 제출 1/3", { exact: true })
    .waitFor({ timeout: 30000 });
  await page
    .getByText("계산 중", { exact: true })
    .first()
    .waitFor({ state: "hidden", timeout: 90000 });
  await page.waitForTimeout(800);
  await page.screenshot({
    path: join(tmpdir(), "alpha-results.png"),
    fullPage: true,
  });
  await click("실험 기록");
  await page.locator("tbody tr").first().waitFor();
  assert.equal(await page.locator("tbody tr").count(), 2);
  await click("알파풀");
  await click("내 등록 대기 0");
  await page.getByText("내보낼 실데이터 후보가 없습니다.").waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await click("시뮬레이션");
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  console.log("Browser smoke passed", tmpdir());
} finally {
  await browser?.close();
  if (server.exitCode === null && server.signalCode === null) {
    const closed = new Promise((resolve) => server.once("close", resolve));
    server.kill();
    await closed;
  }
  await rm(dir, { recursive: true, force: true });
}
