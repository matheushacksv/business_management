<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskOut']
definePageMeta({ permission: ['tasks', 'view'] })

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('taskSectors').catch(notifyError)
const canChange = computed(() => auth.can('tasks', 'change'))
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

const quickTitle = ref('')
async function quickAdd() {
  const title = quickTitle.value.trim()
  if (!title) return
  try {
    await unwrap(api.POST('/api/task', { body: { title, description: '', priority: 'medium', checklist: [] } }))
    quickTitle.value = ''
    await load()
  } catch (e) {
    notifyError(e)
  }
}

async function toggle(t: Task) {
  try {
    await unwrap(api.PATCH('/api/task/{task_id}', { params: { path: { task_id: t.id } }, body: { done: !t.done } }))
    await load()
  } catch (e) {
    notifyError(e)
  }
}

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

    <UInput v-if="auth.can('tasks', 'create')" v-model="quickTitle" icon="i-lucide-plus" placeholder="Nova tarefa" size="lg"
            class="w-full" @keydown.enter="quickAdd" />

    <SPanel :padded="false">
      <ul class="divide-y divide-default" :class="{ 'opacity-70': loading }">
        <li v-for="t in items" :key="t.id" class="flex cursor-pointer items-center gap-3 px-4 py-2.5 hover:bg-elevated/50"
            @click="openTask(t.id)">
          <UButton :icon="t.done ? 'i-lucide-circle-check' : 'i-lucide-circle'" variant="link" :color="t.done ? 'success' : 'neutral'"
                   class="-m-1 shrink-0 p-1" :disabled="!canChange" :aria-label="t.done ? 'Reabrir' : 'Concluir'" @click.stop="toggle(t)" />
          <p class="min-w-0 flex-1 truncate text-sm" :class="t.done ? 'text-muted line-through' : 'text-highlighted'">{{ t.title }}</p>
          <span v-if="t.checklist_total" class="text-xs tabular text-dimmed">
            <UIcon name="i-lucide-list-checks" class="mr-0.5 size-3.5 align-[-2px]" />{{ t.checklist_done }}/{{ t.checklist_total }}
          </span>
          <UBadge v-if="t.sector" :label="t.sector.name" color="neutral" variant="outline" size="sm" />
          <UBadge :label="TASK_PRIORITY[t.priority].label" :color="TASK_PRIORITY[t.priority].color" variant="subtle" size="sm" />
          <span v-if="t.due_date" class="w-20 text-right text-xs tabular"
                :class="!t.done && t.due_date < today() ? 'text-error' : 'text-muted'">{{ formatDate(t.due_date) }}</span>
          <span v-else class="w-20" />
        </li>
        <li v-if="!items.length && !loading" class="px-4 py-3 text-sm text-dimmed">Nada.</li>
      </ul>
    </SPanel>

    <TasksDrawer v-model:open="drawerOpen" :task-id="selected" @changed="load" />
  </AppPage>
</template>
