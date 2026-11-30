<script setup lang="ts">
import type { components } from '~/types/api'

// Collection history of the customer: next activities, then everything that happened (newest first)
type Item = components['schemas']['TimelineItemOut']
const props = defineProps<{ contactId: number }>()
const { api, unwrap, notifyError } = useApi()

const items = ref<Item[]>([])
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/contact/{contact_id}/timeline', { params: { path: { contact_id: props.contactId } } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(() => props.contactId, load, { immediate: true })

const next = computed(() => items.value.filter(i => i.kind === 'scheduled').reverse())
const past = computed(() => items.value.filter(i => i.kind !== 'scheduled'))
const ICONS: Record<string, string> = { activity: 'i-lucide-circle-check', call: 'i-lucide-phone', interaction: 'i-lucide-message-square-quote', legal: 'i-lucide-scale' }
const icon = (i: Item) => i.kind === 'activity' ? DUNNING_LABELS.activityIcon[i.activity_kind!] ?? ICONS.activity : ICONS[i.kind]
const badge = (i: Item) => i.kind === 'interaction'
  ? { label: DUNNING_LABELS.interactionKind[i.interaction_kind!], color: DUNNING_LABELS.interactionColor[i.interaction_kind!] }
  : i.kind === 'call'
    ? { label: i.answered ? 'Atendida' : 'Não atendida', color: i.answered ? 'success' : 'warning' }
    : i.kind === 'activity' ? { label: 'Executada', color: 'neutral' } : { label: 'Jurídico', color: 'warning' }
</script>

<template>
  <div class="flex flex-col gap-5" :class="{ 'opacity-70': loading }">
    <div v-if="next.length">
      <p class="mb-2 text-xs font-medium uppercase tracking-wide text-dimmed">Próximas atividades</p>
      <ul class="flex flex-col divide-y divide-muted text-sm">
        <li v-for="(i, n) in next" :key="n" class="flex items-center gap-3 py-2">
          <UIcon :name="DUNNING_LABELS.activityIcon[i.activity_kind!] ?? 'i-lucide-circle'" class="size-4 shrink-0 text-muted" />
          <span class="min-w-0 flex-1 truncate text-highlighted">{{ i.title }}</span>
          <span class="text-xs text-dimmed">{{ i.company_name }}</span>
          <span class="w-24 text-right tabular" :class="i.at.slice(0, 10) < today() ? 'text-error' : 'text-muted'">{{ formatDate(i.at.slice(0, 10)) }}</span>
        </li>
      </ul>
    </div>
    <ol class="flex flex-col gap-3">
      <li v-for="(i, n) in past" :key="n" class="flex gap-3">
        <UIcon :name="icon(i)!" class="mt-1 size-4 shrink-0 text-muted" />
        <div class="min-w-0 flex-1 rounded-lg p-3 text-sm ring ring-default">
          <div class="flex flex-wrap items-center gap-2">
            <UBadge :label="badge(i).label" :color="badge(i).color as any" variant="subtle" size="sm" />
            <span class="text-highlighted">{{ i.title }}</span>
            <span class="ms-auto text-xs text-dimmed">{{ formatDateTime(i.at) }} · {{ i.user_name ?? 'Sistema' }}</span>
          </div>
          <p v-if="i.text" class="mt-1 whitespace-pre-line text-toned">{{ i.text }}</p>
          <p v-if="i.promise_date" class="mt-1 text-xs text-warning">
            Prometeu pagar {{ i.promise_amount ? formatMoney(i.promise_amount) : '' }} em {{ formatDate(i.promise_date) }}
          </p>
          <audio v-if="i.record_url" :src="i.record_url" controls preload="none" class="mt-2 h-8 w-full" />
          <p v-if="i.company_name && i.kind !== 'call'" class="mt-1 text-xs text-dimmed">{{ i.company_name }}</p>
        </div>
      </li>
      <li v-if="!loading && !past.length" class="text-sm text-dimmed">Nenhum registro.</li>
    </ol>
  </div>
</template>
