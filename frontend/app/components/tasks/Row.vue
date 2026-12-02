<script setup lang="ts">
import type { components } from '~/types/api'

type Task = components['schemas']['TaskOut']
// compact: floating popover (priority as a dot, tighter padding)
const props = defineProps<{ task: Task; compact?: boolean }>()
defineEmits<{ open: [id: number] }>()

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const tasksVersion = useState('tasks-version', () => 0)
const priority = computed(() => TASK_PRIORITY[props.task.priority])
const DOT = { high: 'bg-error', medium: 'bg-warning', low: 'bg-neutral-400' }  // literal classes for Tailwind

async function toggle() {
  try {
    await unwrap(api.PATCH('/api/task/{task_id}', { params: { path: { task_id: props.task.id } }, body: { done: !props.task.done } }))
    tasksVersion.value++
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <li class="flex cursor-pointer items-center hover:bg-elevated/50" :class="compact ? 'gap-2 px-2 py-1.5' : 'gap-3 px-4 py-2.5'"
      @click="$emit('open', task.id)">
    <UButton :icon="task.done ? 'i-lucide-circle-check' : 'i-lucide-circle'" variant="link" :color="task.done ? 'success' : 'neutral'"
             class="-m-1 shrink-0 p-1" :disabled="!auth.can('tasks', 'change')" :aria-label="task.done ? 'Reabrir' : 'Concluir'"
             @click.stop="toggle" />
    <UTooltip v-if="compact" :text="priority.label">
      <span class="size-2 shrink-0 rounded-full" :class="DOT[task.priority]" />
    </UTooltip>
    <p class="min-w-0 flex-1 truncate text-sm" :class="task.done ? 'text-muted line-through' : 'text-highlighted'">{{ task.title }}</p>
    <span v-if="task.checklist_total" class="text-xs tabular text-dimmed">
      <UIcon name="i-lucide-list-checks" class="mr-0.5 size-3.5 align-[-2px]" />{{ task.checklist_done }}/{{ task.checklist_total }}
    </span>
    <UBadge v-if="task.sector" :label="task.sector.name" color="neutral" variant="outline" size="sm" class="max-w-24 truncate" />
    <UBadge v-if="!compact" :label="priority.label" :color="priority.color" variant="subtle" size="sm" />
    <span class="text-right text-xs tabular" :class="[compact ? 'w-16' : 'w-20', !task.done && task.due_date && task.due_date < today() ? 'text-error' : 'text-muted']">
      {{ task.due_date ? formatDate(task.due_date) : '' }}
    </span>
  </li>
</template>
