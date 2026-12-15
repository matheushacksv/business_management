<script setup lang="ts">
import { Handle, Position } from '@vue-flow/core'

const props = defineProps<{ id: string; data: { amount?: number; unit?: string }; selected?: boolean }>()
const label = computed(() => {
  const unit = WAIT_UNITS.find(u => u.value === props.data.unit)?.label.toLowerCase()
  return props.data.amount && unit ? `${props.data.amount} ${unit}` : 'Defina o tempo'
})
</script>

<template>
  <div class="relative">
    <Handle type="target" :position="Position.Left" />
    <AutomationsNodeShell :id="id" :selected="selected" icon="i-lucide-hourglass" title="Aguardar" tone="text-info">
      {{ label }}
    </AutomationsNodeShell>
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
