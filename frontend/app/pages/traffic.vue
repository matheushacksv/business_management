<script setup lang="ts">
import { h } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Summary = components['schemas']['TrafficSummaryOut']
type Campaign = Summary['campaigns'][number]
type Month = Summary['months'][number]
definePageMeta({ permission: ['traffic', 'view'] })

const { api, unwrap, notifyError } = useApi()
const lookups = useLookups()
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

const totals = computed(() => summary.value?.totals)
const int = (v: number | null | undefined) => (v == null ? '—' : v.toLocaleString('pt-BR'))
const roas = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 2 })}x`)
const right = (label: string) => () => h('span', { class: 'block text-right' }, label)
const cell = (text: string) => h('p', { class: 'text-right tabular' }, text)

const campaignColumns: TableColumn<Campaign>[] = [
  { accessorKey: 'name', header: 'Campanha', cell: ({ row }) => h('p', { class: 'truncate max-w-80 text-highlighted' }, row.original.name) },
  { accessorKey: 'spend', header: right('Investimento'), cell: ({ row }) => cell(formatMoney(row.original.spend)) },
  { accessorKey: 'impressions', header: right('Impressões'), cell: ({ row }) => cell(int(row.original.impressions)) },
  { accessorKey: 'clicks', header: right('Cliques'), cell: ({ row }) => cell(int(row.original.clicks)) },
  { accessorKey: 'leads', header: right('Leads'), cell: ({ row }) => cell(int(row.original.leads)) },
  { accessorKey: 'conversations', header: right('Conversas'), cell: ({ row }) => cell(int(row.original.conversations)) },
  { accessorKey: 'cost_per_lead', header: right('Custo por lead'), cell: ({ row }) => cell(formatMoney(row.original.cost_per_lead)) },
  { accessorKey: 'sales_count', header: right('Vendas'), cell: ({ row }) => cell(int(row.original.sales_count)) },
  { accessorKey: 'sales_amount', header: right('Faturamento'), cell: ({ row }) => cell(formatMoney(row.original.sales_amount)) },
]
const monthColumns: TableColumn<Month>[] = [
  { accessorKey: 'month', header: 'Mês', cell: ({ row }) => formatMonth(row.original.month) },
  { accessorKey: 'spend', header: right('Investimento'), cell: ({ row }) => cell(formatMoney(row.original.spend)) },
  { accessorKey: 'leads', header: right('Leads'), cell: ({ row }) => cell(int(row.original.leads)) },
  { accessorKey: 'conversations', header: right('Conversas'), cell: ({ row }) => cell(int(row.original.conversations)) },
  { accessorKey: 'sales_count', header: right('Vendas'), cell: ({ row }) => cell(int(row.original.sales_count)) },
  { accessorKey: 'sales_amount', header: right('Faturamento'), cell: ({ row }) => cell(formatMoney(row.original.sales_amount)) },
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

    <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <SStat label="Investimento" :value="formatMoney(totals?.spend)" :loading="loading" icon="i-lucide-megaphone" />
      <SStat label="Cobrado" :value="formatMoney(totals?.charged)" :loading="loading" icon="i-lucide-credit-card" />
      <SStat label="Leads" :value="int(totals?.leads)" :loading="loading" icon="i-lucide-user-plus" />
      <SStat label="Conversas" :value="int(totals?.conversations)" :loading="loading" icon="i-lucide-message-circle" />
      <SStat label="Custo por lead" :value="formatMoney(totals?.cost_per_lead)" :loading="loading" icon="i-lucide-target" />
      <SStat label="Vendas" :value="int(totals?.sales_count)" :hint="formatMoney(totals?.sales_amount)" :loading="loading" icon="i-lucide-handshake" />
      <SStat label="Vendas (geral)" :value="int(totals?.all_sales_count)" :hint="formatMoney(totals?.all_sales_amount)" :loading="loading" icon="i-lucide-shopping-bag" />
      <SStat label="ROAS" :value="roas(totals?.roas)" tone="primary" :loading="loading" icon="i-lucide-trending-up" />
      <SStat label="Custo por venda" :value="formatMoney(totals?.cost_per_sale)" :loading="loading" icon="i-lucide-receipt" />
    </div>

    <SPanel title="Campanhas">
      <UTable :data="summary?.campaigns ?? []" :columns="campaignColumns" :loading="loading" empty="Nenhuma campanha" />
    </SPanel>

    <SPanel v-if="(summary?.months.length ?? 0) > 1" title="Por mês">
      <UTable :data="summary?.months ?? []" :columns="monthColumns" :loading="loading" />
    </SPanel>
  </AppPage>
</template>
