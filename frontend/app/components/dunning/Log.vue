<script setup lang="ts">
import type { components } from '~/types/api'

// Change log of one card: stage/outcome/assignee, activities ticked/unticked (when, who), interactions, calls
const props = defineProps<{ cardId: number }>()
const { api, unwrap, notifyError } = useApi()
const items = ref<components['schemas']['LogItemOut'][]>([])
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/dunning/card/{card_id}/log', { params: { path: { card_id: props.cardId } } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(() => props.cardId, load, { immediate: true })
defineExpose({ load })
</script>

<template>
  <ul class="flex flex-col divide-y divide-muted text-sm" :class="{ 'opacity-70': loading }">
    <li v-for="(i, n) in items" :key="n" class="flex items-start gap-3 py-2">
      <span class="w-36 shrink-0 text-xs text-dimmed tabular">{{ formatDateTime(i.at) }}</span>
      <span class="min-w-0 flex-1 text-toned">{{ i.text }}</span>
      <span class="shrink-0 text-xs text-muted">{{ i.user_name ?? (i.source ? `Sistema (${i.source})` : 'Sistema') }}</span>
    </li>
    <li v-if="!loading && !items.length" class="py-2 text-dimmed">Nenhum registro.</li>
  </ul>
</template>
