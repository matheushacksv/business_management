<script setup lang="ts">
// Clickable number with a hover preview of the records behind it.
const props = defineProps<{ items: { label: string, amount: string }[] }>()
defineEmits<{ open: [] }>()
const MAX = 5
const shown = computed(() => props.items.slice(0, MAX))
</script>

<template>
  <UPopover mode="hover" :open-delay="150" :close-delay="100" :content="{ side: 'bottom', align: 'start' }">
    <button type="button" class="block w-full cursor-pointer rounded-xl text-left transition hover:ring-2 hover:ring-primary/30 focus-visible:outline-2 focus-visible:outline-primary"
            @click="$emit('open')">
      <slot />
    </button>
    <template #content>
      <div class="flex min-w-56 flex-col gap-1 p-3 text-sm">
        <div v-for="(item, i) in shown" :key="i" class="flex justify-between gap-4">
          <span class="truncate">{{ item.label }}</span>
          <span class="tabular text-right">{{ formatMoney(item.amount) }}</span>
        </div>
        <p v-if="items.length > MAX" class="text-muted">+{{ items.length - MAX }}</p>
      </div>
    </template>
  </UPopover>
</template>
