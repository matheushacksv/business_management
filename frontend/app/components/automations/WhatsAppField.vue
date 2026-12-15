<script setup lang="ts">
const props = defineProps<{ kind: 'whatsapp_session' | 'whatsapp_group'; session?: string; readonly?: boolean }>()
const model = defineModel<string>()
const { sessions, groupsFor, loadSessions, loadGroups } = useAutomationWhatsApp()

const isSession = computed(() => props.kind === 'whatsapp_session')
const lookup = computed(() => isSession.value ? sessions.value : props.session ? groupsFor(props.session) : undefined)
const items = computed(() => {
  if (isSession.value) {
    return sessions.value.items.map(item => ({ value: item.id, label: item.label, disabled: !item.connected }))
  }
  return (lookup.value?.items ?? []).map(item => ({ value: item.id, label: item.name, disabled: false }))
})
const selectedItem = computed(() => items.value.find(item => item.value === model.value))
const placeholder = computed(() => isSession.value ? 'Selecione o número' : props.session ? 'Buscar grupo' : 'Selecione o número primeiro')

function load(force = false) {
  if (isSession.value) return loadSessions(force)
  if (props.session) return loadGroups(props.session, force)
}

onMounted(() => load())
watch(() => props.session, () => load(true))
</script>

<template>
  <USelectMenu v-model="model" :items="items" value-key="value" clear class="w-full"
               :disabled="readonly || (!isSession && !session)" :loading="lookup?.loading"
               :placeholder="placeholder">
    <template #default>
      <span class="truncate" :class="{ 'text-dimmed': !model }">{{ selectedItem?.label ?? model ?? placeholder }}</span>
      <UBadge v-if="selectedItem?.disabled" label="Desconectado" color="neutral" variant="subtle" size="xs" />
    </template>
    <template #item-trailing="{ item }">
      <UBadge v-if="isSession" :label="item.disabled ? 'Desconectado' : 'Conectado'"
              :color="item.disabled ? 'neutral' : 'success'" variant="subtle" size="xs" />
    </template>
  </USelectMenu>
  <div v-if="lookup?.error" class="mt-1 space-y-1">
    <p class="text-xs text-error">{{ lookup.error }}</p>
    <UButton label="Tentar novamente" size="xs" color="neutral" variant="outline" @click="load(true)" />
  </div>
</template>
