<script setup lang="ts">
// Monthly statement of one professional (fixed pay + commissions), on screen and printable.
// Used by the internal page and the public link.
import type { components } from '~/types/api'

type Commission = components['schemas']['CommissionOut']
type Adjustment = components['schemas']['AdjustmentOut']
const props = defineProps<{ data: components['schemas']['StatementOut']; loading?: boolean; editable?: boolean }>()
const emit = defineEmits<{ add: []; remove: [adjustment: Adjustment] }>()

const monthLabel = (iso: string) => `${iso.slice(5, 7)}/${iso.slice(0, 4)}`
const salary = computed(() => Number(props.data.salary ?? 0))
const groups = computed(() => {
  const map = new Map<string, Commission[]>()
  for (const c of props.data.commissions ?? []) map.set(c.kind, [...(map.get(c.kind) ?? []), c])
  return [...map].map(([kind, rows]) => ({ kind, rows, total: rows.reduce((s, c) => s + Number(c.amount), 0) }))
})
const commissionsTotal = computed(() => groups.value.reduce((s, g) => s + g.total, 0))
const adjustmentsTotal = computed(() => props.data.adjustments.reduce((s, a) => s + Number(a.amount), 0))
const total = computed(() => salary.value + adjustmentsTotal.value + commissionsTotal.value)
// "novembro de 2026" → "Novembro de 2026"
const longMonth = (iso: string) => new Date(`${iso.slice(0, 7)}-15T12:00`).toLocaleDateString('pt-BR', { month: 'long', year: 'numeric' })
  .replace(/^./, m => m.toUpperCase())
const today = new Date().toLocaleDateString('pt-BR', { day: '2-digit', month: 'long', year: 'numeric' })
  .replace(/ de (\p{L})/u, (_, m: string) => ` de ${m.toUpperCase()}`)
const rule = (c: Commission) => c.percent != null
  ? `${Number(c.percent).toLocaleString('pt-BR')}% de ${formatMoney(c.sale_amount)} − ${Number(c.tax_rate).toLocaleString('pt-BR')}% imp.`
  : 'valor fixo'

