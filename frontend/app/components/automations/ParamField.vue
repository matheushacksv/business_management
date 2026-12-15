<script setup lang="ts">
import type { CatalogParam } from '~/composables/useAutomations'

// One action parameter, rendered by catalog `type`. Empty value = undefined (key dropped by the parent).
const props = defineProps<{ param: CatalogParam; dependency?: string; readonly?: boolean }>()
const model = defineModel<any>()

const { catalog } = useAutomationCatalog()
const lookups = useLookups()
const { notifyError } = useApi()

const pipedriveKind = ({ stage: 'stages', deal_field: 'deal-fields', activity_type: 'activity-types', pipedrive_user: 'users' } as const)[
  props.param.type as 'stage' | 'deal_field' | 'activity_type' | 'pipedrive_user'
]
const pipedrive = pipedriveKind ? usePipedriveLookup(pipedriveKind) : null
onMounted(() => {
  if (pipedrive) pipedrive.load()
  if (props.param.type === 'user' || props.param.type === 'users') lookups.ensure('users').catch(notifyError)
  if (props.param.type === 'sector') lookups.ensure('taskSectors').catch(notifyError)
})

const pipedriveItems = computed<any[]>(() => {
  const items = pipedrive?.state.value.items ?? []
  switch (props.param.type) {
    case 'stage': return items.flatMap(p => [{ type: 'label', label: p.name }, ...p.stages.map((s: any) => ({ label: s.name, value: s.id }))])
    case 'deal_field': return items.map(i => ({ label: i.name, value: i.key }))
    case 'activity_type': return items.map(i => ({ label: i.name, value: i.key }))
    default: return items.map(i => ({ label: i.name, value: i.id }))
  }
})

const textarea = ref<any>()
function insertVariable(name: string) {
  const el: HTMLTextAreaElement | undefined = textarea.value?.textareaRef ?? textarea.value?.$el?.querySelector?.('textarea')
  const text = `{{${name}}}`
  const current: string = model.value ?? ''
  if (!el) { model.value = current + text; return }
  const start = el.selectionStart ?? current.length
  const end = el.selectionEnd ?? start
  model.value = current.slice(0, start) + text + current.slice(end)
  nextTick(() => { el.focus(); el.setSelectionRange(start + text.length, start + text.length) })
}
const variableItems = computed(() => [(catalog.value?.fields ?? []).map(f => ({
  label: f.label, description: f.name, onSelect: () => insertVariable(f.name),
}))])

const clean = (v: any) => (v === '' || v === null ? undefined : v)
const checklist = computed<string[]>(() => model.value ?? [])
const setChecklist = (list: string[]) => { model.value = list.length ? list : undefined }
const numberValue = computed({
  get: () => model.value ?? null,
  set: (v: number | null | undefined) => { model.value = v == null || Number.isNaN(v) ? undefined : Math.trunc(v) },
})
</script>

<template>
  <UFormField :label="param.label" :required="param.required" :ui="{ root: 'w-full' }">
    <UInput v-if="param.type === 'text'" :model-value="model ?? ''" class="w-full"
            @update:model-value="model = clean($event)" />

    <div v-else-if="param.type === 'template'" class="space-y-1">
      <UTextarea ref="textarea" :model-value="model ?? ''" :rows="3" autoresize :maxrows="10" class="w-full"
                 @update:model-value="model = clean($event)" />
      <UDropdownMenu :items="variableItems" :content="{ align: 'start' }" :ui="{ content: 'max-h-72' }">
        <UButton label="Inserir variável" icon="i-lucide-braces" size="xs" color="neutral" variant="subtle" />
      </UDropdownMenu>
    </div>

    <UInputNumber v-else-if="param.type === 'number'" v-model="numberValue" :step="1" :min="0" class="w-full" />

    <USelectMenu v-else-if="param.type === 'select'" :model-value="model" :items="param.options ?? []" value-key="value"
                 clear placeholder="Selecione" class="w-full" @update:model-value="model = clean($event)" />

    <AutomationsWhatsAppField v-else-if="param.type === 'whatsapp_session' || param.type === 'whatsapp_group'"
                             v-model="model" :kind="param.type" :session="dependency" :readonly="readonly" />

    <AutomationsStickerPicker v-else-if="param.type === 'stickers'" v-model="model" :readonly="readonly" />

    <USwitch v-else-if="param.type === 'boolean'" :model-value="!!model" @update:model-value="model = $event ? true : undefined" />

    <USelectMenu v-else-if="param.type === 'user'" :model-value="model" :items="lookups.options.users.value" value-key="value"
                 clear placeholder="Selecione o usuário" class="w-full" @update:model-value="model = clean($event)" />

    <USelectMenu v-else-if="param.type === 'users'" :model-value="model ?? []" :items="lookups.options.users.value" value-key="value"
                 multiple placeholder="Selecione os usuários" class="w-full"
                 @update:model-value="model = $event?.length ? $event : undefined" />

    <USelectMenu v-else-if="param.type === 'sector'" :model-value="model" :items="lookups.options.taskSectors.value" value-key="value"
                 clear placeholder="Selecione o setor" class="w-full" @update:model-value="model = clean($event)" />

    <template v-else-if="pipedrive">
      <UAlert v-if="pipedrive.state.value.error" color="warning" variant="subtle" icon="i-lucide-plug-zap"
              title="Pipedrive indisponível" :ui="{ description: 'space-y-1' }">
        <template #description>
          <p>{{ pipedrive.state.value.error }}</p>
          <p>Configure o domínio e o token em <NuxtLink to="/admin/integrations" class="underline">Integrações</NuxtLink>.</p>
          <UButton label="Tentar novamente" size="xs" color="neutral" variant="outline" @click="pipedrive.load(true)" />
        </template>
      </UAlert>
      <USelectMenu v-else :model-value="model" :items="pipedriveItems" value-key="value" clear
                   :loading="pipedrive.state.value.loading" placeholder="Selecione" class="w-full"
                   @update:model-value="model = clean($event)" />
    </template>

    <div v-else-if="param.type === 'checklist'" class="space-y-1.5">
      <div v-for="(item, i) in checklist" :key="i" class="flex gap-1.5">
        <UInput :model-value="item" class="flex-1" @update:model-value="setChecklist(checklist.map((v, j) => (j === i ? $event : v)))" />
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" @click="setChecklist(checklist.filter((_, j) => j !== i))" />
      </div>
      <UButton label="Adicionar item" icon="i-lucide-plus" size="xs" color="neutral" variant="subtle" @click="setChecklist([...checklist, ''])" />
    </div>

    <UAlert v-else color="warning" variant="subtle" :title="`Tipo de parâmetro não suportado: ${param.type}`" />
  </UFormField>
</template>
