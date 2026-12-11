<script setup lang="ts">
import type { components } from '~/types/api'

type Commission = components['schemas']['CommissionOut']
type Kind = components['schemas']['CommissionKind']
const props = defineProps<{ saleId: number }>()
const emit = defineEmits<{ schedulingChanged: [] }>()

const { api, unwrap, notifyError } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('salespeople').catch(notifyError)
const canChange = computed(() => auth.can('sales', 'change'))

const items = ref<Commission[]>([])
async function load() {
  try {
    items.value = await unwrap(api.GET('/api/sale/{sale_id}/commissions', { params: { path: { sale_id: props.saleId } } }))
  } catch (e) {
    notifyError(e)
  }
}
watch(() => props.saleId, load, { immediate: true })

const total = computed(() => items.value.reduce((s, c) => s + Number(c.amount), 0))
const isFlexible = (kind: string) => FLEXIBLE_COMMISSION_KINDS.includes(kind)
const modeItems = [{ label: '%', value: 'percent' }, { label: 'R$', value: 'fixed' }]
const kindItems = Object.entries(LABELS.commissionKind).map(([value, label]) => ({ label, value }))
const people = computed(() => lookups.options.salespeople.value)

// New line
const form = reactive({ kind: 'seller' as Kind, mode: 'percent' as 'percent' | 'fixed', salesperson_id: undefined as number | undefined, value: 10, description: '' })
watch(() => form.kind, k => {
  if (!isFlexible(k)) form.mode = PERCENT_COMMISSION_KINDS.includes(k) ? 'percent' : 'fixed'
})
watch(() => form.mode, m => { form.value = m === 'percent' ? 10 : 0 })
const saving = ref(false)
async function add() {
  if (!form.salesperson_id || form.value == null) return
  saving.value = true
  const kind = form.kind
  try {
    await unwrap(api.POST('/api/sale/{sale_id}/commissions', {
      params: { path: { sale_id: props.saleId } },
      body: {
        kind, salesperson_id: form.salesperson_id, description: form.description,
        ...(form.mode === 'percent' ? { percent: form.value.toFixed(2) } : { fixed_amount: form.value.toFixed(2) }),
      },
    }))
    form.salesperson_id = undefined
    form.description = ''
    if (kind === 'scheduling') emit('schedulingChanged')
    await load()
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}

async function remove(c: Commission) {
  if (!await confirm({ title: `Remover comissão de ${c.salesperson_name}?`, confirmLabel: 'Remover', color: 'error' })) return
  try {
    await unwrap(api.DELETE('/api/commission/{commission_id}', { params: { path: { commission_id: c.id } } }))
    if (c.kind === 'scheduling') emit('schedulingChanged')
    await load()
  } catch (e) {
    notifyError(e)
  }
}

const isPercent = (c: Commission) => c.percent != null
async function setValue(c: Commission, value: number | null, percent = isPercent(c)) {
  if (value == null) return  // 0 is valid: an owner (Henrique) on the sale earns nothing
  try {
    await unwrap(api.PATCH('/api/commission/{commission_id}', {
      params: { path: { commission_id: c.id } },
      body: percent ? { percent: value.toFixed(2) } : { fixed_amount: value.toFixed(2) },
    }))
  } catch (e) {
    notifyError(e)
  }
  await load()
}

// Split one total equally among the unpaid lines of the same kind (cents go to the last one)
const split = reactive({ open: false, kind: '' as string, total: 10 })
const value = (c: Commission) => Number(c.percent)
const splittable = (c: Commission) => isPercent(c) && !c.payment_id && value(c) > 0
const splitLines = computed(() => items.value.filter(c => c.kind === split.kind && splittable(c)))  // zeroed (owner) stays at 0
// ponytail: only % lines split equally; fixed ones (CRM 500 + 250) are typed per person
const kindsToSplit = computed(() => Object.keys(LABELS.commissionKind)
  .filter(k => items.value.filter(c => c.kind === k && splittable(c)).length > 1))
function openSplit(kind: string) {
  split.kind = kind
  split.total = splitLines.value.reduce((s, c) => s + value(c), 0)
  split.open = true
}
async function applySplit() {
  const lines = splitLines.value
  const cents = Math.round(split.total * 100)
  const each = Math.floor(cents / lines.length)
  try {
    await Promise.all(lines.map((c, i) => {
      const value = ((i === lines.length - 1 ? cents - each * (lines.length - 1) : each) / 100).toFixed(2)
      return unwrap(api.PATCH('/api/commission/{commission_id}', {
        params: { path: { commission_id: c.id } },
        body: { percent: value },
      }))
    }))
    split.open = false
  } catch (e) {
    notifyError(e)
  }
  await load()
}
</script>

<template>
  <div class="space-y-4">
    <ul v-if="items.length" class="divide-y divide-muted rounded-xl ring ring-default">
      <li v-for="c in items" :key="c.id" class="flex items-center gap-3 px-3 py-2 text-sm">
        <div class="min-w-0 flex-1">
          <p class="truncate text-highlighted">{{ c.salesperson_name }}</p>
          <p class="truncate text-xs text-dimmed">
            {{ LABELS.commissionKind[c.kind] }}{{ c.description ? ` · ${c.description}` : '' }}
          </p>
        </div>
        <template v-if="canChange && !c.payment_id">
          <USelect v-if="isFlexible(c.kind)" :model-value="isPercent(c) ? 'percent' : 'fixed'" :items="modeItems" size="xs"
                   class="w-16" aria-label="Tipo de valor"
                   @update:model-value="m => setValue(c, Number(c.percent ?? c.fixed_amount), m === 'percent')" />
          <UInputNumber v-if="isPercent(c)" :model-value="Number(c.percent)" :min="0" :max="100" :step="0.01"
                        :increment="false" :decrement="false" size="xs" class="w-20" aria-label="Percentual"
                        @update:model-value="v => setValue(c, v)" />
          <UInputNumber v-else :model-value="Number(c.fixed_amount)" :min="0" :step="0.01" :increment="false" :decrement="false"
                        :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" size="xs" class="w-28"
                        aria-label="Valor" @update:model-value="v => setValue(c, v)" />
        </template>
        <span v-else-if="isPercent(c)" class="text-xs text-muted tabular">{{ Number(c.percent).toLocaleString('pt-BR') }}%</span>
        <UBadge :label="c.payment_id ? 'Paga' : c.first_payment ? 'A pagar' : 'Aguardando cliente'"
                :color="c.payment_id ? 'success' : c.first_payment ? 'warning' : 'neutral'" variant="subtle" size="sm" />
        <span class="w-28 text-right tabular">{{ formatMoney(c.amount) }}</span>
        <UButton v-if="canChange && !c.payment_id" icon="i-lucide-trash-2" color="neutral" variant="ghost" size="xs"
                 aria-label="Remover" @click="remove(c)" />
      </li>
      <li class="flex items-center justify-between px-3 py-2 text-sm font-medium">
        <span>Total</span>
        <span class="tabular">{{ formatMoney(total) }}</span>
      </li>
    </ul>
    <p v-else class="text-sm text-dimmed">Nenhuma comissão.</p>

    <div v-if="canChange && kindsToSplit.length" class="flex flex-wrap gap-2">
      <UButton v-for="k in kindsToSplit" :key="k" :label="`Dividir ${LABELS.commissionKind[k]}`" icon="i-lucide-split"
               size="xs" color="neutral" variant="outline" @click="openSplit(k)" />
    </div>

    <SPanel v-if="canChange" title="Adicionar">
      <div class="grid gap-3 sm:grid-cols-2">
        <UFormField label="Tipo">
          <USelect v-model="form.kind" :items="kindItems" class="w-full" />
        </UFormField>
        <UFormField label="Profissional">
          <USelectMenu v-model="form.salesperson_id" :items="people" value-key="value" class="w-full" />
        </UFormField>
        <UFormField :label="form.mode === 'percent' ? 'Percentual (%)' : 'Valor'">
          <UFieldGroup class="w-full">
            <USelect v-if="isFlexible(form.kind)" v-model="form.mode" :items="modeItems" class="w-20" aria-label="Tipo de valor" />
            <UInputNumber v-if="form.mode === 'percent'" v-model="form.value" :min="0" :max="100" :step="0.01" class="w-full" />
            <UInputNumber v-else v-model="form.value" :min="0" :step="0.01" :increment="false" :decrement="false"
                          :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
          </UFieldGroup>
        </UFormField>
        <UFormField v-if="isFlexible(form.kind)" label="Descrição">
          <UInput v-model="form.description" class="w-full" />
        </UFormField>
      </div>
      <UButton label="Adicionar" icon="i-lucide-plus" class="mt-4" :loading="saving"
               :disabled="!form.salesperson_id || form.value == null" @click="add" />
    </SPanel>

    <UModal v-model:open="split.open" :title="`Dividir ${LABELS.commissionKind[split.kind] ?? ''} entre ${splitLines.length}`">
      <template #body>
        <UFormField label="Total (%)">
          <UInputNumber v-model="split.total" :min="0" :max="100" :step="0.01" class="w-full" />
        </UFormField>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="split.open = false" />
          <UButton label="Dividir" :disabled="!split.total" @click="applySplit" />
        </div>
      </template>
    </UModal>
  </div>
</template>
