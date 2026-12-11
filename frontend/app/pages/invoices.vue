<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Pending = components['schemas']['PendingInvoiceOut']
type Contact = components['schemas']['ContactOut']
type IssueResult = components['schemas']['IssueResult']
definePageMeta({ permission: ['transactions', 'view'] })

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('companies').catch(notifyError)
const SStatusBadge = resolveComponent('SStatusBadge')
const SMoney = resolveComponent('SMoney')
const UBadge = resolveComponent('UBadge')
const UButton = resolveComponent('UButton')

const filters = reactive({
  direction: undefined as string | undefined, kind: undefined as string | undefined, reason: 'all',
  transaction_status: 'realized', company_id: [] as number[], date_from: '', date_to: today(),
})
useQueryFilters(filters)
const page = ref(1)
const items = ref<Pending[]>([])
const count = ref(0)
const loading = ref(false)
const contactEdit = reactive({
  open: false, loading: false, issuing: false,
  contact: null as Contact | null, invoice: null as Pending | null,
})
const saleLink = reactive({
  open: false, saving: false, invoice: null as Pending | null, saleId: null as number | null,
})

function canLinkSale(invoice: Pending) {
  return auth.can('transactions', 'change') && auth.can('sales', 'change') && !!invoice.transaction_id
    && (invoice.error?.startsWith('Parcela sem venda') || (!invoice.sale_id && invoice.direction === 'issue'))
}
function saleLinkButton(invoice: Pending) {
  if (!canLinkSale(invoice)) return null
  return h(UButton, {
    label: 'Vincular à venda', icon: 'i-lucide-link', size: 'xs', color: 'neutral', variant: 'outline',
    loading: saleLink.saving && saleLink.invoice?.id === invoice.id,
    onClick: (event: Event) => { event.stopPropagation(); openSaleLink(invoice) },
  })
}
function openSaleLink(invoice: Pending) {
  saleLink.invoice = invoice
  saleLink.saleId = null
  saleLink.open = true
}
async function linkSale() {
  if (!saleLink.invoice || !saleLink.saleId) return
  saleLink.saving = true
  try {
    await unwrap(api.POST('/api/transaction/link-sale', {
      body: { transaction_ids: [saleLink.invoice.transaction_id], sale_id: saleLink.saleId },
    }))
    notifySuccess('Lançamento vinculado à venda')
    saleLink.open = false
    await load()
  } catch (error) {
    notifyError(error)
  } finally {
    saleLink.saving = false
  }
}

