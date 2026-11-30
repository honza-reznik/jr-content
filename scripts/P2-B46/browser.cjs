// P2-B46: interruption of the first video uploaded through Content → + Add.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const origin = "http://127.0.0.1:13946";
const fixturePath = process.argv[2];
const { email, password, workspace, post, output } = JSON.parse(fs.readFileSync(fixturePath, "utf8"));
const detail = `${origin}/jrc/workspace/${workspace}/content/${post}/?tab=content&output=${output}`;
const movie = path.join(path.dirname(fixturePath), "upload.mp4");
const shots = "ops/screenshoty/kolo4/P2-B46";
const part = /\/versions\/[^/]+\/part\/$/;

async function chooseFile(page, button) {
  const chooser = page.waitForEvent("filechooser");
  await button.click();
  await (await chooser).setFiles(movie);
}

async function interruptUpload(page) {
  const failPart = route => route.fulfill({
    status: 503, contentType: "application/json", body: '{"error":"Test interruption"}',
  });
  await page.route(part, failPart);
  await chooseFile(page, page.locator("[data-item-add]"));
  await page.waitForURL(url => url.searchParams.has("item") && url.searchParams.has("version"));
  const actions = page.locator("[data-version-resume]:visible");
  await actions.getByRole("button", { name: "Continue upload" }).waitFor();
  await actions.getByRole("button", { name: "Discard" }).waitFor();
  const selected = page.locator('[data-item]:has([data-content-item-link][aria-current="page"])');
  assert.equal(await selected.getAttribute("data-item"), new URL(page.url()).searchParams.get("item"));
  await page.unroute(part, failPart);
  return actions;
}

async function main() {
  fs.mkdirSync(shots, { recursive: true });
  execFileSync("ffmpeg", [
    "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
    "testsrc2=size=320x180:rate=24:duration=2", "-threads", "2",
    "-c:v", "libx264", "-pix_fmt", "yuv420p", movie,
  ], { timeout: 15000 });

  const browser = await chromium.launch({ args: ["--disable-dev-shm-usage"] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(30000);
    // Keep this run on the dedicated test project, including media requests.
    await page.route(/^https?:\/\//, route => {
      return new URL(route.request().url()).origin === origin ? route.continue() : route.abort();
    });
    await page.goto(origin + "/jrc/accounts/login/", { waitUntil: "domcontentloaded" });
    await page.locator('input[name="login"]').fill(email);
    await page.locator('input[name="password"]').fill(password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL(url => !url.pathname.includes("/accounts/login/"));
    await page.goto(detail, { waitUntil: "domcontentloaded" });

    const discard = await interruptUpload(page);
    await discard.getByRole("button", { name: "Discard" }).click();
    await page.waitForURL(url => !url.searchParams.has("item") && !url.searchParams.has("version"));
    assert.equal(await page.locator("[data-item]").count(), 0);
    console.log("PASS: Discard removes the interrupted first item.");

    const resume = await interruptUpload(page);
    const version = new URL(page.url()).searchParams.get("version");
    await page.screenshot({ path: `${shots}/review3-interrupted-add-1440.png` });
    await chooseFile(page, resume.getByRole("button", { name: "Continue upload" }));
    await page.locator(`[data-version="${version}"][data-status="ready"]`).waitFor({ timeout: 90000 });
    assert.equal(await page.locator("[data-item]").count(), 1);
    console.log("PASS: Continue upload completes the same version in the recovered item.");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
