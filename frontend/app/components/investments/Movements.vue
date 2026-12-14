<script setup lang="ts">
import type { components } from '~/types/api'

type Investment = components['schemas']['InvestmentOut']
type Movement = components['schemas']['MovementOut']

const props = defineProps<{ investment: Investment }>()
const emit = defineEmits<{ changed: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('accounts').catch(notifyError)
const canChange = computed(() => auth.can('investments', 'change'))

const items = ref<Movement[]>([])
async function load() {
  try {
    items.value = await unwrap(api.GET('/api/investment/{investment_id}/movements', { params: { path: { investment_id: props.investment.id! } } }))
  } catch (e) {
    notifyError(e)
  }
}
watch(() => props.investment.id, load, { immediate: true })

const KINDS = Object.entries(LABELS.movementKind).map(([value, label]) => ({ label, value }))
const form = reactive({ date: today(), kind: 'application', amount: 0, account_id: undefined as number | undefined, notes: '', saving: false })
const cash = computed(() => props.investment.holder !== 'personal' && form.kind !== 'balance')
const accounts = computed(() => lookups.options.accounts.value.filter(a => (a as any).company === props.investment.company_id))

async function add() {
  form.saving = true
  try {
    await unwrap(api.POST('/api/investment/{investment_id}/movements', {
      params: { path: { investment_id: props.investment.id! } },
      body: { date: form.date, kind: form.kind as any, amount: form.amount.toFixed(2), notes: form.notes,
              account_id: cash.value ? form.account_id ?? null : null },
    }))
    Object.assign(form, { amount: 0, notes: '' })
    notifySuccess('Movimento lançado')
    await load()
    emit('changed')
  } catch (e) {
    notifyError(e)
  } finally {
    form.saving = false
  }
}

const manual = ref(false)
async function setProfit(m: Movement, profit: boolean) {
  if (m.profit === profit) return
  try {
    Object.assign(m, await unwrap(api.PATCH('/api/investment-movement/{movement_id}', { params: { path: { movement_id: m.id! } }, body: { profit } })))
    emit('changed')
  } catch (err) {
    notifyError(err)
  }
}
const said = (m: Movement) => ({ application: 'Aplicou', redemption: 'Resgatou', balance: 'Saldo do extrato' } as Record<string, string>)[m.kind]

async function remove(m: Movement) {
  if (!await confirm({ title: 'Excluir movimento?', description: m.transaction_id ? 'O lançamento no caixa também é excluído.' : undefined })) return
  try {
    await unwrap(api.DELETE('/api/investment-movement/{movement_id}', { params: { path: { movement_id: m.id! } } }))
    await load()
    emit('changed')
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <SStat label="Investido" :value="formatMoney(Number(investment.applied) - Number(investment.redeemed))" />
      <SStat label="Total hoje" :value="formatMoney(investment.balance)" tone="primary" />
      <SStat label="Rendeu" :value="formatMoney(investment.yield_amount)" :tone="Number(investment.yield_amount) < 0 ? 'error' : 'success'" />
      <SStat label="Rendeu %" :value="investment.yield_percent == null ? '—' : `${Number(investment.yield_percent).toLocaleString('pt-BR')}%`" />
    </div>

    <div v-if="canChange && !manual" class="flex justify-end">
      <UButton label="Lançar manualmente" icon="i-lucide-plus" size="xs" color="neutral" variant="ghost" @click="manual = true" />
    </div>
    <form v-if="canChange && manual" class="grid gap-3 sm:grid-cols-6 items-end" @submit.prevent="add">
      <UFormField label="Data" class="sm:col-span-1">
        <UInput v-model="form.date" type="date" class="w-full" />
      </UFormField>
      <UFormField label="Tipo" class="sm:col-span-2">
        <USelect v-model="form.kind" :items="KINDS" class="w-full" />
      </UFormField>
      <UFormField :label="form.kind === 'balance' ? 'Saldo' : 'Valor'" class="sm:col-span-1">
        <UInputNumber v-model="form.amount" :step="0.01" :min="0" :increment="false" :decrement="false"
                      :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
      </UFormField>
      <UFormField v-if="cash" label="Conta" class="sm:col-span-2">
        <USelect v-model="form.account_id" :items="accounts" placeholder="Sem lançamento no caixa" class="w-full" />
      </UFormField>
      <UFormField label="Observação" class="sm:col-span-5">
        <UInput v-model="form.notes" class="w-full" />
      </UFormField>
      <UButton type="submit" label="Lançar" icon="i-lucide-plus" :loading="form.saving" :disabled="form.kind !== 'balance' && !form.amount" />
    </form>

    <div class="rounded-xl ring ring-default divide-y divide-muted text-sm">
      <div v-for="m in [...items].reverse()" :key="m.id!" class="flex items-center gap-3 px-3 py-2">
        <span class="w-20 shrink-0 tabular text-muted">{{ formatDate(m.date) }}</span>
        <div class="min-w-0 flex-1">
          <p :class="{ 'text-success': m.kind === 'application', 'text-error': m.kind === 'redemption' }">
            {{ said(m) }} <strong class="tabular">{{ formatMoney(m.amount) }}</strong>
          </p>
          <p v-if="m.notes || m.account_name" class="truncate text-xs text-dimmed">{{ [m.account_name, m.notes].filter(Boolean).join(' · ') }}</p>
        </div>
        <div v-if="m.kind !== 'balance'" class="flex flex-col items-end gap-1">
          <UFieldGroup size="xs">
            <UButton label="Caixa" :color="m.profit ? 'neutral' : 'primary'" :variant="m.profit ? 'outline' : 'solid'"
                     :disabled="!canChange" @click="setProfit(m, false)" />
            <UButton label="Lucros" :color="m.profit ? 'info' : 'neutral'" :variant="m.profit ? 'solid' : 'outline'"
                     :disabled="!canChange" @click="setProfit(m, true)" />
          </UFieldGroup>
          <span v-if="m.kind === 'redemption'" class="text-xs text-dimmed">Resgate de lucros = distribuição aos sócios</span>
        </div>
        <UButton v-if="canChange" icon="i-lucide-trash-2" color="neutral" variant="ghost" size="xs" aria-label="Excluir movimento" @click="remove(m)" />
      </div>
      <p v-if="!items.length" class="px-3 py-4 text-center text-muted">Nenhum movimento</p>
    </div>
  </div>
</template>
