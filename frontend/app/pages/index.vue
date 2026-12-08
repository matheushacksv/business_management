<script setup lang="ts">
import type { components } from '~/types/api'

type Dre = components['schemas']['DREOut']
type Today = components['schemas']['TodayOut']
const { api, unwrap, notifyError } = useApi()
const auth = useAuth()

const now = new Date()
const year = now.getFullYear()
const month = now.getMonth() // 0-based, index into DRE months
const monthStart = `${year}-${String(month + 1).padStart(2, '0')}-01`

const dre = ref<Dre | null>(null)          // current year: the month cards
const chartDre = ref<Dre | null>(null)     // year picked on the chart (defaults to the current one)
const chartYear = ref(year)
const chartLoading = ref(false)
const yearOptions = Array.from({ length: 5 }, (_, i) => ({ label: String(year - i), value: year - i }))
const cash = ref<{ opening: string; closing: string } | null>(null)
const todo = ref<Today | null>(null)
const invested = ref<number | null>(null)  // company money in investments today
const loading = ref(true)

onMounted(async () => {
  try {
    await Promise.all([
      auth.can('reports') && unwrap(api.GET('/api/reports/dre', { params: { query: { year } } }))
        .then(d => (dre.value = chartDre.value = d)),
      auth.can('reports') && unwrap(api.GET('/api/reports/cash-flow', {
        params: { query: { start: monthStart, end: today(), granularity: 'month', status: ['realized'] } as any },
      })).then(c => (cash.value = c)),
      unwrap(api.GET('/api/home/today')).then(t => (todo.value = t)),
      auth.can('investments') && unwrap(api.GET('/api/investment', { params: { query: {} } }))
        .then(list => (invested.value = list.filter(i => i.holder !== 'personal').reduce((s, i) => s + Number(i.balance), 0))),
    ])
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
})

// Other years are fetched on demand; the current one is already loaded for the cards
watch(chartYear, async (value) => {
  if (value === year) {
    chartDre.value = dre.value
    return
  }
  chartLoading.value = true
  try {
    chartDre.value = await unwrap(api.GET('/api/reports/dre', { params: { query: { year: value } } }))
  } catch (e) {
    notifyError(e)
  } finally {
    chartLoading.value = false
  }
})

// "Para hoje": each row opens its screen already filtered (filters live in the URL)
const day = today()
const planned = (type: string, from: string | undefined, to: string) =>
  ({ path: '/transactions', query: { type, status: 'planned', ...(from ? { date_from: from } : {}), date_to: to } })
const TODO = [
  { key: 'overdue_receivables', label: 'Recebimentos em atraso', icon: 'i-lucide-alarm-clock', tone: 'text-error', to: planned('inflow', undefined, addDays(day, -1)) },
  { key: 'overdue_payables', label: 'Pagamentos em atraso', icon: 'i-lucide-alarm-clock', tone: 'text-error', to: planned('outflow', undefined, addDays(day, -1)) },
  { key: 'payables_week', label: 'A pagar nos próximos 7 dias', icon: 'i-lucide-arrow-up-right', tone: 'text-warning', to: planned('outflow', day, addDays(day, 7)) },
  { key: 'receivables_week', label: 'A receber nos próximos 7 dias', icon: 'i-lucide-arrow-down-left', tone: 'text-primary', to: planned('inflow', day, addDays(day, 7)) },
  { key: 'activities', label: 'Atividades de cobrança para hoje', icon: 'i-lucide-phone-call', tone: 'text-warning', to: '/dunning/agenda' },
  { key: 'invoices', label: 'Notas fiscais pendentes', icon: 'i-lucide-receipt-text', tone: 'text-warning', to: { path: '/invoices', query: { reason: 'pending' } } },
  { key: 'commissions', label: 'Comissões a pagar no mês', icon: 'i-lucide-hand-coins', tone: 'text-primary', to: { path: '/sales/commissions', query: { status: 'pending' } } },
] as const
const todoOpen = ref(false)
const todoTotal = computed(() => todoRows.value.reduce((s, r) => s + r.count, 0))
const todoRows = computed(() => TODO.flatMap(r => {
  const item = todo.value?.[r.key]
  return item ? [{ ...r, ...item }] : []
}))

const line = (key: string) => dre.value?.lines.find(l => l.key === key)
const chartLine = (key: string) => chartDre.value?.lines.find(l => l.key === key)
const at = (key: string) => line(key)?.months[month]
// Costs = fixed + variable + non-operating expenses (everything the net result takes out of revenue)
const COST_GROUPS = ['group:variable_costs', 'group:fixed_costs', 'group:non_operating_expenses']
const costsIn = (pick: (key: string) => unknown) => COST_GROUPS.reduce((s, k) => s + Number(pick(k) ?? 0), 0)
const costs = computed(() => costsIn(at))

const chart = computed(() => ({
  labels: MONTHS,
  series: [
    { label: 'Receitas operacionais', data: (chartLine('group:operating_revenue')?.months ?? []).map(Number), color: '#2f9a53', type: 'bar' as const },
    { label: 'Custos', data: MONTHS.map((_, i) => costsIn(k => chartLine(k)?.months[i])),
      color: '#f87171', type: 'bar' as const },
    { label: 'Resultado líquido', data: (chartLine('net_result')?.months ?? []).map(Number), color: '#34d399', type: 'line' as const },
  ],
}))
const greeting = computed(() => {
  const h = now.getHours()
  const name = auth.me.value?.name?.split(' ')[0]
  return `${h < 12 ? 'Bom dia' : h < 18 ? 'Boa tarde' : 'Boa noite'}${name ? `, ${name}` : ''}`
})
</script>

<template>
  <AppPage title="Início">
    <template v-if="todoRows.length" #actions>
      <UChip :text="todoTotal" :show="todoTotal > 0" size="3xl" color="error">
        <UButton label="Para hoje" icon="i-lucide-list-todo" color="neutral" variant="outline" class="rounded-full" @click="todoOpen = true" />
      </UChip>
    </template>
    <div>
      <h1 class="font-display text-3xl font-semibold tracking-tight text-highlighted">{{ greeting }}</h1>
      <p class="mt-1 text-sm text-muted">{{ MONTHS[month] }}/{{ year }} · consolidado de todas as empresas que você acessa</p>
    </div>

    <USlideover v-model:open="todoOpen" title="Para hoje">
      <template #body>
        <div class="flex flex-col">
          <NuxtLink v-for="r in todoRows" :key="r.key" :to="r.to"
                    class="flex items-center gap-3 rounded-lg px-2 py-3 hover:bg-elevated/60 transition" :class="{ 'opacity-50': !r.count }">
            <UIcon :name="r.icon" class="size-5 shrink-0" :class="r.count ? r.tone : 'text-dimmed'" />
            <div class="min-w-0 flex-1">
              <p class="text-sm text-toned">{{ r.label }}</p>
              <p v-if="r.amount != null" class="tabular text-xs text-muted">{{ formatMoney(r.amount) }}</p>
            </div>
            <span class="tabular text-sm font-semibold text-highlighted">{{ r.count }}</span>
            <UIcon name="i-lucide-chevron-right" class="size-4 text-dimmed" />
          </NuxtLink>
        </div>
      </template>
    </USlideover>

    <template v-if="auth.can('reports')">
      <div class="grid gap-4 sm:grid-cols-2" :class="auth.can('investments') ? 'xl:grid-cols-5' : 'xl:grid-cols-4'">
        <!-- short labels + the period as hint: every card keeps the same height and alignment -->
        <SStat label="Receitas operacionais" hint="no mês" :value="formatMoney(at('group:operating_revenue'))" tone="primary"
               :loading="loading" icon="i-lucide-trending-up" />
        <SStat label="Custos" hint="no mês" :value="formatMoney(costs)" tone="error" :loading="loading" icon="i-lucide-trending-down" />
        <SStat label="Resultado líquido" hint="no mês" :value="formatMoney(at('net_result'))"
               :tone="Number(at('net_result')) < 0 ? 'error' : 'success'" :loading="loading" icon="i-lucide-scale" />
        <SStat label="Saldo em caixa" hint="hoje" :value="formatMoney(cash?.closing)" :loading="loading" icon="i-lucide-landmark" />
        <NuxtLink v-if="auth.can('investments')" to="/investments" class="block h-full min-w-0">
          <SStat label="Investimentos" hint="da empresa" :value="formatMoney(invested)" :loading="loading" icon="i-lucide-piggy-bank" />
        </NuxtLink>
      </div>

      <SPanel title="Evolução mensal">
        <template #actions>
          <div class="flex items-center gap-2">
            <USelect v-model="chartYear" :items="yearOptions" size="sm" class="w-24" aria-label="Ano do gráfico" />
            <UButton label="Ver DRE" to="/reports/dre" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="sm" />
          </div>
        </template>
        <SChart type="bar" :labels="chart.labels" :series="chart.series" money :height="300"
                :class="{ 'opacity-50 transition-opacity': chartLoading }" />
      </SPanel>
    </template>

    <div class="grid gap-4 sm:grid-cols-2">
      <NuxtLink v-if="auth.can('transactions', 'create')" to="/transactions" class="s-panel p-5 flex items-center gap-4 hover:ring-1 hover:ring-primary/30 transition">
        <span class="size-10 rounded-xl bg-primary/10 ring ring-primary/20 grid place-items-center">
          <UIcon name="i-lucide-arrow-left-right" class="size-5 text-primary" />
        </span>
        <div class="flex-1">
          <p class="text-sm text-muted">Lançamentos</p>
          <p class="font-display text-lg font-semibold">Registrar entrada ou saída</p>
        </div>
        <UIcon name="i-lucide-chevron-right" class="size-5 text-dimmed" />
      </NuxtLink>
    </div>
  </AppPage>
</template>
