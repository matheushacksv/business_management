<script setup lang="ts">
import { VueFlow, useVueFlow, MarkerType, type Connection } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import type { components } from '~/types/api'

type Automation = components['schemas']['AutomationOut']
// Vue Flow's own Node/Edge generics are huge to typecheck; the canvas only needs these shapes
type Node = { id: string; type?: string; position: { x: number; y: number }; data: Record<string, any>; deletable?: boolean }
type Edge = { id: string; source: string; target: string; sourceHandle?: string | null; [key: string]: any }
type BlockKind = 'condition' | 'wait' | { action: string }
definePageMeta({ permission: ['automations', 'view'], layout: 'default' })

const route = useRoute()
const id = Number(route.params.id)
const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
const { catalog, ensure, action: actionDef } = useAutomationCatalog()
const { screenToFlowCoordinate, getSelectedNodes, getSelectedEdges, removeNodes, removeEdges, fitView, addEdges, vueFlowRef } = useVueFlow()
const readonly = computed(() => !auth.can('automations', 'change'))

// ---- state
const ready = ref(false)
const form = reactive({ name: '', description: '', active: false, company_id: null as number | null })
const nodes = ref<Node[]>([])
const edges = ref<Edge[]>([])
const selectedId = ref<string | null>(null)
const panel = ref<'node' | 'runs'>('node')
const runsVersion = ref(0)
const selectedRun = ref<number | null>(null)
const saving = ref(false)
const baseline = ref('')

const triggerNode = computed(() => nodes.value.find(n => n.type === 'trigger'))
const trigger = computed<string>({
  get: () => triggerNode.value?.data?.trigger ?? 'sale_created',
  set: (value) => { if (triggerNode.value) triggerNode.value.data = { ...triggerNode.value.data, trigger: value } },
})
const selectedNode = computed(() => nodes.value.find(n => n.id === selectedId.value))

const decorate = (edge: Edge): Edge => ({
  ...edge,
  type: 'smoothstep',
  markerEnd: MarkerType.ArrowClosed,
  class: edge.sourceHandle ? `edge-${edge.sourceHandle}` : undefined,
  label: edge.sourceHandle === 'yes' ? 'Sim' : edge.sourceHandle === 'no' ? 'Não' : undefined,
})

// Exactly the backend contract: nothing but id/type/position/data and id/source/target/sourceHandle
function serialize() {
  return {
    nodes: nodes.value.map(n => ({
      id: n.id, type: n.type as 'trigger', position: { x: Math.round(n.position.x), y: Math.round(n.position.y) }, data: n.data,
    })),
    edges: edges.value.map(e => ({
      id: e.id, source: e.source, target: e.target, sourceHandle: (e.sourceHandle ?? null) as 'yes' | 'no' | null,
    })),
  }
}
const snapshot = () => JSON.stringify({ form, graph: serialize() })
const dirty = computed(() => ready.value && snapshot() !== baseline.value)

function apply(automation: Automation) {
  Object.assign(form, {
    name: automation.name, description: automation.description, active: automation.active, company_id: automation.company_id,
  })
  nodes.value = automation.graph.nodes.map(n => ({
    id: n.id, type: n.type, position: n.position, data: n.data, ...(n.type === 'trigger' ? { deletable: false } : {}),
  }))
  if (!nodes.value.some(n => n.type === 'trigger')) {
    nodes.value.unshift({ id: 'trigger', type: 'trigger', position: { x: 80, y: 160 }, data: { trigger: automation.trigger }, deletable: false })
  }
  edges.value = automation.graph.edges.map(e => decorate({ ...e, sourceHandle: e.sourceHandle ?? undefined }))
  baseline.value = snapshot()
}

onMounted(async () => {
  try {
    await Promise.all([ensure(), lookups.ensure('companies')])
    apply(await unwrap(api.GET('/api/automations/{automation_id}', { params: { path: { automation_id: id } } })))
    ready.value = true
    // Child components may normalize node data on mount: take the baseline after that settles.
    await nextTick()
    baseline.value = snapshot()
    nextTick(() => fitView({ padding: 0.3, maxZoom: 1 }))
  } catch (e) {
    notifyError(e)
    navigateTo('/automations')
  }
})

// ---- save
async function save(): Promise<boolean> {
  saving.value = true
  try {
    const saved = await unwrap(api.PUT('/api/automations/{automation_id}', {
      params: { path: { automation_id: id } },
      body: { ...form, trigger: trigger.value, graph: serialize() },
    }))
    form.active = saved.active
    baseline.value = snapshot()
    notifySuccess('Automação salva')
    return true
  } catch (e) {
    notifyError(e)
    return false
  } finally {
    saving.value = false
  }
}

