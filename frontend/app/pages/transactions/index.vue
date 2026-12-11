<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Transaction = components['schemas']['TransactionListOut']
definePageMeta({ permission: ['transactions', 'view'] })

const { api, unwrap, download, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const lookups = useLookups()
lookups.ensure('companies', 'subgroups', 'groups', 'accounts').catch(notifyError)

const SMoney = resolveComponent('SMoney')
const SStatusBadge = resolveComponent('SStatusBadge')
const UBadge = resolveComponent('UBadge')
// Planned and past due (not the ones suspended in a legal case): highlighted in red
const isOverdue = (t: Transaction) => t.status === 'planned' && t.date < today() && !(t.collection_case_id && !t.agreement_installment)
const UButton = resolveComponent('UButton')

// One click settles a planned transaction (transfer legs go through the drawer: both sides change together)
const realizing = ref<number | null>(null)
async function realize(t: Transaction) {
  realizing.value = t.id!
  try {
    await unwrap(api.PATCH('/api/transaction/{transaction_id}', { params: { path: { transaction_id: t.id! } }, body: { status: 'realized' } }))
    notifySuccess('Marcado como realizado')
    await load()
  } catch (e) {
    notifyError(e)
  } finally {
    realizing.value = null
  }
}

const monthItems = monthOptions()

// Filters (all server-side, same names as the API)
const filters = reactive({
  search: '',
  date_from: '',
  date_to: '',
  competence_from: '',  // month (YYYY-MM)
  competence_to: '',
  company_id: [] as number[],
  group: [] as string[],
  subgroup_id: [] as number[],
  account_id: [] as number[],
  type: [] as string[],
  status: [] as string[],
  invoice: [] as string[],
  no_sale: false,
  ordering: '-date',
})
// also the deep links from reports, e.g. /transactions?group=fixed_costs&date_from=2026-03-01&date_to=2026-03-31
useQueryFilters(filters)

const page = ref(1)
const PAGE_SIZE = 50

const query = computed(() => {
  const q: Record<string, unknown> = { page: page.value, ordering: filters.ordering }
  for (const [key, value] of Object.entries(filters)) {
    if (key === 'ordering') continue
    if (Array.isArray(value) ? value.length : value) q[key] = key.startsWith('competence_') ? `${value}-01` : value
  }
  return q
})

const items = ref<Transaction[]>([])
const count = ref(0)
const total = ref(0)  // all pages: e.g. a card's invoice
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    const { page: _, ...filtered } = query.value
    const [data, sum] = await Promise.all([unwrap(api.GET('/api/transaction', { params: { query: query.value as any } })),
      unwrap(api.GET('/api/transaction/total', { params: { query: filtered as any } }))])
    items.value = data.items
    count.value = data.count
    total.value = Number(sum)
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}

// Debounced reload on filter change; page resets
let timer: ReturnType<typeof setTimeout> | undefined
watch(filters, () => {
  selection.resetAllMatching()
  clearTimeout(timer)
  timer = setTimeout(() => { page.value === 1 ? load() : (page.value = 1) }, 300)
}, { deep: true })
watch(page, load)
onMounted(load)

function clearFilters() {
  Object.assign(filters, { search: '', date_from: '', date_to: '', competence_from: '', competence_to: '', company_id: [], group: [], subgroup_id: [], account_id: [], type: [], status: [], invoice: [], no_sale: false })
}
const activeFilters = computed(() => Object.entries(filters).filter(([k, v]) => k !== 'ordering' && (Array.isArray(v) ? v.length : v)).length)

function exportXlsx() {
  const { page: _, ...filters } = query.value as Record<string, unknown>
  const params = toSearchParams(filters)
  download(`/api/transaction/export?${params}`, 'lancamentos.xlsx').catch(notifyError)
}

