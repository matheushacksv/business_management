<script setup lang="ts">
// The dunning card modal over any page; mount it only when needed (useDunning loads stages and assignees)
const open = defineModel<boolean>('open', { default: false })
defineProps<{ cardId: number | null }>()
const { stages, assignees } = useDunning()
</script>

<template>
  <DunningCardModal v-model:open="open" :card-id="cardId" :stages="stages" :assignees="assignees" />
</template>
