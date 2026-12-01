<script setup lang="ts">
// Confirmation card for a pending or settled assistant action.
export type AssistantAction = {
  id: number
  kind: string
  title: string
  lines: string[]
  link: string
  status: string
  result: string
}

const props = defineProps<{ action: AssistantAction }>()
const emit = defineEmits<{ update: [action: AssistantAction] }>()

const { api, unwrap, notifyError } = useApi()
const busy = ref<'confirm' | 'cancel' | null>(null)

const STATUS: Record<string, { label: string; color: 'success' | 'neutral' | 'error' }> = {
  confirmed: { label: 'Confirmada', color: 'success' },
  cancelled: { label: 'Cancelada', color: 'neutral' },
  failed: { label: 'Falhou', color: 'error' },
}

const badge = computed(() => STATUS[props.action.status] ?? { label: props.action.status, color: 'neutral' as const })
const appLink = computed(() => (props.action.link?.startsWith('/') && !props.action.link.startsWith('//') ? props.action.link : undefined))

async function act(decision: 'confirm' | 'cancel') {
  if (busy.value) return
  busy.value = decision
  try {
    const call = decision === 'confirm'
      ? api.POST('/api/assistant/actions/{action_id}/confirm', { params: { path: { action_id: props.action.id } } })
      : api.POST('/api/assistant/actions/{action_id}/cancel', { params: { path: { action_id: props.action.id } } })
    emit('update', await unwrap(call))
  }
  catch (e) {
    notifyError(e)
  }
  finally {
    busy.value = null
  }
}
</script>

<template>
  <div class="space-y-2 rounded-md bg-elevated/50 p-2.5 text-sm ring ring-default">
    <div class="flex items-start justify-between gap-2">
      <p class="min-w-0 font-medium text-highlighted">{{ action.title }}</p>
      <a v-if="appLink" :href="appLink" class="shrink-0 text-xs font-medium text-primary hover:underline">Abrir</a>
    </div>

    <ul v-if="action.lines.length" class="space-y-0.5 text-xs text-muted">
      <li v-for="(line, i) in action.lines" :key="i">{{ line }}</li>
    </ul>

    <div v-if="action.status === 'pending'" class="flex items-center gap-1.5 pt-0.5">
      <UButton label="Confirmar" color="success" size="xs" :loading="busy === 'confirm'" :disabled="!!busy" @click="act('confirm')" />
      <UButton label="Cancelar" color="neutral" variant="ghost" size="xs" :loading="busy === 'cancel'" :disabled="!!busy" @click="act('cancel')" />
    </div>

    <div v-else class="flex flex-wrap items-center gap-2 pt-0.5">
      <UBadge :label="badge.label" :color="badge.color" variant="subtle" size="sm" />
      <p v-if="action.result" class="text-xs" :class="action.status === 'failed' ? 'text-error' : 'text-muted'">{{ action.result }}</p>
    </div>
  </div>
</template>
