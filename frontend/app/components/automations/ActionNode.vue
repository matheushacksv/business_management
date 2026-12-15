<script setup lang="ts">
import { Handle, Position } from '@vue-flow/core'

const props = defineProps<{ id: string; data: { action?: string; params?: Record<string, any> }; selected?: boolean }>()
const { action } = useAutomationCatalog()
const { sessions, groupsFor, loadSessions, loadGroups } = useAutomationWhatsApp()
const stickerImageUrl = useAutomationStickerImage()
const def = computed(() => action(props.data.action))
const isWhatsApp = computed(() => props.data.action === 'system.whatsapp')
const params = computed(() => props.data.params ?? {})
const session = computed<string | undefined>(() => isWhatsApp.value ? params.value.session : undefined)
const groupId = computed<string | undefined>(() => isWhatsApp.value && params.value.target === 'group' ? params.value.group_id : undefined)
const stickerId = computed<number | undefined>(() => isWhatsApp.value ? params.value.sticker_id : undefined)

function loadNames() {
  if (session.value) {
    loadSessions()
    if (groupId.value) loadGroups(session.value)
  }
}
onMounted(loadNames)
watch([session, groupId], loadNames)

const whatsappSummary = computed(() => {
  const { target, phone } = whatsappDestination(params.value)
  const number = session.value ? (sessions.value.items.find(item => item.id === session.value)?.name ?? session.value) : ''
  const group = session.value ? groupsFor(session.value)?.items.find(item => item.id === groupId.value) : undefined
  const recipient = target === 'customer' ? 'cliente' : target === 'phone' ? phone : groupId.value ? `grupo ${group?.name ?? groupId.value}` : ''
  return recipient ? `${number}${number ? ' ' : ''}→ ${recipient}` : number
})
const summary = computed(() => {
  if (isWhatsApp.value) return whatsappSummary.value ? [whatsappSummary.value] : []
  const values = params.value
  return (def.value?.params ?? [])
    .filter(p => values[p.key] != null && values[p.key] !== '' && !(Array.isArray(values[p.key]) && !values[p.key].length))
    .slice(0, 2)
    .map((p) => {
      const value = values[p.key]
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
      <div class="flex items-center gap-2">
        <div v-if="summary.length" class="min-w-0 flex-1">
          <p v-for="line in summary" :key="line" class="truncate" :title="line">{{ line }}</p>
        </div>
        <img v-if="stickerId" :src="stickerImageUrl(stickerId)" alt="Figurinha" loading="lazy" class="size-8 object-contain">
        <span v-if="!summary.length && !stickerId">Sem parâmetros</span>
      </div>
    </AutomationsNodeShell>
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
