// Run in jrc-dev: timeout 120s node --max-old-space-size=2048 scripts/P2-B57/test-mixed-ready-drop.cjs
const { chromium, expect } = require('/opt/jrc-tools/node_modules/playwright/test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');

const root = '/workspace/brightbean/apps';
const scripts = [
  'jrc_ui/static/jrc_ui/card-selection.js',
  'jrc_production/static/jrc_production/stage-move.js',
  'jrc_production/static/jrc_production/board.js',
].map(path => readFileSync(`${root}/${path}`, 'utf8'));
const card = (id, stage, attrs) => `<article class="board-card" data-post="${id}" data-stage="${stage}"
  data-selectable="1" ${attrs}><a class="board-card-link" href="/content/"><h3>${id}</h3></a></article>`;
const column = (stage, cards = '') => `<section class="board-column" data-stage="${stage}">
  <span data-stage-count></span><div class="board-cards">${cards}</div></section>`;
const html = `<!doctype html><style>
    .board-grid { display: flex; gap: 20px; }
    .board-column { width: 180px; height: 200px; }
    .board-drag-ghost { position: fixed; pointer-events: none; }
  </style><main data-board-actions="/actions/">
    <input id="quick-search"><select id="mobile-stage"></select>
    <p id="board-no-results" hidden></p><div id="card-action-menu" hidden></div>
    <div class="board-grid">
      ${column('review', card('Waiting', 'review', 'data-waiting-for-approval="1" data-drop-ready="1"'))}
      ${column('approved', card('Approved', 'approved', 'data-moves="ready"'))}
      ${column('ready')}
    </div>
  </main><dialog id="board-action-dialog"><form id="board-action-form">
    <h2 id="board-action-title"></h2><p id="board-action-hint"></p>
    <select id="action-stage"><option value="ready">Ready to publish</option></select>
    <div id="action-date-wrap"><input id="action-date" type="datetime-local"></div>
    <div id="action-comment-wrap"><textarea id="action-comment"></textarea></div>
    <button type="button" id="cancel-board-action">Cancel</button><button>Confirm</button>
  </form></dialog>`;

async function check(browser, approve, schedule) {
  const page = await browser.newPage();
  page.setDefaultTimeout(7500);
  const calls = [];
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('http://jrc-proxy:8080/**', route => {
    if (route.request().method() === 'GET') return route.fulfill({ contentType: 'text/html', body: html });
    const request = route.request().postDataJSON();
    calls.push(request);
    return route.fulfill({ json: { results: request.items.map(({ id }) => ({
      id, ok: true, count: 1, drop_token: 'approval-token', changed: request.action !== 'preview_drop',
    })) } });
  });
  try {
    await page.goto('http://jrc-proxy:8080/board/');
    await page.evaluate(accept => {
      window.jrcUI = {
        confirm: question => {
          document.body.dataset.question = question;
          return Promise.resolve(accept);
        },
        refresh() {},
      };
    }, approve);
    for (const content of scripts) await page.addScriptTag({ content });
    for (const card of ['Waiting', 'Approved']) {
      await page.locator(`[data-post="${card}"] a`).click({ modifiers: ['Control'] });
    }
    const from = await page.locator('[data-post="Waiting"]').boundingBox();
    const to = await page.locator('[data-stage="ready"]').boundingBox();
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
    await page.mouse.down();
    await page.mouse.move(to.x + to.width / 2, to.y + 70, { steps: 12 });
    await page.mouse.up();

    await expect(page.locator('body')).toHaveAttribute('data-question', 'Approve 1 output waiting for review?');
    const dialog = page.locator('#board-action-dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog.locator('#board-action-title')).toHaveText('Move content · 1 item');
    const date = '2035-05-11T18:00';
    const reload = page.waitForRequest(request => request.isNavigationRequest());
    if (schedule) {
      await dialog.locator('#action-date').fill(date);
      await dialog.getByRole('button', { name: 'Confirm' }).click();
    } else {
      await dialog.getByRole('button', { name: 'Cancel' }).click();
    }
    await reload;
    assert.deepEqual(calls.map(({ action, items }) => [action, items.map(item => item.id)]), [
      ['preview_drop', ['Waiting']],
      ...(approve ? [['drop', ['Waiting']]] : []),
      ...(schedule ? [['move', ['Approved']]] : []),
    ]);
    if (approve) assert.equal(calls[1].items[0].token, 'approval-token');
    if (schedule) assert.equal(calls.at(-1).scheduled_at, date);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    await check(browser, true, true);
    await check(browser, true, false);
    await check(browser, false, true);
    console.log('PASS: mixed Ready drop handles approval and scheduling independently');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
