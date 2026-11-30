const assert = require('node:assert/strict')
const fs = require('node:fs')
const net = require('node:net')
const { chromium } = require('/opt/jrc-tools/node_modules/playwright-core')

const fixture = JSON.parse(fs.readFileSync('/fixture/fixture.json', 'utf8'))
const base = 'http://127.0.0.1:13950/jrc'
const desktop = { width: 1440, height: 900 }
const mobile = { width: 390, height: 844 }
const editor = '#script-editor .tiptap'
const trigger = '[data-palette="text"]'
const palette = '[data-palette-content="text"]'
const slot = '[data-custom-slot]'
const hex = '[data-custom-hex]'
const apply = '[data-custom-apply]'
const scriptEndpoint = '**/script/'
const colors = ['#e11d48', '#0ea5e9', '#16a34a', '#f59e0b', '#8b5cf6', '#14b8a6', '#111827']

function forward() {
  const server = net.createServer(client => {
    const upstream = net.connect(8080, 'jrc-proxy')
    client.pipe(upstream).pipe(client)
    client.on('error', () => upstream.destroy())
    upstream.on('error', () => client.destroy())
  })
  return new Promise((resolve, reject) => {
    server.on('error', reject)
    server.listen(13950, '127.0.0.1', () => resolve(server))
  })
}

async function login(browser, role, viewport) {
  const page = await browser.newPage({ viewport, isMobile: viewport === mobile, hasTouch: viewport === mobile })
  page.setDefaultTimeout(7000)
  await page.goto(base + '/accounts/login/')
  await page.locator('input[name=login]').fill(fixture.credentials[role].email)
  await page.locator('input[name=password]').fill(fixture.credentials[role].password)
  await Promise.all([page.waitForNavigation(), page.locator('button[type=submit]').click()])
  return page
}

async function openScript(page, workspace = 'violet') {
  await page.goto(base + fixture.posts[workspace] + '?tab=script')
  await page.locator(trigger).waitFor()
}

async function openPalette(page) {
  if (!(await page.locator(palette).isVisible())) await page.locator(trigger).click()
}

async function openForm(page, color) {
  await openPalette(page)
  if (!(await page.locator(hex).isVisible())) await page.locator('[data-custom-open]').click()
  await page.locator(hex).fill(color)
  await checkBounds(page)
}

async function addColor(page, color) {
  await openForm(page, color)
  await page.locator(apply).click()
  await page.locator(slot + '[data-color="' + color + '"]').waitFor({ state: 'attached' })
  await page.locator(palette).waitFor({ state: 'hidden' })
}

function slotColors(page) {
  return page.locator(slot).evaluateAll(buttons => buttons.map(button => button.dataset.color || null))
}

async function selectWord(page, word = 'Alpha') {
  const range = word === 'Alpha' ? { from: 1, to: 6 } : { from: 7, to: 11 }
  await page.locator(editor).evaluate((element, positions) => {
    element.editor.view.focus()
    element.editor.commands.setTextSelection(positions)
  }, range)
  assert.equal(await page.evaluate(() => window.getSelection().toString()), word)
}

async function holdCustomResponse(page) {
  const requested = Promise.withResolvers()
  const released = Promise.withResolvers()
  let requests = 0
  const handler = async route => {
    if (route.request().postDataJSON()?.action !== 'custom_color') return route.continue()
    requests += 1
    requested.resolve()
    await released.promise
    await route.continue()
  }
  await page.route(scriptEndpoint, handler)
  return {
    requested: requested.promise,
    async release() {
      const response = page.waitForResponse(item => item.url().endsWith('/script/') &&
        item.request().postDataJSON()?.action === 'custom_color')
      released.resolve()
      assert.equal((await response).status(), 200)
      await page.unroute(scriptEndpoint, handler)
      assert.equal(requests, 1, 'one custom color request while Apply is pending')
    },
  }
}

async function checkFrame(page, color, swatch, accent, screenshot) {
  await openPalette(page)
  const info = await page.locator(slot + '[data-color="' + color + '"]').evaluate(button => {
    const css = getComputedStyle(button)
    return [button.getAttribute('aria-pressed'), css.backgroundColor, css.borderColor, css.boxShadow,
      getComputedStyle(button, '::after').content]
  })
  assert.deepEqual(info.slice(0, 3), ['true', swatch, accent])
  assert.match(info[3], /rgb\(87, 83, 78\)/)
  assert.match(info[4], /✓/)
  await page.screenshot({ path: '/shots/' + screenshot + '.png' })
}

async function checkReader(browser, role, viewport, stored) {
  const page = await login(browser, role, viewport)
  try {
    await openScript(page)
    await page.getByRole('button', { name: 'Custom colors', exact: true }).click()
    assert.deepEqual(await slotColors(page), stored)
    assert.equal(await page.locator(slot + ':disabled').count(), 6)
    assert.equal(await page.locator('[data-custom-open]').isVisible(), false)
    assert.equal(await page.locator('[data-command="bold"]').isVisible(), false)
    assert.equal(await page.locator(slot).first().evaluate(button => getComputedStyle(button).opacity), '1')
    await page.screenshot({ path: '/shots/B-' + role + '-palette.png' })
    console.log('OK: shared read-only palette for ' + role)
  } finally {
    await page.close()
  }
}

async function checkBounds(page) {
  await page.waitForFunction(selector => {
    const { left, top, right, bottom } = document.querySelector(selector).getBoundingClientRect()
    return left >= 7 && top >= 7 && right <= innerWidth - 7 && bottom <= innerHeight - 7
  }, palette)
}

