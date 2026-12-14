<script setup lang="ts">
// Full-screen modal to edit the generated sale contract by hand
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ html: string; keys: string[]; title?: string; saving?: boolean }>()
const emit = defineEmits<{ save: [html: string] }>()
const confirm = useConfirm()

const html = ref('')
const initial = ref('')
type Point = { key: string; text: string; from: number; to: number }
const editor = ref<{
  insertKey: (key: string) => void; headings: () => { level: number; text: string; pos: number }[]; scrollToHeading: (pos: number) => void
  autoFields: () => Point[]; focusRange: (from: number, to: number) => void
}>()
const panel = ref(true)
const tab = ref<'review' | 'keys' | 'outline'>('keys')
const LABELS: Record<string, string> = {
  texto: 'Qualificação do contratante', contratado: 'Qualificação do contratado', contratado_nome: 'Nome do contratado',
  cnpj_contratado: 'CNPJ do contratado', cidade: 'Cidade (foro)', razao_social: 'Razão social do cliente', plano: 'Plano',
  entregaveis: 'Entregáveis do plano', adicionais: 'Adicionais', apostilas: 'Apostilas', forma_de_pagamento: 'Forma de pagamento',
  metade: 'Metade do valor', data_extenso: 'Data do contrato',
}
const points = ref<Point[]>([])
const reviewed = ref(new Set<number>())
const current = ref(-1)
const showAuto = ref(true)
const hasMarkers = computed(() => props.html.includes('data-type="auto"'))
const reviewedCount = computed(() => points.value.filter((_, i) => reviewed.value.has(i)).length)
const refreshPoints = () => nextTick(() => (points.value = editor.value?.autoFields() ?? []))
const preview = (text: string) => (text.length > 90 ? `${text.slice(0, 90)}…` : text)
function goTo(index: number) {
  const point = points.value[index]
  if (!point) return
  current.value = index
  editor.value?.focusRange(point.from, point.to)
}
function step(delta: 1 | -1) {
  if (!points.value.length) return
  if (delta === 1 && current.value >= 0) reviewed.value = new Set(reviewed.value).add(current.value)
  const next = current.value < 0 ? (delta === 1 ? 0 : points.value.length - 1) : current.value + delta
  if (next >= 0 && next < points.value.length) goTo(next)
  else if (delta === 1) tab.value = 'review'
}
function toggleReviewed(index: number) {
  const next = new Set(reviewed.value)
  if (!next.delete(index)) next.add(index)
  reviewed.value = next
}
const search = ref('')
const outline = ref<{ level: number; text: string; pos: number }[]>([])

watch(open, (value) => {
  if (!value) return
  html.value = initial.value = props.html
  search.value = ''
  reviewed.value = new Set()
  current.value = -1
  points.value = []
  showAuto.value = true
  tab.value = hasMarkers.value ? 'review' : 'keys'
  // the editor normalizes the HTML once it loads it: that is the baseline, not an edit
  nextTick(() => setTimeout(() => { initial.value = html.value; refreshPoints() }, 100))
})
watch(html, () => { if (open.value) refreshPoints() })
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
  if (open.value && e.altKey && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
    e.preventDefault()
    step(e.key === 'ArrowDown' ? 1 : -1)
    return
  }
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
          <template v-if="points.length">
            <UButton label="Anterior" icon="i-lucide-chevron-up" color="neutral" variant="outline" size="sm" @click="step(-1)" />
            <UButton label="Próximo ponto" icon="i-lucide-chevron-down" color="neutral" variant="outline" size="sm" @click="step(1)" />
          </template>
          <UButton :icon="panel ? 'i-lucide-panel-right-close' : 'i-lucide-panel-right-open'" color="neutral" variant="ghost" size="sm" class="hidden lg:inline-flex"
                   aria-label="Alternar painel" @click="panel = !panel" />
          <UButton label="Cancelar" color="neutral" variant="outline" size="sm" @click="close" />
          <UButton label="Salvar" icon="i-lucide-check" size="sm" :loading="saving" @click="save" />
        </header>
        <div class="flex min-h-0 flex-1">
          <div class="min-w-0 flex-1">
            <SalesContractEditor ref="editor" v-model="html" :keys="keys" :highlight="showAuto" page />
          </div>
          <aside v-if="panel" class="hidden w-72 shrink-0 flex-col gap-3 border-l border-default p-3 lg:flex">
            <div class="flex gap-1">
              <UButton label="Revisão" size="xs" :variant="tab === 'review' ? 'soft' : 'ghost'" color="neutral" @click="tab = 'review'" />
              <UButton label="Chaves" size="xs" :variant="tab === 'keys' ? 'soft' : 'ghost'" color="neutral" @click="tab = 'keys'" />
              <UButton label="Estrutura" size="xs" :variant="tab === 'outline' ? 'soft' : 'ghost'" color="neutral" @click="tab = 'outline'" />
            </div>
            <template v-if="tab === 'review'">
              <p v-if="!hasMarkers" class="text-xs text-muted">Este contrato foi gerado antes da marcação dos campos. Gere novamente para revisar os pontos.</p>
              <template v-else>
                <USwitch v-model="showAuto" label="Destacar campos gerados" size="sm" />
                <p class="text-xs font-medium text-highlighted">{{ reviewedCount }}/{{ points.length }} revisados</p>
                <div class="min-h-0 flex-1 space-y-1 overflow-auto">
                  <div v-for="(p, i) in points" :key="`${p.key}-${i}`" class="flex items-start gap-2 rounded px-2 py-1.5 hover:bg-elevated"
                       :class="{ 'bg-elevated': current === i }">
                    <UCheckbox :model-value="reviewed.has(i)" aria-label="Revisado" @update:model-value="toggleReviewed(i)" />
                    <button type="button" class="min-w-0 flex-1 text-left" @click="goTo(i)">
                      <span class="block text-xs font-medium text-highlighted">{{ LABELS[p.key] ?? p.key }}</span>
                      <span class="block text-xs text-muted">{{ preview(p.text) }}</span>
                    </button>
                  </div>
                  <p v-if="!points.length" class="text-xs text-muted">Nenhum campo gerado no documento.</p>
                </div>
                <p class="text-xs text-muted">Alt+↓ / Alt+↑ para navegar.</p>
              </template>
            </template>
            <template v-else-if="tab === 'keys'">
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
