<script setup lang="ts">
// Right-hand panel: edits the data of the selected node, generated from the catalog.
type Rule = { field?: string; op?: string; value?: any }
const props = defineProps<{ node: { id: string; type: string; data: Record<string, any> }; readonly?: boolean }>()
const emit = defineEmits<{ update: [data: Record<string, any>]; remove: [] }>()

const { catalog, action: actionDef, field: fieldDef } = useAutomationCatalog()
const data = computed(() => props.node.data)
const patch = (changes: Record<string, any>) => emit('update', { ...data.value, ...changes })

// Condition
const mode = computed(() => (data.value.any ? 'any' : 'all'))
const rules = computed<Rule[]>(() => data.value.any ?? data.value.all ?? [])
const setRules = (list: Rule[], key = mode.value) => emit('update', { [key]: list })
const setRule = (i: number, changes: Rule) => setRules(rules.value.map((r, j) => (j === i ? { ...r, ...changes } : r)))
const fieldItems = computed(() => (catalog.value?.fields ?? []).map(f => ({ label: f.label, value: f.name, description: f.name })))
const opItems = (name?: string) => {
  const kind = fieldDef(name)?.type
  return kind ? catalog.value?.operators[kind]?.map(o => ({ label: o.label, value: o.key })) ?? [] : []
}
function changeField(i: number, name: string) {
  setRule(i, { field: name, op: opItems(name)[0]?.value as string, value: undefined })
}
const needsValue = (r: Rule) => !!r.op && !['empty', 'not_empty'].includes(r.op)
const modeItems = [{ label: 'Todas (E)', value: 'all' }, { label: 'Qualquer (OU)', value: 'any' }]

// Action
const def = computed(() => actionDef(data.value.action))
const params = computed<Record<string, any>>(() => data.value.params ?? {})
const legacyDestination = computed(() => data.value.action === 'system.whatsapp' ? whatsappDestination(params.value) : undefined)
const displayedParams = computed(() => {
  const destination = legacyDestination.value
  const shown: Record<string, any> = destination?.legacy ? { ...params.value, target: destination.target, phone: destination.phone } : { ...params.value }
  // legacy single sticker: shown as a one-item selection (setParam below migrates it to sticker_ids)
  if (shown.sticker_id && !shown.sticker_ids?.length) shown.sticker_ids = [shown.sticker_id]
  return shown
})
const visibleParams = computed(() => def.value?.params.filter(p =>
  Object.entries(p.visible_if ?? {}).every(([key, value]) => displayedParams.value[key] === value),
) ?? [])

function setParam(key: string, value: any) {
  if (props.readonly) return
  const next = { ...params.value }
  if (legacyDestination.value?.legacy && ['session', 'target', 'phone'].includes(key)) {
    next.target = displayedParams.value.target
    if (displayedParams.value.phone) next.phone = displayedParams.value.phone
    delete next.to
  }
  if (key === 'sticker_ids') delete next.sticker_id
  if (value === undefined) delete next[key]
  else next[key] = value
  for (const param of def.value?.params ?? []) {
    if ((param.depends_on === key && params.value[key] !== value)
        || Object.entries(param.visible_if ?? {}).some(([field, expected]) => next[field] !== expected)) {
      delete next[param.key]
    }
  }
  patch({ params: next })
}
const title = computed(() => ({
  trigger: 'Gatilho', condition: 'Condição (Se)', wait: 'Aguardar', action: def.value?.label ?? 'Ação',
}[props.node.type] ?? 'Bloco'))
const waitAmount = computed({
  get: () => data.value.amount ?? null,
  set: (v: number | null | undefined) => patch({ amount: v == null || Number.isNaN(v) ? undefined : Math.trunc(v) }),
})
</script>

<template>
  <div class="space-y-4 p-4">
    <div class="flex items-center justify-between gap-2">
      <h3 class="font-display font-semibold text-highlighted">{{ title }}</h3>
      <UButton v-if="node.type !== 'trigger'" icon="i-lucide-trash-2" label="Remover" color="error" variant="ghost" size="xs" @click="emit('remove')" />
    </div>

    <template v-if="node.type === 'trigger'">
      <UFormField label="Quando">
        <USelectMenu :model-value="data.trigger" :items="(catalog?.triggers ?? []).map(t => ({ label: t.label, value: t.key }))"
                     value-key="value" class="w-full" @update:model-value="patch({ trigger: $event })" />
      </UFormField>
    </template>

    <template v-else-if="node.type === 'condition'">
      <UFormField label="Combinar regras">
        <USelectMenu :model-value="mode" :items="modeItems" value-key="value" class="w-full"
                     @update:model-value="(m: string) => emit('update', { [m]: rules })" />
      </UFormField>
      <div v-for="(rule, i) in rules" :key="i" class="space-y-2 rounded-lg border border-default p-2.5">
        <div class="flex gap-1.5">
          <USelectMenu :model-value="rule.field" :items="fieldItems" value-key="value" placeholder="Campo" class="min-w-0 flex-1"
                       @update:model-value="changeField(i, $event)" />
          <UButton icon="i-lucide-x" color="neutral" variant="ghost" @click="setRules(rules.filter((_, j) => j !== i))" />
        </div>
        <USelectMenu :model-value="rule.op" :items="opItems(rule.field)" value-key="value" placeholder="Operador"
                     :disabled="!rule.field" class="w-full" @update:model-value="setRule(i, { op: $event })" />
        <template v-if="needsValue(rule)">
          <UInputNumber v-if="fieldDef(rule.field)?.type === 'number'" :model-value="rule.value ?? null" class="w-full"
                        @update:model-value="setRule(i, { value: $event ?? undefined })" />
          <UInput v-else-if="fieldDef(rule.field)?.type === 'date'" type="date" :model-value="rule.value ?? ''" class="w-full"
                  @update:model-value="setRule(i, { value: $event })" />
          <UInput v-else-if="fieldDef(rule.field)?.type === 'datetime'" type="datetime-local" :model-value="rule.value ?? ''" class="w-full"
                  @update:model-value="setRule(i, { value: $event })" />
          <UInput v-else :model-value="rule.value ?? ''" placeholder="Valor" class="w-full"
                  @update:model-value="setRule(i, { value: $event })" />
        </template>
      </div>
      <UButton label="Adicionar regra" icon="i-lucide-plus" size="sm" color="neutral" variant="subtle"
               @click="setRules([...rules, {}])" />
      <p class="text-xs text-muted">Sim segue pela saída verde; Não, pela vermelha.</p>
    </template>

    <template v-else-if="node.type === 'wait'">
      <UFormField label="Tempo de espera" required>
        <div class="flex gap-2">
          <UInputNumber v-model="waitAmount" :min="1" class="w-28" />
          <USelectMenu :model-value="data.unit" :items="WAIT_UNITS" value-key="value" placeholder="Unidade" class="flex-1"
                       @update:model-value="patch({ unit: $event })" />
        </div>
      </UFormField>
    </template>

    <template v-else-if="node.type === 'action'">
      <p v-if="!def" class="text-sm text-muted">Ação desconhecida.</p>
      <AutomationsParamField v-for="p in visibleParams" :key="`${node.id}-${p.key}`" :param="p" :readonly="readonly"
                             :dependency="p.depends_on ? displayedParams[p.depends_on] : undefined"
                             :model-value="displayedParams[p.key]" @update:model-value="setParam(p.key, $event)" />
    </template>
  </div>
</template>