async function load() {
  loading.value = true
  try {
    const query: Record<string, unknown> = { page: page.value }
    for (const [k, v] of Object.entries(filters)) if (Array.isArray(v) ? v.length : v) query[k] = v
    const data = await unwrap(api.GET('/api/invoice/pending', { params: { query: query as any } }))
    items.value = data.items
    count.value = data.count
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(() => filters.transaction_status, () => selection.clear())
watch(filters, () => {
  selection.resetAllMatching()
  page.value === 1 ? load() : (page.value = 1)
}, { deep: true })
watch(page, load)
onMounted(load)

const columns: TableColumn<Pending>[] = [
  { accessorKey: 'transaction_date', header: 'Data', cell: ({ row }) => formatDate(row.original.transaction_date) },
  { accessorKey: 'transaction_status', header: 'Lançamento', cell: ({ row }) => h('div', [
    h(SStatusBadge, { kind: 'status', value: row.original.transaction_status }),
    isPlannedInvoiceIssue(row.original) && h('p', { class: 'mt-1 max-w-52 text-xs text-warning' }, PLANNED_INVOICE_ISSUE_MESSAGE),
  ]) },
  { accessorKey: 'contact_name', header: 'Cliente/Fornecedor', cell: ({ row }) => row.original.contact_name ?? '—' },
  { accessorKey: 'company_name', header: 'Empresa', meta: { class: { td: 'text-muted' } } },
  { accessorKey: 'kind', header: 'Nota', cell: ({ row }) => h('div', [
    h('p', LABELS.invoiceKind[row.original.kind]),
    h('p', { class: 'text-xs text-dimmed' }, row.original.direction === 'receive' ? 'Entrada · do fornecedor' : 'Saída · ao cliente'),
  ]) },
  { accessorKey: 'number', header: 'Número', cell: ({ row }) => row.original.done ? h('div', [
    h('p', row.original.number || '—'),
    row.original.issue_date && h('p', { class: 'text-xs text-dimmed' }, formatDate(row.original.issue_date)),
  ]) : '—' },
  { accessorKey: 'pending_reason', header: 'Situação', cell: ({ row }) => h('div', [
    h('div', { class: 'flex items-center gap-1' }, [
      h(SStatusBadge, { kind: 'invoice', value: row.original.pending_reason }),
      row.original.error && !row.original.done && h(UBadge, { label: 'Erro', color: 'error', variant: 'subtle', size: 'sm', title: row.original.error }),
    ]),
    row.original.error && !row.original.done && h('div', { class: 'mt-1 flex max-w-xs items-center gap-2' }, [
      h('p', { class: 'min-w-0 flex-1 truncate text-xs text-error', title: row.original.error }, row.original.error),
      row.original.needs_customer_fix && auth.can('contacts', 'change') && auth.can('transactions', 'change') && h(UButton, {
        label: 'Editar cliente', icon: 'i-lucide-pencil', size: 'xs', color: 'neutral', variant: 'outline',
        loading: contactEdit.loading && contactEdit.invoice?.id === row.original.id,
        disabled: contactEdit.issuing,
        onClick: (event: Event) => { event.stopPropagation(); editCustomer(row.original) },
      }),
      saleLinkButton(row.original),
    ]),
    !row.original.error && canLinkSale(row.original) && h('div', { class: 'mt-1' }, [saleLinkButton(row.original)]),
    row.original.notes && !row.original.done && h('p', { class: 'mt-1 max-w-xs text-xs text-warning' }, row.original.notes),
    row.original.done && row.original.file_waived && h('p', { class: 'mt-1 text-xs text-muted' }, 'Arquivo dispensado'),
  ]) },
  { accessorKey: 'transaction_amount', header: () => h('span', { class: 'block text-right' }, 'Valor'),
    cell: ({ row }) => h('div', { class: 'text-right' }, h(SMoney, { value: row.original.transaction_amount })) },
]

const selection = useSelection<Pending>(() => items.value, () => count.value)
const tableColumns = computed(() => auth.can('transactions', 'change') ? [selection.column, ...columns] : columns)
const confirm = useConfirm()
const bulk = reactive({ date: today(), useTransactionDate: false, busy: false })

function activeFilters() {
  const query: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(filters)) if (Array.isArray(value) ? value.length : value) query[key] = value
  return query
}

type BulkAction = 'done' | 'kind' | 'delete' | 'waive_file' | 'unwaive_file'
async function bulkAction(action: BulkAction, extra: Record<string, unknown> = {}) {
  bulk.busy = true
  try {
    const target = selection.allMatching.value ? activeFilters() : { ids: selection.ids.value }
    const { affected, skipped } = await unwrap(api.POST('/api/invoice/bulk', {
      body: { ...target, action, ...extra } as any,
    }))
    notifySuccess(`${affected} alteradas, ${skipped} ignoradas`)
    selection.clear()
    await load()
  } catch (error) {
    notifyError(error)
  } finally {
    bulk.busy = false
  }
}

async function removeRequirements() {
  const n = selection.count.value
  if (!await confirm({
    title: `Remover a exigência de ${n} nota(s)?`,
    description: 'Somente notas ainda não concluídas e sem emissão no Asaas ou Bling serão removidas.',
    confirmLabel: 'Remover exigência', color: 'error',
  })) return
  await bulkAction('delete')
}

// NF-e via Bling / NFS-e via Asaas, also again after an error; the reason of a failure stays on the note
const issuable = computed(() => selection.rows.value.filter(canIssueInvoice))
const plannedIssues = computed(() => selection.rows.value.filter(isPlannedInvoiceIssue))
const failures = ref<string[]>([])
function showIssueResults(rows: Pending[], results: IssueResult[]) {
  const ok = results.filter(r => r.ok).length
  if (ok) notifySuccess(`${ok} enviada(s)`)
  failures.value = results.filter(r => !r.ok)
    .map(r => `${rows.find(n => n.id === r.invoice_id)?.contact_name ?? `#${r.invoice_id}`}: ${r.message}`)
}
async function issue() {
  const rows = issuable.value
  if (!rows.length) return notifyError(new Error(PLANNED_INVOICE_ISSUE_MESSAGE))
  bulk.busy = true
  try {
    const results = await unwrap(api.POST('/api/invoice/issue', { body: { ids: rows.map(n => n.id!) } }))
    showIssueResults(rows, results)
    selection.clear()
    load()
  } catch (e) {
    notifyError(e)
  } finally {
    bulk.busy = false
  }
}

async function editCustomer(invoice: Pending) {
  if (!invoice.contact_id) return notifyError(new Error('Nota sem cliente'))
  contactEdit.invoice = invoice
  contactEdit.loading = true
  try {
    contactEdit.contact = await unwrap(api.GET('/api/contact/{contact_id}', { params: { path: { contact_id: invoice.contact_id } } }))
    contactEdit.open = true
  } catch (e) {
    notifyError(e)
  } finally {
    contactEdit.loading = false
  }
}

async function customerSaved() {
  const invoice = contactEdit.invoice
  if (!invoice) return
  if (!canIssueInvoice(invoice)) {
    notifyError(new Error(PLANNED_INVOICE_ISSUE_MESSAGE))
    await load()
    return
  }
  contactEdit.issuing = true
  try {
    const results = await unwrap(api.POST('/api/invoice/issue', { body: { ids: [invoice.id!] } }))
    showIssueResults([invoice], results)
  } catch (e) {
    notifyError(e)
  } finally {
    contactEdit.issuing = false
    await load()
  }
}

const REASONS = [
  { label: 'Todas', value: 'all' },
  { label: 'Sem nota', value: 'missing_invoice' },
  { label: 'Sem arquivo', value: 'missing_attachment' },
  { label: 'Completas', value: 'done' },
  { label: 'Emitidas/recebidas', value: 'issued' },
  { label: 'Sem nota ou sem arquivo', value: 'pending' },
  { label: 'Com erro', value: 'error' },
]

// Link for the accountant: the selected NFs, or all the filters show
const share = reactive({ open: false, loading: false, url: '', password: '', expires: '' })
async function createShare() {
  share.loading = true
  try {
    const r = await unwrap(api.POST('/api/invoice/share', {
      body: !selection.allMatching.value && selection.rows.value.length
        ? { ids: selection.ids.value }
        : activeFilters() as any,
    }))
    Object.assign(share, { open: true, url: `${location.origin}/nf/${r.token}`, password: r.password, expires: r.expires_at })
  } catch (e) {
    notifyError(e)
  } finally {
    share.loading = false
  }
}
const selected = ref<number | null>(null)
const drawerOpen = ref(false)
</script>

<template>
  <AppPage title="Notas fiscais">
    <template #actions>
      <UButton v-if="auth.can('transactions', 'change')" :label="`Enviar ao contador (${selection.count.value || count})`"
               icon="i-lucide-share-2" color="neutral" variant="outline" :loading="share.loading" :disabled="!count" @click="createShare" />
    </template>
    <template #toolbar>
      <USelect v-model="filters.direction" :items="[{ label: 'Entrada (fornecedores)', value: 'receive' }, { label: 'Saída (clientes)', value: 'issue' }]"
               placeholder="Entrada e saída" class="w-48" />
      <USelect v-model="filters.kind" :items="[{ label: 'Serviço', value: 'service' }, { label: 'Produto', value: 'product' }]"
               placeholder="Serviço e produto" class="w-44" />
      <USelect v-model="filters.reason" :items="REASONS" class="w-56" />
      <USelect v-model="filters.transaction_status"
               :items="[{ label: 'Realizados', value: 'realized' }, { label: 'Previstos', value: 'planned' }, { label: 'Todos', value: 'all' }]"
               aria-label="Status do lançamento" class="w-40" />
      <USelectMenu v-model="filters.company_id" :items="lookups.options.companies.value" value-key="value" multiple placeholder="Empresas" class="w-44" />
      <UInput v-model="filters.date_from" type="date" class="w-40" aria-label="De" />
      <UInput v-model="filters.date_to" type="date" class="w-40" aria-label="Até" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="tableColumns" :loading="loading" sticky empty="Nenhuma nota"
              class="max-h-[calc(100dvh-16rem)]"
              @select="(_: Event, row: any) => { selected = row.original.transaction_id; drawerOpen = true }" />
    </div>
    <div class="flex items-center justify-between text-sm text-muted">
      <span>{{ count.toLocaleString('pt-BR') }} nota(s)</span>
      <UPagination v-if="count > 50" v-model:page="page" :total="count" :items-per-page="50" />
    </div>

    <AppBulkBar :count="selection.count.value" @clear="selection.clear">
      <UButton v-if="selection.canSelectAll.value" :label="`Selecionar todas as ${count.toLocaleString('pt-BR')}`"
               size="sm" color="primary" variant="ghost" @click="selection.selectAllMatching" />
      <UInput v-model="bulk.date" type="date" size="sm" class="w-36" aria-label="Data de emissão" :disabled="bulk.useTransactionDate" />
      <UCheckbox v-model="bulk.useTransactionDate" label="Data do lançamento" size="sm" />
      <UButton label="Concluída" icon="i-lucide-check-check" size="sm" variant="soft" :loading="bulk.busy"
               :disabled="!bulk.useTransactionDate && !bulk.date"
               @click="bulkAction('done', bulk.useTransactionDate ? { use_transaction_date: true } : { issue_date: bulk.date })" />
      <span v-if="plannedIssues.length" class="max-w-72 text-xs text-warning">
        {{ plannedIssues.length }} nota(s) de lançamentos Previstos não serão emitidas. Realize o recebimento antes.
      </span>
      <UButton v-if="!selection.allMatching.value && (issuable.length || plannedIssues.length)"
               :label="issuable.length ? `Emitir (${issuable.length})` : 'Emitir'" icon="i-lucide-send" size="sm" variant="soft"
               :loading="bulk.busy" :disabled="!issuable.length || issuable.length > 50"
               :title="issuable.length ? undefined : PLANNED_INVOICE_ISSUE_MESSAGE" @click="issue" />
      <UButton label="Serviço" size="sm" color="neutral" variant="soft" :loading="bulk.busy"
               @click="bulkAction('kind', { target_kind: 'service' })" />
      <UButton label="Produto" size="sm" color="neutral" variant="soft" :loading="bulk.busy"
               @click="bulkAction('kind', { target_kind: 'product' })" />
      <UButton label="Arquivo dispensado" icon="i-lucide-file-x-2" size="sm" color="neutral" variant="soft" :loading="bulk.busy"
               @click="bulkAction('waive_file')" />
      <UButton label="Remover exigência" icon="i-lucide-trash-2" size="sm" color="error" variant="ghost" :loading="bulk.busy"
               @click="removeRequirements" />
    </AppBulkBar>
    <UModal :open="!!failures.length" title="Não enviadas" @update:open="failures = []">
      <template #body>
        <ul class="space-y-1 text-sm">
          <li v-for="f in failures" :key="f">{{ f }}</li>
        </ul>
      </template>
    </UModal>
    <AppShareModal v-model:open="share.open" :url="share.url" :password="share.password" :expires="share.expires" />
    <AppContactFormModal v-model:open="contactEdit.open" :contact="contactEdit.contact" @saved="customerSaved" />
    <UModal v-model:open="saleLink.open" title="Vincular lançamento da nota à venda">
      <template #body>
        <UFormField label="Venda" description="Se o cliente tiver apenas uma venda sugerida, ela já vem selecionada.">
          <AppSaleSelect v-if="saleLink.open && saleLink.invoice" v-model="saleLink.saleId"
                         :contact-id="saleLink.invoice.contact_id" :company-id="saleLink.invoice.company_id" preselect-single />
        </UFormField>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="saleLink.open = false" />
          <UButton label="Vincular" icon="i-lucide-link" :loading="saleLink.saving" :disabled="!saleLink.saleId"
                   @click="linkSale" />
        </div>
      </template>
    </UModal>
    <TransactionsDrawer v-model:open="drawerOpen" :transaction-id="selected" @changed="load" />
  </AppPage>
</template>