const INVOICE_FILTER_OPTIONS = [
  { label: 'Pendente', value: 'pending' },
  { label: 'Emitida / recebida', value: 'done' },
  { label: 'Sem arquivo', value: 'missing_attachment' },
  { label: 'Sem NF', value: 'none' },
]
function invoiceBadge(t: Transaction) {
  if (!t.invoices.length) return null
  const doneLabel = t.type === 'inflow' ? 'emitida' : 'recebida'
  const title = t.invoices.map(i => `${LABELS.invoiceKind[i.kind]}: ${i.done ? doneLabel : 'pendente'}`).join(' · ')
  const done = t.invoices.every(i => i.done)
  return h(UBadge, { label: 'NF', color: done ? 'success' : 'neutral', variant: 'subtle', size: 'sm', title, 'aria-label': title })
}

// Same name in several companies (e.g. "Conta ASAAS"): the company tells them apart
const accountItems = computed(() => (lookups.cache.value.accounts ?? []).map(a => ({ label: a.name, value: a.id!,
  description: lookups.cache.value.companies?.find(c => c.id === a.company)?.name })))

const columns: TableColumn<Transaction>[] = [
  { accessorKey: 'date', header: 'Data', cell: ({ row }) => h('div', [
    isOverdue(row.original)
      ? h('div', { class: 'text-error' }, [h('p', { class: 'font-medium' }, formatDate(row.original.date)),
          h('p', { class: 'text-xs' }, `${daysLate(row.original.date)} dia(s) de atraso`)])
      : h('p', formatDate(row.original.date)),
    row.original.flex_due
      ? h(UBadge, { label: `Flexibilizada até ${formatDate(row.original.flex_due)}`, color: 'warning', variant: 'subtle', size: 'xs' })
      : null,
  ]) },
  {
    accessorKey: 'contact_name',
    header: 'Cliente/Fornecedor',
    cell: ({ row }) => h('div', { class: 'min-w-0' }, [
      h('p', { class: 'truncate text-highlighted' }, row.original.contact_name ?? '—'),
      row.original.reference ? h('p', { class: 'truncate text-xs text-dimmed' }, row.original.reference) : null,
    ]),
  },
  {
    accessorKey: 'subgroup_name',
    header: 'Subgrupo',
    cell: ({ row }) => h('div', [
      h('p', { class: 'flex items-center gap-1.5' }, [row.original.subgroup_name, invoiceBadge(row.original)]),
      h('p', { class: 'text-xs text-dimmed' }, lookups.groupLabel(row.original.group)),
    ]),
  },
  { accessorKey: 'competence', header: 'Competência', cell: ({ row }) => row.original.competence.slice(0, 7) === row.original.date.slice(0, 7)
    ? null : h('p', formatCompetence(row.original.competence)) },
  { accessorKey: 'company_name', header: 'Empresa', meta: { class: { td: 'text-muted' } } },
  { accessorKey: 'account_name', header: 'Forma de pagamento', cell: ({ row }) => row.original.account_name ?? '—', meta: { class: { td: 'text-muted' } } },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => row.original.status === 'planned' && row.original.collection_case_id && !row.original.agreement_installment
    ? h(UBadge, { label: 'Jurídico', icon: 'i-lucide-scale', color: 'warning', variant: 'subtle', size: 'sm' })  // defaulted, suspended in a legal case
    : h(SStatusBadge, { kind: 'status', value: row.original.status }) },
  {
    accessorKey: 'amount',
    header: () => h('span', { class: 'block text-right' }, 'Valor'),
    cell: ({ row }) => h('div', { class: 'text-right' }, [
      h(SMoney, { value: row.original.amount, type: row.original.type }),
      row.original.series_index ? h('p', { class: 'text-xs text-dimmed' }, `parcela ${row.original.series_index}`) : null,
    ]),
  },
  {
    id: 'realize',
    header: '',
    meta: { class: { td: 'w-px' } },
    cell: ({ row }) => auth.can('transactions', 'change') && row.original.status === 'planned' && !row.original.transfer_id
      ? h(UButton, {
          icon: 'i-lucide-check', color: 'success', variant: 'ghost', size: 'sm', title: 'Marcar realizado', 'aria-label': 'Marcar realizado',
          loading: realizing.value === row.original.id,
          onClick: (e: Event) => { e.stopPropagation(); realize(row.original) },
        })
      : null,
  },
]

