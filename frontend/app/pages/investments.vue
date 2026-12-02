<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { components } from '~/types/api'

type Investment = components['schemas']['InvestmentOut']
definePageMeta({ permission: ['investments', 'view'] })

const { api, unwrap, download, notifyError } = useApi()
const lookups = useLookups()
await lookups.ensure('companies').catch(notifyError)
const UButton = resolveComponent('UButton')

const auth = useAuth()
const crud = ref<{ reload: () => Promise<void> } | null>(null)
const filters = reactive({ company_id: [] as number[], inactive: false })
const rowFilter = (r: Investment) => (!filters.company_id.length || filters.company_id.includes(r.company_id)) && (filters.inactive || r.active)

const options = (labels: Record<string, string>) => Object.entries(labels).map(([value, label]) => ({ label, value }))
const percent = (v: unknown) => v == null ? '—' : `${Number(v).toLocaleString('pt-BR')}%`
const sum = (rows: Investment[], key: 'balance' | 'yield_amount' | 'applied' | 'redeemed' | 'profit_balance') => rows.reduce((s, r) => s + Number(r[key]), 0)
const balanceBy = (rows: Investment[], key: (r: Investment) => string) => Object.entries(rows.reduce<Record<string, number>>((acc, r) => {
  acc[key(r)] = (acc[key(r)] ?? 0) + Number(r.balance)
  return acc
}, {})).sort((a, b) => b[1] - a[1])

const viewing = ref<Investment | null>(null)
async function refreshViewing() {
  await crud.value?.reload()
  if (viewing.value) viewing.value = await unwrap(api.GET('/api/investment/{investment_id}', { params: { path: { investment_id: viewing.value.id! } } }))
}

const right = (label: string) => () => h('span', { class: 'block text-right' }, label)
const money = (key: keyof Investment) => ({ row }: any) => h('p', { class: 'text-right tabular' }, formatMoney(row.original[key]))
const columns = [
  { accessorKey: 'institution', header: 'Instituição', cell: ({ row }: any) => h('div', [
    h('p', { class: 'text-highlighted' }, row.original.institution),
    h('p', { class: 'text-xs text-dimmed' }, [LABELS.investmentKind[row.original.kind], row.original.description, row.original.company_name].filter(Boolean).join(' · ')),
  ]) },
  { accessorKey: 'applied', header: right('Investido'),
    cell: ({ row }: any) => h('p', { class: 'text-right tabular' }, formatMoney(Number(row.original.applied) - Number(row.original.redeemed))) },
  { accessorKey: 'balance', header: right('Saldo'), cell: ({ row }: any) => h('div', { class: 'text-right' }, [
    h('p', { class: 'tabular text-highlighted' }, formatMoney(row.original.balance)),
    row.original.balance_date ? h('p', { class: 'text-xs text-dimmed' }, `extrato ${formatDate(row.original.balance_date)}`) : null,
  ]) },
  { accessorKey: 'yield_amount', header: right('Rendeu'), cell: ({ row }: any) => h('div', { class: 'text-right tabular' }, [
    h('p', { class: Number(row.original.yield_amount) < 0 ? 'text-error' : 'text-success' }, formatMoney(row.original.yield_amount)),
    h('p', { class: 'text-xs text-dimmed' }, percent(row.original.yield_percent)),
  ]) },
  { id: 'split', header: right('Caixa / Lucros'), cell: ({ row }: any) => h('div', { class: 'text-right tabular text-sm' }, [
    h('p', `Caixa ${formatMoney(Number(row.original.balance) - Number(row.original.profit_balance))}`),
    Number(row.original.profit_balance) > 0 ? h('p', { class: 'text-info' }, `Lucros ${formatMoney(row.original.profit_balance)}`) : null,
  ]) },
  { id: 'movements', header: '', cell: ({ row }: any) => h('div', { class: 'flex justify-end' }, h(UButton, {
    label: 'Movimentos', icon: 'i-lucide-arrow-down-up', size: 'xs', color: 'neutral', variant: 'outline',
    onClick: (e: Event) => { e.stopPropagation(); viewing.value = row.original },
  })) },
]
const fields = computed(() => [
  { key: 'institution', label: 'Instituição', required: true },
  { key: 'kind', label: 'Tipo', type: 'select' as const, options: options(LABELS.investmentKind), required: true, default: 'cdb' },
  { key: 'company_id', label: 'Empresa', type: 'select' as const, options: lookups.options.companies.value, required: true },
  { key: 'description', label: 'Descrição', span: 2 as const },
  { key: 'notes', label: 'Observações', type: 'textarea' as const },
  { key: 'active', label: 'Ativo', type: 'switch' as const, default: true },
])
const importOpen = ref(false)
</script>

