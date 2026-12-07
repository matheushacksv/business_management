<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Template = components['schemas']['ContractTemplateListOut']
definePageMeta({ permission: ['sales', 'view'] })
const { api, unwrap, raw, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('companies').catch(notifyError)
const UBadge = resolveComponent('UBadge')
const UButton = resolveComponent('UButton')

const items = ref<Template[]>([])
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/contract-template'))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)

const canCreate = computed(() => auth.can('sales', 'create'))
const canChange = computed(() => auth.can('sales', 'change'))
const canDelete = computed(() => auth.can('sales', 'delete'))

async function act(call: () => Promise<unknown>, done?: string) {
  try {
    await call()
    if (done) notifySuccess(done)
    await load()
  } catch (e) {
    notifyError(e)
  }
}
const setDefault = (t: Template) => act(() => unwrap(api.PATCH('/api/contract-template/{template_id}', { params: { path: { template_id: t.id } }, body: { is_default: true } })), 'Modelo padrão atualizado')
const duplicate = (t: Template) => act(() => unwrap(api.POST('/api/contract-template/{template_id}/duplicate', { params: { path: { template_id: t.id } } })), 'Modelo duplicado')
async function remove(t: Template) {
  if (!await confirm({ title: `Excluir ${t.name}?`, confirmLabel: 'Excluir' })) return
  await act(() => unwrap(api.DELETE('/api/contract-template/{template_id}', { params: { path: { template_id: t.id } } })))
}

const columns: TableColumn<Template>[] = [
  { accessorKey: 'name', header: 'Modelo', cell: ({ row }) => h('span', { class: 'text-highlighted' }, row.original.name) },
  { accessorKey: 'company_name', header: 'Empresa' },
  { accessorKey: 'is_default', header: 'Padrão', cell: ({ row }) => (row.original.is_default ? h(UBadge, { label: 'Padrão', color: 'success', variant: 'subtle' }) : '') },
  { accessorKey: 'updated_at', header: 'Atualizado em', cell: ({ row }) => formatDate(row.original.updated_at) },
  {
    id: 'actions',
    cell: ({ row }) => h('div', { class: 'flex justify-end gap-1' }, [
      h(UButton, { icon: 'i-lucide-pencil', color: 'neutral', variant: 'ghost', size: 'xs', 'aria-label': 'Editar', onClick: () => navigateTo(`/sales/contract-templates/${row.original.id}`) }),
      canChange.value && !row.original.is_default && h(UButton, { icon: 'i-lucide-star', color: 'neutral', variant: 'ghost', size: 'xs', 'aria-label': 'Tornar padrão', onClick: () => setDefault(row.original) }),
      canCreate.value && h(UButton, { icon: 'i-lucide-copy', color: 'neutral', variant: 'ghost', size: 'xs', 'aria-label': 'Duplicar', onClick: () => duplicate(row.original) }),
      canDelete.value && h(UButton, { icon: 'i-lucide-trash-2', color: 'error', variant: 'ghost', size: 'xs', 'aria-label': 'Excluir', onClick: () => remove(row.original) }),
    ]),
  },
]

// New (blank) and import (.docx): both need the company
const modal = ref<'new' | 'import' | null>(null)
const form = reactive({ name: '', company_id: undefined as number | undefined })
const file = ref<File | null>(null)
const saving = ref(false)
const open = computed({ get: () => modal.value !== null, set: (v) => { if (!v) modal.value = null } })
function show(kind: 'new' | 'import') {
  Object.assign(form, { name: '', company_id: lookups.options.companies.value[0]?.value })
  file.value = null
  modal.value = kind
}
async function submit() {
  if (!form.company_id || (modal.value === 'new' ? !form.name.trim() : !file.value)) return notifyError('Preencha os campos.', 'Dados incompletos')
  saving.value = true
  try {
    let created: Template
    if (modal.value === 'new') {
      created = await unwrap(api.POST('/api/contract-template', { body: { name: form.name, company_id: form.company_id, html: '', is_default: false } }))
    } else {
      const body = new FormData()
      body.append('company_id', String(form.company_id))
      body.append('file', file.value!)
      created = await (await raw('/api/contract-template/import', { method: 'POST', body })).json()
    }
    modal.value = null
    await navigateTo(`/sales/contract-templates/${created.id}`)
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppPage title="Catálogo" tabs="catalog">
    <template v-if="canCreate" #actions>
      <UButton label="Importar .docx" icon="i-lucide-file-up" color="neutral" variant="outline" class="rounded-full" @click="show('import')" />
      <UButton label="Novo modelo" icon="i-lucide-plus" class="rounded-full" @click="show('new')" />
    </template>
    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="columns" :loading="loading" empty="Nenhum modelo cadastrado" />
    </div>

    <UModal v-model:open="open" :title="modal === 'import' ? 'Importar .docx' : 'Novo modelo'">
      <template #body>
        <form class="space-y-3" @submit.prevent="submit">
          <UFormField v-if="modal === 'new'" label="Nome"><UInput v-model="form.name" class="w-full" autofocus /></UFormField>
          <UFormField label="Empresa">
            <USelectMenu v-model="form.company_id" :items="lookups.options.companies.value" value-key="value" class="w-full" />
          </UFormField>
          <UFileUpload v-if="modal === 'import'" v-model="file" accept=".docx" label="Solte o arquivo ou clique para enviar" icon="i-lucide-upload" class="min-h-28 w-full" />
          <div class="flex justify-end gap-2">
            <UButton label="Cancelar" color="neutral" variant="outline" @click="modal = null" />
            <UButton type="submit" :label="modal === 'import' ? 'Importar' : 'Criar'" :loading="saving" />
          </div>
        </form>
      </template>
    </UModal>
  </AppPage>
</template>