// ---- unsaved changes guard
onBeforeRouteLeave(async () => {
  if (!dirty.value) return true
  return await confirm({
    title: 'Sair sem salvar?', description: 'As alterações desta automação serão perdidas.',
    confirmLabel: 'Sair sem salvar', color: 'warning', icon: 'i-lucide-log-out',
  })
})
const beforeUnload = (e: BeforeUnloadEvent) => { if (dirty.value) e.preventDefault() }
onMounted(() => window.addEventListener('beforeunload', beforeUnload))
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

// ---- palette / canvas
const palette = computed(() => {
  const actions = catalog.value?.actions ?? []
  return [
    { title: 'Lógica', blocks: [
      { label: 'Condição (Se)', icon: 'i-lucide-git-branch', kind: 'condition' as BlockKind },
      { label: 'Aguardar', icon: 'i-lucide-hourglass', kind: 'wait' as BlockKind },
    ] },
    ...(['pipedrive', 'system'] as const).map(prefix => ({
      title: prefix === 'pipedrive' ? 'Pipedrive' : 'Sistema',
      blocks: actions.filter(a => a.key.startsWith(`${prefix}.`)).map(a => ({
        label: a.label, icon: ACTION_ICONS[a.key] ?? 'i-lucide-play', kind: { action: a.key } as BlockKind,
      })),
    })),
  ]
})

let seq = 0
const uid = (prefix: string) => `${prefix}${Date.now().toString(36)}${(seq++).toString(36)}`

function addBlock(kind: BlockKind, position: { x: number; y: number }) {
  if (readonly.value) return
  const node: Node = typeof kind === 'string'
    ? { id: uid('n'), type: kind, position, data: kind === 'condition' ? { all: [{}] } : { amount: 1, unit: 'hours' } }
    : { id: uid('n'), type: 'action', position, data: { action: kind.action, params: {} } }
  node.position = { x: Math.round(position.x / 20) * 20, y: Math.round(position.y / 20) * 20 }
  nodes.value = [...nodes.value, node]
  selectedId.value = node.id
  panel.value = 'node'
}

function onDragStart(event: DragEvent, kind: BlockKind) {
  event.dataTransfer?.setData('application/x-automation-block', JSON.stringify(kind))
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
}
function onDrop(event: DragEvent) {
  const raw = event.dataTransfer?.getData('application/x-automation-block')
  if (!raw) return
  addBlock(JSON.parse(raw), screenToFlowCoordinate({ x: event.clientX, y: event.clientY }))
}
function addAtCenter(kind: BlockKind) {
  const box = vueFlowRef.value?.getBoundingClientRect()
  const center = box ? { x: box.left + box.width / 2, y: box.top + box.height / 2 } : { x: 300, y: 200 }
  addBlock(kind, screenToFlowCoordinate(center))
}

function onConnect(c: Connection) {
  if (readonly.value || c.source === c.target) return
  const handle = c.sourceHandle ?? null
  if (edges.value.some(e => e.source === c.source && e.target === c.target && (e.sourceHandle ?? null) === handle)) return
  addEdges([decorate({ id: uid('e'), source: c.source, target: c.target, sourceHandle: handle ?? undefined })])
}

function updateNode(data: Record<string, any>) {
  const node = selectedNode.value
  if (node) node.data = data
}
function removeSelection() {
  const list = getSelectedNodes.value.filter(n => n.type !== 'trigger')
  removeNodes(list)
  removeEdges(getSelectedEdges.value)
  if (list.some(n => n.id === selectedId.value)) selectedId.value = null
}
function removeNode() {
  const node = selectedNode.value
  if (!node || node.type === 'trigger') return
  removeNodes([node])
  selectedId.value = null
}
const onNodeClick = ({ node }: { node: Node }) => { selectedId.value = node.id; panel.value = 'node' }

const nodeLabel = (nodeId: string) => {
  const node = nodes.value.find(n => n.id === nodeId)
  if (!node) return nodeId
  return ({ trigger: 'Gatilho', condition: 'Condição (Se)', wait: 'Aguardar' } as Record<string, string>)[node.type ?? '']
    ?? actionDef(node.data?.action)?.label ?? 'Ação'
}
const marks = useAutomationRunMarks()
watch(() => marks.focus.value, (nodeId) => {
  if (nodeId) selectedId.value = nodeId
})

