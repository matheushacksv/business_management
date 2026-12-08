<script setup lang="ts">
import type { components } from '~/types/api'

type Overview = components['schemas']['TrafficBudgetOverviewOut']
type Budget = components['schemas']['TrafficBudgetOut']
type Platform = components['schemas']['TrafficPlatform']

const props = defineProps<{ data: Overview | null }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ saved: [] }>()
const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('subgroups', 'groups').catch(notifyError)

const monthItems = monthOptions()
const state = reactive({
  month: today().slice(0, 7),
  meta_amount: 0,
  google_amount: 0,
  google_subgroup_id: undefined as number | undefined,
  new_threshold: 100,
})
const thresholds = ref<number[]>([50, 90, 100])
const budgets = ref<Budget[]>([])
const saving = ref(false)
const deletingId = ref<number>()

function effectiveBudget(platform: Platform) {
  const month = `${state.month}-01`
  return budgets.value
    .filter(budget => budget.platform === platform && budget.month <= month)
    .sort((a, b) => b.month.localeCompare(a.month))[0]
}

function fillAmounts() {
  state.meta_amount = Number(effectiveBudget('meta')?.amount ?? 0)
  state.google_amount = Number(effectiveBudget('google')?.amount ?? 0)
}

watch(() => state.month, fillAmounts)
watch(open, value => {
  if (!value) return
  state.month = today().slice(0, 7)
  state.google_subgroup_id = props.data?.google_subgroup_id ?? undefined
  state.new_threshold = 100
  thresholds.value = [...(props.data?.thresholds ?? [50, 90, 100])]
  budgets.value = [...(props.data?.budgets ?? [])]
  fillAmounts()
})

function addThreshold() {
  const value = Number(state.new_threshold)
  if (!Number.isInteger(value) || value < 1 || value > 1000) {
    notifyError('Informe um percentual inteiro entre 1 e 1000', 'Limite inválido')
    return
  }
  thresholds.value = [...new Set([...thresholds.value, value])].sort((a, b) => a - b)
}

function platformLabel(platform: Platform) {
  return platform === 'meta' ? 'Meta Ads' : 'Google Ads'
}

async function save() {
  saving.value = true
  try {
    await Promise.all([
      unwrap(api.PUT('/api/traffic/budget/config', {
        body: { thresholds: thresholds.value, google_subgroup_id: state.google_subgroup_id ?? null },
      })),
      unwrap(api.PUT('/api/traffic/budget', {
        body: { platform: 'meta', month: `${state.month}-01`, amount: Number(state.meta_amount || 0).toFixed(2) },
      })),
      unwrap(api.PUT('/api/traffic/budget', {
        body: { platform: 'google', month: `${state.month}-01`, amount: Number(state.google_amount || 0).toFixed(2) },
      })),
    ])
    notifySuccess('Orçamento atualizado')
    open.value = false
    emit('saved')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}

async function deleteBudget(budget: Budget) {
  deletingId.value = budget.id
  try {
    await unwrap(api.DELETE('/api/traffic/budget/{budget_id}', { params: { path: { budget_id: budget.id } } }))
    budgets.value = budgets.value.filter(item => item.id !== budget.id)
    fillAmounts()
    notifySuccess('Orçamento excluído')
    emit('saved')
  } catch (e) {
    notifyError(e)
  } finally {
    deletingId.value = undefined
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Configurar orçamento" :ui="{ content: 'sm:max-w-2xl' }">
    <template #body>
      <UForm id="traffic-budget" :state="state" class="flex flex-col gap-5" @submit="save">
        <div class="grid gap-4 sm:grid-cols-2">
          <UFormField label="Mês" name="month" required class="sm:col-span-2">
            <USelect v-model="state.month" :items="monthItems" class="w-full sm:w-48" />
          </UFormField>
          <UFormField label="Orçamento do Meta Ads" name="meta_amount" required>
            <UInputNumber v-model="state.meta_amount" :min="0" :step="100" :increment="false" :decrement="false"
                          :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
          </UFormField>
          <UFormField label="Orçamento do Google Ads" name="google_amount" required>
            <UInputNumber v-model="state.google_amount" :min="0" :step="100" :increment="false" :decrement="false"
                          :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
          </UFormField>
        </div>

        <UFormField label="Alertas (% do orçamento)" description="Um alerta por limite, plataforma e mês.">
          <div class="flex flex-wrap items-center gap-2">
            <UBadge v-for="threshold in thresholds" :key="threshold" color="neutral" variant="subtle" size="lg">
              {{ threshold }}%
              <button type="button" class="ml-1 inline-flex cursor-pointer items-center" :aria-label="`Remover limite de ${threshold}%`"
                      @click="thresholds = thresholds.filter(value => value !== threshold)">
                <UIcon name="i-lucide-x" class="size-3.5" />
              </button>
            </UBadge>
            <span v-if="!thresholds.length" class="text-sm text-muted">Nenhum alerta configurado</span>
          </div>
          <div class="mt-2 flex items-center gap-2">
            <UInputNumber v-model="state.new_threshold" :min="1" :max="1000" :step="1" :increment="false" :decrement="false"
                          class="w-32" aria-label="Novo percentual" @keydown.enter.prevent="addThreshold" />
            <UButton label="Adicionar" icon="i-lucide-plus" color="neutral" variant="outline" @click="addThreshold" />
          </div>
        </UFormField>

        <UFormField label="Plano de contas do Google Ads"
                    description="As entradas e saídas deste subgrupo, em todas as empresas, formam o gasto do Google Ads.">
          <div class="flex items-center gap-2">
            <USelect v-model="state.google_subgroup_id" :items="lookups.options.subgroups.value" value-key="value"
                     placeholder="Selecione o subgrupo" class="w-full" />
            <UButton v-if="state.google_subgroup_id" icon="i-lucide-x" color="neutral" variant="ghost"
                     aria-label="Limpar plano de contas" @click="state.google_subgroup_id = undefined" />
          </div>
        </UFormField>

        <div v-if="budgets.length" class="rounded-lg border border-default">
          <h3 class="border-b border-default px-3 py-2 text-sm font-medium text-highlighted">Orçamentos salvos</h3>
          <div class="max-h-56 divide-y divide-default overflow-y-auto">
            <div v-for="budget in budgets" :key="budget.id" class="flex items-center gap-3 px-3 py-2 text-sm">
              <span class="min-w-0 flex-1 truncate">{{ platformLabel(budget.platform) }}</span>
              <span class="text-muted">{{ formatCompetence(budget.month) }}</span>
              <span class="tabular">{{ formatMoney(budget.amount) }}</span>
              <UButton icon="i-lucide-trash-2" color="error" variant="ghost" size="xs"
                       :loading="deletingId === budget.id" :aria-label="`Excluir orçamento de ${platformLabel(budget.platform)} em ${formatCompetence(budget.month)}`"
                       @click="deleteBudget(budget)" />
            </div>
          </div>
        </div>
      </UForm>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Cancelar" color="neutral" variant="ghost" @click="open = false" />
        <UButton type="submit" form="traffic-budget" label="Salvar" :loading="saving" />
      </div>
    </template>
  </UModal>
</template>
