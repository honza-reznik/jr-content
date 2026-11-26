// P2-B23: trvalý test nástěnky ve skutečném Chromiu (výběr klávesnicí a Shift/Cmd/Ctrl, stav pro čtečku,
// přetažení smíšeného výběru, myší i prstem, podržení,
// důvod zamítnutí, koš s Undo, hledání, okno New content, rozvržení). Jen v Dockeru přes scripts/board/run-browser.sh.
// Vymyšlená data ze scripts/board/seed.py (BOARD_FIXTURE v souboru $BOARD_FIXTURE). BOARD_MODE=before jen změří a vyfotí.
const { chromium } = require('/opt/jrc-tools/node_modules/playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');

const out = process.env.BOARD_SCREENSHOTS || 'ops/screenshoty/board';
const mode = process.env.BOARD_MODE || 'after';
fs.mkdirSync(out, { recursive: true });
const fixtureText = fs.readFileSync(process.env.BOARD_FIXTURE, 'utf8');
const fixture = JSON.parse(fixtureText.split('\n').find(line => line.startsWith('BOARD_FIXTURE=')).slice('BOARD_FIXTURE='.length));
const port = Number(process.env.BOARD_PORT || 13923);
const origin = `http://127.0.0.1:${port}`;
const boardUrl = `${origin}/jrc/board/?client=${fixture.workspace}`;
const log = (...parts) => console.log('[board]', ...parts);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