<template>
  <AppCrud
    ref="crud" title="Investimentos" module="investments" singular="Investimento"
    :columns="columns" :fields="fields" :search-keys="['institution', 'description', 'company_name']" :row-filter="rowFilter"
    :load="() => unwrap(api.GET('/api/investment', { params: { query: {} } }))"
    :create="(d) => unwrap(api.POST('/api/investment', { body: d as any }))"
    :update="(id, d) => unwrap(api.PATCH('/api/investment/{investment_id}', { params: { path: { investment_id: id } }, body: d }))"
    :remove="(id) => unwrap(api.DELETE('/api/investment/{investment_id}', { params: { path: { investment_id: id } } }))"
  >
    <template #actions>
      <UButton v-if="auth.can('investments', 'create')" label="Importar extrato" icon="i-lucide-file-up" color="neutral"
               variant="outline" @click="importOpen = true" />
      <UButton label="Exportar" icon="i-lucide-file-down" color="neutral" variant="outline"
               @click="download('/api/investment/export', 'investimentos.xlsx').catch(notifyError)" />
    </template>
    <template #toolbar>
      <USelectMenu v-model="filters.company_id" :items="lookups.options.companies.value" value-key="value" multiple
                   placeholder="Empresas" class="w-44" />
      <UButton v-if="filters.company_id.length" icon="i-lucide-x" color="neutral" variant="ghost" aria-label="Limpar filtros"
               @click="filters.company_id = []" />
      <USwitch v-model="filters.inactive" label="Inativos" class="ms-auto" />
    </template>
    <template #summary="{ rows }">
      <div class="grid gap-3 sm:grid-cols-3">
        <SStat label="Total hoje" :value="formatMoney(sum(rows, 'balance'))" tone="primary" icon="i-lucide-piggy-bank" />
        <SStat label="Investido" :value="formatMoney(sum(rows, 'applied') - sum(rows, 'redeemed'))" icon="i-lucide-arrow-down-to-line" />
        <SStat label="Rendeu" :value="formatMoney(sum(rows, 'yield_amount'))" tone="success" icon="i-lucide-trending-up" />
      </div>
      <div v-if="sum(rows, 'profit_balance') > 0" class="space-y-1">
        <div class="flex h-2 overflow-hidden rounded-full bg-info/70">
          <div class="bg-primary" :style="{ width: `${(1 - sum(rows, 'profit_balance') / sum(rows, 'balance')) * 100}%` }" />
        </div>
        <div class="flex justify-between text-sm text-muted">
          <span>Caixa <strong class="text-highlighted tabular">{{ formatMoney(sum(rows, 'balance') - sum(rows, 'profit_balance')) }}</strong></span>
          <span>Lucros <strong class="text-highlighted tabular">{{ formatMoney(sum(rows, 'profit_balance')) }}</strong></span>
        </div>
      </div>
      <div v-for="(groups, g) in [balanceBy(rows, r => r.institution)]" v-show="groups.length > 1"
           :key="g" class="flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted">
        <span v-for="[name, total] in groups" :key="name">{{ name }} <strong class="text-highlighted tabular">{{ formatMoney(total) }}</strong></span>
      </div>
    </template>
  </AppCrud>
  <InvestmentsImportModal v-model:open="importOpen" @imported="crud?.reload()" />

  <UModal :open="!!viewing" :title="viewing ? `${viewing.institution}${viewing.description ? ` · ${viewing.description}` : ''}` : ''"
          :ui="{ content: 'sm:max-w-4xl' }" @update:open="(v: boolean) => { if (!v) viewing = null }">
    <template #body>
      <InvestmentsMovements v-if="viewing" :investment="viewing" @changed="refreshViewing" />
    </template>
  </UModal>
</template>