const selection = useSelection<Transaction>(() => items.value, () => count.value)
const bulkFilters = computed(() => {
  const { page: _, ...filtered } = query.value
  return filtered
})
const tableColumns = computed(() => auth.can('transactions', 'change') || auth.can('transactions', 'delete')
  ? [selection.column, ...columns] : columns)
function afterBulk() {
  selection.clear()
  load()
}
// The assistant sees the selected rows ("dá baixa nestes")
const assistantSelection = useState<{ kind: 'transactions'; ids: number[] } | null>('assistant-selection', () => null)
watch(selection.ids, ids => { assistantSelection.value = ids.length ? { kind: 'transactions', ids: ids.slice(0, 200) } : null })
onUnmounted(() => { assistantSelection.value = null })

const orderings = [
  { label: 'Mais recentes', value: '-date' },
  { label: 'Mais antigos', value: 'date' },
  { label: 'Competência recente', value: '-competence' },
  { label: 'Competência antiga', value: 'competence' },
  { label: 'Maior valor', value: '-amount' },
  { label: 'Menor valor', value: 'amount' },
  { label: 'Criados por último', value: '-created_at' },
]

// Drawer / create modal
const selected = ref<number | null>(null)
const drawerOpen = ref(false)
const createOpen = ref(false)
const transferOpen = ref(false)
const importOpen = ref(false)
const statementOpen = ref(false)
const reconcileOpen = ref(false)
function onTransferred(transfer: { outflow_id: number }) {
  transferOpen.value = false
  load()
  selected.value = transfer.outflow_id
  drawerOpen.value = true
}
function openTransaction(id: number) {
  selected.value = id
  drawerOpen.value = true
}
useQueryOpen('transaction', openTransaction, drawerOpen)
function onSelect(_: Event, row: { original: Transaction }) {
  openTransaction(row.original.id!)
}
function onCreated(id: number | null, again?: boolean) {
  load()
  if (again) return  // "Criar e novo": modal stays open
  createOpen.value = false
  if (id) { selected.value = id; drawerOpen.value = true }
}
// Duplicate = new transaction prefilled from the one in the drawer
const copy = ref<components['schemas']['TransactionOut'] | null>(null)
function duplicate(tx: components['schemas']['TransactionOut']) {
  copy.value = tx
  createOpen.value = true
}
watch(createOpen, (value) => { if (!value) copy.value = null })
</script>

