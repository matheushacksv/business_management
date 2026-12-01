<script setup lang="ts">
// Admin assistant (phase 1: answers, links and lookups; changes nothing). A floating window over the page corner: the
// page keeps its width and stays usable, the chat survives navigation (it lives in the layout) and closing (v-show);
// "expand" turns it into full screen.
const { api, unwrap, notifyError } = useApi()
const route = useRoute()

const open = useState('assistant-open', () => false)
const expanded = ref(false)
const input = ref('')
const sending = ref(false)
const conversationId = ref<number | null>(null)
const messages = ref<{ id: string; role: 'user' | 'assistant'; parts: { type: 'text'; text: string }[] }[]>([])
const add = (role: 'user' | 'assistant', text: string) =>
  messages.value.push({ id: String(messages.value.length), role, parts: [{ type: 'text', text }] })

async function send() {
  const message = input.value.trim()
  if (!message || sending.value) return
  add('user', message)
  input.value = ''
  sending.value = true
  try {
    const r = await unwrap(api.POST('/api/assistant', {
      body: { message, conversation_id: conversationId.value, page: route.fullPath },
    }))
    conversationId.value = r.conversation_id
    add('assistant', r.reply)
  } catch (e) {
    notifyError(e)
    messages.value.pop()
    input.value = message
  } finally {
    sending.value = false
  }
}
function reset() {
  conversationId.value = null
  messages.value = []
}
watch(open, (v) => { if (!v) expanded.value = false })

// Replies are markdown: escaped first, then only app links, bold, inline code, lists and paragraphs become HTML
const escape = (s: string) => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', '\'': '&#39;' })[c]!)
const inline = (s: string) => s
  .replace(/\[([^\]]+)\]\((\/[^)\s]*)\)/g, '<a href="$2" class="font-medium text-primary hover:underline">$1</a>')
  .replace(/\*\*([^*]+)\*\*/g, '<strong class="text-highlighted">$1</strong>')
  .replace(/`([^`]+)`/g, '<code class="rounded bg-muted px-1 text-xs">$1</code>')
function render(text: string) {
  return escape(text).split(/\n{2,}/).map((block) => {
    const lines = block.split('\n')
    if (lines.every(l => /^\s*([-*•]|\d+[.)])\s/.test(l))) {
      const ordered = /^\s*\d/.test(lines[0]!)
      const items = lines.map(l => `<li>${inline(l.replace(/^\s*([-*•]|\d+[.)])\s/, ''))}</li>`).join('')
      return ordered ? `<ol class="list-decimal ps-5 space-y-1">${items}</ol>` : `<ul class="list-disc ps-5 space-y-1">${items}</ul>`
    }
    return `<p>${lines.map(l => inline(l.replace(/^#+\s*/, ''))).join('<br>')}</p>`
  }).join('')
}
function onClick(e: MouseEvent) {  // app links navigate inside the app (and the chat stays open)
  const href = (e.target as HTMLElement).closest('a')?.getAttribute('href')
  if (href?.startsWith('/')) {
    e.preventDefault()
    expanded.value = false
    navigateTo(href)
  }
}
</script>

<template>
  <aside v-show="open" class="fixed z-50 flex flex-col overflow-hidden bg-default shadow-2xl ring ring-default"
         :class="expanded ? 'inset-0 sm:inset-4 sm:rounded-xl'
           : 'inset-0 sm:inset-auto sm:right-4 sm:bottom-4 sm:h-[min(42rem,calc(100dvh-2rem))] sm:w-[26rem] sm:rounded-xl'">
    <header class="flex h-(--ui-header-height) shrink-0 items-center gap-2 border-b border-default px-4">
      <span class="grid size-7 place-items-center rounded-full bg-primary/10 text-primary">
        <UIcon name="i-lucide-sparkles" class="size-4" />
      </span>
      <p class="font-display font-semibold text-highlighted">Assistente</p>
      <div class="ms-auto flex items-center gap-1">
        <UButton v-if="messages.length" icon="i-lucide-square-pen" color="neutral" variant="ghost" size="sm" aria-label="Nova conversa"
                 title="Nova conversa" @click="reset" />
        <UButton :icon="expanded ? 'i-lucide-minimize-2' : 'i-lucide-maximize-2'" color="neutral" variant="ghost" size="sm"
                 class="max-sm:hidden" :aria-label="expanded ? 'Recolher' : 'Tela cheia'" :title="expanded ? 'Recolher' : 'Tela cheia'"
                 @click="expanded = !expanded" />
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="sm" aria-label="Fechar" @click="open = false" />
      </div>
    </header>

    <div class="min-h-0 flex-1 overflow-y-auto px-4 py-4" @click="onClick">
      <div class="text-sm" :class="{ 'mx-auto max-w-3xl': expanded }">
        <UChatMessages :messages="messages as any" :status="sending ? 'submitted' : 'ready'" :should-auto-scroll="true" compact
                       :user="{ side: 'right', variant: 'soft' }"
                       :assistant="{ side: 'left', variant: 'outline', icon: 'i-lucide-sparkles' }">
          <template #content="{ message }">
            <p v-if="message.role === 'user'" class="whitespace-pre-wrap">{{ (message as any).parts[0].text }}</p>
            <!-- eslint-disable-next-line vue/no-v-html -- escaped before formatting: only app links, bold, code and lists -->
            <div v-else class="space-y-2 leading-relaxed" v-html="render((message as any).parts[0].text)" />
          </template>
        </UChatMessages>
      </div>
    </div>

    <footer class="shrink-0 border-t border-default p-3">
      <UChatPrompt v-model="input" :rows="1" autoresize :maxrows="6" variant="subtle" :ui="{ base: 'px-0 text-sm' }" :class="{ 'mx-auto max-w-3xl': expanded }"
                   @submit="send">
        <UChatPromptSubmit status="ready" :loading="sending" :disabled="!input.trim()" />
      </UChatPrompt>
    </footer>
  </aside>
</template>
