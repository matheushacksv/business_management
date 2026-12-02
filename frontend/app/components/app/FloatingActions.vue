<script setup lang="ts">
// Round buttons at the bottom-right of every page; hidden while the assistant window (same corner) is open
const auth = useAuth()
const { notifySuccess } = useApi()
const assistantOpen = useState('assistant-open', () => false)
const taskOpen = ref(false)
</script>

<template>
  <div v-show="!assistantOpen" class="fixed right-4 bottom-4 z-40 flex flex-col items-center gap-2">
    <UPopover v-if="auth.can('tasks', 'create')" v-model:open="taskOpen" :content="{ side: 'top', align: 'end' }">
      <UTooltip text="Nova tarefa" :disabled="taskOpen">
        <UButton icon="i-lucide-list-plus" color="neutral" variant="outline" class="rounded-full bg-default p-2.5 shadow-lg"
                 aria-label="Nova tarefa" />
      </UTooltip>
      <template #content>
        <div class="w-[22rem] space-y-2 p-3">
          <TasksQuickAdd @created="notifySuccess('Tarefa criada')" />
          <div class="flex justify-end">
            <UButton label="Abrir tarefas" to="/tasks" size="xs" color="neutral" variant="link" trailing-icon="i-lucide-arrow-right"
                     @click="taskOpen = false" />
          </div>
        </div>
      </template>
    </UPopover>
    <UTooltip v-if="auth.me.value?.is_admin" text="Assistente (Ctrl+J)">
      <UButton icon="i-lucide-sparkles" class="rounded-full p-2.5 shadow-lg" aria-label="Assistente" @click="assistantOpen = true" />
    </UTooltip>
  </div>
</template>
