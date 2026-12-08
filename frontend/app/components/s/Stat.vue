<script setup lang="ts">
// SORA "Statistic": big number + caption
defineProps<{
  label: string
  value: string
  hint?: string
  icon?: string
  tone?: 'default' | 'success' | 'error' | 'primary'
  loading?: boolean
}>()

const tones = {
  default: 'text-highlighted',
  success: 'text-success',
  error: 'text-error',
  primary: 'text-primary',
}
</script>

<template>
  <!-- @container: the value scales with the card's width, so narrow grid columns never overflow -->
  <!-- Same anatomy in every card of a row: label area of two lines, value pinned to the bottom (h-full + mt-auto) -->
  <div class="s-panel @container flex h-full min-w-0 flex-col p-5">
    <div class="flex items-start justify-between gap-3">
      <p class="line-clamp-2 min-h-10 min-w-0 text-sm leading-5 text-muted" :title="label">{{ label }}</p>
      <span v-if="icon" class="size-8 shrink-0 rounded-lg bg-primary/10 ring ring-primary/20 grid place-items-center">
        <UIcon :name="icon" class="size-4 text-primary" />
      </span>
    </div>
    <USkeleton v-if="loading" class="mt-auto h-9 w-40 max-w-full" />
    <p v-else class="mt-auto pt-3 whitespace-nowrap font-display text-[clamp(1.25rem,13cqi,1.875rem)] leading-9 font-semibold tracking-tight tabular"
       :class="tones[tone ?? 'default']" :title="value">
      {{ value }}
    </p>
    <p v-if="hint" class="mt-1 text-xs text-dimmed">{{ hint }}</p>
    <slot />
  </div>
</template>
