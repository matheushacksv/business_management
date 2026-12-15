<script setup lang="ts">
import { Handle, Position } from '@vue-flow/core'

const props = defineProps<{ id: string; data: { all?: any[]; any?: any[] }; selected?: boolean }>()
const { field } = useAutomationCatalog()
const rules = computed(() => (props.data.all ?? props.data.any ?? []).filter(r => r.field))
const mode = computed(() => props.data.any ? 'OU' : 'E')
</script>

<template>
  <div class="relative">
    <Handle type="target" :position="Position.Left" />
    <AutomationsNodeShell :id="id" :selected="selected" icon="i-lucide-git-branch" title="Condição (Se)" tone="text-warning">
      <template v-if="rules.length">
        <p v-for="(r, i) in rules.slice(0, 3)" :key="i" class="truncate">
          <span v-if="i" class="font-semibold">{{ mode }} </span>{{ field(r.field)?.label ?? r.field }}
        </p>
        <p v-if="rules.length > 3">+{{ rules.length - 3 }}</p>
      </template>
      <span v-else>Sem regras (sempre sim)</span>
      <div class="mt-2 flex flex-col items-end gap-3 text-[11px] font-semibold">
        <span class="text-success">Sim</span>
        <span class="text-error">Não</span>
      </div>
    </AutomationsNodeShell>
    <Handle id="yes" type="source" :position="Position.Right" :style="{ top: 'auto', bottom: '44px', background: 'var(--ui-success)' }" />
    <Handle id="no" type="source" :position="Position.Right" :style="{ top: 'auto', bottom: '16px', background: 'var(--ui-error)' }" />
  </div>
</template>
