// Run in the jrc-p2b66 ingress network with freshly seeded JSON from seed-heading-regressions.py on stdin.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const net = require('node:net')
const { after, before, test } = require('node:test')
const { chromium } = require('/opt/jrc-tools/node_modules/playwright-core')

const seed = JSON.parse(fs.readFileSync(0, 'utf8'))
const origin = 'http://127.0.0.1:13966'
const editor = '#script-editor .tiptap'
const formatMenu = '#script-format-choices'
let browser, server

before(async () => {
  server = net.createServer(client => {
    const upstream = net.connect(8080, 'jrc-proxy')
    client.pipe(upstream).pipe(client)
    client.on('error', () => upstream.destroy())
    upstream.on('error', () => client.destroy())
  })
  await new Promise((resolve, reject) => {
    server.on('error', reject)
    server.listen(13966, '127.0.0.1', resolve)
  })
  browser = await chromium.launch({ executablePath: process.env.JRC_CHROMIUM, args: ['--no-sandbox'] })
})

after(async () => {
  await browser?.close()
  server?.close()
})

async function openScript(t, user, path, mobile = false) {
  assert.ok(path.startsWith('/jrc/'))
  const context = await browser.newContext({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 },
    isMobile: mobile, hasTouch: mobile, reducedMotion: 'reduce',
  })
  t.after(() => context.close())
  await context.route(/^https?:\/\/(?!127\.0\.0\.1:13966\/)/, route => route.abort())
  const page = await context.newPage()
  await page.clock.install()
  page.setDefaultTimeout(5000)
  await page.goto(`${origin}/jrc/accounts/login/`)
  await page.locator('input[name=login]').fill(user.email)
  await page.locator('input[name=password]').fill(user.password)
  await Promise.all([page.waitForNavigation(), page.locator('button[type=submit]').click()])
  await page.goto(`${origin}${path}?tab=script`)
  await page.locator(`${editor}[contenteditable=true] > p`).waitFor()
  return page
}

function scriptResponse(page, method) {
  return page.waitForResponse(response => response.request().method() === method &&
    new URL(response.url()).pathname.endsWith('/script/'))
}

function formatAttributes(page) {
  return page.locator(editor).evaluate(element => element.editor.getJSON().content
    .filter(node => node.type === 'heading').map(node => node.attrs))
}

test('choosing H2 again preserves every selected format heading and its link', async t => {
  const page = await openScript(t, seed.first, seed.sameLevel)
  const headings = page.locator(`${editor} > h2`)
  const expected = await formatAttributes(page)
  assert.equal(expected.length, 2)
  assert.ok(expected.every(heading => heading.level === 2 && heading.outputId && heading.outputLabel))
  await headings.evaluateAll(([first, last]) => {
    const model = first.closest('.tiptap').editor
    model.view.focus()
    model.commands.setTextSelection({
      from: model.view.posAtDOM(first, 0),
      to: model.view.posAtDOM(last, 0) + last.textContent.length,
    })
  })
  await page.locator('#script-heading-toggle').click()
  await page.locator('#script-heading-choices [data-heading-level="2"]').click()
  assert.deepEqual(await formatAttributes(page), expected)
  for (const { outputId } of expected) await page.locator(`#script-output-${outputId}`).waitFor()
  const contents = page.locator('#script-sections')
  const sidebar = await contents.boundingBox()
  assert.ok(sidebar.x + sidebar.width <= (await page.locator(editor).boundingBox()).x)
  await contents.locator('[data-heading-index]').first().click()
  assert.equal(await page.evaluate(() => document.activeElement.id), `script-output-${expected[0].outputId}`)
  assert.ok(await contents.isVisible())
})

test('mobile contents overlays the editor and closes from the toggle, outside and on a jump', async t => {
  const page = await openScript(t, seed.first, seed.sameLevel, true)
  const toggle = page.locator('#script-sections-toggle')
  const contents = page.locator('#script-sections')
  const headings = contents.locator('[data-heading-index]')
  const centerToolbar = () => page.locator('#script-toolbar').evaluate(element => element.scrollIntoView({ block: 'center' }))
  await contents.waitFor()
  await centerToolbar()
  const editorBox = () => page.locator(editor).boundingBox()
  const openBox = await editorBox()

  await toggle.tap()
  await contents.waitFor({ state: 'hidden' })
  assert.deepEqual(await editorBox(), openBox, 'closing the overlay must not move or resize the editor')
  await toggle.tap()
  await contents.waitFor()
  assert.deepEqual(await editorBox(), openBox, 'opening the overlay must not move or resize the editor')

  await contents.locator('#script-section-add').tap()
  const picker = page.locator(formatMenu)
  await picker.waitFor()
  assert.ok(await contents.isVisible())
  await page.keyboard.press('Escape')
  await picker.waitFor({ state: 'hidden' })
  assert.ok(await contents.isVisible())

  const overlay = await contents.boundingBox()
  await page.touchscreen.tap(overlay.x - 2, overlay.y + 10)
  await contents.waitFor({ state: 'hidden' })
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
  assert.deepEqual(await editorBox(), openBox)

  await toggle.tap()
  const target = `script-output-${(await formatAttributes(page))[1].outputId}`
  await headings.nth(1).tap()
  await contents.waitFor({ state: 'hidden' })
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
  assert.equal(await page.evaluate(() => document.activeElement.id), target)
  await centerToolbar()
  await toggle.tap()
  await contents.locator('[aria-current=location][data-heading-index="1"]').waitFor()
})

test('a concurrent save leaves the open format picker attached to the original cursor', async t => {
  const first = await openScript(t, seed.first, seed.concurrent)
  const second = await openScript(t, seed.second, seed.concurrent)
  const paragraph = `${editor} > p`
  await first.locator(paragraph).evaluate(element => {
    const model = element.closest('.tiptap').editor
    model.view.focus()
    model.commands.setTextSelection(model.view.posAtDOM(element, 0) + 'Beginning'.length)
  })
  await first.locator('#script-section-add').click()
  const choice = first.locator(`${formatMenu} [data-insert-output]`).first()
  await choice.waitFor()
  const id = await choice.getAttribute('data-insert-output')
  const label = await choice.innerText()

  await second.locator(paragraph).click()
  await second.keyboard.press('End')
  const remoteSave = scriptResponse(second, 'POST')
  await second.keyboard.insertText(' from the second editor')
  const remote = await (await remoteSave).json()
  assert.ok(remote.saved.changed)

  const poll = scriptResponse(first, 'GET')
  await first.clock.fastForward(15000)
  assert.equal((await (await poll).json()).latest, remote.latest)
  await first.locator(`#script-panel[data-comment-version="${remote.latest}"]`).waitFor()
  assert.equal(await first.locator(paragraph).innerText(), 'Beginning and end')
  await first.locator('#script-lock').waitFor()

  const localSave = scriptResponse(first, 'POST')
  await choice.click()
  const local = await (await localSave).json()
  assert.ok(local.saved.changed && local.saved.concurrent)
  assert.ok(local.versions.some(version => version.id === remote.latest))
  const [start, inserted, end] = local.shown.content.content.slice(2)
  assert.deepEqual([start, inserted, end].map(node => node.content[0].text), ['Beginning', label, ' and end'])
  assert.equal(inserted.attrs.outputId, id)
})
