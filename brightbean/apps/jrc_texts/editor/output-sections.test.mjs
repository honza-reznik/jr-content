import assert from 'node:assert/strict'
import test from 'node:test'
import { getSchema } from '@tiptap/core'
import { EditorState } from '@tiptap/pm/state'
import { editorExtensions } from './extensions.mjs'
import { contentToMarkdown, validateContent } from './content.mjs'
import { filterPastedOutputs, outputHeadingDecorations, outputHeadings, ScriptOutputHeadings } from './output-sections.mjs'

const first = '12345678-0000-0000-0000-000000000001'
const second = '12345678-0000-0000-0000-000000000002'
const schema = getSchema(editorExtensions())
const heading = (id, label) => ({
  type: 'heading', attrs: { level: 2, outputId: id, outputLabel: label }, content: [{ type: 'text', text: label }],
})
const paragraph = text => ({ type: 'paragraph', content: [{ type: 'text', text }] })
const documentWith = (...content) => ({ type: 'doc', content })

test('the contents includes repeated headings in document order and a format link has one anchor', () => {
  const doc = schema.nodeFromJSON(documentWith(heading(second, 'Story'), paragraph('Lines'),
    heading(first, 'Reel'), heading(second, 'Closing')))
  const entries = outputHeadings(doc)
  assert.deepEqual(entries.map(({ node }) => node.textContent), ['Story', 'Reel', 'Closing'])
  assert.deepEqual(outputHeadingDecorations(doc).find().map(item => [item.from, item.type.attrs.id]), [
    [entries[0].pos, `script-output-${second}`], [entries[1].pos, `script-output-${first}`],
  ])

  const moved = schema.nodeFromJSON(documentWith(heading(second, 'Closing'), heading(second, 'Story')))
  const [anchor] = outputHeadingDecorations(moved).find()
  assert.equal(anchor.from, 0)
  assert.equal(anchor.to, moved.firstChild.nodeSize)
})

test('clipboard keeps local identities and preserves text copied from another script', () => {
  const doc = schema.nodeFromJSON(documentWith(heading(first, 'Reel'), heading(second, 'Story')))
  const clipboard = doc.slice(0, doc.content.size)
  const filtered = filterPastedOutputs(clipboard, new Set([second]))
  assert.equal(filtered.content.firstChild.attrs.outputId, null)
  assert.equal(filtered.content.firstChild.attrs.outputLabel, null)
  assert.equal(filtered.content.firstChild.textContent, 'Reel')
  assert.equal(filtered.content.lastChild.attrs.outputId, second)
  assert.equal(filtered.content.lastChild.attrs.outputLabel, 'Story')
})

test('editing and deleting an output heading works with ordinary transactions and round-trips to Markdown', () => {
  const doc = schema.nodeFromJSON(documentWith(heading(first, 'Reel'), paragraph('Body'), heading(first, 'Outro')))
  const state = EditorState.create({ schema, doc })
  const renamed = state.apply(state.tr.insertText('New title', 1, 5))
  const normalized = validateContent(renamed.doc.toJSON())
  assert.equal(normalized.content[0].attrs.outputId, first)
  assert.equal(normalized.content[0].attrs.outputLabel, '')
  assert.equal(normalized.content[2].attrs.outputLabel, 'Outro')
  assert.match(contentToMarkdown(normalized), /^## New title\n\nBody/)
  const deleted = renamed.apply(renamed.tr.delete(0, renamed.doc.firstChild.nodeSize))
  assert.equal(deleted.doc.firstChild.textContent, 'Body')
  assert.equal(outputHeadings(deleted.doc).length, 1)
})

test('a manually edited heading keeps its custom status when typed back to the original title', () => {
  const doc = schema.nodeFromJSON(documentWith(heading(first, 'Reel')))
  const state = EditorState.create({ schema, doc, plugins: ScriptOutputHeadings.config.addProseMirrorPlugins() })
  const custom = state.apply(state.tr.insertText('New title', 1, 5))
  assert.equal(custom.doc.firstChild.attrs.outputLabel, '')
  const restored = custom.apply(custom.tr.insertText('Reel', 1, 10))
  assert.equal(restored.doc.firstChild.textContent, 'Reel')
  assert.equal(restored.doc.firstChild.attrs.outputLabel, '')
  assert.equal(restored.doc.firstChild.attrs.outputId, first)
})
