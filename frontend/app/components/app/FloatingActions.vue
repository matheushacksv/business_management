<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskOut']
// Round buttons at the bottom-right of every page; hidden while the assistant window (same corner) is open
const auth = useAuth()
const { api, unwrap, notifyError, notifySuccess } = useApi()
const assistantOpen = useState('assistant-open', () => false)
const tasksVersion = useState('tasks-version', () => 0)  // bumped by every create/tick/edit: lists here reload

const taskOpen = ref(false)
const view = ref<'open' | 'today' | 'done' | 'dunning'>('open')
const mine = useMyActivities()  // dunning activities of my cards: own tab, only when there are some
const VIEWS = computed(() => [
  { label: 'Abertas', value: 'open' }, { label: 'Hoje', value: 'today' }, { label: 'Concluídas', value: 'done' },
  ...(mine.items.value.length ? [{ label: mine.due.value ? `Cobrança (${mine.due.value})` : 'Cobrança', value: 'dunning' }] : []),
])
const openTasks = ref<Task[]>([])  // always loaded: feeds the badge, "Abertas" and "Hoje"
const doneTasks = ref<Task[]>([])

async function loadOpen() {
  if (!auth.can('tasks')) return
  try {
    openTasks.value = await unwrap(api.GET('/api/task', { params: { query: { status: 'open' } } }))
  } catch (e) {
    notifyError(e)
  }
}
async function loadDone() {
  if (!taskOpen.value || view.value !== 'done') return
  try {
    // ponytail: fetches every done task and shows the 30 latest; add a limit param if the history gets large
    doneTasks.value = (await unwrap(api.GET('/api/task', { params: { query: { status: 'done' } } }))).slice(0, 30)
  } catch (e) {
    notifyError(e)
  }
}
watch(() => [auth.me.value?.id, tasksVersion.value], loadOpen, { immediate: true })
watch([tasksVersion, view, taskOpen], loadDone)
watch(taskOpen, (open) => { if (open) view.value = 'open' })
watch(() => [auth.me.value?.id, mine.version.value], mine.load, { immediate: true })
watch(() => mine.items.value.length, (n) => { if (!n && view.value === 'dunning') view.value = 'open' })
const badge = computed(() => openTasks.value.length + mine.due.value)

const list = computed(() => view.value === 'done' ? doneTasks.value
  : view.value === 'today' ? openTasks.value.filter(t => t.due_date && t.due_date <= today())
    : openTasks.value)

// The drawer is a modal: the popover closes first so focus/dismiss layers don't fight
const selected = ref<number | null>(null)
const drawerOpen = ref(false)
function openTask(id: number) {
  taskOpen.value = false
  selected.value = id
  drawerOpen.value = true
}
const cardId = ref<number | null>(null)
const cardOpen = ref(false)
function openCard(id: number) {
  taskOpen.value = false
  cardId.value = id
  cardOpen.value = true
}
</script>

<template>
  <div v-show="!assistantOpen" class="fixed right-4 bottom-4 z-40 flex flex-col items-center gap-2">
    <UPopover v-if="auth.can('tasks')" v-model:open="taskOpen" :content="{ side: 'top', align: 'end' }">
      <UTooltip text="Tarefas" :disabled="taskOpen">
        <UChip :text="badge" :show="badge > 0" size="3xl" color="neutral" inset>
          <UButton icon="i-lucide-list-plus" color="neutral" variant="outline" class="rounded-full bg-default p-2.5 shadow-lg"
                   aria-label="Tarefas" />
        </UChip>
      </UTooltip>
      <template #content>
        <div class="flex max-h-[70dvh] w-[24rem] max-w-[calc(100vw-2rem)] flex-col gap-3 p-3">
          <TasksQuickAdd v-if="auth.can('tasks', 'create')" autofocus @created="notifySuccess('Tarefa criada')" />
          <div class="flex items-center gap-2">
            <UTabs v-model="view" :items="VIEWS" :content="false" size="xs" class="flex-1" />
            <UButton to="/tasks" icon="i-lucide-arrow-up-right" size="xs" color="neutral" variant="ghost" aria-label="Abrir tarefas"
                     @click="taskOpen = false" />
          </div>
          <ul v-if="view === 'dunning'" class="-mx-1 min-h-0 flex-1 divide-y divide-default overflow-y-auto">
            <TasksActivityRow v-for="a in mine.items.value" :key="a.id" :activity="a" compact @open="openCard" />
          </ul>
          <ul v-else class="-mx-1 min-h-0 flex-1 divide-y divide-default overflow-y-auto">
            <TasksRow v-for="t in list" :key="t.id" :task="t" compact @open="openTask" />
            <li v-if="!list.length" class="px-2 py-2 text-sm text-dimmed">Nenhuma tarefa</li>
          </ul>
        </div>
      </template>
    </UPopover>
    <UTooltip v-if="auth.me.value?.is_admin" text="Assistente (Ctrl+J)">
      <UButton icon="i-lucide-sparkles" class="rounded-full p-2.5 shadow-lg" aria-label="Assistente" @click="assistantOpen = true" />
    </UTooltip>
  </div>
  <TasksDrawer v-if="auth.can('tasks')" v-model:open="drawerOpen" :task-id="selected" />
  <TasksDunningCard v-if="cardId" v-model:open="cardOpen" :card-id="cardId" />
</template>
