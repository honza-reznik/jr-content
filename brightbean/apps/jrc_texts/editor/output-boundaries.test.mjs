import assert from 'node:assert/strict'
import test from 'node:test'
import { getSchema } from '@tiptap/core'
import { EditorState } from '@tiptap/pm/state'
import { editorExtensions } from './extensions.mjs'
import { preservesOutputBoundaries, syncOutputSections } from './output-sections.mjs'

const ids = ['12345678-0000-0000-0000-000000000001', '12345678-0000-0000-0000-000000000002']
const outputs = ids.map((id, i) => ({ id, label: `Reel ${i + 1}`, legacyLabel: 'Reel' }))
const heading = (id, text) => ({ type: 'heading', attrs: { level: 2, outputId: id }, content: [{ type: 'text', text }] })
const paragraph = text => ({ type: 'paragraph', content: [{ type: 'text', text }] })
const schema = getSchema(editorExtensions())

test('deleting a heading or crossing its boundary is rejected; editing the body is allowed', () => {
  const doc = schema.nodeFromJSON({ type: 'doc', content: [heading(ids[0], 'Reel 1'), paragraph('First'), heading(ids[1], 'Reel 2'), paragraph('Second')] })
  const state = EditorState.create({ schema, doc })
  const pos = doc.child(0).nodeSize + doc.child(1).nodeSize
  const end = pos + doc.child(2).nodeSize
  assert.equal(preservesOutputBoundaries(state.tr.delete(pos, end), state), false)
  assert.equal(preservesOutputBoundaries(state.tr.delete(pos - 2, end + 2), state), false)
  assert.equal(preservesOutputBoundaries(state.tr.insertText('Edited', doc.child(0).nodeSize + 1), state), true)
  assert.equal(preservesOutputBoundaries(state.tr.insertText('Edited', end + 1), state), true)
})

test('ambiguous legacy title remains unassigned; removal keeps the tagged section body', () => {
  const doc = { type: 'doc', content: [heading(null, 'Reel'), paragraph('Legacy text')] }
  const projected = syncOutputSections(doc, outputs)
  assert.equal(projected.content[1].content[0].text, 'Legacy text')
  assert.equal(projected.content[0].attrs.outputId, null)
  const existing = { type: 'doc', content: [heading(ids[0], 'Reel 1'), paragraph('Keep')] }
  const removed = syncOutputSections(existing, [outputs[1]])
  assert.equal(removed.content.at(-2).attrs.outputId, ids[0])
  assert.equal(removed.content.at(-1).content[0].text, 'Keep')
})
