<script setup lang="ts">
// Visual frame shared by every canvas node: selection ring + run status ring
const props = defineProps<{ id: string; selected?: boolean; icon: string; title: string; tone?: string }>()
const marks = useAutomationRunMarks()
const status = computed(() => marks.statuses.value[props.id])
const ring = computed(() => {
  if (marks.focus.value === props.id) return 'ring-2 ring-info'
  if (status.value === 'failed') return 'ring-2 ring-error'
  if (status.value === 'succeeded') return 'ring-2 ring-success/70'
  if (status.value) return 'ring-2 ring-warning/70'
  return props.selected ? 'ring-2 ring-primary' : ''
})
</script>

<template>
  <div class="w-60 rounded-lg border border-default bg-elevated text-sm shadow-sm" :class="ring">
    <div class="flex items-center gap-2 border-b border-default px-3 py-2" :class="tone">
      <UIcon :name="icon" class="size-4 shrink-0" />
      <span class="truncate font-medium text-highlighted">{{ title }}</span>
      <UIcon v-if="status === 'succeeded'" name="i-lucide-check" class="ml-auto size-4 text-success" />
      <UIcon v-else-if="status === 'failed'" name="i-lucide-x" class="ml-auto size-4 text-error" />
    </div>
    <div class="px-3 py-2 text-xs text-muted">
      <slot />
    </div>
  </div>
</template>
