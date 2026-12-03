<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Presentation = components['schemas']['PresentationListOut']
definePageMeta({ permission: ['proposals', 'view'] })

const { api, unwrap, raw, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const UButton = resolveComponent('UButton')

const items = ref<Presentation[]>([])
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    items.value = await unwrap(api.GET('/api/proposals'))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)

// Static page outside the Nuxt router (public/proposals/view.html)
function present(item: Presentation) {
  window.open(`/proposals/view.html?id=${item.id}`, '_blank')
}

async function duplicate(item: Presentation) {
  try {
    await unwrap(api.POST('/api/proposals/{presentation_id}/duplicate', { params: { path: { presentation_id: item.id } } }))
    notifySuccess('Proposta duplicada')
    await load()
  } catch (e) {
    notifyError(e)
  }
}

async function destroy(item: Presentation) {
  if (!await confirm({ title: `Excluir ${item.title}?` })) return
  try {
    await unwrap(api.DELETE('/api/proposals/{presentation_id}', { params: { path: { presentation_id: item.id } } }))
    notifySuccess('Proposta excluída')
    await load()
  } catch (e) {
    notifyError(e)
  }
}

const renameOpen = ref(false)
const renaming = ref<Presentation | null>(null)
const title = ref('')
function openRename(item: Presentation) {
  renaming.value = item
  title.value = item.title
  renameOpen.value = true
}
async function rename() {
  if (!renaming.value || !title.value.trim()) return
  try {
    await unwrap(api.PUT('/api/proposals/{presentation_id}', {
      params: { path: { presentation_id: renaming.value.id } }, body: { title: title.value.trim() },
    }))
    renameOpen.value = false
    await load()
  } catch (e) {
    notifyError(e)
  }
}

const importOpen = ref(false)
const file = ref<File | null>(null)
const importing = ref(false)
watch(importOpen, (value) => { if (value) file.value = null })
async function submitImport() {
  if (!file.value) return
  importing.value = true
  try {
    const form = new FormData()
    form.append('file', file.value)
    await raw('/api/proposals/import', { method: 'POST', body: form })
    importOpen.value = false
    notifySuccess('Proposta importada')
    await load()
  } catch (e) {
    notifyError(e)
  } finally {
    importing.value = false
  }
}

function action(icon: string, label: string, onClick: () => void, color: 'neutral' | 'error' = 'neutral') {
  return h(UButton, {
    icon, color, variant: 'ghost', size: 'sm', 'aria-label': label, title: label,
    onClick: (event: Event) => { event.stopPropagation(); onClick() },
  })
}
const columns = computed<TableColumn<Presentation>[]>(() => [
  { accessorKey: 'title', header: 'Título', cell: ({ row }) => h('span', { class: 'font-medium text-highlighted' }, row.original.title) },
  { accessorKey: 'updated_at', header: 'Atualizada em', cell: ({ row }) => h('span', { class: 'whitespace-nowrap' }, formatDateTime(row.original.updated_at)) },
  {
    id: 'actions', header: '', meta: { class: { td: 'w-px' } },
    cell: ({ row }) => h('div', { class: 'flex justify-end' }, [
      action('i-lucide-presentation', 'Apresentar', () => present(row.original)),
      auth.can('proposals', 'create') && action('i-lucide-copy', 'Duplicar', () => duplicate(row.original)),
      auth.can('proposals', 'change') && action('i-lucide-pencil', 'Renomear', () => openRename(row.original)),
      auth.can('proposals', 'delete') && action('i-lucide-trash-2', 'Excluir', () => destroy(row.original), 'error'),
    ]),
  },
])
</script>

<template>
  <AppPage title="Propostas">
    <template #actions>
      <UButton v-if="auth.can('proposals', 'create')" label="Importar HTML" icon="i-lucide-file-up" color="neutral"
               variant="outline" @click="importOpen = true" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="items" :columns="columns" :loading="loading" empty="Nenhuma proposta"
              :ui="{ th: 'px-2 py-2', td: 'px-2 py-1.5' }" @select="(_: Event, row: any) => present(row.original)" />
    </div>

    <UModal v-model:open="renameOpen" title="Renomear proposta">
      <template #body>
        <UForm :state="{ title }" @submit="rename">
          <UFormField label="Título" name="title" required>
            <UInput v-model="title" class="w-full" maxlength="120" autofocus />
          </UFormField>
        </UForm>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="renameOpen = false" />
          <UButton label="Salvar" :disabled="!title.trim()" @click="rename" />
        </div>
      </template>
    </UModal>

    <UModal v-model:open="importOpen" title="Importar HTML" :ui="{ content: 'sm:max-w-2xl' }">
      <template #body>
        <UFileUpload v-model="file" accept=".html" label="Arquivo .html" class="min-h-40 w-full" />
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="importOpen = false" />
          <UButton label="Importar" :loading="importing" :disabled="!file" @click="submitImport" />
        </div>
      </template>
    </UModal>
  </AppPage>
</template>
