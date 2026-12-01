<script setup lang="ts">
// Admin assistant (phase 1: answers, links and lookups; changes nothing). Opened from the page header (AppPage).
const { api, unwrap, notifyError } = useApi()
const route = useRoute()

const open = useState('assistant-open', () => false)
const text = ref('')
const sending = ref(false)
const conversationId = ref<number | null>(null)
const messages = ref<{ role: 'user' | 'assistant'; text: string }[]>([])
const list = ref<HTMLElement | null>(null)

async function send() {
  const message = text.value.trim()
  if (!message || sending.value) return
  messages.value.push({ role: 'user', text: message })
  text.value = ''
  sending.value = true
  scroll()
  try {
    const r = await unwrap(api.POST('/api/assistant', {
      body: { message, conversation_id: conversationId.value, page: route.fullPath },
    }))
    conversationId.value = r.conversation_id
    messages.value.push({ role: 'assistant', text: r.reply })
  } catch (e) {
    notifyError(e)
    messages.value.pop()
    text.value = message
  } finally {
    sending.value = false
    scroll()
  }
}
function reset() {
  conversationId.value = null
  messages.value = []
}
const scroll = () => nextTick(() => list.value?.scrollTo({ top: list.value.scrollHeight }))

// Replies are markdown: escaped first, then only links inside the app, bold and line breaks become HTML
const escape = (s: string) => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', '\'': '&#39;' })[c]!)
const render = (s: string) => escape(s)
  .replace(/\[([^\]]+)\]\((\/[^)\s]*)\)/g, '<a href="$2" class="text-primary underline">$1</a>')
  .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  .replace(/^[-*] /gm, '• ')
  .replace(/\n/g, '<br>')
function onClick(e: MouseEvent) {  // app links navigate inside the app
  const a = (e.target as HTMLElement).closest('a')
  const href = a?.getAttribute('href')
  if (href?.startsWith('/')) {
    e.preventDefault()
    navigateTo(href)
  }
}
</script>

<template>
  <USlideover v-model:open="open" title="Assistente" :ui="{ content: 'max-w-lg' }">
    <template #actions>
      <UButton v-if="messages.length" label="Nova conversa" icon="i-lucide-plus" size="xs" color="neutral" variant="ghost" @click="reset" />
    </template>
    <template #body>
      <div class="flex h-full flex-col gap-3">
        <div ref="list" class="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto" @click="onClick">
          <div v-for="(m, i) in messages" :key="i" class="max-w-[90%] rounded-lg px-3 py-2 text-sm"
               :class="m.role === 'user' ? 'self-end bg-primary/10 text-highlighted' : 'self-start bg-elevated text-toned'">
            <p v-if="m.role === 'user'" class="whitespace-pre-line">{{ m.text }}</p>
            <!-- eslint-disable-next-line vue/no-v-html -- escaped above; only app links, bold and line breaks -->
            <p v-else v-html="render(m.text)" />
          </div>
          <div v-if="sending" class="self-start rounded-lg bg-elevated px-3 py-2 text-sm text-dimmed">
            <UIcon name="i-lucide-loader-circle" class="animate-spin align-middle" /> Pensando…
          </div>
        </div>
        <form class="flex items-end gap-2" @submit.prevent="send">
          <UTextarea v-model="text" :rows="2" autoresize :maxrows="6" class="flex-1" aria-label="Pergunta"
                     @keydown.enter.exact.prevent="send" />
          <UButton type="submit" icon="i-lucide-send" :loading="sending" :disabled="!text.trim()" aria-label="Enviar" />
        </form>
      </div>
    </template>
  </USlideover>
</template>
