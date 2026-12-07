<script setup lang="ts">
import type { components } from '~/types/api'

type Transaction = components['schemas']['TransactionOut']
// `copy`: new transaction prefilled from another one (duplicate), dated the next month
const props = defineProps<{ transaction?: Transaction | null, copy?: Transaction | null }>()
const emit = defineEmits<{ saved: [id: number | null, again?: boolean]; cancel: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('companies', 'subgroups', 'groups', 'accounts').catch(notifyError)

const isEdit = computed(() => !!props.transaction)
const mode = ref<'single' | 'installment' | 'recurring'>('single')
const saving = ref(false)

const t = props.transaction ?? props.copy
const state = reactive({
  company_id: t?.company ?? (lookups.options.companies.value[0]?.value as number | undefined),
  date: props.copy ? nextMonth(props.copy.date) : t?.date ?? today(),
  competence: '',  // YYYY-MM, set below
  type: t?.type ?? 'outflow',
  subgroup_id: t?.subgroup as number | undefined,
  amount: t ? Number(t.amount) : (undefined as number | undefined),
  status: props.transaction?.status ?? 'planned',
  account_id: (t?.account ?? undefined) as number | undefined,
  contact_id: (t?.contact ?? null) as number | null,
  reference: t?.reference ?? '',
  notes: t?.notes ?? '',
  count: 2,
  invoice_kinds: [] as ('service' | 'product')[],
})
state.competence = (props.copy ? state.date : t?.competence ?? state.date).slice(0, 7)
// Competence follows the date until it is picked; an existing transaction only while it stays planned
const competencePicked = ref(false)
watch(() => state.date, (date) => {
  if (!competencePicked.value && (!isEdit.value || (t?.status === 'planned' && state.status === 'planned'))) state.competence = date.slice(0, 7)
})
const competenceItems = computed(() => {
  const items = monthOptions()
  return items.some(i => i.value === state.competence) ? items : [...items, { label: formatCompetence(`${state.competence}-01`), value: state.competence }]
})
const INVOICE_KINDS = [{ label: 'Serviço', value: 'service' }, { label: 'Produto', value: 'product' }]

const accounts = computed(() =>
  (lookups.cache.value.accounts ?? []).filter(a => a.company === state.company_id).map(a => ({ label: a.name, value: a.id! })),
)
// Default company once the list arrives (new transactions only)
watch(lookups.options.companies, (companies) => {
  if (!state.company_id && companies.length) state.company_id = companies[0]!.value as number
}, { immediate: true })

// Picking a subgroup sets its natural type (revenue -> inflow, cost -> outflow).
// Not immediate: opening an existing transaction keeps its type. The user may still flip it (reversal).
// Transfers between companies have their own form: their system subgroup isn't offered here
const subgroupItems = computed(() => lookups.options.subgroups.value.filter(o => o.group !== 'transfer'))
const subgroupGroup = computed(() => lookups.cache.value.subgroups?.find(s => s.id === state.subgroup_id)?.group)
watch(() => state.subgroup_id, () => {
  const natural = naturalType(subgroupGroup.value)
  if (natural) state.type = natural
})
const isReversal = computed(() => {
  const natural = naturalType(subgroupGroup.value)
  return !!natural && natural !== state.type
})

watch(() => state.company_id, () => {
  if (state.account_id && !accounts.value.some(a => a.value === state.account_id)) state.account_id = undefined
})

const modes = [
  { label: 'Único', value: 'single' },
  { label: 'Parcelado', value: 'installment' },
  { label: 'Recorrente', value: 'recurring' },
]
const amountLabel = computed(() => (mode.value === 'installment' ? 'Valor total' : mode.value === 'recurring' ? 'Valor de cada mês' : 'Valor'))
const preview = computed(() => mode.value === 'installment' && state.amount && state.count
  ? `${state.count}× de ${formatMoney(state.amount / state.count)} (centavos ajustados na 1ª)` : '')

// "Criar e novo": keeps company, date, type, status, subgroup and account for the next one
const again = ref(false)
function resetForNext() {
  Object.assign(state, { amount: undefined, contact_id: null, reference: '', notes: '' })
}

async function submit(event?: Event) {
  if (event) again.value = false  // form submit (Enter / "Criar")
  if (!state.company_id || !state.subgroup_id || !state.amount || state.amount <= 0) {
    notifyError('Preencha empresa, subgrupo e um valor maior que zero.', 'Dados incompletos')
    return
  }
  saving.value = true
  const common = {
    subgroup_id: state.subgroup_id, type: state.type as any, status: state.status as any,
    account_id: state.account_id ?? null, contact_id: state.contact_id, reference: state.reference, notes: state.notes,
  }
  const amount = state.amount.toFixed(2)
  try {
    if (isEdit.value) {
      const saved = await unwrap(api.PATCH('/api/transaction/{transaction_id}', {
        params: { path: { transaction_id: t!.id! } },
        body: { ...common, date: state.date, amount, ...(`${state.competence}-01` !== t!.competence ? { competence: `${state.competence}-01` } : {}) },
      }))
      // late installment of an open dunning card: it keeps its due date, the new date goes to the Asaas charge
      notifySuccess(saved.date !== state.date ? 'Vencimento flexibilizado: card mantido na cobrança' : 'Lançamento atualizado')
      emit('saved', t!.id!)
    } else if (mode.value === 'single') {
      const created = await unwrap(api.POST('/api/transaction', {
        body: { ...common, company_id: state.company_id, date: state.date, competence: `${state.competence}-01`, amount, invoice_kinds: state.invoice_kinds },
      }))
      notifySuccess('Lançamento criado')
      if (again.value) resetForNext()
      emit('saved', created.id!, again.value)
    } else {
      await unwrap(api.POST('/api/transaction-series', {
        body: {
          ...common, kind: mode.value as any, count: mode.value === 'installment' ? state.count : null, first_date: state.date,
          company_id: state.company_id, invoice_kinds: state.invoice_kinds,
          amount: mode.value === 'recurring' ? amount : null,
          total_amount: mode.value === 'installment' ? amount : null,
        },
      }))
      notifySuccess(mode.value === 'installment' ? `${state.count} lançamentos criados` : 'Recorrente criado: todo mês, até ser cancelado')
      if (again.value) resetForNext()
      emit('saved', null, again.value)
    }
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <form class="grid gap-4 sm:grid-cols-2" @submit.prevent="submit($event)">
    <UFormField v-if="!isEdit" label="Tipo de lançamento" class="sm:col-span-2">
      <UTabs v-model="mode" :items="modes" :content="false" size="sm" />
    </UFormField>

    <UFormField label="Empresa" required>
      <USelect v-model="state.company_id" :items="lookups.options.companies.value" :disabled="isEdit" class="w-full" />
    </UFormField>
    <UFormField :label="mode === 'single' ? 'Data' : 'Data da 1ª ocorrência'" required>
      <UInput v-model="state.date" type="date" class="w-full" />
    </UFormField>
    <UFormField v-if="mode === 'single' || isEdit" label="Competência">
      <USelect v-model="state.competence" :items="competenceItems" class="w-full" @update:model-value="competencePicked = true" />
    </UFormField>

    <UFormField label="Tipo" required
                :help="isReversal ? `Estorno: ${state.type === 'inflow' ? 'entrada' : 'saída'} em ${lookups.groupLabel(subgroupGroup)} reduz esse grupo no DRE` : undefined"
                :ui="{ help: 'text-warning' }">
      <UTabs v-model="state.type" :items="TYPE_OPTIONS" :content="false" size="sm" />
    </UFormField>
    <UFormField label="Status" required>
      <UTabs v-model="state.status" :items="STATUS_OPTIONS" :content="false" size="sm" />
    </UFormField>

    <UFormField label="Subgrupo" required class="sm:col-span-2">
      <USelectMenu v-model="state.subgroup_id" :items="subgroupItems" value-key="value"
                   placeholder="Escolha a categoria" class="w-full" />
    </UFormField>

    <UFormField :label="amountLabel" required>
      <UInputNumber v-model="state.amount" :min="0" :step="0.01" :increment="false" :decrement="false"
                    :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
    </UFormField>
    <UFormField v-if="mode === 'installment'" label="Parcelas" required :hint="preview">
      <UInputNumber v-model="state.count" :min="2" :max="120" class="w-full" />
    </UFormField>
    <UFormField v-else label="Forma de pagamento">
      <USelect v-model="state.account_id" :items="accounts" placeholder="Opcional" class="w-full" />
    </UFormField>

    <UFormField v-if="mode === 'installment'" label="Forma de pagamento">
      <USelect v-model="state.account_id" :items="accounts" placeholder="Opcional" class="w-full" />
    </UFormField>
    <UFormField label="Cliente/Fornecedor" :class="isEdit ? 'sm:col-span-2' : ''">
      <AppContactSelect v-model="state.contact_id" :initial-label="t?.contact_name" />
    </UFormField>
    <!-- Edits keep NFs in the drawer's own section -->
    <UFormField v-if="!isEdit" label="Nota fiscal" :class="mode === 'installment' ? 'sm:col-span-2' : ''">
      <UCheckboxGroup v-model="state.invoice_kinds" :items="INVOICE_KINDS" orientation="horizontal" class="py-1.5" />
    </UFormField>

    <UFormField label="Produto / Nº boleto" class="sm:col-span-2">
      <UInput v-model="state.reference" class="w-full" />
    </UFormField>
    <UFormField label="Observações" class="sm:col-span-2">
      <UTextarea v-model="state.notes" :rows="2" class="w-full" />
    </UFormField>

    <div class="flex justify-end gap-2 sm:col-span-2">
      <UButton label="Cancelar" color="neutral" variant="ghost" @click="emit('cancel')" />
      <!-- type=button: Enter in a field submits with the default "Criar" -->
      <UButton v-if="!isEdit" label="Criar e novo" color="neutral" variant="outline" :loading="saving && again"
               @click="again = true; submit()" />
      <UButton type="submit" :label="isEdit ? 'Salvar' : 'Criar'" :loading="saving && !again" />
    </div>
  </form>
</template>
