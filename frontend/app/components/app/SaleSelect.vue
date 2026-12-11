<script setup lang="ts">
import type { components } from '~/types/api'

type Sale = components['schemas']['SaleSuggestionOut']
type Option = { label: string; value: number; description?: string; same_contact: boolean }

// Server-backed sale picker. The transaction's customer and company provide the suggestion context.
const model = defineModel<number | null | undefined>({ default: null })
const props = withDefaults(defineProps<{
  contactId?: number | null
  companyId?: number | null
  initialLabel?: string | null
  placeholder?: string
  preselectSingle?: boolean
}>(), {
  contactId: null,
  companyId: null,
  initialLabel: null,
  placeholder: 'Buscar venda',
  preselectSingle: false,
})

const { api, unwrap, notifyError } = useApi()
const search = ref('')
const options = ref<Option[]>([])
const loading = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined
let request = 0

function option(sale: Sale): Option {
  return {
    label: `#${sale.id} · ${sale.contact_name ?? 'Sem cliente'} · ${formatDate(sale.date)} · ${formatMoney(sale.amount)} · ${sale.plan_name ?? 'Sem plano'}`,
    value: sale.id,
    description: sale.company_name,
    same_contact: sale.same_contact,
  }
}

async function load(term = '') {
  const currentRequest = ++request
  loading.value = true
  try {
    const sales = await unwrap(api.GET('/api/sale/suggestions', {
      params: {
        query: {
          contact_id: props.contactId ?? undefined,
          company_id: props.companyId ?? undefined,
          search: term || undefined,
        },
      },
    }))
    if (currentRequest !== request) return
    const selected = options.value.find(item => item.value === model.value)
    const next = sales.map(option)
    if (selected && !next.some(item => item.value === selected.value)) next.unshift(selected)
    options.value = next
    const sameContact = sales.filter(sale => sale.same_contact)
    if (props.preselectSingle && !term && model.value == null && sameContact.length === 1) {
      model.value = sameContact[0]!.id
    }
  } catch (error) {
    if (currentRequest === request) notifyError(error)
  } finally {
    if (currentRequest === request) loading.value = false
  }
}

watch(search, (term) => {
  clearTimeout(timer)
  timer = setTimeout(() => load(term), 250)
})
watch(() => [props.contactId, props.companyId], () => load(search.value))
watchEffect(() => {
  if (model.value && props.initialLabel && !options.value.some(item => item.value === model.value)) {
    options.value.unshift({ label: props.initialLabel, value: model.value, same_contact: false })
  }
})
onMounted(() => load())
onUnmounted(() => clearTimeout(timer))

const items = computed<any[]>(() => {
  const customer = options.value.filter(item => item.same_contact)
  const others = options.value.filter(item => !item.same_contact)
  return [
    ...(customer.length ? [{ type: 'label', label: 'Vendas do cliente' }, ...customer] : []),
    ...(others.length ? [{ type: 'label', label: 'Outras vendas' }, ...others] : []),
  ]
})
const otherCustomer = computed(() => !!props.contactId && !!model.value
  && options.value.find(item => item.value === model.value)?.same_contact === false)
</script>

<template>
  <div class="w-full">
    <USelectMenu
      v-model="model"
      v-model:search-term="search"
      :items="items"
      value-key="value"
      :loading="loading"
      ignore-filter
      clear
      :placeholder="placeholder"
      :search-input="{ placeholder: 'Cliente, empresa ou #venda', icon: 'i-lucide-search' }"
      class="w-full"
    />
    <p v-if="otherCustomer" class="mt-1.5 text-xs text-warning">Venda de outro cliente</p>
  </div>
</template>
