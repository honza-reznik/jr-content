// Run in jrc-dev on the block network with the seed JSON path as argv[2].
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const net = require("node:net");
const { chromium } = require("playwright");

const fixture = JSON.parse(readFileSync(process.argv[2], "utf8"));
const origin = "http://127.0.0.1:13967";
const day = at => at.slice(0, 10);
const shift = (at, days, hours = 0) =>
    new Date(Date.parse(at + "Z") + (days * 24 + hours) * 3600000).toISOString().slice(0, 16);
const position = async locator => {
    const box = await locator.boundingBox();
    assert.ok(box);
    return { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) };
};

async function checkCalendar(page, width) {
    const mobile = width === 390;
    const {
        anchor, other, late_week: lateWeek, friday, saturday, same_day: sameDay,
        reject_anchor: rejectAnchor, reject_other: rejectOther, calendar, board,
    } = fixture.cases[width];
    const shot = name => page.screenshot({path: `/shots/${width}-${name}.png`});
    const card = item => page.locator(`[data-calendar-output="${item.id}"]:visible`);
    const chip = item => card(item).locator(".calendar-output-link");
    const cell = (at, hourly) => page.locator(hourly ?
        `[data-drop-datetime="${at.slice(0, 13)}:00"]:visible` : `[data-drop-date="${day(at)}"]:visible`);
    const bar = page.locator("[data-calendar-bulk]");
    const isMove = request => request.method() === "POST" && request.url().includes("/reschedule/");
    const calendarUrl = (view, date) => origin + calendar + `?mode=calendar&view=${view}&date=${date}&tz=UTC`;
    const load = async (view, date = day(anchor.at)) => {
        await page.goto(calendarUrl(view, date));
        await page.locator("#calendar-content .cal-drop:visible").first().waitFor();
        await page.evaluate(() => document.fonts.ready);
    };

    await page.route(/^https?:\/\//, route =>
        new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    await page.goto(origin + "/jrc/accounts/login/");
    await page.locator('input[name="login"]').fill(fixture.email);
    await page.locator('input[name="password"]').fill(fixture.password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL(url => !url.pathname.includes("/accounts/login/"));
    await page.goto(origin + board);
    await page.locator(".board-card-link").first().waitFor();
    await shot("board-reference");

    const session = mobile ? await page.context().newCDPSession(page) : null;
    const touch = (type, point) => session.send("Input.dispatchTouchEvent", {
        type, touchPoints: point ? [point] : [],
    });
    let requests = 0;
    page.on("request", request => { if (isMove(request)) requests++; });

    async function select(items) {
        if (mobile) {
            await chip(items[0]).scrollIntoViewIfNeeded();
            await touch("touchStart", await position(chip(items[0])));
            await page.waitForTimeout(510);
            await touch("touchEnd");
            for (const item of items.slice(1)) await chip(item).tap();
        } else {
            for (const item of items) await chip(item).click({modifiers: ["Control"]});
        }
        await page.getByText(`${items.length} selected`, {exact: true}).waitFor();
    }

    async function drag(from, to, hourly, shifted, { cancel, reject, name, scroll, bottomTarget, outside = [] } = {}) {
        const before = requests;
        await chip(from).scrollIntoViewIfNeeded();
        await cell(to, hourly).scrollIntoViewIfNeeded();
        if (mobile && outside.length) {
            await cell(to, hourly).evaluate(element => element.scrollIntoView({block: "center", behavior: "instant"}));
        }
        const barBox = await bar.boundingBox();
        assert.ok(barBox);
        if (bottomTarget) {
            await cell(bottomTarget, hourly).evaluate((element, y) => {
                element.closest("main").scrollTop += element.getBoundingClientRect().bottom - y;
            }, barBox.y + 38);
        }
        const start = await position(chip(from));
        if (mobile) {
            await touch("touchStart", start);
            await page.waitForTimeout(510);
            // The first move crosses the native touch slop.
            await touch("touchMove", {x: start.x + 14, y: start.y});
            await touch("touchMove", await position(cell(to, hourly)));
        } else {
            const end = await position(cell(to, hourly));
            await page.mouse.move(start.x, start.y);
            await page.mouse.down();
            await page.mouse.move(end.x, end.y, {steps: 12});
        }
        const stack = page.locator(".calendar-drag-preview");
        await stack.waitFor();
        assert.equal(await bar.isVisible(), false);
        const count = await page.locator(".calendar-drag-origin:visible").count();
        assert.equal(count, shifted.length);
        const box = await stack.boundingBox();
        assert.ok(box.x >= 0 && box.x + box.width <= width);
        assert.ok(box.y >= 0 && box.y + box.height <= page.viewportSize().height);
        assert.equal((await stack.locator(".calendar-drag-count").textContent()).split(" · ")[0], `${count} outputs`);
        for (const [item, at] of shifted) {
            if (outside.includes(item)) {
                assert.equal(await cell(at, hourly).count(), 0);
                const time = stack.locator(`.calendar-drag-outside time[datetime="${at}"]`);
                await time.waitFor();
                const date = new Intl.DateTimeFormat("en", {
                    month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
                }).format(new Date(at + "Z"));
                assert.equal(await time.textContent(), `${date} · ${at.slice(11)}`);
                const title = await card(item).locator(".calendar-output-title").textContent();
                assert.ok((await time.locator("..").textContent()).includes(title));
            } else {
                assert.match(await cell(at, hourly).getAttribute("class"), /cal-drop-active/);
            }
        }
        assert.equal(await stack.locator(".calendar-drag-outside li").count(), outside.length);
        if (bottomTarget) {
            const lowerCell = cell(bottomTarget, hourly);
            const marker = await lowerCell.locator(".calendar-drop-preview").boundingBox();
            const point = {x: Math.round(marker.x + marker.width / 2), y: Math.round(marker.y + marker.height / 2)};
            assert.ok(point.y > barBox.y && point.y < barBox.y + barBox.height);
            assert.ok(point.x > barBox.x && point.x < barBox.x + barBox.width);
            assert.ok(marker.y + marker.height <= page.viewportSize().height);
            assert.equal(await lowerCell.evaluate((node, {x, y}) =>
                document.elementFromPoint(x, y)?.closest(".cal-drop") === node, point), true);
        }
        if (scroll) {
            const main = page.locator("main[data-jrc-app-main]");
            const originalTop = await main.evaluate(element => element.scrollTop);
            await main.evaluate(element => { element.scrollTop += 56; });
            await cell(shift(to, 0, 1), hourly).locator(".calendar-drop-preview").waitFor();
            await main.evaluate((element, top) => { element.scrollTop = top; }, originalTop);
            await cell(to, hourly).locator(".calendar-drop-preview").waitFor();
        }
        if (mobile && name === "day-drag") {
            const previewBox = await stack.boundingBox();
            const markers = page.locator(".calendar-drop-preview");
            assert.ok(await markers.count() > 0, "day drag should show destination labels");
            for (const marker of await markers.all()) {
                const markerBox = await marker.boundingBox();
                assert.ok(markerBox, "destination label should be visible");
                assert.equal(
                    previewBox.x < markerBox.x + markerBox.width
                        && previewBox.x + previewBox.width > markerBox.x
                        && previewBox.y < markerBox.y + markerBox.height
                        && previewBox.y + previewBox.height > markerBox.y,
                    false,
                    "floating drag stack must not cover a mobile day destination label",
                );
            }
        }
        if (name) await shot(name);
        if (cancel) {
            if (mobile) await touch("touchCancel");
            else {
                await page.keyboard.press("Escape");
                await page.mouse.up();
            }
            await stack.waitFor({state: "detached"});
            await bar.waitFor({state: "visible"});
            assert.equal(requests, before);
            assert.equal(await page.locator(".cal-drop-active, .calendar-drag-origin").count(), 0);
            return;
        }
        const saved = page.waitForResponse(response => isMove(response.request()));
        if (mobile) await touch("touchEnd");
        else await page.mouse.up();
        const response = await saved;
        assert.equal(response.status(), reject ? 400 : 200);
        const submitted = new URLSearchParams(response.request().postData());
        assert.deepEqual(new Set(submitted.getAll("platform_post_ids")), new Set(shifted.map(([item]) => item.id)));
        assert.deepEqual(JSON.parse(submitted.get("source_revisions")), Object.fromEntries(
            shifted.map(([item]) => [item.id, `${item.at}:00+00:00`])
        ));
        if (reject) {
            await page.getByText("Could not move the selection", {exact: true}).waitFor();
            await page.getByText(/the date is in the past/).waitFor();
            for (const [item] of shifted) assert.equal(await card(item).getAttribute("data-output-date"), item.at);
            await shot("rejected");
            return;
        }
        for (const [item, at] of shifted) {
            if (outside.includes(item)) {
                const nextWeek = await page.request.get(calendarUrl("week", day(at)));
                assert.ok(nextWeek.ok());
                assert.match(await nextWeek.text(), new RegExp(`data-calendar-output="${item.id}"[^>]+data-output-date="${at}"`));
            } else {
                await card(item).and(page.locator(`[data-output-date="${at}"]`)).waitFor();
            }
        }
        const undone = page.waitForResponse(response => isMove(response.request()));
        await page.getByRole("button", {name: "Undo", exact: true}).click();
        assert.equal((await undone).status(), 200);
        for (const [item] of shifted) await card(item).and(page.locator(`[data-output-date="${item.at}"]`)).waitFor();
    }

    await load("month");
    await chip(anchor).scrollIntoViewIfNeeded();
    await shot("month-reference");
    // Selecting with a click, or holding without movement, cannot send a move.
    await select([anchor, other]);
    assert.equal(requests, 0);
    const monthShift = [[anchor, shift(anchor.at, 2)], [other, shift(other.at, 2)]];
    await drag(anchor, monthShift[0][1], false, monthShift, {cancel: true});
    await drag(anchor, monthShift[0][1], false, monthShift, {
        name: "month-drag", bottomTarget: mobile ? monthShift[1][1] : null,
    });

    await load("week");
    const weekShift = [[anchor, shift(anchor.at, 1, mobile ? 0 : 1)], [other, shift(other.at, 1, mobile ? 0 : 1)]];
    await select([anchor, other]);
    await drag(anchor, weekShift[0][1], !mobile, weekShift, {name: "week-drag", scroll: !mobile});

    await load("week");
    const crossing = [lateWeek, friday, saturday].map(item => [item, shift(item.at, 3, mobile ? 0 : 1)]);
    await select([lateWeek, friday, saturday]);
    await drag(lateWeek, crossing[0][1], !mobile, crossing, {name: "week-boundary", outside: [friday, saturday]});

    await load("day");
    const dayShift = [[anchor, shift(anchor.at, 0, 1)], [sameDay, shift(sameDay.at, 0, 1)]];
    await select([anchor, sameDay]);
    await drag(anchor, dayShift[0][1], true, dayShift, {name: "day-drag"});

    await load("month", day(rejectAnchor.at));
    const rejected = [rejectAnchor, rejectOther].map(item => [item, shift(item.at, -2)]);
    for (const [item, at] of rejected) {
        await card(item).waitFor();
        await cell(at, false).waitFor();
    }
    await select([rejectAnchor, rejectOther]);
    await drag(rejectAnchor, rejected[0][1], false, rejected, {reject: true});
}

async function main() {
    const sockets = new Set();
    const forwarder = net.createServer(client => {
        const proxy = net.connect(8080, "jrc-proxy");
        sockets.add(client);
        client.on("close", () => { sockets.delete(client); proxy.destroy(); });
        proxy.on("close", () => client.destroy());
        client.on("error", () => proxy.destroy());
        proxy.on("error", () => client.destroy());
        client.pipe(proxy).pipe(client);
    });
    await new Promise((resolve, reject) => {
        forwarder.once("error", reject);
        forwarder.listen(13967, "127.0.0.1", resolve);
    });
    try {
        const browser = await chromium.launch({args: ["--disable-dev-shm-usage"]});
        try {
            for (const [width, height] of [[1440, 900], [390, 844]]) {
                const page = await browser.newPage({viewport: {width, height}, hasTouch: width === 390});
                page.setDefaultTimeout(10000);
                try {
                    await checkCalendar(page, width);
                    console.log(`PASS calendar drag ${width} × ${height}`);
                } catch (error) {
                    await page.screenshot({path: `/shots/${width}-failure.png`});
                    throw error;
                } finally {
                    await page.close();
                }
            }
        } finally {
            await browser.close();
        }
    } finally {
        for (const socket of sockets) socket.destroy();
        await new Promise(resolve => forwarder.close(resolve));
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
