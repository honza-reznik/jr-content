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

    await page.goto(origin + urls.general);
    await tabs.getByRole("link", {name: "Colours"}).click();
    assert.equal(page.url(), origin + urls.colours);
    await shot(page, "colours", width);
    await settings.getByRole("button", {name: "Use Blue", exact: true}).click();
    assert.equal(await settings.getByRole("button", {name: "Use Blue", exact: true}).getAttribute("aria-pressed"), "true");

    await tabs.getByRole("link", {name: "Formats"}).click();
    assert.equal(page.url(), origin + urls.formats);
    await shot(page, "formats", width);
    const panel = settings.locator("[data-channel-formats]");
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
    await page.waitForFunction(() => document.querySelector("[data-format-status]")?.textContent === "Saved");
    if (width === 390) {
        await status.evaluate(element => {
            let ancestor = element.parentElement;
            while (ancestor && ancestor !== document.documentElement) {
                const style = getComputedStyle(ancestor);
                if (ancestor.scrollHeight > ancestor.clientHeight && /auto|scroll/.test(style.overflowY)) {
                    ancestor.scrollTop = ancestor.scrollHeight;
                    return;
                }
                ancestor = ancestor.parentElement;
            }
            document.scrollingElement.scrollTop = document.scrollingElement.scrollHeight;
        });
        const [addBox, statusBox] = await Promise.all([
            add.boundingBox(),
            status.boundingBox(),
        ]);
        assert.ok(addBox && statusBox, "Add format and save status should be present on mobile");
        assert.equal(await status.textContent(), "Saved", "The saved state should remain available for the overlap check");
        assert.ok(statusBox.y >= 0 && statusBox.y + statusBox.height <= 844,
            `The save status should remain visible in the mobile viewport: ${JSON.stringify(statusBox)}`);
        assert.ok(
            addBox.y + addBox.height <= statusBox.y || statusBox.y + statusBox.height <= addBox.y,
            "The save status must not cover Add format on mobile",
        );
    }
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
    await panel.locator("[data-format-status][data-state=error]").waitFor();
    assert.match(await status.textContent(), /Formats changed in another window/);
    const reload = panel.getByRole("link", {name: "Reload formats"});
    const scrollBeforeReloadCheck = await page.evaluate(() => window.scrollY);
    await reload.click({trial: true});
    assert.equal(await page.evaluate(() => window.scrollY), scrollBeforeReloadCheck,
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
