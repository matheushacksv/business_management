<script setup lang="ts">
import type { components } from '~/types/api'

type Transaction = components['schemas']['TransactionOut']
type Change = components['schemas']['BulkUpdateTransactions']
const props = defineProps<{
  rows: Transaction[]
  allMatching?: boolean
  totalCount?: number
  canSelectAll?: boolean
  filters?: Record<string, unknown>
}>()
const emit = defineEmits<{ done: []; clear: []; selectAll: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('companies', 'subgroups', 'accounts').catch(notifyError)

const ids = computed(() => props.rows.map(r => r.id!))
const selectedCount = computed(() => props.allMatching ? (props.totalCount ?? props.rows.length) : props.rows.length)
const total = computed(() => props.rows.reduce((s, r) => s + (r.type === 'inflow' ? 1 : -1) * Number(r.amount), 0))
const busy = ref(false)

async function apply(change: Omit<Change, 'ids'>) {
  busy.value = true
  try {
    const { affected } = await unwrap(api.POST('/api/transaction/bulk-update', { body: { ids: ids.value, ...change } }))
    notifySuccess(`${affected} lançamento(s) alterado(s)`)
    editOpen.value = false
    emit('done')
  } catch (e) {
    notifyError(e)
  } finally {
    busy.value = false
  }
}

const invoiceOpen = ref(false)
const invoiceForm = reactive({ choice: 'both', alreadyDone: false, applyToSeries: false })
const invoiceChoices = [
  { label: 'Serviço + produto', value: 'both' },
  { label: 'Só serviço', value: 'service' },
  { label: 'Só produto', value: 'product' },
  { label: 'Nenhuma', value: 'none' },
]
function openInvoices() {
  Object.assign(invoiceForm, { choice: 'both', alreadyDone: false, applyToSeries: false })
  invoiceOpen.value = true
}
async function applyInvoices() {
  const kinds = invoiceForm.choice === 'both' ? ['service', 'product']
    : invoiceForm.choice === 'none' ? [] : [invoiceForm.choice]
  const target = props.allMatching ? (props.filters ?? {}) : { ids: ids.value }
  busy.value = true
  try {
    const { affected, skipped } = await unwrap(api.POST('/api/transaction/bulk-invoices', {
      body: {
        ...target, kinds, already_done: invoiceForm.alreadyDone, apply_to_series: invoiceForm.applyToSeries,
      } as any,
    }))
    notifySuccess(`${affected} lançamento(s) alterado(s), ${skipped} ignorado(s)`)
    invoiceOpen.value = false
    emit('done')
  } catch (error) {
    notifyError(error)
  } finally {
    busy.value = false
  }
}

async function remove() {
  const n = ids.value.length
  if (!await confirm({ title: `Excluir ${n} lançamento(s)?`, description: 'Esta ação não pode ser desfeita.', confirmLabel: 'Excluir', color: 'error' })) return
  busy.value = true
  try {
    const { affected } = await unwrap(api.POST('/api/transaction/bulk-delete', { body: { ids: ids.value } }))
    notifySuccess(`${affected} lançamento(s) excluído(s)`)
    emit('done')
  } catch (e) {
    notifyError(e)
  } finally {
    busy.value = false
  }
}

// Edit modal: one field at a time
const FIELDS = computed(() => [
  { label: 'Subgrupo', value: 'subgroup_id' },
  { label: 'Cliente/Fornecedor', value: 'contact_id' },
  { label: 'Forma de pagamento', value: 'account_id' },
  { label: 'Empresa', value: 'company_id' },
  { label: 'Data', value: 'date' },
  { label: 'Competência', value: 'competence' },
  { label: 'Adiantar/adiar dias', value: 'shift_days' },
  ...(auth.can('sales', 'change') ? [{ label: 'Venda', value: 'sale_id' }] : []),
])
const monthItems = monthOptions()
const editOpen = ref(false)
const field = ref<keyof Omit<Change, 'ids'>>('subgroup_id')
const value = ref<any>(null)
watch(field, () => { value.value = field.value === 'shift_days' ? 30 : null })
const nullable = computed(() => ['contact_id', 'account_id', 'sale_id'].includes(field.value))
// accounts belong to the company: only those of the selected rows' companies
const accounts = computed(() => (lookups.cache.value.accounts ?? []).filter(a => props.rows.some(r => r.company === a.company))
  .map(a => ({ label: a.name, value: a.id! })))
const ready = computed(() => nullable.value || (value.value !== null && value.value !== '' && value.value !== 0))
function openEdit() {
  field.value = 'subgroup_id'
  value.value = null
  editOpen.value = true
}

// Direct sale actions also work for every row matching the current list filters.
const saleLinkOpen = ref(false)
const saleLinkId = ref<number | null>(null)
const saleContext = computed(() => ({
  contactId: props.rows[0]?.contact ?? null,
  companyId: props.rows[0]?.company ?? null,
}))
function openSaleLink() {
  saleLinkId.value = null
  saleLinkOpen.value = true
}
async function applySaleLink(saleId: number | null) {
  busy.value = true
  try {
    const target = props.allMatching ? (props.filters ?? {}) : { transaction_ids: ids.value }
    const { affected } = await unwrap(api.POST('/api/transaction/link-sale', {
      body: { ...target, sale_id: saleId } as any,
    }))
    notifySuccess(saleId === null ? `${affected} lançamento(s) desvinculado(s)` : `${affected} lançamento(s) vinculado(s) à venda`)
    saleLinkOpen.value = false
    editOpen.value = false
    emit('done')
  } catch (error) {
    notifyError(error)
  } finally {
    busy.value = false
  }
}
async function unlinkSales() {
  if (!await confirm({
    title: `Desvincular venda de ${selectedCount.value} lançamento(s)?`,
    description: 'Os lançamentos serão mantidos, mas deixarão de contar no recebido da venda e nas comissões.',
    confirmLabel: 'Desvincular', color: 'warning',
  })) return
  await applySaleLink(null)
}
</script>

<template>
  <AppBulkBar :count="selectedCount" @clear="emit('clear')">
    <UButton v-if="canSelectAll" :label="`Selecionar todas as ${(totalCount ?? rows.length).toLocaleString('pt-BR')}`"
             size="sm" color="primary" variant="ghost" @click="emit('selectAll')" />
    <span v-if="!allMatching" class="text-sm tabular whitespace-nowrap" :class="total < 0 ? 'text-error' : 'text-success'">{{ formatMoney(total) }}</span>
    <template v-if="auth.can('transactions', 'change')">
      <UButton label="Realizado" icon="i-lucide-check-check" size="sm" variant="soft" :loading="busy" :disabled="allMatching"
               @click="apply({ status: 'realized' })" />
      <UButton label="Previsto" icon="i-lucide-clock" size="sm" color="neutral" variant="soft" :loading="busy" :disabled="allMatching"
               @click="apply({ status: 'planned' })" />
      <UButton label="Editar" icon="i-lucide-pencil" size="sm" color="neutral" variant="soft" :disabled="allMatching" @click="openEdit" />
      <template v-if="auth.can('sales', 'change')">
        <UButton label="Vincular à venda" icon="i-lucide-link" size="sm" color="neutral" variant="soft" :loading="busy" @click="openSaleLink" />
        <UButton label="Desvincular venda" icon="i-lucide-unlink" size="sm" color="neutral" variant="ghost" :loading="busy" @click="unlinkSales" />
      </template>
      <UButton label="Nota fiscal" icon="i-lucide-receipt-text" size="sm" color="neutral" variant="soft" @click="openInvoices" />
    </template>
    <UButton v-if="auth.can('transactions', 'delete')" icon="i-lucide-trash-2" size="sm" color="error" variant="ghost"
             aria-label="Excluir" :loading="busy" :disabled="allMatching" @click="remove" />
  </AppBulkBar>

  <UModal v-model:open="editOpen" :title="`Editar ${selectedCount} lançamento(s)`">
    <template #body>
      <div class="flex flex-col gap-3">
        <UFormField label="Campo">
          <USelect v-model="field" :items="FIELDS" class="w-full" />
        </UFormField>
        <UFormField label="Novo valor">
          <USelectMenu v-if="field === 'subgroup_id'" v-model="value" :items="lookups.options.subgroups.value" value-key="value" class="w-full" />
          <AppContactSelect v-else-if="field === 'contact_id'" v-model="value" />
          <USelect v-else-if="field === 'account_id'" v-model="value" :items="accounts" placeholder="Nenhuma" class="w-full" />
          <USelect v-else-if="field === 'company_id'" v-model="value" :items="lookups.options.companies.value" class="w-full" />
          <UInput v-else-if="field === 'date'" v-model="value" type="date" class="w-full" />
          <USelect v-else-if="field === 'competence'" v-model="value" :items="monthItems" class="w-full" />
          <UInputNumber v-else-if="field === 'shift_days'" v-model="value" class="w-full" />
          <AppSaleSelect v-else-if="field === 'sale_id'" v-model="value"
                         :contact-id="saleContext.contactId" :company-id="saleContext.companyId" />
        </UFormField>
      </div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" @click="editOpen = false" />
        <UButton label="Aplicar" :loading="busy" :disabled="!ready" @click="apply({ [field]: field === 'competence' ? `${value}-01` : value ?? null })" />
      </div>
    </template>
  </UModal>

  <UModal v-model:open="saleLinkOpen" :title="`Vincular ${selectedCount} lançamento(s) à venda`">
    <template #body>
      <UFormField label="Venda" description="Vendas do cliente do primeiro lançamento aparecem primeiro.">
        <AppSaleSelect v-if="saleLinkOpen" v-model="saleLinkId"
                       :contact-id="saleContext.contactId" :company-id="saleContext.companyId" />
      </UFormField>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" @click="saleLinkOpen = false" />
        <UButton label="Vincular" icon="i-lucide-link" :loading="busy" :disabled="!saleLinkId" @click="saleLinkId && applySaleLink(saleLinkId)" />
      </div>
    </template>
  </UModal>

  <UModal v-model:open="invoiceOpen" :title="`Nota fiscal · ${selectedCount} lançamento(s)`">
    <template #body>
      <div class="flex flex-col gap-4">
        <UFormField label="Notas exigidas">
          <URadioGroup v-model="invoiceForm.choice" :items="invoiceChoices" />
        </UFormField>
        <UCheckbox v-model="invoiceForm.alreadyDone" label="Já emitida/recebida (data do lançamento)" />
        <UCheckbox v-model="invoiceForm.applyToSeries" label="Aplicar aos próximos da série" />
      </div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" @click="invoiceOpen = false" />
        <UButton label="Aplicar" :loading="busy" @click="applyInvoices" />
      </div>
    </template>
  </UModal>
</template>
