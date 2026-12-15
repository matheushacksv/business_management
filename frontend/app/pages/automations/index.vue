<script setup lang="ts">
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Automation = components['schemas']['AutomationOut']
definePageMeta({ permission: ['automations', 'view'] })

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
const { ensure, triggerLabel } = useAutomationCatalog()
lookups.ensure('companies').catch(notifyError)
ensure().catch(notifyError)

const items = ref<Automation[]>([])
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/automations'))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)

const companyName = (id: number | null) => id == null ? 'Todas as empresas' : (lookups.cache.value.companies?.find(c => c.id === id)?.name ?? `#${id}`)

async function create() {
  try {
    const me = auth.me.value
    const created = await unwrap(api.POST('/api/automations', { body: {
      name: 'Nova automação',
      description: '',
      active: false,
      trigger: 'sale_created',
      // null (all companies) is admin-only
      company_id: me?.is_admin ? null : (me?.company_ids?.[0] ?? null),
      graph: { nodes: [{ id: 'trigger', type: 'trigger', position: { x: 80, y: 160 }, data: { trigger: 'sale_created' } }], edges: [] },
    } }))
    await navigateTo(`/automations/${created.id}`)
  } catch (e) {
    notifyError(e)
  }
}

async function toggle(row: Automation, active: boolean) {
  const previous = row.active
  row.active = active
  try {
    Object.assign(row, await unwrap(api.PATCH('/api/automations/{automation_id}/active', {
      params: { path: { automation_id: row.id } }, body: { active },
    })))
    notifySuccess(active ? 'Automação ativada' : 'Automação desativada')
  } catch (e) {
    row.active = previous
    notifyError(e)
  }
}

async function duplicate(row: Automation) {
  try {
    const copy = await unwrap(api.POST('/api/automations/{automation_id}/duplicate', { params: { path: { automation_id: row.id } } }))
    notifySuccess('Automação duplicada')
    await navigateTo(`/automations/${copy.id}`)
  } catch (e) {
    notifyError(e)
  }
}

async function destroy(row: Automation) {
  if (!await confirm({ title: `Excluir “${row.name}”?`, description: 'O histórico de execuções também será excluído.' })) return
  try {
    await unwrap(api.DELETE('/api/automations/{automation_id}', { params: { path: { automation_id: row.id } } }))
    items.value = items.value.filter(i => i.id !== row.id)
    notifySuccess('Automação excluída')
  } catch (e) {
    notifyError(e)
  }
}

const columns: TableColumn<Automation>[] = [
  { accessorKey: 'name', header: 'Nome' },
  { id: 'trigger', header: 'Gatilho' },
  { id: 'company', header: 'Empresa' },
  { id: 'active', header: 'Ativa' },
  { id: 'last_run', header: 'Última execução' },
  { accessorKey: 'updated_at', header: 'Atualizada em' },
  { id: 'actions', header: '', meta: { class: { td: 'w-px' } } },
]
</script>

<template>
  <AppPage title="Automações">
    <template #actions>
      <UButton v-if="auth.can('automations', 'create')" label="Nova automação" icon="i-lucide-plus" @click="create" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="columns" :loading="loading" empty="Nenhuma automação"
              :ui="{ th: 'px-2 py-2', td: 'px-2 py-1.5' }" @select="(_: Event, row: any) => navigateTo(`/automations/${row.original.id}`)">
        <template #name-cell="{ row }">
          <div class="min-w-0">
            <p class="font-medium text-highlighted">{{ row.original.name }}</p>
            <p v-if="row.original.description" class="line-clamp-1 text-xs text-muted">{{ row.original.description }}</p>
          </div>
        </template>
        <template #trigger-cell="{ row }">
          <UBadge :label="triggerLabel(row.original.trigger)" color="neutral" variant="subtle" />
        </template>
        <template #company-cell="{ row }">{{ companyName(row.original.company_id) }}</template>
        <template #active-cell="{ row }">
          <USwitch :model-value="row.original.active" :disabled="!auth.can('automations', 'change')"
                   @click.stop @update:model-value="toggle(row.original, $event)" />
        </template>
        <template #last_run-cell="{ row }">
          <div v-if="row.original.last_run_status" class="flex items-center gap-2 whitespace-nowrap">
            <UBadge :label="RUN_STATUS[row.original.last_run_status]?.label ?? row.original.last_run_status" :color="RUN_STATUS[row.original.last_run_status]?.color" variant="subtle" size="sm" />
            <span class="text-xs text-muted">{{ formatDateTime(row.original.last_run_at!) }}</span>
          </div>
          <span v-else class="text-xs text-muted">—</span>
        </template>
        <template #updated_at-cell="{ row }">
          <span class="whitespace-nowrap">{{ formatDateTime(row.original.updated_at) }}</span>
        </template>
        <template #actions-cell="{ row }">
          <div class="flex justify-end" @click.stop>
            <UTooltip text="Editar"><UButton icon="i-lucide-pencil" color="neutral" variant="ghost" size="sm" :to="`/automations/${row.original.id}`" /></UTooltip>
            <UTooltip v-if="auth.can('automations', 'create')" text="Duplicar">
              <UButton icon="i-lucide-copy" color="neutral" variant="ghost" size="sm" @click="duplicate(row.original)" />
            </UTooltip>
            <UTooltip v-if="auth.can('automations', 'delete')" text="Excluir">
              <UButton icon="i-lucide-trash-2" color="error" variant="ghost" size="sm" @click="destroy(row.original)" />
            </UTooltip>
          </div>
        </template>
      </UTable>
    </div>
  </AppPage>
</template>
