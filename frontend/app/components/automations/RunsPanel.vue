<script setup lang="ts">
import type { components } from '~/types/api'

type Run = components['schemas']['AutomationRunOut']
type Detail = components['schemas']['AutomationRunDetailOut']

// Runs of one automation + step-by-step detail. Steps highlight their node on the canvas.
const props = defineProps<{ automationId: number; nodeLabel: (id: string) => string; version: number }>()
const selectedId = defineModel<number | null>('selected', { default: null })

const { api, unwrap, notifyError } = useApi()
const marks = useAutomationRunMarks()
const runs = ref<Run[]>([])
const total = ref(0)
const loading = ref(false)
const detail = ref<Detail | null>(null)

async function loadRuns() {
  loading.value = true
  try {
    const page = await unwrap(api.GET('/api/automations/{automation_id}/runs', { params: { path: { automation_id: props.automationId } } }))
    runs.value = page.items
    total.value = page.count
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}

async function loadDetail(id: number | null) {
  detail.value = null
  marks.statuses.value = {}
  marks.focus.value = null
  if (!id) return
  try {
    const run = await unwrap(api.GET('/api/automation-runs/{run_id}', { params: { path: { run_id: id } } }))
    if (selectedId.value !== id) return
    detail.value = run
    // last step per node wins (a node runs once, but be safe)
    marks.statuses.value = Object.fromEntries(run.steps.map(s => [s.node_id, s.status]))
  } catch (e) {
    notifyError(e)
  }
}

watch(() => props.version, loadRuns)
watch(selectedId, loadDetail, { immediate: true })
onMounted(loadRuns)
onBeforeUnmount(() => { marks.statuses.value = {}; marks.focus.value = null })

const pretty = (value: unknown) => JSON.stringify(value, null, 1)
</script>

<template>
  <div class="flex h-full flex-col">
    <template v-if="!detail && !selectedId">
      <div class="flex items-center justify-between border-b border-default px-4 py-2">
        <span class="text-sm text-muted">{{ total }} execução(ões)</span>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" size="xs" :loading="loading" @click="loadRuns" />
      </div>
      <div class="flex-1 overflow-y-auto">
        <p v-if="!runs.length && !loading" class="p-4 text-sm text-muted">Nenhuma execução ainda.</p>
        <button v-for="run in runs" :key="run.id" type="button"
                class="block w-full border-b border-default px-4 py-2.5 text-left hover:bg-elevated" @click="selectedId = run.id">
          <div class="flex items-center gap-2">
            <UBadge :label="RUN_STATUS[run.status]?.label ?? run.status" :color="RUN_STATUS[run.status]?.color" variant="subtle" size="sm" />
            <UBadge v-if="run.test" label="Teste" color="info" variant="outline" size="sm" />
            <span class="ml-auto text-xs text-muted">{{ formatDateTime(run.started_at ?? run.created_at) }}</span>
          </div>
          <p class="mt-1 text-xs text-muted">
            {{ run.sale_id ? `Venda #${run.sale_id}` : 'Sem venda' }}
            <span v-if="run.finished_at"> · fim {{ formatDateTime(run.finished_at) }}</span>
          </p>
          <p v-if="run.error" class="mt-1 line-clamp-2 text-xs text-error">{{ run.error }}</p>
        </button>
      </div>
    </template>

    <template v-else>
      <div class="flex items-center gap-2 border-b border-default px-4 py-2">
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" size="xs" @click="selectedId = null" />
        <span class="text-sm font-medium text-highlighted">Execução #{{ selectedId }}</span>
        <UBadge v-if="detail" :label="RUN_STATUS[detail.status]?.label" :color="RUN_STATUS[detail.status]?.color" variant="subtle" size="sm" />
      </div>
      <div v-if="detail" class="flex-1 space-y-3 overflow-y-auto p-4">
        <div class="space-y-0.5 text-xs text-muted">
          <p v-if="detail.sale_id">Venda: <NuxtLink :to="`/sales?sale=${detail.sale_id}`" class="text-primary underline">#{{ detail.sale_id }}</NuxtLink></p>
          <p>Início: {{ formatDateTime(detail.started_at) }} · Fim: {{ formatDateTime(detail.finished_at) }}</p>
          <p v-if="detail.run_after && detail.status === 'waiting'">Retoma em: {{ formatDateTime(detail.run_after) }}</p>
        </div>
        <UAlert v-if="detail.error" color="error" variant="subtle" :description="detail.error" />
        <p v-if="!detail.steps.length" class="text-sm text-muted">Nenhum passo executado.</p>
        <button v-for="step in detail.steps" :key="step.id" type="button"
                class="block w-full rounded-lg border border-default p-2.5 text-left hover:bg-elevated"
                :class="{ 'ring-2 ring-info': marks.focus.value === step.node_id }"
                @click="marks.focus.value = step.node_id">
          <div class="flex items-center gap-2">
            <span class="truncate text-sm font-medium text-highlighted">{{ nodeLabel(step.node_id) }}</span>
            <UBadge class="ml-auto" :label="RUN_STATUS[step.status]?.label ?? step.status" :color="RUN_STATUS[step.status]?.color" variant="subtle" size="sm" />
          </div>
          <p v-if="step.error" class="mt-1 text-xs text-error">{{ step.error }}</p>
          <pre v-if="Object.keys(step.output ?? {}).length" class="mt-1 max-h-32 overflow-auto whitespace-pre-wrap text-xs text-muted">{{ pretty(step.output) }}</pre>
        </button>
      </div>
    </template>
  </div>
</template>
