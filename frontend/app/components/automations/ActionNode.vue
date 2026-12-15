<script setup lang="ts">
import { Handle, Position } from '@vue-flow/core'

const props = defineProps<{ id: string; data: { action?: string; params?: Record<string, any> }; selected?: boolean }>()
const { action } = useAutomationCatalog()
const def = computed(() => action(props.data.action))
const summary = computed(() => {
  const params = props.data.params ?? {}
  return (def.value?.params ?? [])
    .filter(p => params[p.key] != null && params[p.key] !== '' && !(Array.isArray(params[p.key]) && !params[p.key].length))
    .slice(0, 2)
    .map((p) => {
      const value = params[p.key]
      const shown = p.options?.find(o => o.value === value)?.label
        ?? (typeof value === 'boolean' ? (value ? 'Sim' : 'Não') : Array.isArray(value) ? `${value.length} item(ns)` : String(value))
      return `${p.label}: ${shown}`
    })
})
</script>

<template>
  <div class="relative">
    <Handle type="target" :position="Position.Left" />
    <AutomationsNodeShell :id="id" :selected="selected" :icon="ACTION_ICONS[data.action ?? ''] ?? 'i-lucide-play'"
                          :title="def?.label ?? 'Ação'">
      <p v-for="line in summary" :key="line" class="truncate">{{ line }}</p>
      <span v-if="!summary.length">Sem parâmetros</span>
    </AutomationsNodeShell>
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