(async () => {
  // The app's public origin is 127.0.0.1:<port>; a local relay keeps CSRF and cookies on that origin.
  const relay = http.createServer((req, res) => {
    const upstream = http.request({ hostname: 'jrc-proxy', port: 8080, path: req.url, method: req.method, headers: req.headers }, response => {
      res.writeHead(response.statusCode, response.headers); response.pipe(res);
    });
    upstream.setTimeout(20000, () => upstream.destroy());
    upstream.on('error', () => res.destroy());
    req.pipe(upstream);
  });
  await new Promise(resolve => relay.listen(port, '127.0.0.1', resolve));
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const errors = [];
  async function session(role, viewport, extra = {}) {
    const context = await browser.newContext({ viewport, ...extra });
    await context.addCookies([{ name: fixture.cookie, value: fixture.sessions[role], url: origin }]);
    await context.route('**/*', route => (new URL(route.request().url()).origin === origin ? route.continue() : route.abort()));
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(`${role}: ${error.message}`));
    await page.goto(boardUrl, { waitUntil: 'networkidle' });
    return { context, page };
  }
  const card = (page, title) => page.locator('.board-card').filter({ has: page.locator('h3', { hasText: new RegExp(`^${title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) }) });
  const column = (page, stage) => page.locator(`.board-column[data-stage="${stage}"]`);
  // Cards entirely visible: inside the window and inside the visible part of their column.
  const visibleCards = page => page.evaluate(() => [...document.querySelectorAll('.board-card')].filter(card => {
    const box = card.getBoundingClientRect();
    const area = card.closest('.board-column').getBoundingClientRect();
    return box.height > 0 && box.top >= Math.max(0, area.top) && box.bottom <= Math.min(innerHeight, area.bottom)
      && box.left >= Math.max(0, area.left) && box.right <= Math.min(innerWidth, area.right);
  }).length);
  async function mouseDrag(page, from, to, steps = 12, beforeDrop = async () => {}) {
    const a = await from.boundingBox(); const b = await to.boundingBox();
    await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= steps; i++) await page.mouse.move(a.x + a.width / 2 + (b.x + b.width / 2 - a.x - a.width / 2) * i / steps, a.y + a.height / 2 + (b.y + Math.min(b.height / 2, 60) - a.y - a.height / 2) * i / steps);
    await beforeDrop();
    await page.mouse.up();
  }
  // Check Chromium's accessibility tree, including the focused title link's description.
  async function selectionState(page, title, on) {
    const link = card(page, title).locator('.board-card-link');
    const state = on ? 'board-card-selected' : 'board-card-unselected';
    assert.equal(await link.getAttribute('aria-describedby'), state, `${title}: selection description`);
    const cdp = await page.context().newCDPSession(page);
    try {
      // The creation toast links to the same title; inspect this card's DOM node specifically.
      const { root } = await cdp.send('DOM.getDocument');
      const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: `.board-card[data-post="${await card(page, title).getAttribute('data-post')}"] .board-card-link` });
      const { nodes } = await cdp.send('Accessibility.getPartialAXTree', { nodeId });
      const node = nodes.find(node => !node.ignored && node.role?.value === 'link' && node.name?.value === title);
      assert(node, `${title}: title link is accessible`);
      assert.equal(node.description?.value, on ? 'Selected' : 'Not selected', `${title}: state exposed to assistive technology`);
    } finally { await cdp.detach(); }
  }
  // Real touch input through the DevTools protocol: press, hold, move and lift like a finger.
  async function touch(page, cdp, points, { hold = 0, stepMs = 16 } = {}) {
    const [first] = points;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: first.x, y: first.y }] });
    if (hold) await pause(hold);
    for (const point of points.slice(1)) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: point.x, y: point.y }] });
      await pause(stepMs);
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  }
  const line = (from, to, steps = 10) => Array.from({ length: steps + 1 }, (_, i) => ({ x: from.x + (to.x - from.x) * i / steps, y: from.y + (to.y - from.y) * i / steps }));
  const center = box => ({ x: box.x + box.width / 2, y: box.y + box.height / 2 });
  const toastText = page => page.locator('#jrc-notices .jrc-toast').last().innerText();
  const emptyUrl = `${origin}/jrc/board/?client=${fixture.empty_workspace}`;
  // Review P2-B23: empty board → New content → the card arrives in place → selection → actions → Cancel.
  async function firstCardOnEmptyBoard(page, title, phone) {
    await page.goto(emptyUrl, { waitUntil: 'networkidle' });
    assert.equal(await page.locator('.board-card').count(), 0, 'the board starts empty');
    assert(await page.locator('.board-bulk').isHidden());
    const opener = page.locator('.board-bar [data-open-new-content]');
    if (phone) await opener.tap(); else await opener.click();
    const dialog = page.locator('#jrc-new-content');
    await dialog.getByLabel('Title').fill(title);
    await dialog.getByRole('button', { name: 'Create content' }).click();
    await card(page, title).waitFor();
    await selectionState(page, title, false);
    assert.equal(page.url(), emptyUrl, 'no reload');
    return card(page, title);
  }

  try {
    // ---- Desktop 1440×900 ----
    const { context: desktopContext, page } = await session('owner', { width: 1440, height: 900 });
    const desktopCount = await visibleCards(page);
    log(`${mode}: desktop 1440x900 fully visible cards = ${desktopCount} of ${await page.locator('.board-card').count()}`);
    await page.screenshot({ path: `${out}/${mode}-desktop-board.png` });
    const { context: phone0, page: mobile0 } = await session('owner', { width: 390, height: 844 }, { isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
    log(`${mode}: mobile 390x844 fully visible cards = ${await visibleCards(mobile0)}`);
    await mobile0.screenshot({ path: `${out}/${mode}-mobile-board.png` });
    await mobile0.screenshot({ path: `${out}/${mode}-mobile-board-full.png`, fullPage: true });
    await phone0.close();
    if (mode === 'before') { await desktopContext.close(); return; }

    // One row of controls; "+ New" is whole; help behind "?".
    const bar = await page.locator('.board-bar').boundingBox();
    assert(bar.height < 56, `controls in one row (height ${bar.height})`);
    const newButton = await page.locator('.board-bar [data-open-new-content]').boundingBox();
    assert(newButton.x >= 0 && newButton.x + newButton.width <= 1440 && newButton.width > 50, '+ New is not cut off');
    assert.equal(await page.locator('.board-card input[type=checkbox], [data-card-menu], [data-drag-handle], .board-move').count(), 0);
    assert(await page.locator('#board-help').isHidden());
    await page.getByRole('button', { name: 'How the board works' }).click();
    assert(await page.locator('#board-help').isVisible());
    await page.getByRole('button', { name: 'How the board works' }).click();
    // Columns fill the window and scroll inside.
    const grid = await page.locator('.board-grid').boundingBox();
    assert(grid.y + grid.height <= 900 && grid.y + grid.height > 840, `columns reach the bottom (${grid.y + grid.height})`);
    assert.equal(await page.evaluate(() => document.scrollingElement.scrollHeight <= innerHeight + 1), true, 'the page itself does not scroll');

    // Plain click opens; a 3 px wobble is still a click.
    const studio = card(page, 'Five studio rituals');
    const box = await studio.boundingBox();
    await page.mouse.move(box.x + 40, box.y + 12); await page.mouse.down(); await page.mouse.move(box.x + 43, box.y + 13); await page.mouse.up();
    await page.waitForURL(/\/content\//);
    await page.goBack({ waitUntil: 'networkidle' });

    // Keyboard only: context-menu selection, Shift+Enter range, Deselect and Escape.
    await selectionState(page, 'Morning routine', false);
    await card(page, 'Morning routine').locator('.board-card-link').focus();
    await page.keyboard.press('Shift+F10');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('.board-card.is-selected').count(), 1);
    await selectionState(page, 'Morning routine', true);
    await card(page, 'Thank-you post').locator('.board-card-link').focus();
    await page.keyboard.press('Shift+Enter');
    assert.equal(await page.locator('.board-card.is-selected').count(), 4, 'keyboard Shift selects the same range');
    for (const title of ['Morning routine', 'Autumn colours', 'Desk tour', 'Thank-you post']) await selectionState(page, title, true);
    await card(page, 'Desk tour').locator('.board-card-link').focus();
    await page.keyboard.press('Shift+F10');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('.board-card.is-selected').count(), 3, 'keyboard Deselect removes one');
    await selectionState(page, 'Desk tour', false);
    await page.screenshot({ path: `${out}/desktop-keyboard-selection.png` });
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.board-card.is-selected').count(), 0);
    for (const title of ['Morning routine', 'Autumn colours', 'Desk tour', 'Thank-you post']) await selectionState(page, title, false);
    assert.equal(page.url(), boardUrl, 'keyboard selection does not navigate');
    log('OK: keyboard selection, range, Deselect and Escape expose each card’s state');

    // Ctrl / Cmd toggle, Shift range, Esc clears; the bar shows only with a selection.
    assert(await page.locator('.board-bulk').isHidden());
    await card(page, 'Morning routine').click({ modifiers: ['Control'] });
    assert.equal(await page.locator('.board-card.is-selected').count(), 1);
    await selectionState(page, 'Morning routine', true);
    assert.equal((await page.locator('#selection-count').innerText()).trim(), '1 selected');
    await card(page, 'Thank-you post').click({ modifiers: ['Shift'] });
    // Board order: dated cards first, so Morning routine … Thank-you post are four cards in a row.
    assert.equal(await page.locator('.board-card.is-selected').count(), 4, 'Shift selects Morning routine … Thank-you post');
    await card(page, 'Desk tour').click({ modifiers: ['Meta'] });
    assert.equal(await page.locator('.board-card.is-selected').count(), 3, 'Cmd removes one');
    await selectionState(page, 'Desk tour', false);
    assert.equal(page.url(), boardUrl, 'selection does not navigate');
    const barText = (await page.locator('.board-bulk').innerText()).replace(/\s+/g, ' ');
    assert.match(barText, /3 selected\s*Move\s*Approve\s*Trash\s*Cancel/);
    await page.screenshot({ path: `${out}/desktop-selection.png` });
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.board-card.is-selected').count(), 0);
    assert(await page.locator('.board-bulk').isHidden());

    // Right-click menu.
    await card(page, 'Autumn colours').click({ button: 'right' });
    assert(await page.locator('#card-action-menu').isVisible());
    assert.match(await page.locator('#card-action-menu').innerText(), /Open content[\s\S]*Select[\s\S]*Move to Script[\s\S]*Move to Trash/);
    await page.screenshot({ path: `${out}/desktop-context-menu.png` });
    await page.keyboard.press('Escape');
    assert(await page.locator('#card-action-menu').isHidden());

    // Mixed stages: dropping on the grabbed card's own stage still moves the other selected card.
    const requests = [];
    const recordAction = request => { if (request.method() === 'POST' && request.url().endsWith('/board/actions/')) requests.push(request.postDataJSON()); };
    page.on('request', recordAction);
    const mixedMove = async (movingTitle, grabbedTitle, target) => {
      requests.length = 0;
      await card(page, movingTitle).click({ modifiers: ['Control'] });
      await card(page, grabbedTitle).click({ modifiers: ['Control'] });
      assert.equal(await page.locator('.board-card.is-selected').count(), 2);
      const movingId = await card(page, movingTitle).getAttribute('data-post');
      await mouseDrag(page, card(page, grabbedTitle), column(page, target).locator('h2'), 12, async () => {
        assert.match(await column(page, target).getAttribute('class'), /is-drop-target/);
        assert.doesNotMatch(await column(page, target).getAttribute('class'), /is-drop-refused/);
        await page.screenshot({ path: `${out}/desktop-mixed-drag-${target}.png` });
      });
      await page.locator('#jrc-notices .jrc-toast').first().waitFor();
      assert.equal(await card(page, movingTitle).getAttribute('data-stage'), target);
      assert.equal(await card(page, grabbedTitle).getAttribute('data-stage'), target);
      assert.equal(requests.length, 1, 'one batch request');
      assert.deepEqual(requests[0].items.map(item => item.id), [movingId], 'only the card from a different stage is submitted');
      assert.equal(requests[0].stage, target);
      await page.locator('#jrc-notices .jrc-notice-close').last().click();
    };
    await mixedMove('Behind the lens', 'Old vs new logo', 'script');
    // All selected cards already in Script: no drop target and no request.
    requests.length = 0;
    await card(page, 'Behind the lens').click({ modifiers: ['Control'] });
    await card(page, 'Old vs new logo').click({ modifiers: ['Control'] });
    await mouseDrag(page, card(page, 'Old vs new logo'), column(page, 'script').locator('h2'), 12, async () => {
      assert.doesNotMatch(await column(page, 'script').getAttribute('class'), /is-drop-target/);
    });
    assert.equal(requests.length, 0, 'a group already in the target stage is unchanged');
    await page.keyboard.press('Escape');
    await mixedMove('Behind the lens', 'Plant care tips', 'idea');
    page.off('request', recordAction);
    log('OK: mixed-stage drag to Script and Idea; same-stage group sends no request');

    // Drag the whole card with the mouse: Idea → Script.
    await mouseDrag(page, card(page, 'Five studio rituals'), column(page, 'script').locator('h2'));
    await page.locator('#jrc-notices .jrc-toast').first().waitFor();
    log('after drag:', (await toastText(page)).replace(/\s+/g, ' '));
    assert.equal(await card(page, 'Five studio rituals').getAttribute('data-stage'), 'script');
    assert.match(await toastText(page), /Content moved to Script/);
    await page.screenshot({ path: `${out}/desktop-after-drag.png` });
    await page.locator('#jrc-notices .jrc-notice-close').last().click();

    // Refused drag names the reason (JRC-6): Intro video FORE waits for the team; Review → Idea.
    await mouseDrag(page, card(page, 'Intro video FORE'), column(page, 'idea').locator('h2'));
    await page.locator('#jrc-notices .jrc-toast[data-jrc-notice=error]').waitFor();
    const refusal = await toastText(page);
    assert.match(refusal, /Not changed: Intro video FORE/);
    assert.match(refusal, /It is waiting for approval by the team\. Approve it, or request changes on its Approval tab\./);
    assert.doesNotMatch(refusal, /Check your permissions/);
    await page.screenshot({ path: `${out}/desktop-drag-refused.png` });
    log('refusal:', refusal.replace(/\s+/g, ' '));
    await page.locator('#jrc-notices .jrc-notice-close').last().click();
    assert.equal(await card(page, 'Intro video FORE').getAttribute('data-stage'), 'review');

    // Trash two cards with the shared confirmation, then Undo brings back exactly those two.
    const before = await page.locator('.board-card').count();
    await card(page, 'Desk tour').click({ modifiers: ['Control'] });
    await card(page, 'Q&A teaser').click({ modifiers: ['Control'] });
    await page.locator('.board-bulk [data-bulk-trash]').click();
    const confirm = page.getByRole('dialog');
    await confirm.waitFor();
    assert.match(await confirm.innerText(), /Move 2 selected items to Trash\?/);
    await page.screenshot({ path: `${out}/desktop-trash-confirm.png` });
    await confirm.getByRole('button', { name: 'Move to Trash' }).click();
    await page.locator('#jrc-notices .jrc-toast', { hasText: '2 items moved to Trash' }).waitFor();
    assert.equal(await page.locator('.board-card').count(), before - 2);
    assert.equal(await card(page, 'Desk tour').count(), 0);
    await page.screenshot({ path: `${out}/desktop-trash-undo.png` });
    await page.locator('#jrc-notices .board-undo').click();
    await page.waitForLoadState('networkidle');
    await page.locator('#jrc-notices .jrc-toast', { hasText: '2 items restored from Trash' }).waitFor();
    assert.equal(await page.locator('.board-card').count(), before);
    assert.equal(await card(page, 'Desk tour').count(), 1);
    await page.locator('#jrc-notices .jrc-notice-close').last().click();

    // One search field: filters titles while typing; Find more searches everywhere.
    await page.locator('#quick-search').fill('glaze');
    assert.equal(await page.locator('.board-card:visible').count(), 1);
    await page.locator('#quick-search').fill('');
    assert.equal(await page.locator('.board-card:visible').count(), before);
    await page.locator('#quick-search').fill('market');
    await page.getByRole('button', { name: 'Find more' }).click();
    await page.waitForURL(/q=market/);
    assert.match(await page.locator('[data-board-search-result]').innerText(), /Found 1 item for “market”/);
    await page.screenshot({ path: `${out}/desktop-find-more.png` });
    await page.goto(boardUrl, { waitUntil: 'networkidle' });

    // "+ New": the window with folded live tabs; Create keeps the page and announces the content.
    await page.evaluate(() => { window.__sameDocument = true; });
    await page.locator('.board-bar [data-open-new-content]').click();
    const windowDialog = page.locator('#jrc-new-content');
    await windowDialog.waitFor();
    assert(await windowDialog.locator('#new-content-panel-concept').isHidden());
    await windowDialog.getByLabel('Title').fill('Window made this');
    await windowDialog.getByLabel('Test YouTube · Shorts').check();
    await windowDialog.getByRole('button', { name: /Concept/ }).click();
    assert(await windowDialog.locator('#new-content-panel-concept').isVisible());
    await windowDialog.locator('#new-content-dialog-concept').fill('A concept typed in the window');
    await windowDialog.getByRole('button', { name: /Shotlist/ }).click();
    assert(await windowDialog.locator('#new-content-panel-concept').isHidden());
    await windowDialog.locator('#new-content-dialog-shotlist').fill('Wide shot\nClose-up');
    await page.screenshot({ path: `${out}/desktop-new-window.png` });
    await windowDialog.getByRole('button', { name: 'Create content' }).click();
    await page.locator('#jrc-notices .jrc-toast', { hasText: 'New content created:' }).waitFor();
    assert.equal(await page.locator('#jrc-notices .jrc-toast a', { hasText: 'Window made this' }).count(), 1);
    assert.equal(await page.evaluate(() => window.__sameDocument), true, 'the page stayed, no reload');
    assert.equal(await card(page, 'Window made this').getAttribute('data-stage'), 'idea');
    await page.screenshot({ path: `${out}/desktop-new-created.png` });
    // "+" in a column opens the full page in that stage.
    await column(page, 'shooting').getByRole('link', { name: 'New content in Shooting' }).click();
    await page.waitForURL(/new\/\?stage=shooting/);
    assert.equal(await page.locator('#new-content-stage').inputValue(), 'shooting');

    // Empty board: the first card from the window can be selected and acted on at once.
    const first = await firstCardOnEmptyBoard(page, 'First on an empty board', false);
    await first.click({ modifiers: ['Control'] });
    await selectionState(page, 'First on an empty board', true);
    assert(await page.locator('.board-bulk').isVisible(), 'the action bar appears for a card added in place');
    assert.equal((await page.locator('#selection-count').innerText()).trim(), '1 selected');
    assert(await page.locator('.board-bulk [data-bulk-move]').isVisible() && await page.locator('.board-bulk [data-bulk-trash]').isVisible());
    assert(await page.locator('.board-bulk [data-bulk-approve]').isHidden(), 'Approve only for cards that can be approved');
    await page.screenshot({ path: `${out}/desktop-empty-board-first-card.png` });
    await page.locator('.board-bulk [data-bulk-move]').click();
    await page.locator('#board-action-dialog').waitFor();
    await page.locator('#cancel-board-action').click();
    await page.locator('.board-bulk').getByRole('button', { name: 'Cancel' }).click();
    assert.equal(await page.locator('.board-card.is-selected').count(), 0);
    await selectionState(page, 'First on an empty board', false);
    assert(await page.locator('.board-bulk').isHidden());
    await first.click({ modifiers: ['Control'] });
    await page.locator('.board-bulk [data-bulk-trash]').click();
    await page.getByRole('dialog').getByRole('button', { name: 'Move to Trash' }).click();
    await page.locator('#jrc-notices .jrc-toast', { hasText: '1 item moved to Trash' }).waitFor();
    assert.equal(await page.locator('.board-card').count(), 0);
    assert(await page.locator('.board-bulk').isHidden());
    await desktopContext.close();

    // Viewer: drag explained, no bar, no "+".
    const { context: viewerContext, page: viewer } = await session('viewer', { width: 1440, height: 900 });
    assert.equal(await viewer.locator('.board-column-add, [data-open-new-content], .board-card[data-selectable="1"]').count(), 0);
    await card(viewer, 'Morning routine').click({ modifiers: ['Control'] });
    assert(await viewer.locator('.board-bulk').isHidden(), 'nothing to select for a viewer');
    await mouseDrag(viewer, card(viewer, 'Morning routine'), column(viewer, 'script').locator('h2'));
    await viewer.locator('#jrc-notices .jrc-toast[data-jrc-notice=error]').waitFor();
    assert.match(await toastText(viewer), /Your role \(viewer\) can view content but not change it/);
    await viewer.screenshot({ path: `${out}/desktop-viewer-refused.png` });
    await viewerContext.close();

    // ---- Phone 390×844: swipe scrolls, hold selects, tap adds, held finger drags ----
    const { context: phone, page: mobile } = await session('owner', { width: 390, height: 844 }, { isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
    const cdp = await phone.newCDPSession(mobile);
    const scroller = () => mobile.evaluate(() => { const grid = document.querySelector('.board-grid'); for (let n = grid.parentElement; n; n = n.parentElement) { if (n.scrollHeight > n.clientHeight && /(auto|scroll)/.test(getComputedStyle(n).overflowY)) return n.scrollTop; } return document.scrollingElement.scrollTop; });
    const start = await scroller();
    const swipeFrom = center(await card(mobile, 'Autumn colours').boundingBox());
    await touch(mobile, cdp, line(swipeFrom, { x: swipeFrom.x, y: swipeFrom.y - 300 }, 12), { stepMs: 12 });
    await pause(400);
    assert((await scroller()) > start + 100, 'a quick swipe over a card scrolls the board');
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 0, 'a swipe selects nothing');
    assert.equal(mobile.url(), boardUrl);
    // Hold selects and shows the bar at the bottom; taps add and remove.
    const held = card(mobile, 'Packing orders');
    await held.scrollIntoViewIfNeeded();
    const heldPoint = center(await held.boundingBox());
    await touch(mobile, cdp, [heldPoint], { hold: 700 });
    await pause(150);
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 1);
    assert.equal(mobile.url(), boardUrl, 'holding does not open the card');
    await selectionState(mobile, 'Packing orders', true);
    const barBox = await mobile.locator('.board-bulk').boundingBox();
    assert(barBox.y + barBox.height <= 844 && barBox.y > 844 - 160, 'action bar at the bottom');
    await card(mobile, 'Studio playlist').tap();
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 2);
    await selectionState(mobile, 'Studio playlist', true);
    await card(mobile, 'Studio playlist').tap();
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 1);
    await selectionState(mobile, 'Studio playlist', false);
    assert.equal(mobile.url(), boardUrl, 'taps in selection mode do not open cards');
    await mobile.screenshot({ path: `${out}/mobile-selection.png` });
    await mobile.locator('.board-bulk').getByRole('button', { name: 'Cancel' }).click();
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 0);
    await selectionState(mobile, 'Packing orders', false);
    // Held finger drags: Script → Idea (the Idea column end is just above Script on a phone).
    const dragged = card(mobile, 'Studio playlist');
    await column(mobile, 'script').locator('h2').scrollIntoViewIfNeeded();
    const from = center(await dragged.boundingBox());
    const target = await column(mobile, 'idea').locator('.board-card').last().boundingBox();
    const to = { x: target.x + target.width / 2, y: Math.max(target.y + target.height / 2, 120) };
    await touch(mobile, cdp, line(from, to, 16), { hold: 650, stepMs: 25 });
    await mobile.locator('#jrc-notices .jrc-toast').first().waitFor();
    log('after touch drag:', (await toastText(mobile)).replace(/\s+/g, ' '));
    assert.equal(await card(mobile, 'Studio playlist').getAttribute('data-stage'), 'idea');
    assert.match(await toastText(mobile), /Content moved to Idea/);
    await mobile.screenshot({ path: `${out}/mobile-after-drag.png` });
    // Empty board on a phone: create, hold to select, the bar offers the actions, Cancel clears.
    const firstOnPhone = await firstCardOnEmptyBoard(mobile, 'First on a phone', true);
    await firstOnPhone.scrollIntoViewIfNeeded();
    await touch(mobile, cdp, [center(await firstOnPhone.boundingBox())], { hold: 700 });
    await pause(150);
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 1);
    assert(await mobile.locator('.board-bulk').isVisible());
    await selectionState(mobile, 'First on a phone', true);
    assert(await mobile.locator('.board-bulk [data-bulk-move]').isVisible() && await mobile.locator('.board-bulk [data-bulk-trash]').isVisible());
    await mobile.screenshot({ path: `${out}/mobile-empty-board-first-card.png` });
    await mobile.locator('.board-bulk').getByRole('button', { name: 'Cancel' }).tap();
    assert.equal(await mobile.locator('.board-card.is-selected').count(), 0);
    await selectionState(mobile, 'First on a phone', false);
    assert(await mobile.locator('.board-bulk').isHidden());
    await mobile.goto(boardUrl, { waitUntil: 'networkidle' });
    // The New window on a phone.
    await mobile.locator('.board-bar [data-open-new-content]').tap();
    await mobile.locator('#jrc-new-content').waitFor();
    await mobile.screenshot({ path: `${out}/mobile-new-window.png` });
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'no sideways scrolling');
    await phone.close();

    assert.deepEqual(errors, [], 'no page errors');
    log('OK: all board checks passed');
  } finally {
    await browser.close();
    relay.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
