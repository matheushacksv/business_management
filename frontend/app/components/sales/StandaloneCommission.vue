<script setup lang="ts">
import type { components } from '~/types/api'

type Commission = components['schemas']['CommissionOut']
type Kind = components['schemas']['CommissionKind']
const props = defineProps<{ commission?: Commission }>()
const emit = defineEmits<{ saved: [] }>()

const STANDALONE_KINDS = ['crm', 'traffic', 'projects', 'customer_success', 'other']
const COMPANY_KEY = 'commission-standalone-company'
const { api, unwrap, notifyError } = useApi()
const lookups = useLookups()
lookups.ensure('companies', 'salespeople').catch(notifyError)
const kindItems = STANDALONE_KINDS.map(value => ({ label: LABELS.commissionKind[value]!, value }))
const companies = computed(() => lookups.options.companies.value)

const c = props.commission
const form = reactive({
  kind: (c?.kind ?? 'crm') as Kind,
  salesperson_id: c?.salesperson_id as number | undefined,
  company_id: c?.company_id as number | undefined,
  date: c?.sale_date ?? today(),
  value: Number(c?.fixed_amount ?? 0),
  description: c?.description ?? '',
})
// One company: no choice; several: the last one used here
watch(companies, (list) => {
  if (form.company_id || !list.length) return
  const last = Number(localStorage.getItem(COMPANY_KEY))
  form.company_id = Number(list.length === 1 ? list[0]!.value : list.find(o => o.value === last)?.value) || undefined
}, { immediate: true })

const saving = ref(false)
const valid = computed(() => form.salesperson_id && form.company_id && form.date && form.description.trim())
async function save() {
  saving.value = true
  const body = {
    kind: form.kind, salesperson_id: form.salesperson_id!, company_id: form.company_id!, date: form.date,
    fixed_amount: form.value.toFixed(2), description: form.description.trim(),
  }
  try {
    if (c) {
      await unwrap(api.PATCH('/api/commission/{commission_id}', { params: { path: { commission_id: c.id } }, body }))
    } else {
      await unwrap(api.POST('/api/commission', { body }))
      localStorage.setItem(COMPANY_KEY, String(form.company_id))
    }
    emit('saved')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="grid gap-3 sm:grid-cols-2">
    <UFormField label="Categoria">
      <USelect v-model="form.kind" :items="kindItems" class="w-full" />
    </UFormField>
    <UFormField label="Profissional">
      <USelectMenu v-model="form.salesperson_id" :items="lookups.options.salespeople.value" value-key="value" class="w-full" />
    </UFormField>
    <UFormField v-if="companies.length > 1" label="Empresa pagadora">
      <USelectMenu v-model="form.company_id" :items="companies" value-key="value" class="w-full" />
    </UFormField>
    <UFormField label="Data">
      <UInput v-model="form.date" type="date" class="w-full" />
    </UFormField>
    <UFormField label="Valor">
      <UInputNumber v-model="form.value" :min="0" :step="0.01" :increment="false" :decrement="false"
                    :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
    </UFormField>
    <UFormField label="Descrição" class="sm:col-span-2">
      <UInput v-model="form.description" :maxlength="120" class="w-full" />
    </UFormField>
    <div class="sm:col-span-2">
      <UButton :label="c ? 'Salvar' : 'Adicionar'" :icon="c ? undefined : 'i-lucide-plus'" :loading="saving"
               :disabled="!valid || form.value == null" @click="save" />
    </div>
  </div>
</template>
