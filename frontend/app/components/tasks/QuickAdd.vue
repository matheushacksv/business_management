<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskDetailOut']
type Priority = Task['priority']
defineProps<{ autofocus?: boolean }>()
const emit = defineEmits<{ created: [task: Task] }>()

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('taskSectors').catch(notifyError)
const tasksVersion = useState('tasks-version', () => 0)  // bumped on create: an open /tasks list reloads

const blank = () => ({ title: '', description: '', priority: 'medium' as Priority, due_date: '', sector_id: null as number | null })
const form = reactive(blank())
const showDescription = ref(false)
const saving = ref(false)
const titleInput = useTemplateRef<{ inputRef: HTMLInputElement }>('titleInput')

async function submit() {
  const title = form.title.trim()
  if (!title || saving.value) return
  saving.value = true
  try {
    const task = await unwrap(api.POST('/api/task', { body: {
      title, description: form.description.trim(), priority: form.priority, due_date: form.due_date || null,
      sector_id: form.sector_id, checklist: [],
    } }))
    Object.assign(form, blank())
    showDescription.value = false
    tasksVersion.value++
    emit('created', task)
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
    nextTick(() => titleInput.value?.inputRef?.focus())
  }
}

async function createSector(name: string) {
  try {
    const sector = await unwrap(api.POST('/api/task-sector', { body: { name } }))
    await lookups.refresh('taskSectors')
    form.sector_id = sector.id
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <div class="flex flex-col gap-2">
    <UInput ref="titleInput" v-model="form.title" icon="i-lucide-plus" placeholder="Nova tarefa" size="lg" class="w-full"
            :autofocus="autofocus" :loading="saving" @keydown.enter.prevent="submit" />
    <div class="flex flex-wrap items-center gap-1.5">
      <UTooltip text="Prioridade">
        <USelect v-model="form.priority" :items="TASK_PRIORITY_OPTIONS" icon="i-lucide-flag" size="xs" class="w-28" />
      </UTooltip>
      <UTooltip text="Data">
        <UInput v-model="form.due_date" type="date" size="xs" class="w-36" :ui="{ trailing: 'pe-1' }">
          <template v-if="form.due_date" #trailing>
            <UButton icon="i-lucide-x" size="xs" color="neutral" variant="link" aria-label="Limpar data" @click="form.due_date = ''" />
          </template>
        </UInput>
      </UTooltip>
      <UTooltip text="Setor">
        <USelectMenu v-model="form.sector_id" :items="lookups.options.taskSectors.value" value-key="value" icon="i-lucide-tag"
                     :create-item="auth.can('tasks', 'create')" clear placeholder="Setor" size="xs" class="w-36"
                     @create="createSector" />
      </UTooltip>
      <UTooltip text="Descrição">
        <UButton icon="i-lucide-text" size="xs" color="neutral" :variant="showDescription ? 'soft' : 'ghost'" aria-label="Descrição"
                 @click="showDescription = !showDescription" />
      </UTooltip>
    </div>
    <UTextarea v-if="showDescription" v-model="form.description" :rows="2" autoresize size="sm" class="w-full"
               @keydown.enter="(e: KeyboardEvent) => (e.ctrlKey || e.metaKey) && submit()" />
  </div>
</template>
