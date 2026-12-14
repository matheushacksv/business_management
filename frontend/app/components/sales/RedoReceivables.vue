<script setup lang="ts">
import type { components } from '~/types/api'
import type { ReceivablesDraft } from './ReceivablesFields.vue'

type Transaction = components['schemas']['TransactionOut']
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ saleId: number; companyId: number; receivables: Transaction[] }>()
const emit = defineEmits<{ settled: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const toast = useToast()
const gen = reactive<ReceivablesDraft>({ first_date: today(), installments: 1, down_payment: 0 })
const saving = ref(false)

watch(open, (value) => {
  if (!value) return
  const planned = props.receivables
    .filter(tx => tx.status === 'planned' && tx.type === 'inflow')
    .sort((a, b) => a.date.localeCompare(b.date) || (a.id! - b.id!))
  const down = planned.find(tx => tx.sale_part === 'down_payment')
  const installments = planned.filter(tx => tx.sale_part === 'installment')
  const first = installments[0] ?? planned.find(tx => tx !== down) ?? planned[0]
  Object.assign(gen, {
    subgroup_id: first?.subgroup ?? down?.subgroup,
    first_date: first?.date ?? today(),
    installments: Math.max(1, installments.length),
    down_payment: Number(down?.amount ?? 0),
    down_payment_date: down?.date,
    account_id: first?.account ?? down?.account ?? undefined,
  })
})

async function submit() {
  if (!gen.subgroup_id || !gen.first_date) {
    notifyError('Escolha o subgrupo de receita e a data do primeiro vencimento.', 'Dados incompletos')
    return
  }
  saving.value = true
  try {
    const result = await unwrap(api.POST('/api/sale/{sale_id}/receivables/redo', {
      params: { path: { sale_id: props.saleId } },
      body: {
        ...gen,
        subgroup_id: gen.subgroup_id,
        account_id: gen.account_id ?? null,
        down_payment: gen.down_payment.toFixed(2),
        down_payment_date: gen.down_payment_date || null,
      },
    }))
    notifySuccess(`${result.receivables.length} parcela(s) a receber refeita(s)`)
    for (const warning of result.warnings) {
      toast.add({ title: 'Aviso ao refazer parcelas', description: warning, color: 'warning', icon: 'i-lucide-triangle-alert' })
    }
    open.value = false
  } catch (error) {
    notifyError(error)
  } finally {
    saving.value = false
    emit('settled')
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Refazer parcelas" :ui="{ content: 'sm:max-w-2xl' }">
    <template #body>
      <div class="space-y-4">
        <UAlert color="warning" variant="subtle" icon="i-lucide-triangle-alert"
                description="As parcelas em aberto e os boletos delas no Asaas serão apagados e gerados de novo com os novos valores. Parcelas pagas ficam como estão." />
        <SalesReceivablesFields v-model="gen" :company-id="companyId" />
      </div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" :disabled="saving" @click="open = false" />
        <UButton label="Refazer parcelas" icon="i-lucide-refresh-cw" color="warning" :loading="saving" @click="submit" />
      </div>
    </template>
  </UModal>
</template>
