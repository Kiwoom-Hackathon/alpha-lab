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
from tests.sample import evaluate_sample
from registry import research, pool
from ui import api, ingest
api.evaluate = evaluate_sample
api.research_version = pool.research_version = lambda: "synthetic-1"
api.snapshot = lambda **kwargs: {"items": [], "series": {}, "commit": "a"*40}
ingest.cache_issue = lambda _: None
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
  assert.equal(await page.getByText("가상 시세").count(), 0);
  await click("직접 입력");
  await page.getByLabel("전략 이름과 의도").fill("승인 흐름 확인");
  await page.getByLabel("수식 설명").fill("영업이익 순위");
  await page.locator(".monaco-editor").first().click();
  await page.keyboard.insertText("rank(op_income)");
  await click("검증 후 초안 저장");
  await click("조건 확인 및 승인");
  const run = page.waitForRequest((req) => req.url().endsWith("/api/run"));
  await click("IS 실행");
  assert(!("demo" in (await run).postDataJSON()));
  const progress = page.getByRole("progressbar", { name: /IS · 승인 흐름 확인/ });
  await progress.waitFor();
  await page.waitForFunction(() => document.querySelector(".run-progress progress")?.value > 0);
  await page.getByText("IS 결과", { exact: true }).waitFor({ timeout: 90000 });
  await page.getByText("2015-01-01 – 2021-12-31").waitFor({ timeout: 15000 });
  assert.equal(await progress.count(), 0);
  assert.equal(await page.locator(".criterion .meaning").count(), 7);
  await page.locator(".criterion").first().screenshot({path:join(tmpdir(),"alpha-check.png")});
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
  await click("목록");
  await click("TEST 통과 1");
  await page.locator(".draft").getByText("TEST 통과").waitFor();
  await page.getByLabel("초안 검색").fill("없는 전략");
  await page.getByText("검색 결과가 없습니다.").waitFor();
  await page.getByLabel("초안 검색").fill("");
  await click("전체 1");
  await click("실험 기록");
  await page.locator("tbody tr").first().waitFor();
  assert.equal(await page.locator("tbody tr").count(), 2);
  await click("알파풀");
  await click("내 등록 대기 1");
  await page.setViewportSize({ width: 390, height: 844 });
  await click("시뮬레이션");
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  const token = (await (await page.request.get(url + "/api/session")).json()).token;
  const headers = { "X-Alpha-Session": token };
  const state = async () => (await page.request.get(url + "/api/state", { headers })).json();
  const template = (await state()).drafts[0].spec;
  for (const expression of ["rank(close)", "neg(rank(op_income))"]) {
    const res = await page.request.post(url + "/api/drafts", {
      headers,
      data: { request_id: expression, spec: { ...template, intent: expression, expression } },
    });
    assert(res.ok(), await res.text());
  }
  await page.reload();
  await click("검토 대기 2");
  await page.getByLabel("현재 목록 전체 선택").check();
  await page.locator(".batch-bar").screenshot({path:join(tmpdir(),"alpha-select.png")});
  await click("일괄 초안 승인 (2)");
  await click("순차 IS 검증 (2)");
  await page.getByText("순차 IS 검증 · 1 / 2").waitFor();
  await page.locator(".queue").scrollIntoViewIfNeeded();
  await page.screenshot({path:join(tmpdir(),"alpha-queue.png")});
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.reload();
  await page.getByText("순차 IS 검증 종료 · 2개 처리 완료").waitFor({ timeout: 180000 });
  const final = await state();
  assert.equal(final.runs.length, 4);
  assert.deepEqual(final.runs.slice(0, 2).map(r => r.draft), final.drafts.slice(0, 2).reverse().map(d => d.id));
  assert(final.runs.slice(0, 2).every(r => r.period === "IS" && r.status !== "RUNNING"));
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
