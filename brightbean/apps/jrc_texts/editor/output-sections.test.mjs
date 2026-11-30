import assert from 'node:assert/strict'
import { test } from 'node:test'

import { syncOutputSections } from './output-sections.mjs'

const first = '00000000-0000-4000-8000-000000000001'
const second = '00000000-0000-4000-8000-000000000002'
const text = (type, value, attrs) => ({
  type, ...(attrs && { attrs }), content: [{ type: 'text', text: value }],
})
const values = content => content.map(block => block.content?.[0]?.text || '')

test('binds a legacy heading while it is unambiguous and keeps it when a second output is added', () => {
  const doc = {
    type: 'doc',
    content: [text('paragraph', 'General opening'), text('heading', 'Short form', { level: 2 }), text('paragraph', 'First take')],
  }
  const single = syncOutputSections(doc, [{ id: first, label: 'Reel', legacyLabel: 'Short form' }])
  const synced = syncOutputSections(single, [
    { id: first, label: 'Reel 1', legacyLabel: 'Short form' },
    { id: second, label: 'Reel 2', legacyLabel: 'Short form' },
  ]).content
  assert.deepEqual(values(synced), ['General opening', 'Reel 1', 'First take', 'Reel 2', ''])
  assert.deepEqual(synced.filter(block => block.type === 'heading').map(block => block.attrs.outputId), [first, second])
})

test('rename, remove and restore preserve the text of both output sections', () => {
  const doc = {
    type: 'doc',
    content: [
      text('heading', 'Reel 1', { level: 2, outputId: first }), text('paragraph', 'A'),
      text('heading', 'Reel 2', { level: 2, outputId: second }), text('paragraph', 'B'),
    ],
  }
  const renamed = syncOutputSections(doc, [{ id: first, label: 'Intro' }, { id: second, label: 'Long take (in Trash)' }])
  const removed = syncOutputSections(renamed, [{ id: first, label: 'Intro' }])
  assert.deepEqual(values(removed.content), ['Intro', 'A', 'Long take (removed)', 'B'])
  const restored = syncOutputSections(removed, [{ id: first, label: 'Intro' }, { id: second, label: 'Long take' }])
  assert.deepEqual(values(restored.content), ['Intro', 'A', 'Long take', 'B'])
})

test('binds the headings that came back from the API as Markdown', () => {
  const doc = {
    type: 'doc',
    content: [
      text('heading', 'Notes', { level: 1 }),
      text('heading', 'Reel 1', { level: 2 }), text('paragraph', 'First take'),
      text('heading', 'Reel 2', { level: 2 }), text('paragraph', 'Second take'),
    ],
  }
  const outputs = [{ id: first, label: 'Reel 1' }, { id: second, label: 'Reel 2' }]
  const synced = syncOutputSections(doc, outputs).content
  assert.deepEqual(values(synced), ['Notes', 'Reel 1', 'First take', 'Reel 2', 'Second take'])
  assert.equal(synced[1].attrs.outputId, first)
  assert.equal(synced[3].attrs.outputId, second)
})