<template>
  <AppPage title="Lançamentos">
    <template #actions>
      <UButton v-if="auth.can('transactions', 'create')" label="Importar" icon="i-lucide-file-up" color="neutral"
               variant="outline" @click="importOpen = true" />
      <UButton v-if="auth.can('transactions', 'create') && auth.can('transactions', 'change')" label="Importar extrato"
               icon="i-lucide-landmark" color="neutral" variant="outline" @click="statementOpen = true" />
      <UButton v-if="auth.can('transactions', 'change')" label="Conciliar Asaas" icon="i-lucide-scan-search" color="neutral"
               variant="outline" @click="reconcileOpen = true" />
      <UButton label="Exportar" icon="i-lucide-file-down" color="neutral" variant="outline" @click="exportXlsx" />
      <UButton v-if="auth.can('transactions', 'create')" label="Transferência" icon="i-lucide-repeat"
               color="neutral" variant="outline" @click="transferOpen = true" />
      <UButton v-if="auth.can('transactions', 'create')" label="Novo lançamento" icon="i-lucide-plus"
               class="rounded-full" @click="createOpen = true" />
    </template>

    <template #toolbar>
      <UInput v-model="filters.search" icon="i-lucide-search" placeholder="Buscar contato, referência, valor…" class="w-64" />
      <UInput v-model="filters.date_from" type="date" class="w-40" aria-label="De" />
      <UInput v-model="filters.date_to" type="date" class="w-40" aria-label="Até" />
      <USelectMenu v-model="filters.competence_from" :items="monthItems" value-key="value" clear placeholder="Competência de" class="w-44" />
      <USelectMenu v-model="filters.competence_to" :items="monthItems" value-key="value" clear placeholder="Competência até" class="w-44" />
      <USelectMenu v-model="filters.company_id" :items="lookups.options.companies.value" value-key="value" multiple
                   placeholder="Empresas" class="w-44" />
      <USelectMenu v-model="filters.group" :items="lookups.options.groups.value" value-key="value" multiple
                   placeholder="Grupos" class="w-44" />
      <USelectMenu v-model="filters.subgroup_id" :items="lookups.options.subgroups.value" value-key="value" multiple
                   placeholder="Subgrupos" class="w-44" />
      <USelectMenu v-model="filters.account_id" :items="accountItems" value-key="value" multiple
                   placeholder="Forma de pagamento" class="w-48" />
      <USelectMenu v-model="filters.type" :items="TYPE_OPTIONS" value-key="value" multiple placeholder="Tipo" class="w-32" />
      <USelectMenu v-model="filters.status" :items="STATUS_FILTER_OPTIONS" value-key="value" multiple placeholder="Status" class="w-36" />
      <USelectMenu v-model="filters.invoice" :items="INVOICE_FILTER_OPTIONS" value-key="value" multiple placeholder="NF" class="w-36" />
      <UCheckbox v-model="filters.no_sale" label="Sem venda" title="Entradas sem venda" class="shrink-0" />
      <USelect v-model="filters.ordering" :items="orderings" class="w-44" />
      <UButton v-if="activeFilters" :label="`Limpar (${activeFilters})`" icon="i-lucide-x" color="neutral" variant="ghost" @click="clearFilters" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="tableColumns" :loading="loading" sticky empty="Nenhum lançamento encontrado"
              class="max-h-[calc(100dvh-16rem)]" @select="onSelect" />
    </div>

    <div class="flex items-center justify-between text-sm text-muted">
      <span>{{ count.toLocaleString('pt-BR') }} lançamento(s) ·
        <span class="tabular" :class="total < 0 ? 'text-error' : 'text-success'">{{ formatMoney(total) }}</span></span>
      <UPagination v-if="count > PAGE_SIZE" v-model:page="page" :total="count" :items-per-page="PAGE_SIZE" />
    </div>

    <TransactionsBulkActions :rows="selection.rows.value" :all-matching="selection.allMatching.value"
                             :total-count="count" :can-select-all="selection.canSelectAll.value" :filters="bulkFilters"
                             @select-all="selection.selectAllMatching" @done="afterBulk" @clear="selection.clear" />
    <TransactionsDrawer v-model:open="drawerOpen" :transaction-id="selected" @changed="load" @duplicate="duplicate" />

    <UModal v-model:open="createOpen" :title="copy ? 'Duplicar lançamento' : 'Novo lançamento'" :ui="{ content: 'max-w-2xl' }">
      <template #body>
        <TransactionsForm :key="copy?.id ?? 0" :copy="copy" @saved="onCreated" @cancel="createOpen = false" />
      </template>
    </UModal>

    <TransactionsImportModal v-model:open="importOpen" @imported="load" />
    <TransactionsStatementImportModal v-model:open="statementOpen" @imported="load" />
    <TransactionsAsaasReconcile v-model:open="reconcileOpen" @done="load" />

    <UModal v-model:open="transferOpen" title="Transferência entre empresas" :ui="{ content: 'max-w-2xl' }">
      <template #body>
        <TransactionsTransferForm @saved="onTransferred" @cancel="transferOpen = false" />
      </template>
    </UModal>
  </AppPage>
</template>
