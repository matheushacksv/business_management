<script setup lang="ts">
import { h } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'
import TrafficPeek from '~/components/traffic/Peek.vue'
import TrafficBudgetModal from '~/components/traffic/BudgetModal.vue'

type Summary = components['schemas']['TrafficSummaryOut']
type BudgetOverview = components['schemas']['TrafficBudgetOverviewOut']
type BudgetStatus = components['schemas']['TrafficBudgetStatusOut']
type Campaign = Summary['campaigns'][number]
type Month = Summary['months'][number]
type Sale = Summary['sales'][number]
type Charge = Summary['charges'][number]
definePageMeta({ permission: ['traffic', 'view'] })

const { api, unwrap, notifyError } = useApi()
const lookups = useLookups()
const auth = useAuth()
lookups.ensure('companies').catch(notifyError)

const filters = reactive({ start: `${today().slice(0, 7)}-01`, end: today(), company_id: undefined as number | undefined })

const summary = ref<Summary>()
const loading = ref(false)
async function load() {
  if (!filters.start || !filters.end || filters.start > filters.end) return
  loading.value = true
  try {
    summary.value = await unwrap(api.GET('/api/traffic/summary', { params: { query: {
      start: filters.start, end: filters.end < today() ? filters.end : today(), company_id: filters.company_id,
    } } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(filters, load, { immediate: true })

const budget = ref<BudgetOverview>()
const budgetLoading = ref(false)
const budgetOpen = ref(false)
async function loadBudget() {
  budgetLoading.value = true
  try {
    budget.value = await unwrap(api.GET('/api/traffic/budget', { params: { query: {} } }))
  } catch (e) {
    notifyError(e)
  } finally {
    budgetLoading.value = false
  }
}
loadBudget()

const hasBudget = (status: BudgetStatus) => status.budget != null && Number(status.budget) > 0
const budgetPercent = (value: string | null) => value == null
  ? '—'
  : `${Number(value).toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 2 })}%`
const progressValue = (status: BudgetStatus) => Math.min(100, Math.max(0, Number(status.percent ?? 0)))
function progressColor(status: BudgetStatus): 'neutral' | 'primary' | 'warning' | 'error' {
  const value = Number(status.percent ?? 0)
  const thresholds = budget.value?.thresholds ?? []
  if (value >= 100) return 'error'
  if (thresholds.length > 1 && value >= thresholds[thresholds.length - 2]!) return 'warning'
  if (thresholds.length && value >= thresholds[0]!) return 'primary'
  return 'neutral'
}
const inheritedBudget = (status: BudgetStatus) => status.budget_from && status.budget_from.slice(0, 7) !== today().slice(0, 7)

const totals = computed(() => summary.value?.totals)
const int = (v: number | null | undefined) => (v == null ? '—' : v.toLocaleString('pt-BR'))
const roas = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 2 })}x`)
const right = (label: string) => () => h('span', { class: 'block text-right' }, label)
const cell = (text: string) => h('p', { class: 'text-right tabular' }, text)

// What the modal shows: charges, or sales (with the campaign column / traffic badge on the general views)
type View = { title: string, charges?: Charge[], sales?: Sale[], campaign?: boolean, badge?: boolean }
const view = ref<View | null>(null)
const sales = computed(() => summary.value?.sales ?? [])
const salesOf = (campaignId: string) => sales.value.filter(s => s.is_traffic && s.campaign_id === campaignId)
const monthSales = (month: string) => sales.value.filter(s => s.is_traffic && s.month === month)
const salePeek = (list: Sale[]) => list.map(s => ({ label: s.contact_name || '—', amount: s.amount }))
const chargePeek = computed(() => (summary.value?.charges ?? []).map(c => ({ label: formatDate(c.date), amount: c.amount })))
const openSales = (title: string, list: Sale[], campaign = false, badge = false) => { view.value = { title, sales: list, campaign, badge } }
// number cell that opens the modal (only when there is something behind it)
const drill = (text: string, count: number, list: () => Sale[], title: string) => count > 0
  ? h(TrafficPeek, { items: salePeek(list()), onOpen: () => openSales(title, list()) }, () => cell(text))
  : cell(text)

const link = (text: string, to: string, allowed: boolean) => allowed
  ? h('button', { type: 'button', class: 'cursor-pointer text-primary hover:underline', onClick: () => navigateTo(to) }, text)
  : text
const saleColumns = computed<TableColumn<Sale>[]>(() => [
  { accessorKey: 'date', header: 'Data', cell: ({ row }) => formatDate(row.original.date) },
  { accessorKey: 'contact_name', header: 'Cliente', cell: ({ row }) => h('span', { class: 'flex items-center gap-2' }, [
    link(row.original.contact_name || '—', `/sales?sale=${row.original.id}`, auth.can('sales', 'view')),
    view.value?.badge && row.original.is_traffic ? h(resolveComponent('UBadge'), { label: 'Tráfego', size: 'sm', variant: 'subtle' }) : null,
  ]) },
  ...(view.value?.campaign ? [{ accessorKey: 'campaign_name', header: 'Campanha' } as TableColumn<Sale>] : []),
  { accessorKey: 'amount', header: right('Valor'), cell: ({ row }) => cell(formatMoney(row.original.amount)) },
])
const chargeColumns: TableColumn<Charge>[] = [
  { accessorKey: 'date', header: 'Data', cell: ({ row }) => link(formatDate(row.original.date), `/transactions?transaction=${row.original.id}`, auth.can('transactions', 'view')) },
  { accessorKey: 'amount', header: right('Valor'), cell: ({ row }) => cell(formatMoney(row.original.amount)) },
]

const campaignColumns: TableColumn<Campaign>[] = [
  { accessorKey: 'name', header: 'Campanha', cell: ({ row }) => h('p', { class: 'truncate max-w-80 text-highlighted' }, row.original.name) },
  { accessorKey: 'spend', header: right('Investimento'), cell: ({ row }) => cell(formatMoney(row.original.spend)) },
  { accessorKey: 'impressions', header: right('Impressões'), cell: ({ row }) => cell(int(row.original.impressions)) },
  { accessorKey: 'clicks', header: right('Cliques'), cell: ({ row }) => cell(int(row.original.clicks)) },
  { accessorKey: 'leads', header: right('Leads'), cell: ({ row }) => cell(int(row.original.leads)) },
  { accessorKey: 'conversations', header: right('Conversas'), cell: ({ row }) => cell(int(row.original.conversations)) },
  { accessorKey: 'cost_per_lead', header: right('Custo por lead'), cell: ({ row }) => cell(formatMoney(row.original.cost_per_lead)) },
  { accessorKey: 'sales_count', header: right('Vendas'), cell: ({ row }) => drill(int(row.original.sales_count), row.original.sales_count, () => salesOf(row.original.id), row.original.name) },
  { accessorKey: 'sales_amount', header: right('Faturamento'), cell: ({ row }) => drill(formatMoney(row.original.sales_amount), row.original.sales_count, () => salesOf(row.original.id), row.original.name) },
]
const monthColumns: TableColumn<Month>[] = [
  { accessorKey: 'month', header: 'Mês', cell: ({ row }) => formatMonth(row.original.month) },
  { accessorKey: 'spend', header: right('Investimento'), cell: ({ row }) => cell(formatMoney(row.original.spend)) },
  { accessorKey: 'leads', header: right('Leads'), cell: ({ row }) => cell(int(row.original.leads)) },
  { accessorKey: 'conversations', header: right('Conversas'), cell: ({ row }) => cell(int(row.original.conversations)) },
  { accessorKey: 'sales_count', header: right('Vendas'), cell: ({ row }) => drill(int(row.original.sales_count), row.original.sales_count, () => monthSales(row.original.month), formatMonth(row.original.month)) },
  { accessorKey: 'sales_amount', header: right('Faturamento'), cell: ({ row }) => drill(formatMoney(row.original.sales_amount), row.original.sales_count, () => monthSales(row.original.month), formatMonth(row.original.month)) },
  { accessorKey: 'roas', header: right('ROAS'), cell: ({ row }) => cell(roas(row.original.roas)) },
]
</script>

<template>
  <AppPage title="Tráfego">
    <template #toolbar>
      <UInput v-model="filters.start" type="date" class="w-40" aria-label="De" />
      <UInput v-model="filters.end" type="date" class="w-40" aria-label="Até" />
      <USelect v-model="filters.company_id" :items="lookups.options.companies.value" placeholder="Empresas" class="w-44" />
      <UButton v-if="filters.company_id" icon="i-lucide-x" color="neutral" variant="ghost" aria-label="Limpar empresa"
               @click="filters.company_id = undefined" />
    </template>

    <SPanel title="Orçamento do mês" description="Orçamento consolidado do grupo por plataforma.">
      <template v-if="auth.me.value?.is_admin" #actions>
        <UButton label="Configurar orçamento" icon="i-lucide-settings-2" color="neutral" variant="outline" size="sm"
                 @click="budgetOpen = true" />
      </template>
      <div v-if="budgetLoading && !budget" class="grid gap-3 sm:grid-cols-2">
        <USkeleton class="h-32" />
        <USkeleton class="h-32" />
      </div>
      <div v-else class="grid gap-3 sm:grid-cols-2">
        <div v-for="status in budget?.status ?? []" :key="status.platform" class="rounded-xl border border-default p-4">
          <div class="mb-3 flex items-center justify-between gap-3">
            <h3 class="text-sm font-medium text-highlighted">{{ status.label }}</h3>
            <span v-if="hasBudget(status) && status.spent != null" class="text-sm font-semibold tabular text-highlighted">
              {{ budgetPercent(status.percent) }}
            </span>
          </div>

          <template v-if="hasBudget(status) && status.spent != null">
            <div class="mb-2 flex items-end justify-between gap-3 text-sm">
              <span class="font-medium tabular text-highlighted">{{ formatMoney(status.spent) }}</span>
              <span class="tabular text-muted">de {{ formatMoney(status.budget) }}</span>
            </div>
            <UProgress :model-value="progressValue(status)" :color="progressColor(status)" size="sm" />
          </template>
          <template v-else>
            <p v-if="status.spent == null" class="text-sm text-muted">Sem dados de gasto</p>
            <p v-else class="text-sm tabular text-highlighted">Gasto de {{ formatMoney(status.spent) }}</p>
            <p class="mt-1 text-sm text-muted">
              {{ hasBudget(status) ? `Orçamento de ${formatMoney(status.budget)}` : 'Sem orçamento' }}
            </p>
          </template>

          <p v-if="status.platform === 'google' && status.spent == null && !budget?.google_subgroup_id" class="mt-2 text-xs text-warning">
            Defina o plano de contas do Google Ads
          </p>
          <p v-else-if="hasBudget(status) && inheritedBudget(status)" class="mt-2 text-xs text-muted">
            Vigente desde {{ formatCompetence(status.budget_from!) }}
          </p>
        </div>
      </div>
    </SPanel>

    <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <SStat label="Investimento" :value="formatMoney(totals?.spend)" :loading="loading" icon="i-lucide-megaphone" />
      <TrafficPeek v-if="summary?.charges.length" :items="chargePeek" @open="view = { title: 'Cobranças', charges: summary.charges }">
        <SStat label="Cobrado" :value="formatMoney(totals?.charged)" :loading="loading" icon="i-lucide-credit-card" />
      </TrafficPeek>
      <SStat v-else label="Cobrado" :value="formatMoney(totals?.charged)" :loading="loading" icon="i-lucide-credit-card" />
      <SStat label="Leads" :value="int(totals?.leads)" :loading="loading" icon="i-lucide-user-plus" />
      <SStat label="Conversas" :value="int(totals?.conversations)" :loading="loading" icon="i-lucide-message-circle" />
      <SStat label="Custo por lead" :value="formatMoney(totals?.cost_per_lead)" :loading="loading" icon="i-lucide-target" />
      <TrafficPeek v-if="totals?.sales_count" :items="salePeek(sales.filter(s => s.is_traffic))" @open="openSales('Vendas de tráfego', sales.filter(s => s.is_traffic), true)">
        <SStat label="Vendas" :value="int(totals?.sales_count)" :hint="formatMoney(totals?.sales_amount)" :loading="loading" icon="i-lucide-handshake" />
      </TrafficPeek>
      <SStat v-else label="Vendas" :value="int(totals?.sales_count)" :hint="formatMoney(totals?.sales_amount)" :loading="loading" icon="i-lucide-handshake" />
      <TrafficPeek v-if="totals?.all_sales_count" :items="salePeek(sales)" @open="openSales('Vendas', sales, true, true)">
        <SStat label="Vendas (geral)" :value="int(totals?.all_sales_count)" :hint="formatMoney(totals?.all_sales_amount)" :loading="loading" icon="i-lucide-shopping-bag" />
      </TrafficPeek>
      <SStat v-else label="Vendas (geral)" :value="int(totals?.all_sales_count)" :hint="formatMoney(totals?.all_sales_amount)" :loading="loading" icon="i-lucide-shopping-bag" />
      <SStat label="ROAS" :value="roas(totals?.roas)" tone="primary" :loading="loading" icon="i-lucide-trending-up" />
      <SStat label="Custo por venda" :value="formatMoney(totals?.cost_per_sale)" :loading="loading" icon="i-lucide-receipt" />
    </div>

    <SPanel title="Campanhas">
      <UTable :data="summary?.campaigns ?? []" :columns="campaignColumns" :loading="loading" empty="Nenhuma campanha" />
    </SPanel>

    <SPanel v-if="(summary?.months.length ?? 0) > 1" title="Por mês">
      <UTable :data="summary?.months ?? []" :columns="monthColumns" :loading="loading" />
    </SPanel>

    <UModal :open="!!view" :title="view?.title" :ui="{ content: 'sm:max-w-2xl' }" @update:open="(v: boolean) => { if (!v) view = null }">
      <template #body>
        <UTable v-if="view?.charges" :data="view.charges" :columns="chargeColumns" class="max-h-[60dvh]" />
        <UTable v-else :data="view?.sales ?? []" :columns="saleColumns" class="max-h-[60dvh]" />
      </template>
    </UModal>

    <TrafficBudgetModal v-if="auth.me.value?.is_admin" v-model:open="budgetOpen" :data="budget ?? null" @saved="loadBudget" />
  </AppPage>
</template>
