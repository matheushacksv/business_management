<script setup lang="ts">
export interface ReceivablesDraft {
  subgroup_id?: number
  first_date: string
  installments: number
  down_payment: number
  down_payment_date?: string
  account_id?: number
}

const props = defineProps<{ companyId?: number | null }>()
const gen = defineModel<ReceivablesDraft>({ required: true })

const { notifyError } = useApi()
const lookups = useLookups()
lookups.ensure('subgroups', 'accounts').catch(notifyError)

const revenueSubgroups = computed(() => (lookups.cache.value.subgroups ?? [])
  .filter(s => s.group === 'operating_revenue' || s.group === 'non_operating_revenue')
  .map(s => ({ label: s.name, value: s.id! })))
const accounts = computed(() => (lookups.cache.value.accounts ?? []).filter(a => a.company === props.companyId)
  .map(a => ({ label: a.name, value: a.id! })))
</script>

<template>
  <div class="grid gap-3 sm:grid-cols-2">
    <UFormField label="Subgrupo de receita" class="sm:col-span-2">
      <USelect v-model="gen.subgroup_id" :items="revenueSubgroups" placeholder="Ex.: Mentorias e Treinamentos" class="w-full" />
    </UFormField>
    <UFormField label="Entrada">
      <UInputNumber v-model="gen.down_payment" :min="0" :step="0.01" :increment="false" :decrement="false"
                    :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
    </UFormField>
    <UFormField label="Data da entrada">
      <UInput v-model="gen.down_payment_date" type="date" class="w-full" />
    </UFormField>
    <UFormField label="Parcelas (após a entrada)">
      <UInputNumber v-model="gen.installments" :min="1" :max="120" class="w-full" />
    </UFormField>
    <UFormField label="1º vencimento">
      <UInput v-model="gen.first_date" type="date" class="w-full" />
    </UFormField>
    <UFormField label="Conta">
      <USelect v-model="gen.account_id" :items="accounts" placeholder="Opcional" class="w-full" />
    </UFormField>
  </div>
</template>
