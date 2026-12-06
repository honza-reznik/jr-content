// Run in jrc-dev: timeout 120s node --max-old-space-size=2048 scripts/P2-B24/test-content-tabs.cjs
// Browser-level regressions for remote changes, autosave load and in-flight invalidation.
const { chromium } = require('/opt/jrc-tools/node_modules/playwright');
const { readFileSync } = require('node:fs');
const assert = require('node:assert/strict');
const source = readFileSync('/workspace/brightbean/apps/jrc_production/static/jrc_production/content-tabs.js', 'utf8');
const base = 'http://jrc-proxy:8080/content/';
const tabs = ['concept', 'script', 'shotlist', 'caption', 'video', 'content', 'approval', 'publish', 'history'];
(async () => {
    const browser = await chromium.launch({headless: true});
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const reads = [], errors = [];
    let revision = 1, held = null, release = null;
    page.on('pageerror', error => errors.push(String(error)));
    await page.clock.install();
    await page.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url());
        if (request.method() !== 'GET') return route.fulfill({json: {ok: true}});
        if (request.headers()['x-jrc-tab']) {
            const tab = url.searchParams.get('tab');
            reads.push(tab);
            const current = revision;
            if (tab === held) {
                held = null;
                await new Promise(resolve => { release = resolve; });
            }
            const json = ['concept', 'script'].includes(tab) ? `<div id="script-panel" data-url="${base}${tab}/"></div>` : '';
            const carousel = tab === 'content' ? '<div data-carousel></div>' : '';
            return route.fulfill({headers: {'X-JRC-Tab': tab}, contentType: 'text/html',
                body: `<section data-tab="${tab}">${tab} revision ${current}${json}${carousel}</section>`});
        }
        if (url.pathname !== '/content/') {
            reads.push(url.pathname);
            return route.fulfill({json: {can_edit: true, revision}});
        }
        return route.fulfill({contentType: 'text/html', body: `<!doctype html><div data-content-tabs>
            <button class="jrc-tabs-previous"></button><button class="jrc-tabs-next"></button>
            <div data-tabs-scroll>${tabs.map(tab => `<a data-tab-link="${tab}" href="?tab=${tab}">${tab}</a>`).join('')}</div>
            </div><div data-content-panel><section data-tab="concept">initial</section></div>`});
    });
    const show = tab => page.evaluate(url => window.jrcTabs.show(url), base + '?tab=' + tab);
    const text = () => page.locator('[data-content-panel]').innerText();
    try {
        await page.goto(base);
        await page.addScriptTag({content: source});
        await page.evaluate(() => window.jrcTabs.preload());
        const initial = reads.length;
        await show('history');
        assert.equal(reads.length, initial);
        revision = 2;
        await page.clock.fastForward(46000);
        assert.equal(await page.evaluate(url => window.jrcTabs.readJSON(url), base + 'concept/'), null);
        await show('concept');
        assert.match(await text(), /revision 2/);
        assert(reads.length > initial, 'expired HTML must be reread');
        await page.evaluate(() => window.jrcTabs.preload());
        await show('history');
        assert.match(await text(), /revision 2/);
        console.log('PASS: remote changes and JSON expire after 45 seconds');

        await show('concept');
        const beforeWrite = reads.length;
        revision = 3;
        await page.evaluate(url => fetch(url, {method: 'POST'}), base + 'concept/');
        await page.evaluate(() => window.jrcTabs.preload());
        await show('video');
        assert.equal(reads.length, beforeWrite, 'unaffected video remains cached');
        await page.clock.runFor(4000);
        await page.evaluate(url => fetch(url, {method: 'POST'}), base + 'concept/');
        await page.clock.runFor(7999);
        assert.equal(reads.length, beforeWrite, 'repeated autosaves postpone all background reads');
        await page.clock.runFor(2);
        await page.evaluate(() => window.jrcTabs.preload());
        assert.deepEqual([...new Set(reads.slice(beforeWrite))].sort(), ['/content/concept/', 'concept', 'history']);
        await show('concept');
        assert.match(await text(), /revision 3/);
        console.log('PASS: scoped autosave invalidation and eight-second idle window');

        // A read started before a mutation must never refill the cache with its old response.
        await page.evaluate(() => window.jrcTabs.invalidate());
        revision = 4; held = 'history';
        const pending = page.evaluate(() => window.jrcTabs.preload());
        await page.waitForFunction(() => true); // yield to route handlers
        const deadline = Date.now() + 10000;
        while (!release && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 10));
        assert(release, 'history request should be held');
        revision = 5;
        await page.evaluate(url => fetch(url, {method: 'POST'}), base + 'concept/');
        release(); await pending;
        await show('history');
        assert.match(await text(), /revision 5/);
        console.log('PASS: late background responses cannot resurrect stale panels');

        await page.clock.runFor(8001);
        await page.evaluate(() => window.jrcTabs.preload());
        revision = 6;
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await show('concept');
        assert.match(await text(), /revision 6/);
        console.log('PASS: returning focus invalidates cached permissions and text');
        // A cancelled HTMX beforeRequest has no afterRequest; it must not block warming.
        await page.evaluate(() => {
            window.jrcTabs.invalidate();
            document.dispatchEvent(new CustomEvent('htmx:beforeRequest', {detail: {requestConfig: {verb: 'post'}}}));
            return window.jrcTabs.preload();
        });
        assert(await page.evaluate(url => !!window.jrcTabs.readJSON(url), base + 'concept/'));
        const beforeHtmx = reads.length;
        await page.evaluate(() => document.dispatchEvent(new CustomEvent('htmx:beforeSend', {detail: {requestConfig: {verb: 'post'}}})));
        await page.clock.runFor(10000);
        await page.evaluate(() => window.jrcTabs.preload());
        assert.equal(reads.length, beforeHtmx, 'in-flight HTMX writes block speculation');
        await page.evaluate(() => document.dispatchEvent(new CustomEvent('htmx:afterRequest', {detail: {requestConfig: {verb: 'post'}}})));
        await page.clock.runFor(8001);
        await page.evaluate(() => window.jrcTabs.preload());
        assert(reads.length > beforeHtmx);
        console.log('PASS: cancelled and in-flight HTMX writes preserve the idle window');

        const undoMedia = () => page.evaluate(() => document.body.dispatchEvent(new CustomEvent('jrc:trash-changed', {
            bubbles: true, detail: {type: 'media', restored: true},
        })));
        const waitRevision = (tab, version) => page.getByText(`${tab} revision ${version}`, {exact: true}).waitFor();
        await page.locator('[data-tab-link=approval]').click();
        await waitRevision('approval', 6);
        revision = 7;
        await undoMedia();
        await waitRevision('approval', 7);
        await page.locator('[data-tab-link=content]').click();
        await waitRevision('content', 7);
        await page.locator('[data-carousel]').evaluate(root => { root.jrcMediaBusy = () => true; });
        const readsWhileBusy = reads.length;
        revision = 8;
        await undoMedia();
        await page.clock.runFor(500);
        assert.match(await text(), /content revision 7/);
        assert.equal(reads.length, readsWhileBusy);
        await page.locator('[data-carousel]').evaluate(root => {
            root.jrcMediaBusy = () => false;
            root.dispatchEvent(new CustomEvent('jrc:media-idle', {bubbles: true}));
        });
        await waitRevision('content', 8);
        console.log('PASS: media Undo refreshes Approval and waits for active Content uploads');
        assert.deepEqual(errors, []);
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
