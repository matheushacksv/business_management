<script setup lang="ts">
import { Mark, mergeAttributes } from '@tiptap/core'
import TextAlign from '@tiptap/extension-text-align'

// Visual editor of a contract: the stored HTML keeps `{{key}}`, the editor shows each key as a chip
const model = defineModel<string>({ required: true })
const props = withDefaults(defineProps<{ keys: string[]; disabled?: boolean; page?: boolean; highlight?: boolean }>(), { highlight: true })
const { notifyError } = useApi()

const KEY = /\{\{(\w+)\}\}/g
const toEditor = (html: string) => html.replace(KEY, '<span data-type="mention" data-id="$1" data-label="$1" data-mention-suggestion-char="{{"></span>')
function fromEditor(html: string) {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  doc.querySelectorAll('span[data-type="mention"]').forEach(chip => chip.replaceWith(`{{${chip.getAttribute('data-id')}}}`))
  return doc.body.innerHTML
}

const content = ref(toEditor(model.value))
watch(model, (html) => { if (html !== fromEditor(content.value)) content.value = toEditor(html) })
watch(content, html => (model.value = fromEditor(html)))

// Text generated from the sale's data (`<span data-type="auto" data-id="key">`), kept so the user can review it
const AutoField = Mark.create({
  name: 'autoField',
  inclusive: false,
  addAttributes() {
    return { id: { default: null, parseHTML: (el: HTMLElement) => el.getAttribute('data-id'), renderHTML: (attrs: any) => ({ 'data-id': attrs.id }) } }
  },
  parseHTML() { return [{ tag: 'span[data-type="auto"]' }] },
  renderHTML({ HTMLAttributes }) { return ['span', mergeAttributes({ 'data-type': 'auto' }, HTMLAttributes), 0] },
})
const extensions = [TextAlign.configure({ types: ['heading', 'paragraph'] }), AutoField]
const mention = {
  renderHTML: ({ options, node }: any) => ['span', mergeAttributes({ 'data-type': 'mention' }, options.HTMLAttributes), `{{${node.attrs.label ?? node.attrs.id}}}`],
  renderText: ({ node }: any) => `{{${node.attrs.label ?? node.attrs.id}}}`,
}
const keyItems = computed(() => props.keys.map(key => ({ id: key, label: key })))

const picker = ref<HTMLInputElement>()
let insertImage: (src: string) => void = () => {}
function pickImage(editor: any) {
  insertImage = src => editor.chain().focus().setImage({ src }).run()
  picker.value?.click()
}
function onImage(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (!/^image\/(png|jpe?g|gif|webp)$/.test(file.type) || file.size > 2 * 1024 * 1024) return notifyError('Use uma imagem PNG, JPG, GIF ou WebP de até 2 MB.', 'Imagem inválida')
  const reader = new FileReader()
  reader.onload = () => insertImage(String(reader.result))
  reader.readAsDataURL(file)
}
function insertKeyMenu(editor: any) {
  const { from } = editor.state.selection
  const before = from > 1 ? editor.state.doc.textBetween(from - 1, from) : ''
  editor.chain().focus().insertContent(before && !/\s/.test(before) ? ' {{' : '{{').run()  // the menu opens on `{{`
}

const items = (editor: any) => [
  [
    { kind: 'mark', mark: 'bold', icon: 'i-lucide-bold', tooltip: { text: 'Negrito' } },
    { kind: 'mark', mark: 'italic', icon: 'i-lucide-italic', tooltip: { text: 'Itálico' } },
    { kind: 'mark', mark: 'underline', icon: 'i-lucide-underline', tooltip: { text: 'Sublinhado' } },
  ],
  [
    { kind: 'heading', level: 1, icon: 'i-lucide-heading-1', tooltip: { text: 'Título 1' } },
    { kind: 'heading', level: 2, icon: 'i-lucide-heading-2', tooltip: { text: 'Título 2' } },
    { kind: 'heading', level: 3, icon: 'i-lucide-heading-3', tooltip: { text: 'Título 3' } },
    { kind: 'paragraph', icon: 'i-lucide-pilcrow', tooltip: { text: 'Parágrafo' } },
  ],
  [
    { kind: 'bulletList', icon: 'i-lucide-list', tooltip: { text: 'Lista' } },
    { kind: 'orderedList', icon: 'i-lucide-list-ordered', tooltip: { text: 'Lista numerada' } },
  ],
  [
    { kind: 'textAlign', align: 'left', icon: 'i-lucide-align-left', tooltip: { text: 'Esquerda' } },
    { kind: 'textAlign', align: 'center', icon: 'i-lucide-align-center', tooltip: { text: 'Centralizar' } },
    { kind: 'textAlign', align: 'right', icon: 'i-lucide-align-right', tooltip: { text: 'Direita' } },
    { kind: 'textAlign', align: 'justify', icon: 'i-lucide-align-justify', tooltip: { text: 'Justificar' } },
  ],
  [
    { icon: 'i-lucide-image', tooltip: { text: 'Imagem' }, onClick: () => pickImage(editor) },
    { icon: 'i-lucide-braces', tooltip: { text: 'Inserir chave' }, onClick: () => insertKeyMenu(editor) },
  ],
  [
    { kind: 'undo', icon: 'i-lucide-undo-2', tooltip: { text: 'Desfazer' } },
    { kind: 'redo', icon: 'i-lucide-redo-2', tooltip: { text: 'Refazer' } },
  ],
]

