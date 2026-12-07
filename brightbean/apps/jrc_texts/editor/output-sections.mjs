import { Extension } from '@tiptap/core'
import { Fragment, Slice } from '@tiptap/pm/model'
import { Plugin } from '@tiptap/pm/state'
import { Decoration, DecorationSet } from '@tiptap/pm/view'

export function outputHeadings(doc) {
  const headings = []
  doc.forEach((node, pos) => {
    if (node.type.name === 'heading' && node.attrs.outputId) headings.push({ node, pos })
  })
  return headings
}

export function outputHeadingDecorations(doc) {
  const seen = new Set()
  const anchors = []
  for (const { node, pos } of outputHeadings(doc)) {
    const id = node.attrs.outputId
    // A format link selects its first heading in document order. The contents can address each one.
    if (seen.has(id)) continue
    seen.add(id)
    anchors.push(Decoration.node(pos, pos + node.nodeSize, { id: `script-output-${id}` }))
  }
  return DecorationSet.create(doc, anchors)
}

export function filterPastedOutputs(slice, allowed) {
  function copy(fragment) {
    const children = []
    fragment.forEach(node => {
      if (node.type.name === 'heading' && node.attrs.outputId && !allowed.has(node.attrs.outputId)) {
        node = node.type.create({ ...node.attrs, outputId: null, outputLabel: null }, node.content, node.marks)
      }
      children.push(node.isLeaf ? node : node.copy(copy(node.content)))
    })
    return Fragment.fromArray(children)
  }
  return new Slice(copy(slice.content), slice.openStart, slice.openEnd)
}

export const ScriptOutputHeadings = Extension.create({
  name: 'scriptOutputHeadings',
  addProseMirrorPlugins() {
    return [new Plugin({
      props: { decorations: state => outputHeadingDecorations(state.doc) },
      appendTransaction(transactions, _, state) {
        if (!transactions.some(transaction => transaction.docChanged)) return null
        const tr = state.tr
        state.doc.descendants((node, pos, parent) => {
          if (node.type.name !== 'heading' || !node.attrs.outputId) return
          if (parent !== state.doc) {
            // Pasting and wrapping can nest a heading. Output links address top-level blocks.
            tr.setNodeMarkup(pos, undefined, { ...node.attrs, outputId: null, outputLabel: null })
          } else if (node.attrs.outputLabel && node.attrs.outputLabel !== node.textBetween(0, node.content.size, '', '\n')) {
            tr.setNodeMarkup(pos, undefined, { ...node.attrs, outputLabel: '' })
          }
        })
        return tr.docChanged ? tr : null
      },
    })]
  },
})
