<script setup lang="ts">
import type { components } from '~/types/api'

type Template = components['schemas']['ContractTemplateOut']
definePageMeta({ permission: ['sales', 'view'] })
const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const id = Number(useRoute().params.id)

const template = ref<Template | null>(null)
const name = ref('')
const html = ref('')
const keys = ref<string[]>([])
const saving = ref(false)
const canChange = computed(() => auth.can('sales', 'change'))

onMounted(async () => {
  try {
    const [loaded, list] = await Promise.all([
      unwrap(api.GET('/api/contract-template/{template_id}', { params: { path: { template_id: id } } })),
      unwrap(api.GET('/api/contract-key')),
    ])
    template.value = loaded
    name.value = loaded.name
    html.value = loaded.html
    keys.value = list
  } catch (e) {
    notifyError(e)
  }
})

async function save() {
  saving.value = true
  try {
    await unwrap(api.PATCH('/api/contract-template/{template_id}', { params: { path: { template_id: id } }, body: { name: name.value, html: html.value } }))
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppPage title="Catálogo" tabs="catalog">
    <template #actions>
      <UButton label="Voltar" icon="i-lucide-arrow-left" color="neutral" variant="outline" class="rounded-full" to="/sales/contract-templates" />
      <UButton v-if="canChange && template" label="Salvar" icon="i-lucide-check" class="rounded-full" :loading="saving" @click="save" />
    </template>
    <div v-if="template" class="space-y-3">
      <UFormField label="Nome" class="max-w-md"><UInput v-model="name" :disabled="!canChange" class="w-full" /></UFormField>
      <SalesContractEditor v-model="html" :keys="keys" :disabled="!canChange" />
    </div>
  </AppPage>
</template>
