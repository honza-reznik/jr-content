// Run in the block's jrc-dev image on its internal network, with the JSON from seed.py as argv[2].
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const net = require("node:net");
const { chromium } = require("playwright");

const fixture = JSON.parse(readFileSync(process.argv[2], "utf8"));
const origin = "http://127.0.0.1:13969";

async function checkFormats(page, width) {
    const {board, detail, target} = fixture.cases[width];
    const shot = name => page.screenshot({path: `/shots/${width}-${name}.png`});
    await page.route(/^https?:\/\//, route =>
        new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    await page.goto(origin + "/jrc/accounts/login/");
    await page.locator('input[name="login"]').fill(fixture.email);
    await page.locator('input[name="password"]').fill(fixture.password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL(url => !url.pathname.includes("/accounts/login/"));
    await page.goto(origin + board);
    await page.locator(".sidebar-nav").waitFor({state: "attached"});
    await shot("board-reference");
    const initial = origin + detail + "?tab=concept";
    await page.goto(initial);

    const table = page.getByRole("table", {name: "Formats"});
    const row = table.locator(`[data-output-tag="${target}"]`);
    const form = row.locator("[data-output-date-form]");
    const input = form.locator('input[name="scheduled_at"]');
    const picker = form.getByRole("button", {name: /Choose publication date/});
    const clear = form.getByRole("button", {name: "Clear date"});
    const feedback = form.locator("[data-date-feedback]");
    for (const heading of ["Format", "Script", "Content", "Thumbnail", "Approval", "Date", "Publish"]) {
        await table.getByRole("columnheader", {name: heading, exact: true}).waitFor();
    }
    const stage = await page.getByRole("button", {name: "Stage Editing", exact: true}).boundingBox();
    const trash = await page.getByRole("link", {name: /^Trash \(/}).boundingBox();
    assert.ok(stage && trash && Math.abs(stage.y - trash.y) < 1);
    assert.ok(Math.abs(stage.width - trash.width) < 1);
    assert.equal(stage.height, trash.height);
    assert.ok(stage.height >= 44);
    await picker.waitFor();
    const dateBox = await picker.boundingBox();
    assert.ok(dateBox.height >= 44);
    await shot("detail");
    assert.ok(await table.evaluate(element => element.getBoundingClientRect().right <= innerWidth));
    assert.ok(await table.locator(".channel-tag-format").evaluateAll(labels =>
        labels.every(label => label.scrollWidth === label.clientWidth)));
    const reels = table.getByRole("rowheader").filter({hasText: /Reel/});
    assert.equal(await reels.count(), 2);
    for (const channel of ["Studio A", "Studio B"]) {
        const label = reels.getByText(channel, {exact: true});
        await label.waitFor();
        const {scrollWidth, clientWidth} = await label.evaluate(element => ({
            scrollWidth: element.scrollWidth, clientWidth: element.clientWidth,
        }));
        assert.ok(scrollWidth <= clientWidth, `${channel} needs ${scrollWidth}px and has ${clientWidth}px`);
    }
    assert.ok(await table.locator(".output-date-state").evaluateAll(states => states.every(state => {
        const bounds = state.getBoundingClientRect();
        const text = state.firstElementChild.getBoundingClientRect();
        return Math.abs(bounds.x + bounds.width / 2 - text.x - text.width / 2) < 1;
    })));

    const add = page.getByRole("combobox", {name: "Add format"});
    await add.click();
    const options = page.getByRole("listbox", {name: /Outputs to add/});
    await options.getByRole("option", {name: /Story/}).first().click();
    await options.waitFor({state: "hidden"});
    await table.getByRole("rowheader").filter({hasText: /Story/}).waitFor();
    assert.equal(await add.getAttribute("aria-expanded"), "false");

    // The named form control shadows the DOM action property, as it does in production.
    const {endpoint, isShadowed} = await form.evaluate(element => ({
        endpoint: new URL(element.getAttribute("action"), location.href).href,
        isShadowed: element.action instanceof HTMLInputElement,
    }));
    assert.equal(isShadowed, true);
    await page.evaluate(() => {
        const showPicker = HTMLInputElement.prototype.showPicker;
        window.b69PickerCalls = 0;
        HTMLInputElement.prototype.showPicker = function () {
            showPicker.call(this);
            window.b69PickerCalls++;
        };
        window.b69Document = true;
    });
    await picker.click();
    assert.equal(await page.evaluate(() => window.b69PickerCalls), 1);
    await shot("calendar");
    await table.getByRole("columnheader", {name: "Format", exact: true}).click();

    async function save(change, action, status = 200) {
        const posted = page.waitForResponse(response => response.request().method() === "POST");
        await change();
        const response = await posted;
        assert.equal(response.url(), endpoint);
        assert.equal(response.status(), status);
        const request = response.request();
        const fields = await new Response(request.postDataBuffer(), {
            headers: {"content-type": request.headers()["content-type"]},
        }).formData();
        assert.equal(fields.get("platform_post"), target);
        assert.equal(fields.get("action"), action);
        const state = status === 200 ? "saved" : "error";
        await form.locator(`[data-date-feedback][data-state="${state}"]`).waitFor();
        return response;
    }

    const setDate = value => () => input.fill(value, {force: true});
    const first = await save(setDate(fixture.date), "propose_output_date");
    assert.equal((await first.json()).value, fixture.date);
    const second = await save(setDate(fixture.changed_date), "change_proposed_output_date");
    assert.equal((await second.json()).value, fixture.changed_date);
    assert.equal(await feedback.textContent(), "Saved");
    assert.match(await picker.innerText(), /12:05/);
    assert.ok((await clear.boundingBox()).height >= 44);
    assert.equal(await page.evaluate(() => window.b69Document), true);
    await shot("date-saved");

    const past = await save(setDate("2000-01-01T10:00"), "change_proposed_output_date", 400);
    assert.equal(await feedback.textContent(), (await past.json()).error);
    await page.route(endpoint, route => route.request().method() === "POST"
        ? route.fulfill({status: 403, contentType: "text/html", body: "<p>Forbidden</p>"})
        : route.fallback(), {times: 1});
    await save(() => clear.click(), "clear_output_date", 403);
    assert.equal(await feedback.textContent(), "The date could not be saved.");
    assert.equal(await input.inputValue(), fixture.changed_date);
    await shot("date-error");

    const cleared = await save(() => clear.click(), "clear_output_date");
    assert.equal((await cleared.json()).value, "");
    await clear.waitFor({state: "hidden"});
    assert.match(await picker.innerText(), /No date/);
    assert.equal(await feedback.textContent(), "Saved");
    assert.equal(await page.evaluate(() => window.b69Document), true);
    await shot("date-cleared");
    await page.reload();
    await picker.getByText("No date").waitFor();
    assert.equal(await input.inputValue(), "");

    const publish = row.getByRole("link", {name: /^Publish ·/});
    const publishURL = await publish.evaluate(link => link.href);
    await page.evaluate(() => { window.b69Document = true; });
    const navigations = [];
    page.on("request", request => { if (request.isNavigationRequest()) navigations.push(request.url()); });
    await publish.click();
    const panel = page.locator(`[data-content-panel] [data-tab="publish"][data-output="${target}"]`);
    await panel.waitFor();
    await page.waitForURL(publishURL);
    await panel.locator('[data-output-link][aria-current="page"]:focus').waitFor();
    assert.equal(await page.evaluate(() => window.b69Document), true);
    await shot("publish");
    await page.goBack();
    await page.locator('[data-content-panel] [data-tab="concept"]').waitFor();
    assert.equal(page.url(), initial);
    assert.deepEqual(navigations, []);

    await publish.click();
    await panel.waitFor();
    const publishDate = panel.locator(`#publication-date-${target}`);
    const publishInput = publishDate.locator('input[name="scheduled_at"]');
    await publishDate.getByText("Publication date", {exact: true}).click();
    assert.equal(await publishInput.inputValue(), "");
    const savedInPublish = await save(setDate(fixture.date), "propose_output_date");
    const {revision: savedRevision} = await savedInPublish.json();
    assert.equal(await publishInput.inputValue(), fixture.date);
    assert.equal(await publishDate.locator('input[name="date_revision"]').inputValue(), savedRevision);
    assert.ok(await publishInput.isVisible());
    assert.equal(page.url(), publishURL);
    assert.deepEqual(navigations, []);
    await publishInput.scrollIntoViewIfNeeded();
    await shot("publish-date-synced");

    await publishInput.fill(fixture.changed_date);
    const publishPost = page.waitForResponse(response => response.request().method() === "POST");
    await publishDate.getByRole("button", {name: "Save proposal"}).click();
    assert.equal((await publishPost).status(), 302);
    await panel.waitFor();
    assert.equal(await input.inputValue(), fixture.changed_date);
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
        forwarder.listen(13969, "127.0.0.1", resolve);
    });
    try {
        const browser = await chromium.launch({args: ["--disable-dev-shm-usage"]});
        try {
            for (const [width, height] of [[1440, 900], [390, 844]]) {
                const page = await browser.newPage({viewport: {width, height}});
                page.setDefaultTimeout(10000);
                try {
                    await checkFormats(page, width);
                    console.log(`PASS formats table ${width}×${height}`);
                } finally {
                    await page.close();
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
