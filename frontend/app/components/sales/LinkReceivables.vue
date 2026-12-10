<script setup lang="ts">
import type { components } from '~/types/api'

type Transaction = components['schemas']['TransactionOut']
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ saleId: number | null; saleAmount: string | number }>()
const emit = defineEmits<{ linked: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()

// Imported receivables of the customer that still belong to no sale
const rows = ref<Transaction[]>([])
const selected = ref<number[]>([])
const loading = ref(false)
const saving = ref(false)

watch(open, async (isOpen) => {
  if (!isOpen || !props.saleId) return
  selected.value = []
  rows.value = []
  loading.value = true
  try {
    rows.value = await unwrap(api.GET('/api/sale/{sale_id}/receivables/candidates', {
      params: { path: { sale_id: props.saleId } },
    }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
})

const allSelected = computed(() => rows.value.length > 0 && selected.value.length === rows.value.length)
const total = computed(() => rows.value.filter(r => selected.value.includes(r.id!))
  .reduce((sum, r) => sum + Number(r.amount), 0))

function toggle(id: number, checked: boolean) {
  selected.value = checked ? [...selected.value, id] : selected.value.filter(x => x !== id)
}

async function link() {
  if (!props.saleId || !selected.value.length) return
  saving.value = true
  try {
    const linked = await unwrap(api.POST('/api/sale/{sale_id}/receivables/link', {
      params: { path: { sale_id: props.saleId } },
      body: { transaction_ids: selected.value },
    }))
    notifySuccess(`${linked.length} lançamento(s) vinculado(s) à venda`)
    open.value = false
    emit('linked')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Vincular lançamentos" :ui="{ content: 'sm:max-w-2xl' }"
          description="Recebimentos do cliente que ainda não pertencem a nenhuma venda. Selecione os desta venda. Valores já recebidos passam a contar no recebido da venda e na liberação das comissões.">
    <template #body>
      <div v-if="loading" class="space-y-2">
        <USkeleton v-for="i in 4" :key="i" class="h-9 w-full" />
      </div>
      <p v-else-if="!rows.length" class="text-sm text-dimmed">
        Nenhum recebimento deste cliente está sem venda. Use “Gerar parcelas” para programar os que faltam.
      </p>
      <template v-else>
        <div class="mb-3 flex items-center justify-between gap-3">
          <UCheckbox :model-value="allSelected" label="Selecionar todos"
                     @update:model-value="(v: boolean | 'indeterminate') => selected = v === true ? rows.map(r => r.id!) : []" />
          <p class="text-xs text-muted">
            {{ selected.length }} de {{ rows.length }} · <span class="tabular text-highlighted">{{ formatMoney(total) }}</span>
            de {{ formatMoney(saleAmount) }}
          </p>
        </div>
        <ul class="max-h-80 divide-y divide-muted overflow-y-auto rounded-xl ring ring-default">
          <li v-for="r in rows" :key="r.id!" class="flex items-center gap-3 px-3 py-2 text-sm">
            <UCheckbox :model-value="selected.includes(r.id!)" :aria-label="`Vincular ${formatDate(r.date)}`"
                       @update:model-value="(v: boolean | 'indeterminate') => toggle(r.id!, v === true)" />
            <span class="w-24 shrink-0 text-muted tabular">{{ formatDate(r.date) }}</span>
            <span class="flex-1 truncate">{{ r.subgroup_name }}{{ r.reference ? ` · ${r.reference}` : '' }}</span>
            <SStatusBadge kind="status" :value="r.status" />
            <SMoney :value="r.amount" class="w-28 text-right" />
          </li>
        </ul>
        <p v-if="total && Math.abs(total - Number(saleAmount)) >= 0.01" class="mt-2 text-xs text-warning">
          A soma selecionada difere do valor da venda em {{ formatMoney(Math.abs(total - Number(saleAmount))) }}.
        </p>
      </template>
    </template>
    <template #footer>
      <UButton label="Cancelar" color="neutral" variant="ghost" @click="open = false" />
      <UButton icon="i-lucide-link" :label="selected.length ? `Vincular ${selected.length}` : 'Vincular'"
               :disabled="!selected.length" :loading="saving" @click="link" />
    </template>
  </UModal>
</template>
