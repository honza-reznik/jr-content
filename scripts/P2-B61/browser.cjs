// Run in the jrc-p2b61 dev image on its internal network, with the JSON from seed.py as argv[2].
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const net = require("node:net");
const { chromium } = require("playwright");

const fixture = JSON.parse(readFileSync(process.argv[2], "utf8"));
const origin = "http://127.0.0.1:13961";
const rowSelector = "[data-format-row]";

async function login(page, credentials) {
    await page.route(/^https?:\/\//, route => {
        return new URL(route.request().url()).origin === origin ? route.continue() : route.abort();
    });
    await page.goto(origin + "/jrc/accounts/login/");
    await page.locator('input[name="login"]').fill(credentials.email);
    await page.locator('input[name="password"]').fill(credentials.password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL(url => !url.pathname.includes("/accounts/login/"));
}

async function delayNextSave(page, endpoint) {
    let release;
    const waiting = new Promise(resolve => { release = resolve; });
    await page.route(endpoint, async route => {
        await waiting;
        await route.continue();
    }, {times: 1});
    const requested = page.waitForRequest(request => request.url() === endpoint && request.method() === "POST");
    requested.catch(() => {});
    return {requested, release};
}

async function saveData(request) {
    return new Response(request.postDataBuffer(), {
        headers: {"content-type": request.headers()["content-type"]},
    }).formData();
}

async function formatSettings(page, width) {
    await login(page, fixture.credentials.owner);
    const profile = origin + fixture.profiles[width];
    await page.goto(profile);
    const panel = page.locator("[data-channel-formats][open]");
    const rows = panel.locator(rowSelector);
    const rename = panel.locator("[data-format-rename]");
    const input = panel.getByRole("textbox", {name: "Format name", exact: true});
    const status = panel.locator("[data-format-status]");
    const before = await rows.evaluateAll(elements => elements.map(element => element.dataset.formatRow));
    const last = before.at(-1);
    const form = rename.locator("xpath=ancestor::form");
    const endpoint = new URL(await form.getAttribute("action"), origin).href;
    const delayedMove = await delayNextSave(page, endpoint);
    await rename.click();
    await input.fill("Renamed before moving");
    // One click must both commit the blurred value and enqueue the move.
    await panel.getByRole("button", {name: "Move Original format up"}).click();
    const renameRequest = await saveData(await delayedMove.requested);
    assert.equal(renameRequest.get("action"), "rename_custom");
    const move = page.waitForRequest(request => request.url() === endpoint && request.method() === "POST");
    delayedMove.release();
    const moveRequest = await saveData(await move);
    assert.equal(moveRequest.get("action"), "up");
    assert.notEqual(moveRequest.get("revision"), renameRequest.get("revision"));
    await page.waitForFunction(({selector, last}) => {
        return [...document.querySelectorAll(selector)].at(-2)?.dataset.formatRow === last;
    }, {selector: rowSelector, last});
    await panel.getByRole("button", {name: "Rename Renamed before moving"}).waitFor();

    const general = page.locator("nav.sidebar-nav").getByRole("link", {name: "General", exact: true});
    const destination = new URL(await general.getAttribute("href"), origin).href;
    const openNavigation = page.getByRole("button", {name: "Open navigation"});
    async function clickGeneral() {
        if (await openNavigation.isVisible() && await openNavigation.getAttribute("aria-expanded") === "false") {
            await openNavigation.click();
        }
        await general.click();
    }
    await rename.click();
    await input.fill("");
    await clickGeneral();
    await panel.locator("[data-format-status][data-state=error]").waitFor();
    assert.equal(page.url(), profile);
    assert.equal(await input.inputValue(), "");
    assert.equal(await input.getAttribute("aria-invalid"), "true");

    await input.fill("Saved before leaving");
    const delayedNavigation = await delayNextSave(page, endpoint);
    await clickGeneral();
    assert.equal((await saveData(await delayedNavigation.requested)).get("action"), "rename_custom");
    assert.equal(page.url(), profile);
    delayedNavigation.release();
    await page.waitForURL(destination);
    await page.goto(profile);
    await panel.getByRole("button", {name: "Rename Saved before leaving"}).waitFor();
    assert.equal(await status.textContent(), "");
}

async function clientDraft(page, width) {
    await login(page, fixture.credentials.client);
    await page.goto(origin + fixture.draftPages[width]);
    await page.locator('[name="open_tab"][value="concept"]').click();
    const title = page.getByRole("textbox", {name: "Content title"});
    assert.equal(await title.inputValue(), "Untitled content");
    await title.fill("A new client concept");
    if (process.env.B61_SHOTS) {
        await page.getByText("Loading concept…", {exact: true}).waitFor({state: "hidden"});
        await title.evaluate(element => element.closest("header").scrollIntoView({block: "start"}));
        await page.screenshot({path: `${process.env.B61_SHOTS}/klient-nazev-${width}.png`});
    }
    await page.getByRole("button", {name: "Create content", exact: true}).click();
    await page.getByRole("heading", {name: "A new client concept"}).waitFor();
    assert.equal(await page.locator("[data-rename-start]").count(), 0);
}

async function main() {
    const forwarder = net.createServer(client => {
        const proxy = net.connect(8080, "jrc-proxy");
        client.on("error", () => proxy.destroy());
        proxy.on("error", () => client.destroy());
        client.pipe(proxy).pipe(client);
    });
    await new Promise((resolve, reject) => {
        forwarder.once("error", reject);
        forwarder.listen(13961, "127.0.0.1", resolve);
    });
    try {
        const browser = await chromium.launch({args: ["--disable-dev-shm-usage"]});
        try {
            for (const [width, height] of [[1440, 900], [390, 844]]) {
                for (const test of [formatSettings, clientDraft]) {
                    const page = await browser.newPage({viewport: {width, height}});
                    page.setDefaultTimeout(15000);
                    try {
                        await test(page, width);
                        console.log(`PASS ${test.name} ${width}×${height}`);
                    } finally {
                        await page.close();
                    }
                }
            }
        } finally {
            await browser.close();
        }
    } finally {
        forwarder.close();
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
