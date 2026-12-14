<script setup lang="ts">
import type { components } from '~/types/api'

type Pending = components['schemas']['PendingInvoiceOut']
type Transaction = components['schemas']['TransactionOut']
type Contact = components['schemas']['ContactOut']
type IssueResult = components['schemas']['IssueResult']
type BulkAction = 'done' | 'delete' | 'waive_file' | 'unwaive_file'

const props = defineProps<{ saleId: number; receivables: Transaction[] }>()
const emit = defineEmits<{ changed: []; openPlan: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const canChange = computed(() => auth.can('transactions', 'change'))
const items = ref<Pending[]>([])
const loading = ref(false)
const busy = reactive({ bulk: false, issue: false, adding: null as number | null })
const selection = useSelection<Pending>(() => items.value)

async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/sale/{sale_id}/invoices', {
      params: { path: { sale_id: props.saleId } },
    }))
  } catch (error) {
    notifyError(error)
  } finally {
    loading.value = false
  }
}

async function reload() {
  selection.clear()
  await load()
  emit('changed')
}

watch(() => props.saleId, load, { immediate: true })
defineExpose({ load })

const groups = computed(() => props.receivables.map(transaction => ({
  transaction,
  invoices: items.value.filter(invoice => invoice.transaction_id === transaction.id),
})))
const complete = computed(() => groups.value.filter(group => group.invoices.length > 0
  && group.invoices.every(invoice => invoice.pending_reason === 'done')).length)
