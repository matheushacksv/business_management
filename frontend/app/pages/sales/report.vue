<script setup lang="ts">
import type { components } from '~/types/api'

type Report = components['schemas']['SalesReportOut']
definePageMeta({ permission: ['reports', 'view'] })

const { api, unwrap, notifyError } = useApi()
const lookups = useLookups()
lookups.ensure('companies', 'products', 'salespeople').catch(notifyError)

const year = new Date().getFullYear()
const start = ref(`${year}-01-01`)
const end = ref(`${year}-12-31`)
const company_id = ref<number[]>([])
const product_id = ref<number[]>([])
const salesperson_id = ref<number[]>([])
const report = ref<Report | null>(null)
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    const query: Record<string, unknown> = { start: start.value, end: end.value }
    if (company_id.value.length) query.company_id = company_id.value
    if (product_id.value.length) query.product_id = product_id.value
    if (salesperson_id.value.length) query.salesperson_id = salesperson_id.value
    report.value = await unwrap(api.GET('/api/reports/sales', { params: { query: query as any } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch([start, end, company_id, product_id, salesperson_id], load, { immediate: true, deep: true })

const chart = computed(() => {
  const periods = report.value?.periods ?? []
  return {
    labels: periods.map(p => formatMonth(p.period)),
    series: [
      { label: 'Vendido', data: periods.map(p => Number(p.sold)), color: '#38bdf8' },
      { label: 'Recebido', data: periods.map(p => Number(p.received)), color: '#34d399' },
    ],
  }
})
const rate = computed(() => {
  const sold = Number(report.value?.total_sold ?? 0)
  return sold ? Number(report.value!.total_received) / sold : null
})
const revenue = computed(() => Number(report.value?.revenue_realized ?? 0) + Number(report.value?.revenue_planned ?? 0))
const contractsOpen = ref(false)
</script>

<template>
  <AppPage title="Vendido × recebido">
    <template #toolbar>
      <UInput v-model="start" type="date" class="w-40" aria-label="Início" />
      <UInput v-model="end" type="date" class="w-40" aria-label="Fim" />
      <USelectMenu v-model="company_id" :items="lookups.options.companies.value" value-key="value" multiple placeholder="Empresas" class="w-44" />
      <USelectMenu v-model="product_id" :items="lookups.options.products.value" value-key="value" multiple placeholder="Produtos" class="w-44" />
      <USelectMenu v-model="salesperson_id" :items="lookups.options.salespeople.value" value-key="value" multiple placeholder="Vendedores" class="w-44" />
    </template>

    <div class="grid gap-4 sm:grid-cols-3">
      <SStat label="Receita operacional" :value="formatMoney(revenue)" :loading="loading && !report" icon="i-lucide-wallet">
        <p class="mt-1 text-sm text-success tabular">Realizado: {{ formatMoney(report?.revenue_realized) }}</p>
        <p class="text-sm text-warning tabular">Previsto: {{ formatMoney(report?.revenue_planned) }}</p>
      </SStat>
      <SStat label="Vendido" :value="formatMoney(report?.total_sold)" tone="primary" :loading="loading && !report" icon="i-lucide-handshake" />
      <SStat label="Contratos" :value="String(report?.sales_count ?? 0)" :loading="loading && !report" icon="i-lucide-file-signature"
             role="button" tabindex="0" class="cursor-pointer hover:ring-primary/40" @click="contractsOpen = true" @keydown.enter="contractsOpen = true" />
      <SStat label="Recolhido dos contratos" :value="formatMoney(report?.total_collected)" tone="success" :loading="loading && !report"
             icon="i-lucide-piggy-bank" />
      <SStat label="Recebido" :value="formatMoney(report?.total_received)" tone="success" :loading="loading && !report" icon="i-lucide-banknote" />
      <SStat label="Recebido / vendido" :value="formatPercent(rate)" :loading="loading && !report" icon="i-lucide-percent" />
    </div>

    <UModal v-model:open="contractsOpen" :title="`Contratos · ${formatMoney(report?.total_sold)}`" :ui="{ content: 'sm:max-w-3xl' }">
      <template #body>
        <ul class="divide-y divide-muted text-sm">
          <li v-for="c in report?.contracts" :key="c.id" class="flex items-center gap-3 py-2">
            <span class="w-24 text-dimmed tabular">{{ formatDate(c.date) }}</span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-highlighted">{{ c.contact_name ?? '—' }}</span>
              <span class="text-xs text-dimmed">{{ c.company_name }}</span>
            </span>
            <span class="text-right tabular">
              <span class="block">{{ formatMoney(c.amount) }}</span>
              <span class="block text-xs text-success">recolhido {{ formatMoney(c.collected) }}</span>
            </span>
          </li>
        </ul>
        <p v-if="!report?.contracts.length" class="text-sm text-dimmed">Nenhum contrato no período.</p>
      </template>
    </UModal>

    <SPanel title="Por mês">
      <SChart type="bar" :labels="chart.labels" :series="chart.series" money :height="320" />
    </SPanel>
  </AppPage>
</template>
