<script setup lang="ts">
// Admin assistant: answers, links, lookups and proposed changes confirmed on a card. A floating window over the page
// corner: the page keeps its width and stays usable, the chat survives navigation (it lives in the layout) and closing
// (v-show); "expand" turns it into full screen. Answers arrive as server-sent events from POST /api/assistant/stream.
import type { AssistantAction } from './ActionCard.vue'

type Message = { id: string; role: 'user' | 'assistant'; parts: { type: 'text'; text: string }[]; actions: AssistantAction[] }
type StreamEvent = { type: 'delta' | 'reset' | 'status'; text: string } | { type: 'action'; action: AssistantAction }
  | { type: 'done'; conversation_id: number } | { type: 'error'; message: string; conversation_id: number }

const { api, unwrap, raw, notifyError } = useApi()
const route = useRoute()
const toast = useToast()

const open = useState('assistant-open', () => false)
const selection = useState<{ kind: 'transactions'; ids: number[] } | null>('assistant-selection', () => null)
const expanded = ref(false)
const input = ref('')
const sending = ref(false)
const status = ref('')
const conversationId = ref<number | null>(null)
const messages = ref<Message[]>([])
const add = (role: Message['role'], text: string, actions: AssistantAction[] = []) =>
  messages.value.push({ id: String(messages.value.length), role, parts: [{ type: 'text', text }], actions })

const STORAGE_KEY = 'assistant-conversation'
watch(conversationId, id => id ? localStorage.setItem(STORAGE_KEY, String(id)) : localStorage.removeItem(STORAGE_KEY))

async function send() {
  const message = input.value.trim()
  if (!message || sending.value) return
  add('user', message)
  add('assistant', '')
  const reply = messages.value.at(-1)!
  input.value = ''
  sending.value = true
  status.value = 'Pensando…'
  try {
    const response = await raw('/api/assistant/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, conversation_id: conversationId.value, page: route.fullPath, selection: selection.value }),
    })
    const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader()
    let buffer = ''
    for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
      const events = (buffer + chunk.value).split('\n\n')
      buffer = events.pop()!
      for (const e of events) handle(JSON.parse(e.slice('data: '.length)) as StreamEvent, reply)
    }
  } catch (e) {
    notifyError(e)
    messages.value.splice(-2)
    input.value = message
  } finally {
    sending.value = false
    status.value = ''
  }
}
function handle(e: StreamEvent, reply: Message) {
  if (e.type === 'delta') { reply.parts[0]!.text += e.text; status.value = '' }
  else if (e.type === 'reset') reply.parts[0]!.text = e.text
  else if (e.type === 'status') status.value = e.text
  else if (e.type === 'action') reply.actions.push(e.action)
  else if (e.type === 'done') conversationId.value = e.conversation_id
  else if (e.type === 'error') {
    conversationId.value = e.conversation_id  // the question was saved: a retry continues the same conversation
    throw new ApiError(500, e.message)
  }
}
function updateAction(message: Message, action: AssistantAction) {
  message.actions = message.actions.map(a => a.id === action.id ? action : a)
}
function reset() {
  conversationId.value = null
  messages.value = []
}
async function load(id: number) {
  try {
    const conv = await unwrap(api.GET('/api/assistant/conversations/{conversation_id}', { params: { path: { conversation_id: id } } }))
    messages.value = []
    for (const m of conv.messages) add(m.role, m.text, m.actions)
    conversationId.value = conv.id
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) reset()
    else notifyError(e)
  }
}
onMounted(() => {
  const id = Number(localStorage.getItem(STORAGE_KEY))
  if (id) load(id)
})

// History: past conversations and this month's token use
const history = ref<{ id: number; title: string; updated_at: string }[]>([])
const usage = ref('')
async function loadHistory() {
  try {
    const [list, months] = await Promise.all([unwrap(api.GET('/api/assistant/conversations')), unwrap(api.GET('/api/assistant/usage'))])
    history.value = list
    const now = new Date()
    const month = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
    const row = months.find(m => m.month === month)
    const tokens = new Intl.NumberFormat('pt-BR', { notation: 'compact' }).format(row ? row.input_tokens + row.output_tokens : 0)
    usage.value = `${formatMonth(month)} · ${tokens} tokens`
  } catch (e) {
    notifyError(e)
  }
}
async function remove(id: number) {
  try {
    await unwrap(api.DELETE('/api/assistant/conversations/{conversation_id}', { params: { path: { conversation_id: id } } }))
    history.value = history.value.filter(c => c.id !== id)
    if (id === conversationId.value) reset()
  } catch (e) {
    notifyError(e)
  }
}

async function copy(message: Message) {
  await navigator.clipboard.writeText(message.parts[0]!.text)
  toast.add({ title: 'Copiado', color: 'success', icon: 'i-lucide-check' })
}

const prompt = useTemplateRef<HTMLElement>('prompt')
watch(open, async (v) => {
  if (!v) {
    expanded.value = false
    return
  }
  await nextTick()
  prompt.value?.querySelector('textarea')?.focus()
})
defineShortcuts({ ctrl_j: { usingInput: true, handler: () => { open.value = !open.value } } })

