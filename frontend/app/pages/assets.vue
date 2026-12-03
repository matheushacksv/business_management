<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Asset = components['schemas']['AssetOut']
type Facets = components['schemas']['AssetFacetsOut']
definePageMeta({ permission: ['assets', 'view'] })

const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('salespeople').catch(notifyError)
const UBadge = resolveComponent('UBadge')
const UButton = resolveComponent('UButton')

const filters = reactive({
  q: '', category: '' as string | undefined, responsible_id: '' as string | undefined,
  location: '' as string | undefined, status: '' as string | undefined,
})
useQueryFilters(filters)
const responsibleItems = computed(() => lookups.options.salespeople.value.map(item => ({ ...item, value: String(item.value) })))
const facets = ref<Facets>({ categories: [], locations: [] })
const items = ref<Asset[]>([])
const count = ref(0)
const total = ref('0')
const page = ref(1)
const loading = ref(false)
const PAGE_SIZE = 100

function filterQuery() {
  const query: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(filters)) if (value) query[key] = value
  return query
}

async function load() {
  loading.value = true
  try {
    const query = { page: page.value, ...filterQuery() }
    const [data, summary] = await Promise.all([
      unwrap(api.GET('/api/assets', { params: { query: query as any } })),
      unwrap(api.GET('/api/assets/summary', { params: { query: filterQuery() as any } })),
    ])
    items.value = data.items
    count.value = summary.count
    total.value = summary.total
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}

async function loadFacets() {
  try {
    facets.value = await unwrap(api.GET('/api/assets/facets'))
  } catch (e) {
    notifyError(e)
  }
}

let timer: ReturnType<typeof setTimeout> | undefined
watch(filters, () => {
  clearTimeout(timer)
  timer = setTimeout(() => (page.value === 1 ? load() : (page.value = 1)), 300)
}, { deep: true })
watch(page, load)
onMounted(() => {
  load()
  loadFacets()
})

const formOpen = ref(false)
const importOpen = ref(false)
const editing = ref<Asset | null>(null)
function openCreate() {
  editing.value = null
  formOpen.value = true
}
function openEdit(asset: Asset) {
  if (!auth.can('assets', 'change')) return
  editing.value = asset
  formOpen.value = true
}
async function afterChange() {
  await Promise.all([load(), loadFacets()])
}
async function destroy(asset: Asset) {
  if (!await confirm({ title: `Excluir ${asset.code}?` })) return
  try {
    await unwrap(api.DELETE('/api/assets/{asset_id}', { params: { path: { asset_id: asset.id! } } }))
    notifySuccess('Item excluído')
    await afterChange()
  } catch (e) {
    notifyError(e)
  }
}

const statusColors = { active: 'success', inactive: 'neutral', discarded: 'error' } as const
const nowrap = 'whitespace-nowrap'
const baseColumns: TableColumn<Asset>[] = [
  { accessorKey: 'code', header: 'Código', cell: ({ row }) => h('span', { class: `font-medium text-highlighted ${nowrap}` }, row.original.code) },
  { accessorKey: 'name', header: 'Item', cell: ({ row }) => h('div', { class: 'min-w-40' }, [
    h('p', { class: 'font-medium text-highlighted' }, row.original.name),
    row.original.model && h('p', { class: 'text-xs text-muted' }, row.original.model),
    row.original.notes && h('p', { class: 'line-clamp-2 text-xs text-dimmed', title: row.original.notes }, row.original.notes),
  ]) },
  { accessorKey: 'category', header: 'Categoria', cell: ({ row }) => row.original.category || '—' },
  { id: 'responsibles', header: 'Responsável', cell: ({ row }) => row.original.responsibles.length
    ? h('span', { class: 'text-xs' }, row.original.responsibles.map(person => person.name).join(', ')) : '—' },
  { accessorKey: 'location', header: 'Localização', cell: ({ row }) => row.original.location || '—' },
  { accessorKey: 'purchase_date', header: 'Compra', cell: ({ row }) => h('span', { class: nowrap }, formatDate(row.original.purchase_date)) },
  { accessorKey: 'value', header: () => h('span', { class: 'block text-right' }, 'Valor'),
    cell: ({ row }) => h('span', { class: `block text-right tabular ${nowrap}` }, formatMoney(row.original.value)) },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => h(UBadge, {
    label: LABELS.assetStatus[row.original.status] ?? row.original.status,
    color: statusColors[row.original.status as keyof typeof statusColors] ?? 'neutral', variant: 'subtle', size: 'sm',
  }) },
]
const columns = computed<TableColumn<Asset>[]>(() => {
  if (!auth.can('assets', 'change') && !auth.can('assets', 'delete')) return baseColumns
  return [...baseColumns, {
    id: 'actions', header: '', meta: { class: { td: 'w-px' } },
    cell: ({ row }) => h('div', { class: 'flex justify-end' }, [
      auth.can('assets', 'change') ? h(UButton, {
        icon: 'i-lucide-pencil', color: 'neutral', variant: 'ghost', size: 'sm', 'aria-label': 'Editar',
        onClick: (event: Event) => { event.stopPropagation(); openEdit(row.original) },
      }) : null,
      auth.can('assets', 'delete') ? h(UButton, {
        icon: 'i-lucide-trash-2', color: 'error', variant: 'ghost', size: 'sm', 'aria-label': 'Excluir',
        onClick: (event: Event) => { event.stopPropagation(); destroy(row.original) },
      }) : null,
    ]),
  }]
})
</script>

<template>
  <AppPage title="Patrimônio">
    <template #actions>
      <UButton v-if="auth.can('assets', 'create')" label="Importar" icon="i-lucide-file-up" color="neutral"
               variant="outline" @click="importOpen = true" />
      <UButton v-if="auth.can('assets', 'create')" label="Novo item" icon="i-lucide-plus" class="rounded-full" @click="openCreate" />
    </template>
    <template #toolbar>
      <UInput v-model="filters.q" icon="i-lucide-search" placeholder="Buscar" class="w-56" />
      <USelect v-model="filters.category" :items="facets.categories" clear placeholder="Categoria" class="w-40" />
      <USelect v-model="filters.responsible_id" :items="responsibleItems" clear placeholder="Responsável" class="w-44" />
      <USelect v-model="filters.location" :items="facets.locations" clear placeholder="Localização" class="w-40" />
      <USelect v-model="filters.status" :items="ASSET_STATUS_OPTIONS" clear placeholder="Status" class="w-36" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="columns" :loading="loading" sticky empty="Nenhum item encontrado"
              :ui="{ th: 'px-2 py-2', td: 'px-2 py-1.5 whitespace-normal align-top' }"
              class="max-h-[calc(100dvh-16rem)]" @select="(_: Event, row: any) => openEdit(row.original)" />
    </div>
    <div class="flex items-center justify-between text-sm text-muted">
      <span>{{ count.toLocaleString('pt-BR') }} item(s) · {{ formatMoney(total) }}</span>
      <UPagination v-if="count > PAGE_SIZE" v-model:page="page" :total="count" :items-per-page="PAGE_SIZE" />
    </div>

    <AssetsFormModal v-model:open="formOpen" :asset="editing" :categories="facets.categories" :locations="facets.locations"
                     @saved="afterChange" />
    <AssetsImportModal v-model:open="importOpen" @imported="afterChange" />
  </AppPage>
</template>