// Collapsed parcels (by transaction id): complete ones start collapsed, the ones needing work stay open
const collapsed = ref(new Set<number>())
const isComplete = (invoices: Pending[]) => invoices.length > 0 && invoices.every(invoice => invoice.pending_reason === 'done')
watch(items, () => {
  collapsed.value = new Set(groups.value.filter(group => isComplete(group.invoices)).map(group => group.transaction.id!))
})
function toggle(id: number) {
  const next = new Set(collapsed.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  collapsed.value = next
}
const allCollapsed = computed(() => groups.value.length > 0 && groups.value.every(group => collapsed.value.has(group.transaction.id!)))
function toggleAll() {
  collapsed.value = allCollapsed.value ? new Set() : new Set(groups.value.map(group => group.transaction.id!))
}

const withError = computed(() => items.value.filter(invoice => !invoice.done && !!invoice.error).length)
const toIssue = computed(() => items.value.filter(invoice => invoice.pending_reason === 'missing_invoice').length)

function selectInvoice(invoice: Pending, selected: boolean) {
  const next = new Map(selection.picked.value)
  if (selected) next.set(invoice.id!, invoice)
  else next.delete(invoice.id!)
  selection.picked.value = next
}

function receivableLabel(transaction: Transaction) {
  if (transaction.reference) return transaction.reference
  if (transaction.sale_part === 'down_payment') return 'Entrada'
  if (transaction.sale_part === 'deposit') return 'Sinal'
  return transaction.series_index ? `Parcela ${transaction.series_index}` : 'Parcela'
}

const issuable = computed(() => selection.rows.value.filter(canIssueInvoice))
const plannedIssues = computed(() => selection.rows.value.filter(isPlannedInvoiceIssue))
const failures = ref<string[]>([])

function showIssueResults(rows: Pending[], results: IssueResult[]) {
  const succeeded = results.filter(result => result.ok).length
  if (succeeded) notifySuccess(`${succeeded} enviada(s)`)
  failures.value = results.filter(result => !result.ok).map(result => {
    const invoice = rows.find(row => row.id === result.invoice_id)
    return `${invoice ? LABELS.invoiceKind[invoice.kind] : `Nota #${result.invoice_id}`}: ${result.message}`
  })
}

async function issue(rows: Pending[]) {
  const targets = rows.filter(canIssueInvoice)
  if (!targets.length) return notifyError(new Error(PLANNED_INVOICE_ISSUE_MESSAGE))
  busy.issue = true
  try {
    const results = await unwrap(api.POST('/api/invoice/issue', { body: { ids: targets.map(invoice => invoice.id!) } }))
    showIssueResults(targets, results)
    await reload()
  } catch (error) {
    notifyError(error)
  } finally {
    busy.issue = false
  }
}

async function addInvoice(transaction: Transaction, kind: 'service' | 'product') {
  busy.adding = transaction.id!
  try {
    await unwrap(api.POST('/api/invoice', {
      body: { transaction_id: transaction.id!, kind, done: false, number: '', notes: '' },
    }))
    notifySuccess('Nota fiscal adicionada')
    await reload()
  } catch (error) {
    notifyError(error)
  } finally {
    busy.adding = null
  }
}

async function bulkAction(action: BulkAction, ids = selection.ids.value, extra: Record<string, unknown> = {}) {
  if (!ids.length) return false
  busy.bulk = true
  try {
    const { affected, skipped } = await unwrap(api.POST('/api/invoice/bulk', {
      body: { ids, action, ...extra } as any,
    }))
    notifySuccess(`${affected} alteradas, ${skipped} ignoradas`)
    await reload()
    return true
  } catch (error) {
    notifyError(error)
    return false
  } finally {
    busy.bulk = false
  }
}

const completion = reactive({ open: false, ids: [] as number[], date: today(), useTransactionDate: false })
function completeInvoices(rows: Pending[]) {
  completion.ids = rows.filter(invoice => !invoice.done).map(invoice => invoice.id!)
  if (!completion.ids.length) return
  completion.date = today()
  completion.useTransactionDate = false
  completion.open = true
}
async function saveCompletion() {
  const extra = completion.useTransactionDate ? { use_transaction_date: true } : { issue_date: completion.date }
  if (await bulkAction('done', completion.ids, extra)) completion.open = false
}

async function removeRequirement(invoice: Pending) {
  if (!await confirm({
    title: 'Remover exigência da nota?',
    description: 'Somente notas ainda não concluídas e sem emissão no Asaas ou Bling serão removidas.',
    confirmLabel: 'Remover exigência', color: 'error',
  })) return
  await bulkAction('delete', [invoice.id!])
}

const editor = reactive({ open: false, transactionId: null as number | null, label: '' })
function openEditor(transaction: Transaction) {
  editor.transactionId = transaction.id!
  editor.label = receivableLabel(transaction)
  editor.open = true
}

const contactEdit = reactive({
  open: false, loading: false, issuing: false,
  contact: null as Contact | null, invoice: null as Pending | null,
})
async function editCustomer(invoice: Pending) {
  if (!invoice.contact_id) return notifyError(new Error('Nota sem cliente'))
  contactEdit.invoice = invoice
  contactEdit.loading = true
  try {
    contactEdit.contact = await unwrap(api.GET('/api/contact/{contact_id}', {
      params: { path: { contact_id: invoice.contact_id } },
    }))
    contactEdit.open = true
  } catch (error) {
    notifyError(error)
  } finally {
    contactEdit.loading = false
  }
}

async function customerSaved() {
  const invoice = contactEdit.invoice
  if (!invoice) return
  if (!canIssueInvoice(invoice)) {
    notifyError(new Error(PLANNED_INVOICE_ISSUE_MESSAGE))
    await reload()
    return
  }
  contactEdit.issuing = true
  try {
    const results = await unwrap(api.POST('/api/invoice/issue', { body: { ids: [invoice.id!] } }))
    showIssueResults([invoice], results)
  } catch (error) {
    notifyError(error)
  } finally {
    contactEdit.issuing = false
    await reload()
  }
}

const share = reactive({ open: false, loading: false, url: '', password: '', expires: '' })
async function createShare(ids = selection.ids.value) {
  const target = ids.length ? ids : items.value.map(invoice => invoice.id!)
  if (!target.length) return
  share.loading = true
  try {
    const result = await unwrap(api.POST('/api/invoice/share', { body: { ids: target } }))
    Object.assign(share, {
      open: true, url: `${location.origin}/nf/${result.token}`,
      password: result.password, expires: result.expires_at,
    })
    await reload()
  } catch (error) {
    notifyError(error)
  } finally {
    share.loading = false
  }
}
</script>

<template>
  <div class="space-y-4 pb-16">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <p class="text-sm text-muted">
        {{ complete }} de {{ groups.length }} parcelas com NF completa · {{ withError }} com erro · {{ toIssue }} sem nota
      </p>
      <div class="flex flex-wrap gap-2">
      <UButton v-if="groups.length" :label="allCollapsed ? 'Expandir todas' : 'Recolher todas'"
               :icon="allCollapsed ? 'i-lucide-chevrons-up-down' : 'i-lucide-chevrons-down-up'" color="neutral"
               variant="ghost" size="sm" @click="toggleAll" />
      <UButton v-if="canChange" label="Enviar todas ao contador" icon="i-lucide-share-2" color="neutral"
               variant="outline" size="sm" :loading="share.loading" :disabled="!items.length" @click="createShare([])" />
      </div>
    </div>

    <USkeleton v-if="loading" class="h-40 w-full" />
    <p v-else-if="!groups.length" class="text-sm text-dimmed">Nenhuma parcela programada ainda.</p>
    <div v-else class="space-y-3" :class="{ 'opacity-70': loading }">
      <section v-for="group in groups" :key="group.transaction.id!" class="rounded-xl ring ring-default">
        <header class="flex cursor-pointer select-none flex-wrap items-center gap-2 px-3 py-2"
                :class="{ 'border-b border-muted': !collapsed.has(group.transaction.id!) }"
                role="button" :aria-expanded="!collapsed.has(group.transaction.id!)" @click="toggle(group.transaction.id!)">
          <UIcon :name="collapsed.has(group.transaction.id!) ? 'i-lucide-chevron-right' : 'i-lucide-chevron-down'"
                 class="size-4 text-dimmed" />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-highlighted">{{ receivableLabel(group.transaction) }}</p>
            <p class="text-xs text-dimmed">{{ formatDate(group.transaction.date) }}</p>
          </div>
          <template v-if="collapsed.has(group.transaction.id!)">
            <span v-if="!group.invoices.length" class="text-xs text-dimmed">Sem NF exigida</span>
            <span v-for="invoice in group.invoices" :key="invoice.id!" class="flex items-center gap-1 text-xs text-muted">
              {{ invoice.kind === 'service' ? 'Serviço' : 'Produto' }}
              <SStatusBadge kind="invoice" :value="invoice.pending_reason" />
            </span>
          </template>
          <SStatusBadge kind="status" :value="group.transaction.status" />
          <SMoney :value="group.transaction.amount" class="text-sm" />
        </header>

        <template v-if="!collapsed.has(group.transaction.id!)">
        <div v-if="!group.invoices.length" class="flex flex-wrap items-center gap-2 px-3 py-3">
          <p class="flex-1 text-sm text-dimmed">Sem NF exigida</p>
          <template v-if="canChange">
            <UButton label="Adicionar NF de serviço" icon="i-lucide-plus" color="neutral" variant="outline" size="xs"
                     :loading="busy.adding === group.transaction.id" @click="addInvoice(group.transaction, 'service')" />
            <UButton label="Adicionar NF de produto" icon="i-lucide-plus" color="neutral" variant="outline" size="xs"
                     :disabled="busy.adding === group.transaction.id" @click="addInvoice(group.transaction, 'product')" />
          </template>
        </div>

        <ul v-else class="divide-y divide-muted">
          <li v-for="invoice in group.invoices" :key="invoice.id!" class="space-y-2 px-3 py-3">
            <div class="flex flex-wrap items-center gap-2">
              <UCheckbox v-if="canChange" :model-value="selection.picked.value.has(invoice.id!)"
                         aria-label="Selecionar nota" @update:model-value="(value: any) => selectInvoice(invoice, value === true)" />
              <UIcon name="i-lucide-receipt-text" class="size-4 text-primary" />
              <p class="text-sm font-medium text-highlighted">{{ LABELS.invoiceKind[invoice.kind] }}</p>
              <SStatusBadge kind="invoice" :value="invoice.pending_reason" />
              <UBadge v-if="invoice.error && !invoice.done" label="Com erro" color="error" variant="subtle" size="sm" />
            </div>
            <p v-if="invoice.number || invoice.issue_date" class="text-xs text-muted">
              Nº {{ invoice.number || '—' }} · {{ formatDate(invoice.issue_date) }}
            </p>
            <p v-if="invoice.error && !invoice.done" class="text-xs text-warning">{{ invoice.error }}</p>
            <div v-if="invoice.error && !invoice.done" class="flex flex-wrap gap-2">
              <UButton v-if="invoice.needs_customer_fix && auth.can('contacts', 'change') && canChange"
                       label="Editar cliente" icon="i-lucide-pencil" size="xs" color="neutral" variant="outline"
                       :loading="contactEdit.loading && contactEdit.invoice?.id === invoice.id"
                       :disabled="contactEdit.issuing" @click="editCustomer(invoice)" />
              <UButton v-if="invoice.error.includes('sem itens de NF-e')" label="Abrir planos" icon="i-lucide-list-checks"
                       size="xs" color="neutral" variant="outline" to="/sales/plans" />
              <UButton v-if="invoice.error.includes('Venda sem plano')" label="Abrir resumo" icon="i-lucide-file-text"
                       size="xs" color="neutral" variant="outline" @click="emit('openPlan')" />
            </div>
            <p v-if="invoice.done && invoice.file_waived" class="text-xs text-muted">Arquivo dispensado</p>
            <div class="flex flex-wrap gap-1">
              <UButton v-if="canChange && canIssueInvoice(invoice)" :label="invoice.error ? 'Reemitir' : 'Emitir'"
                       icon="i-lucide-send" size="xs" variant="soft" :loading="busy.issue" @click="issue([invoice])" />
              <UButton v-if="canChange && !invoice.done" label="Concluída" icon="i-lucide-check" size="xs"
                       color="neutral" variant="soft" @click="completeInvoices([invoice])" />
              <UButton :label="canChange ? 'Anexar arquivo' : 'Ver arquivos'" icon="i-lucide-paperclip" size="xs"
                       color="neutral" variant="ghost" @click="openEditor(group.transaction)" />
              <UButton v-if="canChange && invoice.done" :label="invoice.file_waived ? 'Exigir arquivo' : 'Dispensar arquivo'"
                       icon="i-lucide-file-x-2" size="xs" color="neutral" variant="ghost" :loading="busy.bulk"
                       @click="bulkAction(invoice.file_waived ? 'unwaive_file' : 'waive_file', [invoice.id!])" />
              <UButton v-if="canChange && !invoice.done" label="Remover exigência" icon="i-lucide-trash-2" size="xs"
                       color="error" variant="ghost" :loading="busy.bulk" @click="removeRequirement(invoice)" />
            </div>
          </li>
        </ul>
        </template>
      </section>
    </div>

    <AppBulkBar :count="selection.count.value" @clear="selection.clear">
      <UButton :label="`Emitir pendentes (${issuable.length})`" icon="i-lucide-send" size="sm" variant="soft"
               :loading="busy.issue" :disabled="!issuable.length || issuable.length > 50"
               :title="issuable.length > 50 ? 'Selecione no máximo 50 notas' : undefined" @click="issue(selection.rows.value)" />
      <span v-if="plannedIssues.length" class="max-w-64 text-xs text-warning">
        {{ plannedIssues.length }} nota(s) de lançamentos Previstos não serão emitidas.
      </span>
      <UButton label="Concluída" icon="i-lucide-check-check" size="sm" color="neutral" variant="soft"
               @click="completeInvoices(selection.rows.value)" />
      <UButton label="Arquivo dispensado" icon="i-lucide-file-x-2" size="sm" color="neutral" variant="soft"
               :loading="busy.bulk" @click="bulkAction('waive_file')" />
      <UButton label="Enviar ao contador" icon="i-lucide-share-2" size="sm" color="neutral" variant="soft"
               :loading="share.loading" @click="createShare()" />
    </AppBulkBar>

    <UModal v-model:open="completion.open" title="Concluir notas fiscais">
      <template #body>
        <div class="space-y-4">
          <UFormField label="Data de emissão" required>
            <UInput v-model="completion.date" type="date" class="w-full" :disabled="completion.useTransactionDate" />
          </UFormField>
          <UCheckbox v-model="completion.useTransactionDate" label="Data do lançamento" />
        </div>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="completion.open = false" />
          <UButton label="Concluída" icon="i-lucide-check" :loading="busy.bulk"
                   :disabled="!completion.useTransactionDate && !completion.date" @click="saveCompletion" />
        </div>
      </template>
    </UModal>

    <UModal v-model:open="editor.open" :title="`Notas fiscais · ${editor.label}`" :ui="{ content: 'sm:max-w-2xl' }">
      <template #body>
        <TransactionsInvoices v-if="editor.transactionId" :transaction-id="editor.transactionId"
                              :editable="canChange" @changed="reload" />
      </template>
    </UModal>

    <UModal :open="!!failures.length" title="Não enviadas" @update:open="failures = []">
      <template #body>
        <ul class="space-y-1 text-sm">
          <li v-for="failure in failures" :key="failure">{{ failure }}</li>
        </ul>
      </template>
    </UModal>
    <AppShareModal v-model:open="share.open" :url="share.url" :password="share.password" :expires="share.expires" />
    <AppContactFormModal v-model:open="contactEdit.open" :contact="contactEdit.contact" @saved="customerSaved" />
  </div>
</template>
