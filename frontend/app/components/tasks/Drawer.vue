<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskDetailOut']
type Item = components['schemas']['TaskChecklistItemOut']
type Patch = components['schemas']['PatchTask']
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ taskId: number | null }>()
const emit = defineEmits<{ changed: [] }>()
const tasksVersion = useState('tasks-version', () => 0)  // every open task list (page, floating button) reloads
function changed() {
  tasksVersion.value++
  emit('changed')
}

const { api, unwrap, notifyError, notifySuccess } = useApi()
const confirm = useConfirm()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('taskSectors').catch(notifyError)
const canChange = computed(() => auth.can('tasks', 'change'))

const task = ref<Task | null>(null)
// Edited copy: text fields save on change (blur), selects as soon as they change
const form = reactive({ title: '', description: '', priority: 'medium' as Task['priority'], due_date: '', sector_id: null as number | null })
const newItem = ref('')

function fill(t: Task) {
  task.value = t
  Object.assign(form, { title: t.title, description: t.description, priority: t.priority, due_date: t.due_date ?? '', sector_id: t.sector?.id ?? null })
}

async function load() {
  if (!props.taskId) return
  try {
    fill(await unwrap(api.GET('/api/task/{task_id}', { params: { path: { task_id: props.taskId } } })))
  } catch (e) {
    notifyError(e)
    open.value = false
  }
}

watch(() => [props.taskId, open.value], () => {
  if (open.value) {
    task.value = null
    newItem.value = ''
    load()
  }
}, { immediate: true })

async function patch(body: Patch) {
  if (!task.value) return
  try {
    fill(await unwrap(api.PATCH('/api/task/{task_id}', { params: { path: { task_id: task.value.id } }, body })))
    changed()
  } catch (e) {
    notifyError(e)
    fill(task.value)
  }
}

function saveTitle() {
  const title = form.title.trim()
  if (!title) form.title = task.value!.title
  else if (title !== task.value!.title) patch({ title })
}

async function createSector(name: string) {
  try {
    const sector = await unwrap(api.POST('/api/task-sector', { body: { name } }))
    await lookups.refresh('taskSectors')
    await patch({ sector_id: sector.id })
  } catch (e) {
    notifyError(e)
  }
}

async function remove() {
  if (!task.value || !await confirm({ title: 'Excluir tarefa?' })) return
  try {
    await unwrap(api.DELETE('/api/task/{task_id}', { params: { path: { task_id: task.value.id } } }))
    notifySuccess('Tarefa excluída')
    open.value = false
    changed()
  } catch (e) {
    notifyError(e)
  }
}

// Checklist
async function addItem() {
  const text = newItem.value.trim()
  if (!text || !task.value) return
  try {
    const item = await unwrap(api.POST('/api/task/{task_id}/checklist', { params: { path: { task_id: task.value.id } }, body: { text } }))
    task.value.checklist.push(item)
    newItem.value = ''
    changed()
  } catch (e) {
    notifyError(e)
  }
}

async function patchItem(item: Item, body: { text?: string; done?: boolean }) {
  if (body.text !== undefined && !(body.text = body.text.trim())) return load()  // emptied: back to the saved text
  try {
    Object.assign(item, await unwrap(api.PATCH('/api/task-checklist/{item_id}', { params: { path: { item_id: item.id } }, body })))
    changed()
  } catch (e) {
    notifyError(e)
  }
}

async function removeItem(item: Item) {
  try {
    await unwrap(api.DELETE('/api/task-checklist/{item_id}', { params: { path: { item_id: item.id } } }))
    task.value!.checklist = task.value!.checklist.filter(i => i.id !== item.id)
    changed()
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <USlideover v-model:open="open" title="Tarefa" :ui="{ content: 'max-w-xl' }">
    <template #body>
      <div v-if="!task" class="space-y-3">
        <USkeleton class="h-10 w-full" />
        <USkeleton class="h-40 w-full" />
      </div>

      <div v-else class="space-y-5">
        <div class="flex items-start gap-2">
          <UButton :icon="task.done ? 'i-lucide-circle-check' : 'i-lucide-circle'" variant="link" :color="task.done ? 'success' : 'neutral'"
                   class="mt-1 shrink-0 p-1" :disabled="!canChange" :aria-label="task.done ? 'Reabrir' : 'Concluir'"
                   @click="patch({ done: !task.done })" />
          <UInput v-model="form.title" :disabled="!canChange" variant="ghost" size="xl" class="flex-1"
                  :ui="{ base: 'font-display text-lg font-semibold' }" aria-label="Título"
                  @change="saveTitle" @keydown.enter="($event.target as HTMLInputElement).blur()" />
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <UFormField label="Prioridade">
            <USelect v-model="form.priority" :items="TASK_PRIORITY_OPTIONS" :disabled="!canChange" class="w-full"
                     @update:model-value="(v: string) => patch({ priority: v as Task['priority'] })" />
          </UFormField>
          <UFormField label="Data">
            <UInput v-model="form.due_date" type="date" :disabled="!canChange" class="w-full"
                    @change="patch({ due_date: form.due_date || null })" />
          </UFormField>
          <UFormField label="Setor">
            <USelectMenu v-model="form.sector_id" :items="lookups.options.taskSectors.value" value-key="value" :disabled="!canChange"
                         :create-item="auth.can('tasks', 'create')" clear placeholder="Nenhum" class="w-full"
                         @update:model-value="(v: string | number | null) => patch({ sector_id: (v as number | null) ?? null })" @create="createSector" />
          </UFormField>
        </div>

        <UFormField label="Descrição">
          <UTextarea v-model="form.description" :rows="3" autoresize :disabled="!canChange" class="w-full"
                     @change="form.description !== task.description && patch({ description: form.description })" />
        </UFormField>

        <div class="space-y-1">
          <p class="text-sm font-medium text-highlighted">Checklist</p>
          <div v-for="item in task.checklist" :key="item.id" class="group flex items-center gap-1">
            <UButton :icon="item.done ? 'i-lucide-circle-check' : 'i-lucide-circle'" size="sm" variant="link"
                     :color="item.done ? 'success' : 'neutral'" class="shrink-0 p-1" :disabled="!canChange"
                     :aria-label="item.done ? 'Desmarcar' : 'Concluir'" @click="patchItem(item, { done: !item.done })" />
            <UInput :model-value="item.text" variant="ghost" size="sm" class="flex-1" :disabled="!canChange"
                    :ui="{ base: item.done ? 'line-through text-muted' : '' }" aria-label="Item"
                    @change="patchItem(item, { text: ($event.target as HTMLInputElement).value })"
                    @keydown.enter="($event.target as HTMLInputElement).blur()" />
            <UButton v-if="canChange" icon="i-lucide-x" size="xs" color="neutral" variant="ghost" aria-label="Remover item"
                     class="opacity-0 group-hover:opacity-100 focus:opacity-100" @click="removeItem(item)" />
          </div>
          <UInput v-if="canChange" v-model="newItem" icon="i-lucide-plus" variant="ghost" size="sm" placeholder="Adicionar item"
                  class="w-full" @keydown.enter="addItem" />
        </div>

        <div v-if="auth.can('tasks', 'delete')" class="flex pt-2">
          <UButton label="Excluir" icon="i-lucide-trash-2" color="error" variant="ghost" class="ms-auto" @click="remove" />
        </div>
      </div>
    </template>
  </USlideover>
</template>
