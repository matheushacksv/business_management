<script setup lang="ts">
import type { components } from '~/types/api'

type Activity = components['schemas']['AgendaOut']
// Dunning activity of a card assigned to me, in the tasks areas; ticking = the same PATCH as the card modal
const props = defineProps<{ activity: Activity; compact?: boolean }>()
defineEmits<{ open: [cardId: number] }>()

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const dunningVersion = useState('dunning-version', () => 0)

async function done() {
  try {
    await unwrap(api.PATCH('/api/dunning/activity/{activity_id}', { params: { path: { activity_id: props.activity.id } }, body: { done: true } }))
    dunningVersion.value++
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <li class="flex cursor-pointer items-center hover:bg-elevated/50" :class="compact ? 'gap-2 px-2 py-1.5' : 'gap-3 px-4 py-2.5'"
      @click="$emit('open', activity.card_id)">
    <UButton icon="i-lucide-circle" variant="link" color="neutral" class="-m-1 shrink-0 p-1" :disabled="!auth.can('dunning', 'change')"
             aria-label="Concluir" @click.stop="done" />
    <UIcon :name="DUNNING_LABELS.activityIcon[activity.kind]!" class="size-4 shrink-0 text-muted" />
    <div class="min-w-0 flex-1">
      <p class="truncate text-sm text-highlighted">{{ activity.title }}</p>
      <p class="truncate text-xs text-dimmed">{{ activity.contact_name }} · {{ activity.stage_name }}</p>
    </div>
    <span class="text-right text-xs tabular" :class="[compact ? 'w-16' : 'w-20', activity.due_date < today() ? 'text-error' : 'text-muted']">
      {{ formatDate(activity.due_date) }}
    </span>
  </li>
</template>
