<script setup lang="ts">
// Full-screen modal to edit the generated sale contract by hand
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ html: string; keys: string[]; title?: string; saving?: boolean }>()
const emit = defineEmits<{ save: [html: string] }>()
const confirm = useConfirm()

const html = ref('')
const initial = ref('')
const editor = ref<{ insertKey: (key: string) => void; headings: () => { level: number; text: string; pos: number }[]; scrollToHeading: (pos: number) => void }>()
const panel = ref(true)
const tab = ref<'keys' | 'outline'>('keys')
const search = ref('')
const outline = ref<{ level: number; text: string; pos: number }[]>([])

watch(open, (value) => {
  if (!value) return
  html.value = initial.value = props.html
  search.value = ''
  // the editor normalizes the HTML once it loads it: that is the baseline, not an edit
  nextTick(() => setTimeout(() => (initial.value = html.value), 100))
})
watch([html, tab], () => { if (tab.value === 'outline') nextTick(() => (outline.value = editor.value?.headings() ?? [])) })

const dirty = computed(() => html.value !== initial.value)
const filtered = computed(() => props.keys.filter(k => k.toLowerCase().includes(search.value.trim().toLowerCase())))

async function close() {
  if (dirty.value && !await confirm({ title: 'Descartar alterações?', description: 'As edições feitas no contrato ainda não foram salvas.', confirmLabel: 'Descartar', color: 'warning' })) return
  open.value = false
}
function save() {
  if (!props.saving) emit('save', html.value)
}
function onKey(e: KeyboardEvent) {
  if (open.value && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault()
    save()
  }
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <UModal :open="open" fullscreen :dismissible="false" :ui="{ content: 'divide-y-0' }" @update:open="(v: boolean) => !v && close()"
          @keydown.esc.prevent="close">
    <template #content>
      <div class="flex h-full flex-col">
        <header class="flex flex-wrap items-center gap-2 border-b border-default px-4 py-3">
          <div class="min-w-0 flex-1">
            <h2 class="text-base font-semibold text-highlighted">Editar contrato</h2>
            <p v-if="title" class="truncate text-xs text-muted">{{ title }}</p>
          </div>
          <UButton :icon="panel ? 'i-lucide-panel-right-close' : 'i-lucide-panel-right-open'" color="neutral" variant="ghost" size="sm" class="hidden lg:inline-flex"
                   aria-label="Alternar painel" @click="panel = !panel" />
          <UButton label="Cancelar" color="neutral" variant="outline" size="sm" @click="close" />
          <UButton label="Salvar" icon="i-lucide-check" size="sm" :loading="saving" @click="save" />
        </header>
        <div class="flex min-h-0 flex-1">
          <div class="min-w-0 flex-1">
            <SalesContractEditor ref="editor" v-model="html" :keys="keys" page />
          </div>
          <aside v-if="panel" class="hidden w-72 shrink-0 flex-col gap-3 border-l border-default p-3 lg:flex">
            <div class="flex gap-1">
              <UButton label="Chaves" size="xs" :variant="tab === 'keys' ? 'soft' : 'ghost'" color="neutral" @click="tab = 'keys'" />
              <UButton label="Estrutura" size="xs" :variant="tab === 'outline' ? 'soft' : 'ghost'" color="neutral" @click="tab = 'outline'" />
            </div>
            <template v-if="tab === 'keys'">
              <UInput v-model="search" placeholder="Buscar chave" icon="i-lucide-search" size="sm" />
              <div class="min-h-0 flex-1 space-y-1 overflow-auto">
                <button v-for="key in filtered" :key="key" type="button"
                        class="block w-full truncate rounded px-2 py-1 text-left font-mono text-xs text-default hover:bg-elevated" @click="editor?.insertKey(key)">
                  {{ key }}
                </button>
                <p v-if="!filtered.length" class="text-xs text-muted">Nenhuma chave encontrada.</p>
              </div>
              <p class="text-xs text-muted">Clique para inserir no cursor.</p>
            </template>
            <div v-else class="min-h-0 flex-1 space-y-1 overflow-auto">
              <button v-for="h in outline" :key="h.pos" type="button" class="block w-full truncate rounded px-2 py-1 text-left text-xs text-default hover:bg-elevated"
                      :style="{ paddingLeft: `${(h.level - 1) * 12 + 8}px` }" @click="editor?.scrollToHeading(h.pos)">
                {{ h.text }}
              </button>
              <p v-if="!outline.length" class="text-xs text-muted">Sem títulos no documento.</p>
            </div>
          </aside>
        </div>
      </div>
    </template>
  </UModal>
</template>