// ---- header selects
const companyItems = computed(() => [
  ...(auth.me.value?.is_admin ? [{ label: 'Todas as empresas', value: 'all' }] : []),
  ...lookups.options.companies.value,
])
const companyModel = computed({
  get: () => form.company_id ?? 'all',
  set: (value: string | number) => { form.company_id = value === 'all' ? null : Number(value) },
})
const triggerItems = computed(() => (catalog.value?.triggers ?? []).map(t => ({ label: t.label, value: t.key })))

// ---- test with a sale
const testOpen = ref(false)
const testSale = ref<number | null>(null)
const testing = ref(false)
async function openTest() {
  if (dirty.value && !await save()) return
  testSale.value = null
  testOpen.value = true
}
async function runTest() {
  if (!testSale.value) return
  testing.value = true
  try {
    const run = await unwrap(api.POST('/api/automations/{automation_id}/test', {
      params: { path: { automation_id: id } }, body: { sale_id: testSale.value },
    }))
    testOpen.value = false
    runsVersion.value++
    selectedRun.value = run.id
    panel.value = 'runs'
    notifySuccess('Teste executado')
  } catch (e) {
    notifyError(e)
  } finally {
    testing.value = false
  }
}
</script>

<template>
  <UDashboardPanel id="automation-editor" :ui="{ body: 'p-0 sm:p-0 gap-0 sm:gap-0 overflow-hidden' }">
    <template #header>
      <UDashboardNavbar :ui="{ root: 'border-default', left: 'min-w-0 flex-1' }">
        <template #leading>
          <UDashboardSidebarCollapse />
          <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" to="/automations" aria-label="Voltar" />
        </template>
        <template #title>
          <UInput v-model="form.name" variant="ghost" placeholder="Nome da automação" maxlength="160" :disabled="readonly"
                  class="w-72 max-w-full" :ui="{ base: 'font-display font-semibold tracking-tight text-base' }" />
          <UBadge v-if="dirty" label="Não salvo" color="warning" variant="subtle" size="sm" class="ml-2" />
        </template>
        <template #right>
          <label class="flex items-center gap-2 text-sm">
            <USwitch v-model="form.active" :disabled="readonly" /> Ativa
          </label>
          <UButton label="Testar com venda…" icon="i-lucide-flask-conical" color="neutral" variant="outline"
                   :disabled="!ready || !auth.can('automations', 'change')" @click="openTest" />
          <UButton label="Salvar" icon="i-lucide-save" :loading="saving" :disabled="!ready || readonly" @click="save" />
          <UColorModeButton color="neutral" variant="ghost" />
        </template>
      </UDashboardNavbar>
      <UDashboardToolbar :ui="{ root: 'border-default py-2 h-auto' }">
        <div class="flex w-full flex-wrap items-center gap-2">
          <UInput v-model="form.description" icon="i-lucide-text" placeholder="Descrição (opcional)" :disabled="readonly" class="w-80" />
          <USelectMenu v-model="companyModel" :items="companyItems" value-key="value" :disabled="readonly" class="w-52" />
          <USelectMenu v-model="trigger" :items="triggerItems" value-key="value" icon="i-lucide-zap" :disabled="readonly" class="w-56" />
          <UButton v-if="!readonly" label="Remover seleção" icon="i-lucide-trash-2" color="neutral" variant="ghost" size="sm" class="ml-auto"
                   @click="removeSelection" />
        </div>
      </UDashboardToolbar>
    </template>

    <template #body>
      <div v-if="!ready" class="flex flex-1 items-center justify-center text-muted">
        <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin" />
      </div>
      <div v-else class="flex h-full min-h-0 flex-1">
        <!-- palette -->
        <aside class="w-56 shrink-0 space-y-4 overflow-y-auto border-r border-default p-3">
          <p class="text-xs text-muted">Arraste os blocos para o canvas ou clique para adicionar.</p>
          <div v-for="group in palette" :key="group.title" class="space-y-1.5">
            <p class="text-xs font-semibold uppercase tracking-wide text-muted">{{ group.title }}</p>
            <button v-for="block in group.blocks" :key="block.label" type="button" :draggable="!readonly" :disabled="readonly"
                    class="flex w-full cursor-grab items-center gap-2 rounded-lg border border-default bg-elevated px-2.5 py-2 text-left text-sm hover:border-primary active:cursor-grabbing"
                    @dragstart="onDragStart($event, block.kind)" @click="addAtCenter(block.kind)">
              <UIcon :name="block.icon" class="size-4 shrink-0 text-muted" />
              <span class="truncate">{{ block.label }}</span>
            </button>
          </div>
        </aside>

        <!-- canvas -->
        <div class="relative min-w-0 flex-1" @dragover.prevent @drop.prevent="onDrop">
          <VueFlow v-model:nodes="nodes" v-model:edges="edges" :snap-to-grid="true" :snap-grid="[20, 20]"
                   :delete-key-code="readonly ? null : ['Backspace', 'Delete']" :nodes-draggable="!readonly" :nodes-connectable="!readonly"
                   :min-zoom="0.2" :max-zoom="1.5" :default-viewport="{ zoom: 1 }"
                   @connect="onConnect" @node-click="onNodeClick" @pane-click="selectedId = null">
            <Background pattern-color="var(--ui-border-accented)" :gap="20" />
            <Controls position="bottom-left" />
            <MiniMap pannable zoomable />
            <template #node-trigger="props"><AutomationsTriggerNode v-bind="props" /></template>
            <template #node-condition="props"><AutomationsConditionNode v-bind="props" /></template>
            <template #node-wait="props"><AutomationsWaitNode v-bind="props" /></template>
            <template #node-action="props"><AutomationsActionNode v-bind="props" /></template>
          </VueFlow>
        </div>

        <!-- side panel -->
        <aside class="flex w-80 shrink-0 flex-col border-l border-default">
          <div class="flex gap-1 border-b border-default p-2">
            <UButton label="Bloco" icon="i-lucide-sliders-horizontal" size="sm" :color="panel === 'node' ? 'primary' : 'neutral'"
                     :variant="panel === 'node' ? 'soft' : 'ghost'" @click="panel = 'node'" />
            <UButton label="Execuções" icon="i-lucide-history" size="sm" :color="panel === 'runs' ? 'primary' : 'neutral'"
                     :variant="panel === 'runs' ? 'soft' : 'ghost'" @click="panel = 'runs'" />
          </div>
          <div class="min-h-0 flex-1 overflow-y-auto">
            <AutomationsRunsPanel v-show="panel === 'runs'" v-model:selected="selectedRun" :automation-id="id"
                                  :node-label="nodeLabel" :version="runsVersion" class="h-full" />
            <template v-if="panel === 'node'">
              <AutomationsNodeForm v-if="selectedNode" :key="selectedNode.id" :node="selectedNode as any" :readonly="readonly"
                                   @update="updateNode" @remove="removeNode" />
              <p v-else class="p-4 text-sm text-muted">Selecione um bloco no canvas para editar.</p>
            </template>
          </div>
        </aside>
      </div>

      <UModal v-model:open="testOpen" title="Testar com venda"
              description="Executa as ações de verdade usando os dados da venda escolhida.">
        <template #body>
          <UFormField label="Venda" required>
            <AppSaleSelect v-model="testSale" :company-id="form.company_id" />
          </UFormField>
        </template>
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton label="Cancelar" color="neutral" variant="ghost" @click="testOpen = false" />
            <UButton label="Executar teste" icon="i-lucide-play" :loading="testing" :disabled="!testSale" @click="runTest" />
          </div>
        </template>
      </UModal>
    </template>
  </UDashboardPanel>
