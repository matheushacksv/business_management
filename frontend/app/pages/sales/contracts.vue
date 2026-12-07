<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Row = components['schemas']['ContractListOut']
definePageMeta({ permission: ['sales', 'view'] })
const { api, unwrap, download, notifyError } = useApi()
const lookups = useLookups()
lookups.ensure('companies').catch(notifyError)
const UBadge = resolveComponent('UBadge')
const UButton = resolveComponent('UButton')

const STATUS = {
  draft: { label: 'Rascunho', color: 'neutral' },
  pending: { label: 'Aguardando assinatura', color: 'warning' },
  signed: { label: 'Assinado', color: 'success' },
  refused: { label: 'Recusado', color: 'error' },
  revoked: { label: 'Revogado', color: 'neutral' },
} as const
const statusOptions = Object.entries(STATUS).map(([value, { label }]) => ({ value, label }))

const filters = reactive({ search: '', company_id: [] as number[], status: [] as string[] })
const page = ref(1)
const items = ref<Row[]>([])
const count = ref(0)
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    const query: Record<string, unknown> = { page: page.value }
    for (const [k, v] of Object.entries(filters)) if (Array.isArray(v) ? v.length : v) query[k] = v
    const data = await unwrap(api.GET('/api/contract', { params: { query: query as any } }))
    items.value = data.items
    count.value = data.count
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
let timer: ReturnType<typeof setTimeout> | undefined
watch(filters, () => { clearTimeout(timer); timer = setTimeout(() => (page.value === 1 ? load() : (page.value = 1)), 300) }, { deep: true })
watch(page, load)
onMounted(load)

// Signed: the file kept on ZapSign (the tab opens on the click, a window.open after an await is blocked); otherwise the draft
async function pdf(row: Row) {
  if (row.status !== 'signed') return download(`/api/sale/${row.sale_id}/contract/pdf`, 'contrato.pdf').catch(notifyError)
  const tab = window.open('', '_blank')
  try {
    tab!.location.href = (await unwrap(api.GET('/api/sale/{sale_id}/contract/signature/file', { params: { path: { sale_id: row.sale_id } } }))).url
  } catch (e) {
    tab?.close()
    notifyError(e)
  }
}

const selected = ref<number | null>(null)
const drawerOpen = ref(false)
const open = (row: Row) => { selected.value = row.sale_id; drawerOpen.value = true }

const columns: TableColumn<Row>[] = [
  { accessorKey: 'contact_name', header: 'Cliente', cell: ({ row }) => h('span', { class: 'text-highlighted' }, row.original.contact_name ?? '—') },
  { accessorKey: 'sale_date', header: 'Venda', cell: ({ row }) => formatDate(row.original.sale_date) },
  { accessorKey: 'company_name', header: 'Empresa' },
  { accessorKey: 'template_name', header: 'Modelo', cell: ({ row }) => row.original.template_name ?? '—' },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => h(UBadge, { ...STATUS[row.original.status], variant: 'subtle' }) },
  { accessorKey: 'generated_at', header: 'Gerado em', cell: ({ row }) => formatDate(row.original.generated_at) },
  { accessorKey: 'signed_at', header: 'Assinado em', cell: ({ row }) => (row.original.signed_at ? formatDate(row.original.signed_at) : '—') },
  {
    id: 'actions',
    cell: ({ row }) => h('div', { class: 'flex justify-end gap-1' }, [
      h(UButton, { icon: 'i-lucide-download', color: 'neutral', variant: 'ghost', size: 'xs', 'aria-label': 'Baixar PDF', onClick: (e: Event) => { e.stopPropagation(); pdf(row.original) } }),
      h(UButton, { icon: 'i-lucide-external-link', color: 'neutral', variant: 'ghost', size: 'xs', 'aria-label': 'Abrir venda', onClick: (e: Event) => { e.stopPropagation(); open(row.original) } }),
    ]),
  },
]
</script>

<template>
  <AppPage title="Catálogo" tabs="catalog">
    <template #toolbar>
      <UInput v-model="filters.search" icon="i-lucide-search" placeholder="Cliente" class="w-64" />
      <USelectMenu v-model="filters.company_id" :items="lookups.options.companies.value" value-key="value" multiple placeholder="Empresas" class="w-44" />
      <USelectMenu v-model="filters.status" :items="statusOptions" value-key="value" multiple placeholder="Status" class="w-48" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="columns" :loading="loading" sticky empty="Nenhum contrato encontrado" class="max-h-[calc(100dvh-16rem)]"
              @select="(_: Event, row: any) => open(row.original)" />
    </div>
    <div class="flex items-center justify-between text-sm text-muted">
      <span>{{ count.toLocaleString('pt-BR') }} contrato(s)</span>
      <UPagination v-if="count > 50" v-model:page="page" :total="count" :items-per-page="50" />
    </div>

    <SalesDrawer v-model:open="drawerOpen" :sale-id="selected" initial-tab="contract" @changed="load" />
  </AppPage>
</template>
