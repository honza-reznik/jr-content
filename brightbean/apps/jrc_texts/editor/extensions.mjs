// Společná sada rozšíření editoru: stejná v prohlížeči (editor) i na serveru (kontrola dat, Markdown).
import StarterKit from '@tiptap/starter-kit'
import { TaskList, TaskItem } from '@tiptap/extension-list'
import { Extension, Mark } from '@tiptap/core'

export const TEXT_COLORS = Object.freeze([
  '#000000', '#ffffff',
  '#b91c1c', '#c2410c', '#a16207', '#15803d',
  '#0f766e', '#0369a1', '#4338ca', '#7e22ce',
])

// P2-B50: besides the preset palette a text color may be any custom color of the workspace, so the
// rule is the form (#rrggbb in lowercase), not membership in a list. Nothing else reaches style="...".
export const isTextColor = value => typeof value === 'string' && /^#[0-9a-f]{6}$/.test(value)

const TextColor = Mark.create({
  name: 'textColor',
  addAttributes() {
    return {
      color: {
        default: null,
        parseHTML: element => isTextColor(element.getAttribute('data-jrc-text-color'))
          ? element.getAttribute('data-jrc-text-color') : null,
        renderHTML: attributes => isTextColor(attributes.color)
          ? { 'data-jrc-text-color': attributes.color, style: `color: ${attributes.color}` } : {},
      },
    }
  },
  parseHTML() {
    return [{ tag: 'span[data-jrc-text-color]' }]
  },
  renderHTML({ HTMLAttributes }) {
    return ['span', HTMLAttributes, 0]
  },
  renderMarkdown(node, helpers) {
    const color = isTextColor(node.attrs?.color) ? node.attrs.color : null
    const content = helpers.renderChildren(node)
    return color ? `<span data-jrc-text-color="${color}" style="color: ${color}">${content}</span>` : content
  },
  markdownTokenizer: {
    name: 'jrcTextColor',
    level: 'inline',
    start: source => source.indexOf('<span data-jrc-text-color='),
    tokenize(source, _tokens, lexer) {
      const match = /^<span data-jrc-text-color="(#[0-9a-f]{6})" style="color: \1">([\s\S]*?)<\/span>/.exec(source)
      if (!match || !isTextColor(match[1])) return undefined
      return {
        type: 'jrcTextColor',
        raw: match[0],
        color: match[1],
        tokens: lexer.inlineTokens(match[2]),
      }
    },
  },
  markdownTokenName: 'jrcTextColor',
  parseMarkdown(token, helpers) {
    return helpers.applyMark('textColor', helpers.parseInline(token.tokens || []), { color: token.color })
  },
})

export const validOutputID = value => typeof value === 'string'
  && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value)

const OutputHeading = Extension.create({
  name: 'outputHeading',
  addGlobalAttributes() {
    return [{
      types: ['heading'],
      attributes: {
        outputId: {
          default: null,
          keepOnSplit: false,
          parseHTML: element => {
            const id = element.getAttribute('data-output-heading')
            return validOutputID(id) ? id : null
          },
          renderHTML: attrs => validOutputID(attrs.outputId)
            ? { 'data-output-heading': attrs.outputId, tabindex: '-1' }
            : {},
        },
        outputLabel: {
          default: null,
          keepOnSplit: false,
          parseHTML: element => element.getAttribute('data-output-label'),
          renderHTML: attrs => validOutputID(attrs.outputId) && attrs.outputLabel != null
            ? { 'data-output-label': attrs.outputLabel } : {},
        },
      },
    }]
  },
})

export function editorExtensions({ focusableHeadings = false } = {}) {
  return [
    StarterKit.configure({
      heading: { levels: [1, 2, 3], HTMLAttributes: focusableHeadings ? { tabindex: '-1' } : {} },
      link: false,
    }),
    OutputHeading,
    TextColor,
    HighlightColor,
    TaskList,
    TaskItem.configure({ nested: true }),
  ]
}

export const HIGHLIGHT_COLORS = Object.freeze(['#fef08a', '#fed7aa', '#fecaca', '#bbf7d0', '#bae6fd', '#ddd6fe', '#fbcfe8', '#e7e5e4'])
export const isHighlightColor = value => typeof value === 'string' && /^#[0-9a-f]{6}$/.test(value)
const HighlightColor = Mark.create({
  name: 'highlightColor',
  addAttributes() {
    return { color: {
      default: null,
      parseHTML: element => isHighlightColor(element.getAttribute('data-jrc-highlight')) ? element.getAttribute('data-jrc-highlight') : null,
      renderHTML: attributes => isHighlightColor(attributes.color)
        ? { 'data-jrc-highlight': attributes.color, style: `background-color: ${attributes.color}` } : {},
    } }
  },
  parseHTML() { return [{ tag: 'mark[data-jrc-highlight]' }] },
  renderHTML({ HTMLAttributes }) { return ['mark', HTMLAttributes, 0] },
  renderMarkdown(node, helpers) {
    const content = helpers.renderChildren(node)
    const color = node.attrs?.color
    return isHighlightColor(color) ? `<mark data-jrc-highlight="${color}" style="background-color: ${color}">${content}</mark>` : content
  },
  markdownTokenizer: {
    name: 'jrcHighlightColor', level: 'inline',
    start: source => source.indexOf('<mark data-jrc-highlight='),
    tokenize(source, _tokens, lexer) {
      const match = /^<mark data-jrc-highlight="(#[0-9a-f]{6})" style="background-color: \1">([\s\S]*?)<\/mark>/.exec(source)
      if (!match || !isHighlightColor(match[1])) return undefined
      return { type: 'jrcHighlightColor', raw: match[0], color: match[1], tokens: lexer.inlineTokens(match[2]) }
    },
  },
  markdownTokenName: 'jrcHighlightColor',
  parseMarkdown(token, helpers) { return helpers.applyMark('highlightColor', helpers.parseInline(token.tokens || []), { color: token.color }) },
})
