<script setup lang="ts">
import { Handle, Position } from '@vue-flow/core'

const props = defineProps<{ id: string; data: { trigger?: string }; selected?: boolean }>()
const { triggerLabel } = useAutomationCatalog()
</script>

<template>
  <AutomationsNodeShell :id="id" :selected="selected" icon="i-lucide-zap" title="Gatilho" tone="text-primary">
    {{ triggerLabel(props.data.trigger) || 'Selecione o gatilho' }}
    <Handle type="source" :position="Position.Right" />
  </AutomationsNodeShell>
</template>
