// P2-B30: owner/admin organizace bez členství otevře klienta a schválí za klienta (desktop 1440×900, mobil 390×844).
// Jen Docker jrc-p2b30; run-browser.sh omezuje paměť a dobu běhu. Data jsou vymyšlená (seed v průběhu bloku).
process.env.LANG = process.env.LC_ALL = 'C.UTF-8';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('/opt/jrc-tools/node_modules/playwright');
assert.equal(process.env.JRC_PROJECT, 'jrc-p2b30');
const origin = 'http://127.0.0.1:13930', base = origin + '/jrc';
const shots = 'ops/screenshoty/kolo2/P2-B30';
const creds = JSON.parse(fs.readFileSync('/live/creds.json'));
const fx = JSON.parse(fs.readFileSync('/live/fixture.json'));
const detail = (title, tab) => `${base}/workspace/${fx.ella}/content/${fx.posts[title]}/?tab=${tab}`;
const errors = [];
const log = (...a) => console.log(...a);

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    async function session(role, width) {
      const mobile = width === 390;
      const context = await browser.newContext({ viewport: { width, height: mobile ? 844 : 900 }, isMobile: mobile, hasTouch: mobile });
      await context.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
      const page = await context.newPage();
      page.setDefaultTimeout(30000); page.setDefaultNavigationTimeout(90000);
      page.on('pageerror', e => errors.push(`${role}/${width}: ${e.message}`));
      await page.goto(`${base}/accounts/login/`);
      await page.fill('input[name=login]', creds[role].email);
      await page.fill('input[name=password]', creds[role].password);
      await Promise.all([page.waitForLoadState('networkidle'), page.locator('form button[type=submit]').first().click()]);
      assert.ok(!page.url().includes('/accounts/login/'), `${role} přihlášení`);
      return { page, context };
    }
    const shot = async (page, name) => {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), name + ' přetéká do šířky');
      await page.screenshot({ path: `${shots}/${name}.png` });
      log('snímek', name);
    };

    // 1) Admin bez členství, desktop: přepínač klientů, nástěnka klienta, detail, schválení za klienta, historie, hromadně.
    {
      const { page, context } = await session('admin', 1440);
      await page.goto(`${base}/board/?client=${fx.ella}`);
      const board = await page.locator('body').innerText();
      assert.ok(board.includes('Jarní reel – detail') && board.includes('Hromadně A'), 'nástěnka Elly');
      assert.ok(!board.includes('Tajný cizí obsah'), 'cizí organizace na nástěnce');
      await shot(page, 'desktop-01-admin-nastenka-ella');
      await page.goto(detail('Jarní reel – detail', 'approval'));
      const button = page.getByRole('button', { name: 'Approve on behalf of the client' });
      await button.waitFor();
      assert.equal(await page.getByRole('button', { name: 'Request changes' }).count(), 0);
      await shot(page, 'desktop-02-admin-approval-za-klienta');
      await Promise.all([page.waitForNavigation(), button.click()]);
      await page.getByText('Approved on behalf of the client.').first().waitFor();
      assert.ok((await page.locator('body').innerText()).includes('Approved on behalf of the client.'));
      await shot(page, 'desktop-03-admin-schvaleno');
      await page.goto(detail('Jarní reel – detail', 'history'));
      assert.ok((await page.locator('body').innerText()).includes('Approved by Adam Admin on behalf of the client'));
      await shot(page, 'desktop-04-historie');
      // Hromadně na nástěnce: oba zbývající obsahy na kroku klienta.
      await page.goto(`${base}/board/?client=${fx.ella}`);
      for (const title of ['Hromadně A', 'Hromadně B']) await page.getByLabel(`Select ${title}`).check();
      await page.locator('[data-bulk-approve]').click();
      await page.locator('#board-action-dialog').waitFor({ state: 'visible' });
      await shot(page, 'desktop-05-hromadne-dialog');
      const done = page.waitForResponse(r => r.url().includes('/board/actions/') && r.request().method() === 'POST');
      await page.locator('#board-action-form button[type=submit]').click();
      assert.equal((await done).status(), 200);
      await page.waitForLoadState('networkidle');
      await page.waitForTimeout(1500);
      for (const title of ['Hromadně A', 'Hromadně B']) {
        assert.equal(await page.locator(`article.board-card[data-post="${fx.posts[title]}"]`).getAttribute('data-stage'), 'approved', title);
      }
      await shot(page, 'desktop-06-hromadne-hotovo');
      // Cizí organizace: 404.
      assert.equal((await page.goto(`${base}/workspace/${fx.foreign}/content/${fx.posts['Tajný cizí obsah']}/`)).status(), 404);
      assert.equal((await page.goto(`${base}/board/?client=${fx.foreign}`)).status(), 404);
      await context.close();
    }

    // 2) Admin bez členství, mobil: otevře klienta a schválí za klienta.
    {
      const { page, context } = await session('admin', 390);
      await page.goto(`${base}/board/?client=${fx.ella}`);
      await shot(page, 'mobil-01-admin-nastenka-ella');
      await page.goto(detail('Mobilní schválení', 'approval'));
      const button = page.getByRole('button', { name: 'Approve on behalf of the client' });
      await button.scrollIntoViewIfNeeded();
      await shot(page, 'mobil-02-admin-approval-za-klienta');
      await Promise.all([page.waitForNavigation(), button.click()]);
      await page.getByText('Approved on behalf of the client.').first().waitFor();
      assert.ok((await page.locator('body').innerText()).includes('Approved on behalf of the client.'));
      await shot(page, 'mobil-03-admin-schvaleno');
      await page.goto(detail('Mobilní schválení', 'history'));
      assert.ok((await page.locator('body').innerText()).includes('Approved by Adam Admin on behalf of the client'));
      await shot(page, 'mobil-04-historie');
      await context.close();
    }

    // 3) Owner organizace bez členství: Members ukáže plný přístup, ne členství; tým vidí rozhodnutí v detailu.
    {
      const { page, context } = await session('owner', 1440);
      await page.goto(`${base}/members/`);
      const text = await page.locator('body').innerText();
      assert.ok(text.includes('Full access to every workspace of the organization (as admin)'));
      assert.ok(text.includes('Full access to every workspace of the organization (as owner)'));
      await shot(page, 'desktop-07-owner-members');
      await page.goto(detail('Jarní reel – detail', 'approval'));
      assert.ok((await page.locator('body').innerText()).includes('by Adam Admin on behalf of the client'));
      await shot(page, 'desktop-08-owner-posledni-rozhodnuti');
      await context.close();
    }

    // 4) Běžný člen organizace (editor jen v Elle): jiný klient 404, krok klienta neschválí.
    {
      const { page, context } = await session('member', 1440);
      assert.equal((await page.goto(`${base}/board/?client=${fx.bruno}`)).status(), 404);
      assert.equal((await page.goto(`${base}/workspace/${fx.foreign}/content/${fx.posts['Tajný cizí obsah']}/`)).status(), 404);
      await page.goto(detail('Jarní reel – detail', 'approval'));
      assert.equal(await page.getByRole('button', { name: /Approve/ }).count(), 0);
      await shot(page, 'desktop-09-clen-bez-schvaleni');
      await context.close();
    }
    assert.deepEqual(errors, []);
    log('PRŮCHOD OK');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