async function run(browser) {
  const owner = await login(browser, 'owner', desktop)
  await openScript(owner)
  await openPalette(owner)
  assert.deepEqual(await slotColors(owner), Array(6).fill(null))
  for (const color of colors.slice(0, 6)) {
    await selectWord(owner)
    await addColor(owner, color)
  }
  assert.deepEqual(await slotColors(owner), colors.slice(0, 6))
  await selectWord(owner)
  const stored = [colors[6], ...colors.slice(1, 6)]
  const selectionSave = await holdCustomResponse(owner)
  await openForm(owner, colors[6])
  await owner.locator(apply).click()
  await selectionSave.requested
  assert.equal(await owner.locator(apply).getAttribute('aria-disabled'), 'true')
  await owner.locator(hex).press('Enter')
  await selectWord(owner, 'Beta')
  await selectionSave.release()
  const marked = owner.locator(editor + ' [data-jrc-text-color="' + colors[6] + '"]')
  await marked.waitFor()
  assert.equal(await marked.textContent(), 'Alpha')
  assert.equal(await owner.evaluate(() => window.getSelection().toString()), 'Beta')
  assert.deepEqual(await slotColors(owner), stored)
  console.log('OK: seven colors, oldest replaced, one request and original selection preserved')

  await selectWord(owner)
  await checkFrame(owner, colors[6], 'rgb(17, 24, 39)', 'rgb(126, 34, 206)', 'B-desktop-violet')
  await owner.waitForFunction(() => document.querySelector('#script-status').textContent.includes('Saved'))
  await checkReader(browser, 'client', desktop, stored)
  await checkReader(browser, 'viewer', mobile, stored)

  const focused = owner.locator(slot + '[data-custom-slot="2"]')
  await focused.focus()
  await focused.evaluate(button => { window.focusedColorSlot = button })
  const replacement = '#4a5772'
  const status = await owner.evaluate(async color => {
    const panel = document.querySelector('#script-panel')
    const token = panel.querySelector('[name=csrfmiddlewaretoken]').value
    const response = await fetch(panel.dataset.url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
      body: JSON.stringify({ action: 'custom_color', color }),
    })
    return response.status
  }, replacement)
  assert.equal(status, 200)
  await owner.waitForFunction(color => document.querySelector('[data-custom-slot="2"]').dataset.color === color,
    replacement, { timeout: 20000 })
  assert.equal(await focused.evaluate(button => button === window.focusedColorSlot && document.activeElement === button), true)
  console.log('OK: keyboard focus survives replacement of a slot during palette refresh')

  const versionColor = '#925d6b'
  const versionSave = await holdCustomResponse(owner)
  await selectWord(owner)
  await openForm(owner, versionColor)
  await owner.locator(apply).click()
  await versionSave.requested
  await owner.getByRole('button', { name: /^V1 / }).click()
  await owner.locator('#script-latest').waitFor()
  await versionSave.release()
  await openPalette(owner)
  await owner.locator(slot + '[data-color="' + versionColor + '"]').waitFor()
  assert.equal(await owner.locator(editor).textContent(), 'Older text')
  assert.equal(await owner.locator(editor + ' [data-jrc-text-color]').count(), 0)
  await owner.locator('#script-latest').click()
  await owner.locator(editor + '[contenteditable="true"]').waitFor()
  assert.equal(await marked.textContent(), 'Alpha')

  const tabColor = '#597b31'
  const tabSave = await holdCustomResponse(owner)
  await selectWord(owner)
  await openForm(owner, tabColor)
  await owner.locator(apply).click()
  await tabSave.requested
  await owner.locator('[data-tab-link="concept"]').click()
  await owner.locator('#script-panel[data-noun="concept"] ' + editor + '[contenteditable="true"]').waitFor()
  await tabSave.release()
  assert.equal(await owner.locator(editor + ' [data-jrc-text-color]').count(), 0)
  await openScript(owner)
  assert.equal(await marked.textContent(), 'Alpha')
  assert.ok((await slotColors(owner)).includes(tabColor))
  console.log('OK: a response arriving after a version or tab switch only updates the workspace palette')

  for (const [workspace, accent] of [['yellow', 'rgb(234, 179, 8)'], ['white', 'rgb(255, 255, 255)']]) {
    await openScript(owner, workspace)
    assert.deepEqual(await slotColors(owner), Array(6).fill(null))
    await selectWord(owner)
    await addColor(owner, '#d946ef')
    await checkFrame(owner, '#d946ef', 'rgb(217, 70, 239)', accent, 'B-desktop-' + workspace)
  }
  console.log('OK: isolated workspaces and unchanged swatches with violet, yellow and white accents')

  const phone = await login(browser, 'owner', mobile)
  await openScript(phone)
  await openForm(phone, '#782050')
  await checkBounds(phone)
  await phone.screenshot({ path: '/shots/B-mobile-custom-form.png' })
  await phone.setViewportSize({ width: 390, height: 260 })
  await checkBounds(phone)
  assert.equal(await phone.locator(palette).evaluate(element => element.scrollHeight > element.clientHeight), true)
  await phone.locator(apply).click()
  await phone.locator(palette).waitFor({ state: 'hidden' })
  assert.ok((await slotColors(phone)).includes('#782050'))
  console.log('OK: mobile form fits and Apply is reachable by scrolling in a short viewport')
}

;(async () => {
  const server = await forward()
  try {
    const chrome = fs.readdirSync('/opt/playwright-browsers').find(dir => /^chromium-\d+$/.test(dir))
    const browser = await chromium.launch({
      executablePath: '/opt/playwright-browsers/' + chrome + '/chrome-linux64/chrome',
      args: ['--no-sandbox'],
    })
    try { await run(browser) } finally { await browser.close() }
  } finally {
    server.close()
  }
})().catch(error => { console.error(error); process.exitCode = 1 })