</template>

<style>
.vue-flow__edge.edge-yes .vue-flow__edge-path { stroke: var(--ui-success); }
.vue-flow__edge.edge-no .vue-flow__edge-path { stroke: var(--ui-error); }
.vue-flow__edge-path { stroke-width: 2; }
.vue-flow__edge-text { fill: var(--ui-text); font-size: 11px; }
.vue-flow__edge-textbg { fill: var(--ui-bg); }
.vue-flow__handle { width: 12px; height: 12px; background: var(--ui-primary); border: 2px solid var(--ui-bg); }
.vue-flow__node.selected { box-shadow: none; }
.vue-flow__controls { box-shadow: none; border: 1px solid var(--ui-border); border-radius: 0.5rem; overflow: hidden; }
.vue-flow__controls-button { background: var(--ui-bg-elevated); color: var(--ui-text); border-bottom-color: var(--ui-border); fill: currentColor; }
.vue-flow__controls-button:hover { background: var(--ui-bg-accented); }
.vue-flow__minimap { background: var(--ui-bg-elevated); border: 1px solid var(--ui-border); border-radius: 0.5rem; }
.vue-flow__minimap-mask { fill: var(--ui-bg); fill-opacity: 0.6; }
.vue-flow__minimap-node { fill: var(--ui-bg-accented); }
</style>