// Voice prompt: the browser's own speech recognition (Chrome, Edge, Safari; not Firefox), pt-BR. It only fills the
// text box: the user reviews and sends. ponytail: browser API, no audio upload; a server transcription if Firefox matters
type Recognition = { lang: string, continuous: boolean, interimResults: boolean, start: () => void, stop: () => void,
  onresult: (e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void, onerror: (e: { error: string }) => void, onend: () => void }
const SpeechRecognition = ref<(new () => Recognition) | null>(null)
onMounted(() => {
  const w = window as unknown as Record<string, new () => Recognition>
  SpeechRecognition.value = w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
})
const listening = ref(false)
let recognition: Recognition | null = null
function dictate() {
  if (listening.value) return recognition?.stop()
  recognition = new SpeechRecognition.value!()
  Object.assign(recognition, { lang: 'pt-BR', continuous: true, interimResults: true })
  const before = input.value.trim() ? `${input.value.trimEnd()} ` : ''
  recognition.onresult = (e) => { input.value = before + Array.from(e.results, r => r[0]!.transcript).join('') }
  recognition.onerror = (e) => {
    if (e.error === 'aborted' || e.error === 'no-speech') return
    toast.add({ title: e.error === 'not-allowed' ? 'Microfone bloqueado no navegador' : `Erro no reconhecimento de voz (${e.error})`, color: 'error' })
  }
  recognition.onend = () => { listening.value = false }
  recognition.start()
  listening.value = true
}
watch([open, sending], ([o, s]) => { if (!o || s) recognition?.stop() })
onBeforeUnmount(() => recognition?.stop())

function onClick(e: MouseEvent) {  // app links navigate inside the app (and the chat stays open)
  const href = (e.target as HTMLElement).closest('a')?.getAttribute('href')
  if (href?.startsWith('/') && !href.startsWith('//')) {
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
        <UPopover :content="{ align: 'end' }" @update:open="v => v && loadHistory()">
          <UButton icon="i-lucide-history" color="neutral" variant="ghost" size="sm" aria-label="Conversas" title="Conversas" />
          <template #content>
            <div class="w-72 p-1 text-sm">
              <p class="px-2 py-1.5 text-xs text-muted">{{ usage }}</p>
              <div class="max-h-80 overflow-y-auto">
                <div v-for="c in history" :key="c.id" class="flex items-center gap-1 rounded-md hover:bg-elevated"
                     :class="{ 'bg-elevated': c.id === conversationId }">
                  <button type="button" class="min-w-0 flex-1 px-2 py-1.5 text-start" @click="load(c.id)">
                    <p class="truncate text-highlighted">{{ c.title || 'Sem título' }}</p>
                    <p class="text-xs text-muted">{{ formatDateTime(c.updated_at) }}</p>
                  </button>
                  <UButton icon="i-lucide-trash-2" color="neutral" variant="ghost" size="xs" aria-label="Excluir conversa"
                           title="Excluir" @click="remove(c.id)" />
                </div>
              </div>
            </div>
          </template>
        </UPopover>
        <UButton v-if="messages.length" icon="i-lucide-square-pen" color="neutral" variant="ghost" size="sm" aria-label="Nova conversa"
                 title="Nova conversa" :disabled="sending" @click="reset" />
        <UButton :icon="expanded ? 'i-lucide-minimize-2' : 'i-lucide-maximize-2'" color="neutral" variant="ghost" size="sm"
                 class="max-sm:hidden" :aria-label="expanded ? 'Recolher' : 'Tela cheia'" :title="expanded ? 'Recolher' : 'Tela cheia'"
                 @click="expanded = !expanded" />
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="sm" aria-label="Fechar" @click="open = false" />
      </div>
    </header>

    <div class="min-h-0 flex-1 overflow-y-auto px-4 py-4" @click="onClick">
      <div class="text-sm" :class="{ 'mx-auto max-w-3xl': expanded }">
        <UChatMessages :messages="messages as any" :status="sending ? 'streaming' : 'ready'" :should-auto-scroll="true" compact
                       :user="{ side: 'right', variant: 'soft' }"
                       :assistant="{ side: 'left', variant: 'outline', icon: 'i-lucide-sparkles',
                                     actions: [{ icon: 'i-lucide-copy', onClick: (_: MouseEvent, m: any) => copy(m) }] }">
          <template #content="{ message }">
            <p v-if="message.role === 'user'" class="whitespace-pre-wrap">{{ (message as any).parts[0].text }}</p>
            <div v-else class="space-y-2">
              <AssistantContent v-if="(message as any).parts[0].text" :text="(message as any).parts[0].text" />
              <AssistantActionCard v-for="a in (message as any as Message).actions" :key="a.id" :action="a"
                                   @update="updateAction(message as any, $event)" />
              <p v-if="status && message.id === messages.at(-1)?.id" class="flex items-center gap-1.5 text-xs text-muted">
                <UIcon name="i-lucide-loader-circle" class="size-3.5 animate-spin" />{{ status }}
              </p>
            </div>
          </template>
        </UChatMessages>
      </div>
    </div>

    <footer ref="prompt" class="shrink-0 space-y-2 border-t border-default p-3">
      <div v-if="selection?.ids.length" :class="{ 'mx-auto max-w-3xl': expanded }">
        <UBadge color="neutral" variant="subtle" size="sm" icon="i-lucide-list-checks"
                :label="selection.ids.length === 1 ? '1 lançamento selecionado' : `${selection.ids.length} lançamentos selecionados`" />
      </div>
      <UChatPrompt v-model="input" :rows="1" autoresize :maxrows="6" variant="subtle" :ui="{ base: 'px-0 text-sm' }" :class="{ 'mx-auto max-w-3xl': expanded }"
                   @submit="send">
        <div class="flex items-center gap-1">
          <UButton v-if="SpeechRecognition" :icon="listening ? 'i-lucide-square' : 'i-lucide-mic'" :color="listening ? 'error' : 'neutral'"
                   variant="ghost" :class="{ 'animate-pulse': listening }" :aria-label="listening ? 'Parar gravação' : 'Falar'"
                   :title="listening ? 'Parar gravação' : 'Falar'" @click="dictate" />
          <UChatPromptSubmit status="ready" :loading="sending" :disabled="!input.trim()" />
        </div>
      </UChatPrompt>
    </footer>
  </aside>
</template>