</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <SStat label="Fixo" :value="formatMoney(salary)" :loading="loading" icon="i-lucide-wallet" />
      <SStat label="Ajustes" :value="formatMoney(adjustmentsTotal)" :loading="loading" icon="i-lucide-plus-minus" />
      <SStat :label="`Comissões · ref. ${monthLabel(data.sales_month)}`" :value="formatMoney(commissionsTotal)"
             :loading="loading" icon="i-lucide-hand-coins" />
      <SStat label="Total a receber" :value="formatMoney(total)" tone="primary" :loading="loading" icon="i-lucide-sigma" />
    </div>

    <SPanel :title="`${data.salesperson.name} · ${monthLabel(data.month)}`">
      <table class="w-full text-sm tabular">
        <tbody>
          <tr class="border-b border-default">
            <td class="py-2 font-medium text-highlighted">Fixo</td>
            <td class="py-2" />
            <td class="py-2 text-right">
              <UBadge v-if="salary > 0" :label="data.salary_payment_id ? `Pago ${formatDate(data.salary_paid_on)}` : 'A pagar'"
                      :color="data.salary_payment_id ? 'success' : 'warning'" variant="subtle" size="sm" />
            </td>
            <td class="py-2 text-right text-highlighted">{{ formatMoney(salary) }}</td>
          </tr>
          <tr v-if="data.adjustments.length || editable" class="border-b border-default">
            <td colspan="3" class="pt-4 pb-2 font-medium text-highlighted">
              Ajustes
              <UButton v-if="editable" icon="i-lucide-plus" size="xs" color="neutral" variant="ghost" aria-label="Adicionar ajuste"
                       class="ml-1" @click="emit('add')" />
            </td>
            <td class="pt-4 pb-2 text-right text-highlighted">{{ formatMoney(adjustmentsTotal) }}</td>
          </tr>
          <tr v-for="a in data.adjustments" :key="`a${a.id}`" class="border-b border-muted">
            <td class="py-1.5 pl-3 text-toned">{{ a.description }}</td>
            <td class="py-1.5 text-right">
              <UButton v-if="editable && !a.payment_id" icon="i-lucide-trash-2" size="xs" color="neutral" variant="ghost"
                       aria-label="Remover ajuste" @click="emit('remove', a)" />
            </td>
            <td class="py-1.5 text-right">
              <UBadge :label="a.payment_id ? `Pago ${formatDate(a.paid_on)}` : 'A pagar'"
                      :color="a.payment_id ? 'success' : 'warning'" variant="subtle" size="sm" />
            </td>
            <td class="py-1.5 text-right" :class="{ 'text-error': Number(a.amount) < 0 }">{{ formatMoney(a.amount) }}</td>
          </tr>
          <template v-for="g in groups" :key="g.kind">
            <tr class="border-b border-default">
              <td colspan="3" class="pt-4 pb-2 font-medium text-highlighted">{{ LABELS.commissionKind[g.kind] }}</td>
              <td class="pt-4 pb-2 text-right text-highlighted">{{ formatMoney(g.total) }}</td>
            </tr>
            <tr v-for="c in g.rows" :key="c.id" class="border-b border-muted">
              <td class="py-1.5 pl-3">
                <p class="text-toned">{{ c.contact_name ?? `Venda #${c.sale_id}` }}{{ c.description ? ` · ${c.description}` : '' }}</p>
                <p class="text-xs text-dimmed">{{ formatDate(c.sale_date) }} · {{ c.company_name }}</p>
              </td>
              <td class="py-1.5 text-right text-xs text-muted">{{ rule(c) }}</td>
              <td class="py-1.5 text-right">
                <UBadge :label="c.payment_id ? `Paga ${formatDate(c.paid_on)}` : 'A pagar'"
                        :color="c.payment_id ? 'success' : 'warning'" variant="subtle" size="sm" />
              </td>
              <td class="py-1.5 text-right">{{ formatMoney(c.amount) }}</td>
            </tr>
          </template>
          <tr>
            <td colspan="3" class="pt-4 font-semibold text-highlighted">Total</td>
            <td class="pt-4 text-right font-semibold text-highlighted">{{ formatMoney(total) }}</td>
          </tr>
        </tbody>
      </table>
    </SPanel>

    <Teleport to="body">
      <div class="s-print statement hidden print:block">
        <header class="st-head">
          <div>
            <p class="st-brand">Grupo Enriquecedor</p>
            <h1>Demonstrativo de comissões</h1>
          </div>
          <div class="st-who">
            <p class="st-name">{{ data.salesperson.name }}</p>
            <p>Pagamento {{ monthLabel(data.month) }} · referência {{ monthLabel(data.sales_month) }}</p>
          </div>
        </header>

        <div class="st-cards">
          <div><span>Fixo</span><b>{{ formatMoney(salary) }}</b></div>
          <div><span>Ajustes</span><b>{{ formatMoney(adjustmentsTotal) }}</b></div>
          <div><span>Comissões</span><b>{{ formatMoney(commissionsTotal) }}</b></div>
          <div class="st-total"><span>Total a receber</span><b>{{ formatMoney(total) }}</b></div>
        </div>

        <template v-if="data.adjustments.length">
          <h2>Ajustes</h2>
          <table class="st-table">
            <tbody>
              <tr v-for="a in data.adjustments" :key="a.id"><td>{{ a.description }}</td><td>{{ formatMoney(a.amount) }}</td></tr>
              <tr class="st-sub"><td>Subtotal</td><td>{{ formatMoney(adjustmentsTotal) }}</td></tr>
            </tbody>
          </table>
        </template>
        <template v-for="g in groups" :key="g.kind">
          <h2>{{ LABELS.commissionKind[g.kind] }}</h2>
          <table class="st-table">
            <thead><tr><th>Cliente</th><th>Venda</th><th>Regra</th><th>Valor</th></tr></thead>
            <tbody>
              <tr v-for="c in g.rows" :key="c.id">
                <td>{{ c.contact_name ?? `Venda #${c.sale_id}` }}{{ c.description ? ` · ${c.description}` : '' }}<small>{{ c.company_name }}</small></td>
                <td>{{ formatDate(c.sale_date) }}</td>
                <td>{{ rule(c) }}</td>
                <td>{{ formatMoney(c.amount) }}</td>
              </tr>
              <tr class="st-sub"><td colspan="3">Subtotal</td><td>{{ formatMoney(g.total) }}</td></tr>
            </tbody>
          </table>
        </template>

        <div class="st-grand"><span>Total a receber</span><b>{{ formatMoney(total) }}</b></div>

        <section class="st-decl">
          <p>Declaro que revisei as informações constantes neste relatório de comissões referente ao período de
            <b>{{ longMonth(data.sales_month) }}</b>, estando ciente dos valores apurados, critérios aplicados e condições
            consideradas para o cálculo.</p>
          <p>Reconheço que os valores apresentados refletem as regras previamente acordadas para comissionamento, incluindo
            eventuais ajustes decorrentes de inadimplência, cancelamentos, estornos ou políticas internas vigentes.</p>
          <p>Declaro ainda minha concordância com a sistemática de cálculo e valores aqui descritos, não tendo quaisquer
            ressalvas ou questionamentos a apresentar.</p>
          <p class="st-place">Florianópolis, {{ today }}</p>
          <div class="st-sign">
            <div />
            <p>{{ data.salesperson.name.toUpperCase() }}</p>
          </div>
        </section>
      </div>
    </Teleport>
  </div>
</template>
