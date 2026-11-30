<script setup lang="ts">
import type { components } from '~/types/api'

// Paid on Asaas, still "Previsto" here: list the matches, settle only the lines confirmed
type Row = components['schemas']['ReconcileRowOut']
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ done: [] }>()
const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()

const monthStart = () => `${today().slice(0, 8)}01`
const form = reactive({ company_id: undefined as number | undefined, date_from: monthStart(), date_to: today() })
const rows = ref<Row[] | null>(null)
const chosen = ref<string[]>([])
const loading = ref(false)
const saving = ref(false)
watch(open, (v) => { if (v) { rows.value = null; form.company_id ??= lookups.options.companies.value[0]?.value as number } })

async function search() {
  loading.value = true
  try {
    rows.value = await unwrap(api.GET('/api/integrations/asaas/{company_id}/reconcile', {
      params: { path: { company_id: form.company_id! }, query: { date_from: form.date_from, date_to: form.date_to } },
    }))
    chosen.value = rows.value.filter(r => r.transaction).map(r => r.payment_id)
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
// Customer not found (or the wrong one): pick the system customer; it takes the Asaas CPF/CNPJ and data, and the
// search runs again (this and the next charges of that customer match by document from now on)
const mapping = reactive<Record<string, number | null>>({})
const mappingBusy = ref<string | null>(null)
const canMap = (r: Row) => !r.transaction && !r.reason.startsWith('Já baixada')
async function mapCustomer(r: Row) {
  mappingBusy.value = r.payment_id
  try {
    await unwrap(api.POST('/api/integrations/asaas/{company_id}/map-customer', {
      params: { path: { company_id: form.company_id! } }, body: { asaas_customer_id: r.customer_id, contact_id: mapping[r.payment_id]! },
    }))
    notifySuccess('Cliente vinculado')
    const kept = [...chosen.value]
    await search()
    chosen.value = [...new Set([...kept, ...chosen.value])].filter(id => rows.value?.some(x => x.payment_id === id && x.transaction))
  } catch (e) {
    notifyError(e)
  } finally {
    mappingBusy.value = null
  }
}
const toggle = (id: string) => { chosen.value = chosen.value.includes(id) ? chosen.value.filter(x => x !== id) : [...chosen.value, id] }

async function apply() {
  saving.value = true
  try {
    const items = rows.value!.filter(r => r.transaction && chosen.value.includes(r.payment_id))
      .map(r => ({ payment_id: r.payment_id, transaction_id: r.transaction!.id }))
    const { settled } = await unwrap(api.POST('/api/integrations/asaas/{company_id}/reconcile', {
      params: { path: { company_id: form.company_id! } }, body: { items },
    }))
    notifySuccess(`${settled} parcela(s) baixada(s)`)
    open.value = false
    emit('done')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Conciliar Asaas" :ui="{ content: 'sm:max-w-5xl' }">
    <template #body>
      <form class="mb-4 flex flex-wrap items-end gap-3" @submit.prevent="search">
        <UFormField label="Empresa">
          <USelect v-model="form.company_id" :items="lookups.options.companies.value" class="w-56" />
        </UFormField>
        <UFormField label="Pago de">
          <UInput v-model="form.date_from" type="date" class="w-40" />
        </UFormField>
        <UFormField label="até">
          <UInput v-model="form.date_to" type="date" class="w-40" />
        </UFormField>
        <UButton type="submit" label="Buscar no Asaas" icon="i-lucide-search" :loading="loading" :disabled="!form.company_id" />
      </form>

      <ul v-if="rows" class="flex flex-col divide-y divide-muted text-sm">
        <li v-for="r in rows" :key="r.payment_id" class="flex items-start gap-3 py-2" :class="{ 'opacity-60': !r.transaction }">
          <UCheckbox :model-value="chosen.includes(r.payment_id)" :disabled="!r.transaction" class="mt-0.5"
                     :aria-label="`Baixar ${r.customer_name}`" @update:model-value="toggle(r.payment_id)" />
          <div class="min-w-0 flex-1">
            <p class="text-highlighted">{{ r.customer_name }} · <span class="tabular">{{ formatMoney(r.value) }}</span>
              <a v-if="r.invoice_url" :href="r.invoice_url" target="_blank" rel="noopener" class="text-xs text-muted hover:text-primary">Asaas</a></p>
            <p class="text-xs text-dimmed">Pago em {{ formatDate(r.paid_on) }} · vencimento {{ formatDate(r.due_date) }}<template v-if="r.description"> · {{ r.description }}</template></p>
          </div>
          <UIcon name="i-lucide-arrow-right" class="mt-1 size-4 shrink-0 text-dimmed" />
          <div class="w-72 shrink-0">
            <template v-if="r.transaction">
              <p class="text-toned">{{ r.transaction.contact_name ?? '—' }} · {{ formatDate(r.transaction.date) }}
                <span class="text-dimmed">{{ r.transaction.reference }}</span></p>
              <p class="text-xs tabular" :class="Number(r.transaction.amount) === Number(r.value) ? 'text-dimmed' : 'text-warning'">
                {{ formatMoney(r.transaction.amount) }} · {{ r.reason }}</p>
            </template>
            <template v-else>
              <p class="text-xs text-warning">{{ r.reason }}</p>
              <div v-if="canMap(r)" class="mt-1 flex items-center gap-1">
                <AppContactSelect v-model="mapping[r.payment_id]" class="min-w-0 flex-1" />
                <UButton label="Vincular" size="xs" variant="soft" :loading="mappingBusy === r.payment_id"
                         :disabled="!mapping[r.payment_id]" @click="mapCustomer(r)" />
              </div>
            </template>
          </div>
        </li>
        <li v-if="!rows.length" class="py-2 text-dimmed">Nenhuma cobrança paga fora do sistema nesse período.</li>
      </ul>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" @click="open = false" />
        <UButton :label="`Dar baixa em ${chosen.length}`" color="success" :loading="saving" :disabled="!chosen.length" @click="apply" />
      </div>
    </template>
  </UModal>
</template>
