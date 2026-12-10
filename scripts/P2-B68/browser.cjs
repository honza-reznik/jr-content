// Run in jrc-dev on the jrc-p2b68 internal network with the seed.py JSON as argv[2].
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const net = require("node:net");
const { chromium } = require("playwright");

const fixture = JSON.parse(readFileSync(process.argv[2], "utf8"));
const origin = "http://127.0.0.1:13968";

async function login(page) {
    await page.context().route(/^https?:\/\//, route =>
        new URL(route.request().url()).origin === origin ? route.continue() : route.abort()
    );
    await page.goto(origin + "/jrc/accounts/login/");
    await page.locator('input[name="login"]').fill(fixture.email);
    await page.locator('input[name="password"]').fill(fixture.password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL(url => !url.pathname.includes("/accounts/login/"));
}

async function shot(page, name, width) {
    const overflow = await page.locator("main").evaluate(main => main.scrollWidth > main.clientWidth);
    assert.equal(overflow, false, `${name} overflows at ${width}px`);
    if (process.env.B68_SHOTS) {
        await page.screenshot({path: `${process.env.B68_SHOTS}/${name}-${width}.png`});
    }
}

async function choose(page, trigger, option) {
    await trigger.click();
    await page.getByRole("option", {name: option, exact: true}).click();
}

async function assertFeedbackVisible(panel, state) {
    const status = panel.locator(`[data-format-status][data-state="${state}"]`);
    await status.waitFor();
    const feedback = status.locator("..");
    const box = await feedback.boundingBox();
    const viewport = panel.page().viewportSize();
    assert.ok(box && box.y >= 0 && box.y + box.height <= viewport.height,
        `The ${state} feedback must be inside the viewport`);

    // Measure the visible portion of the controls, including clipping by the scroll container.
    const controls = panel.locator("[data-format-fields] :is(button, input:not([type=hidden]), select)");
    const visibleBoxes = await controls.evaluateAll(elements => new Promise(resolve => {
        const boxes = new Map();
        const observer = new IntersectionObserver(entries => {
            for (const entry of entries) {
                boxes.set(entry.target, entry.intersectionRect.toJSON());
            }
            if (boxes.size === elements.length) {
                observer.disconnect();
                resolve([...boxes.values()]);
            }
        });
        elements.forEach(element => observer.observe(element));
    }));
    for (const control of visibleBoxes) {
        if (!control.width || !control.height) continue;
        assert.ok(control.bottom <= box.y || control.top >= box.y + box.height
            || control.right <= box.x || control.left >= box.x + box.width,
            `The ${state} feedback covers a format control: ${JSON.stringify({control, box})}`);
    }

    if (state === "saved") {
        const add = await panel.getByRole("button", {name: /^Add format/}).boundingBox();
        const scroll = await panel.locator(".channel-settings-scroll").boundingBox();
        assert.ok(add && scroll && add.y >= scroll.y && add.y + add.height <= scroll.y + scroll.height,
            "Add format must be fully visible immediately after saving a custom format");
        if (viewport.width <= 700) {
            const bottomSpace = await panel.locator(".channel-settings").evaluate(element =>
                Number.parseFloat(getComputedStyle(element).paddingBottom));
            assert.ok(bottomSpace >= 80,
                `The mobile format list must reserve space below Add format while save feedback is visible (got ${bottomSpace}px)`);
        }
    }
}

async function verify(page, width) {
    const urls = fixture.channels[width];
    await login(page);
    await page.goto(origin + urls.workspace);
    await shot(page, "workspace-general", width);
    await page.goto(origin + urls.general);
    const settings = page.locator(".channel-settings");
    const tabs = settings.getByRole("navigation", {name: "Channel settings"});
    const name = settings.locator('input[name="name"]');
    const link = settings.locator('input[name="profile_url"]');
    await name.fill("TEST P2-B68 Renamed");
    await link.fill("https://example.invalid/channel");
    await settings.getByRole("button", {name: "Save changes"}).click();
    await settings.getByRole("heading", {name: "TEST P2-B68 Renamed"}).waitFor();
    assert.equal(await link.inputValue(), "https://example.invalid/channel");
    const preview = await page.evaluate(() => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 32;
        const drawing = canvas.getContext("2d");
        drawing.fillStyle = "#5B21B6";
        drawing.fillRect(0, 0, 32, 32);
        return canvas.toDataURL("image/png").split(",")[1];
    });
    await settings.getByLabel("Upload icon").setInputFiles({
        name: "test-icon.png", mimeType: "image/png", buffer: Buffer.from(preview, "base64"),
    });
    await settings.locator('button[type="submit"]').filter({hasText: "Upload icon"}).click();
    await settings.getByRole("button", {name: "Use default icon"}).waitFor();
    await page.goto(origin + urls.general);
    await shot(page, "general", width);

    await page.goto(origin + urls.instagram_general);
    await page.getByRole("heading", {name: "Channel icon"}).waitFor();
    await page.getByRole("button", {name: "Refresh website icon"}).waitFor();
    await shot(page, "instagram-general", width);

    await page.goto(origin + urls.instagram_formats);
    const instagramPanel = page.locator("[data-channel-formats]");
    await instagramPanel.getByRole("button", {name: /^Add format/}).click();
    assert.deepEqual(await page.getByRole("option").allTextContents(), ["Custom"]);
    await page.getByRole("option", {name: "Custom", exact: true}).click();
    const instagramDraft = instagramPanel.locator("[data-format-draft]");
    await instagramDraft.getByRole("textbox", {name: "New format name"}).fill("TEST P2-B68 Instagram format");
    await instagramDraft.getByRole("button", {name: "Add", exact: true}).click();
    await assertFeedbackVisible(instagramPanel, "saved");
    await shot(page, "instagram-formats-saved", width);

    await page.goto(origin + urls.general);
    await tabs.getByRole("link", {name: "Colours"}).click();
    assert.equal(page.url(), origin + urls.colours);
    await shot(page, "colours", width);
    await settings.getByRole("button", {name: "Use Blue", exact: true}).click();
    assert.equal(await settings.getByRole("button", {name: "Use Blue", exact: true}).getAttribute("aria-pressed"), "true");

    await tabs.getByRole("link", {name: "Formats"}).click();
    assert.equal(page.url(), origin + urls.formats);
    await shot(page, "formats", width);
    const panel = page.locator("[data-channel-formats]");
    const rows = panel.locator("[data-format-row]");
    const draft = panel.locator("[data-format-draft]");
    const draftName = draft.getByRole("textbox", {name: "New format name"});
    const add = panel.getByRole("button", {name: /^Add format/});
    const status = panel.locator("[data-format-status]");
    await add.click();
    const options = page.getByRole("option");
    assert.equal(await options.last().textContent(), "Custom");
    await options.last().click();
    assert.equal(await panel.locator("[data-format-list] > [data-format-draft]").count(), 1);
    assert.equal(await draftName.evaluate(element => element === document.activeElement), true);
    await draftName.fill("TEST P2-B68 Custom");
    await choose(page, draft.getByRole("button", {name: /^Content type/}), "Video + images");
    await shot(page, "formats-custom", width);

    const draftElement = await draft.elementHandle();
    await panel.getByRole("button", {name: "Move Reference format 7 up"}).click();
    await page.waitForFunction(() => document.querySelectorAll("[data-format-row]")[8]
        ?.querySelector("[data-format-rename]").textContent.includes("Reference format 7"));
    assert.equal(await draftElement.evaluate(element => element.isConnected), true);
    assert.equal(await draftName.inputValue(), "TEST P2-B68 Custom");
    assert.equal(await draft.locator('select[name="allows_images"]').inputValue(), "1");
    assert.equal(await draft.locator('input[name="revision"]').inputValue(), await rows.first().locator('[name="revision"]').inputValue());
    await draft.getByRole("button", {name: "Add", exact: true}).click();
    await panel.getByRole("button", {name: "Rename TEST P2-B68 Custom"}).waitFor();
    await assertFeedbackVisible(panel, "saved");
    await shot(page, "formats-custom-saved", width);
    const savedName = panel.getByRole("button", {name: "Rename TEST P2-B68 Custom"});
    const savedId = await savedName.evaluate(button => button.form.dataset.formatRow);
    const saved = panel.locator(`[data-format-row="${savedId}"]`);
    assert.equal(await saved.locator("select").inputValue(), "1");
    assert.equal(await draft.count(), 0);

    await savedName.click();
    await saved.getByRole("textbox", {name: "Format name", exact: true}).fill("TEST P2-B68 Renamed format");
    await saved.getByRole("button", {name: "Move TEST P2-B68 Custom up"}).click();
    await page.waitForFunction(() => document.querySelectorAll("[data-format-row]")[9]
        ?.querySelector("[data-format-rename]").textContent.includes("TEST P2-B68 Renamed format"));

    await choose(page, add, "Story");
    await panel.locator('[data-format-row="story"]').waitFor();

    const secondWindow = await page.context().newPage();
    await secondWindow.goto(origin + urls.formats);
    await secondWindow.getByRole("button", {name: "Move Long form up"}).click();
    await secondWindow.locator("[data-format-status][data-state=saved]").waitFor();
    await secondWindow.close();
    await panel.getByRole("button", {name: "Move Reference format 3 down"}).click();
    await assertFeedbackVisible(panel, "error");
    assert.match(await status.textContent(), /Formats changed in another window/);
    const reload = panel.getByRole("link", {name: "Reload formats"});
    const scroller = panel.locator(".channel-settings-scroll");
    const scrollBeforeReloadCheck = await scroller.evaluate(element => element.scrollTop);
    await reload.click({trial: true});
    assert.equal(await scroller.evaluate(element => element.scrollTop), scrollBeforeReloadCheck,
        "The conflict action must be clickable in the current viewport without scrolling");
    await shot(page, "formats-conflict", width);
    await Promise.all([page.waitForNavigation(), reload.click()]);
    assert.equal(await rows.first().getAttribute("data-format-row"), "long_form");

    await page.goto(origin + urls.profile);
    await shot(page, "client-profile", width);
    await page.getByRole("button", {name: "Use Blue", exact: true}).click();
    await page.goto(origin + urls.formats);
    await shot(page, "formats-blue", width);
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
        forwarder.listen(13968, "127.0.0.1", resolve);
    });
    try {
        const browser = await chromium.launch({args: ["--disable-dev-shm-usage"]});
        try {
            for (const [width, height] of [[1440, 900], [390, 844]]) {
                const context = await browser.newContext({viewport: {width, height}});
                const page = await context.newPage();
                page.setDefaultTimeout(12000);
                try {
                    await verify(page, width);
                    console.log(`PASS channel settings ${width}×${height}`);
                } finally {
                    await context.close();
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