const ed = ref<{ editor?: any }>()
/** Insert the `{{key}}` chip at the cursor (used by the side panel of the edit modal) */
function insertKey(key: string) {
  ed.value?.editor?.chain().focus().insertContent({ type: 'mention', attrs: { id: key, label: key } }).insertContent(' ').run()
}
/** Headings (h1-h3) of the document, for the outline */
function headings() {
  const out: { level: number; text: string; pos: number }[] = []
  ed.value?.editor?.state.doc.descendants((node: any, pos: number) => {
    if (node.type.name === 'heading' && node.attrs.level <= 3 && node.textContent.trim()) out.push({ level: node.attrs.level, text: node.textContent, pos })
  })
  return out
}
function scrollToHeading(pos: number) {
  const editor = ed.value?.editor
  if (!editor) return
  editor.chain().focus().setTextSelection(pos + 1).run()
  ;(editor.view.nodeDOM(pos) as HTMLElement | null)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
/** Generated points in document order; consecutive pieces of the same key (a whole list) are merged */
function autoFields() {
  const out: { key: string; text: string; from: number; to: number }[] = []
  let last: string | null = null
  ed.value?.editor?.state.doc.descendants((node: any, pos: number) => {
    if (!node.isText) return
    const mark = node.marks.find((m: any) => m.type.name === 'autoField')
    if (!mark) {
      if (node.text.trim()) last = null  // plain text between two uses of the same key: two separate points
      return
    }
    const key = mark.attrs.id as string
    const prev = out[out.length - 1]
    if (prev && last === key) {
      prev.text += ` ${node.text}`
      prev.to = pos + node.nodeSize
    }
    else out.push({ key, text: node.text, from: pos, to: pos + node.nodeSize })
    last = key
  })
  return out
}
function focusRange(from: number, to: number) {
  const editor = ed.value?.editor
  if (!editor) return
  editor.chain().focus().setTextSelection({ from, to }).scrollIntoView().run()
  const node = editor.view.domAtPos(from).node as Node
  ;(node instanceof HTMLElement ? node : node.parentElement)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}
defineExpose({ insertKey, headings, scrollToHeading, autoFields, focusRange })
</script>

<template>
  <div :class="page ? 'h-full overflow-auto bg-elevated' : 'rounded-lg border border-default'">
    <UEditor v-slot="{ editor }" ref="ed" v-model="content" content-type="html" :editable="!disabled" :extensions="extensions"
             :image="{ allowBase64: true }" :mention="mention as any" class="contract-editor" :class="{ 'show-auto': highlight }"
             :ui="{ base: page ? 'mx-auto my-6 min-h-[297mm] max-w-[210mm] bg-white px-6 py-10 leading-relaxed text-black shadow-lg sm:px-[20mm] sm:py-[18mm]' : 'mx-auto min-h-[60vh] max-w-[210mm] bg-white p-8 text-black sm:px-12' }">
      <UEditorToolbar v-if="!disabled" :editor="editor" :items="items(editor) as any" class="sticky top-0 z-10 border-b border-default bg-default px-2 py-1" />
      <UEditorMentionMenu :editor="editor" :items="keyItems" char="{{" />
    </UEditor>
    <input ref="picker" type="file" accept="image/png,image/jpeg,image/gif,image/webp" class="hidden" @change="onImage">
  </div>
</template>

<style scoped>
.contract-editor :deep(.ProseMirror ol) { list-style-type: lower-alpha; padding-left: 1.5rem; }
.contract-editor :deep(.ProseMirror ul) { list-style-type: disc; padding-left: 1.5rem; }
.contract-editor :deep(.ProseMirror img) { max-width: 100%; }
.contract-editor.show-auto :deep(.ProseMirror span[data-type="auto"]) { background: rgb(252 211 77 / 0.3); border-bottom: 1px dotted rgb(180 83 9); }
</style>
