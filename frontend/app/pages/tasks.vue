<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskOut']
definePageMeta({ permission: ['tasks', 'view'] })

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('taskSectors').catch(notifyError)
const STATUS = [{ label: 'Abertas', value: 'open' }, { label: 'Concluídas', value: 'done' }, { label: 'Todas', value: 'all' }]

const filters = reactive({ search: '', sector_id: [] as number[], priority: [] as string[], status: 'open' })
useQueryFilters(filters)
const items = ref<Task[]>([])
const loading = ref(false)

async function load() {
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
</script>

<template>
  <AppPage title="Tarefas">
    <template #toolbar>
      <UInput v-model="filters.search" icon="i-lucide-search" placeholder="Buscar" class="w-56" />
      <USelectMenu v-model="filters.sector_id" :items="lookups.options.taskSectors.value" value-key="value" multiple placeholder="Setor" class="w-40" />
      <USelectMenu v-model="filters.priority" :items="TASK_PRIORITY_OPTIONS" value-key="value" multiple placeholder="Prioridade" class="w-40" />
      <USelect v-model="filters.status" :items="STATUS" class="w-36" />
    </template>

    <TasksQuickAdd v-if="auth.can('tasks', 'create')" />

    <SPanel :padded="false">
      <ul class="divide-y divide-default" :class="{ 'opacity-70': loading }">
        <TasksRow v-for="t in items" :key="t.id" :task="t" @open="openTask" />
        <li v-if="!items.length && !loading" class="px-4 py-3 text-sm text-dimmed">Nada.</li>
      </ul>
    </SPanel>

    <TasksDrawer v-model:open="drawerOpen" :task-id="selected" />
  </AppPage>
</template>
