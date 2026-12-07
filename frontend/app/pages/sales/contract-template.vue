<script setup lang="ts">
definePageMeta({ permission: ['sales', 'view'] })
const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()

const html = ref('')
const placeholders = ref<string[]>([])
const saving = ref(false)
const canChange = computed(() => auth.can('sales', 'change'))

onMounted(async () => {
  try {
    const template = await unwrap(api.GET('/api/contract-template'))
    html.value = template.html
    placeholders.value = template.placeholders ?? []
  } catch (e) {
    notifyError(e)
  }
})

async function save() {
  saving.value = true
  try {
    await unwrap(api.PUT('/api/contract-template', { body: { html: html.value } }))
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
    <div class="s-panel space-y-3 p-4">
      <UFormField label="Modelo de contrato">
        <UTextarea v-model="html" :rows="28" :disabled="!canChange" class="w-full" :ui="{ base: 'font-mono text-xs' }" />
      </UFormField>
      <div class="flex flex-wrap gap-1.5">
        <UBadge v-for="name in placeholders" :key="name" :label="`{{${name}}}`" color="neutral" variant="subtle" class="font-mono" />
      </div>
      <UButton v-if="canChange" label="Salvar" icon="i-lucide-check" :loading="saving" @click="save" />
    </div>
  </AppPage>
</template>
