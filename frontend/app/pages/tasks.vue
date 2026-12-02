<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskOut']
definePageMeta({ permission: ['tasks', 'view'] })

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('taskSectors').catch(notifyError)
const mine = useMyActivities()  // loaded by the floating buttons; 'dunning' = my dunning activities, not tasks
const STATUS = computed(() => [
  { label: 'Abertas', value: 'open' }, { label: 'Concluídas', value: 'done' }, { label: 'Todas', value: 'all' },
  ...(mine.items.value.length || filters.status === 'dunning'
    ? [{ label: mine.due.value ? `Cobrança (${mine.due.value})` : 'Cobrança', value: 'dunning' }] : []),
])

const filters = reactive({ search: '', sector_id: [] as number[], priority: [] as string[], status: 'open' })
useQueryFilters(filters)
const items = ref<Task[]>([])
const loading = ref(false)

async function load() {
  if (filters.status === 'dunning') return
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/task', { params: { query: filters as any } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(filters, load, { deep: true, immediate: true })

watch(useState('tasks-version', () => 0), load)  // created here or by the floating button

const selected = ref<number | null>(null)
const drawerOpen = ref(false)
function openTask(id: number) {
  selected.value = id
  drawerOpen.value = true
}
useQueryOpen('task', openTask, drawerOpen)

const cardId = ref<number | null>(null)
const cardOpen = ref(false)
function openCard(id: number) {
  cardId.value = id
  cardOpen.value = true
}
</script>

<template>
  <AppPage title="Tarefas">
    <template #toolbar>
      <template v-if="filters.status !== 'dunning'">
        <UInput v-model="filters.search" icon="i-lucide-search" placeholder="Buscar" class="w-56" />
        <USelectMenu v-model="filters.sector_id" :items="lookups.options.taskSectors.value" value-key="value" multiple placeholder="Setor" class="w-40" />
        <USelectMenu v-model="filters.priority" :items="TASK_PRIORITY_OPTIONS" value-key="value" multiple placeholder="Prioridade" class="w-40" />
      </template>
      <USelect v-model="filters.status" :items="STATUS" class="w-36" />
    </template>

    <TasksQuickAdd v-if="auth.can('tasks', 'create')" />

    <SPanel :padded="false">
      <ul v-if="filters.status === 'dunning'" class="divide-y divide-default">
        <TasksActivityRow v-for="a in mine.items.value" :key="a.id" :activity="a" @open="openCard" />
        <li v-if="!mine.items.value.length" class="px-4 py-3 text-sm text-dimmed">Nada.</li>
      </ul>
      <ul v-else class="divide-y divide-default" :class="{ 'opacity-70': loading }">
        <TasksRow v-for="t in items" :key="t.id" :task="t" @open="openTask" />
        <li v-if="!items.length && !loading" class="px-4 py-3 text-sm text-dimmed">Nada.</li>
      </ul>
    </SPanel>

    <TasksDrawer v-model:open="drawerOpen" :task-id="selected" />
    <TasksDunningCard v-if="cardId" v-model:open="cardOpen" :card-id="cardId" />
  </AppPage>
</template>
