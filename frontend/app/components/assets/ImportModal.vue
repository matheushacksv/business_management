<script setup lang="ts">
import type { components } from '~/types/api'

type Result = components['schemas']['AssetImportOut']
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ imported: [] }>()
const { raw, notifyError } = useApi()
const file = ref<File | null>(null)
const result = ref<Result | null>(null)
const loading = ref(false)

watch(open, (value) => {
  if (value) {
    file.value = null
    result.value = null
  }
})

async function submit() {
  if (!file.value) return
  loading.value = true
  try {
    const form = new FormData()
    form.append('file', file.value)
    result.value = await (await raw('/api/assets/import', { method: 'POST', body: form })).json()
    emit('imported')
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Importar patrimônio" :ui="{ content: 'sm:max-w-2xl' }">
    <template #body>
      <div v-if="result" class="flex flex-col gap-4 text-sm">
        <div class="flex gap-2">
          <UBadge :label="`${result.created} criado(s)`" color="success" variant="subtle" />
          <UBadge :label="`${result.updated} atualizado(s)`" color="neutral" variant="subtle" />
        </div>
        <div v-if="result.warnings.length">
          <p class="mb-1 font-medium text-warning">Avisos</p>
          <ul class="space-y-1 text-muted">
            <li v-for="item in result.warnings" :key="`w${item.row}-${item.message}`">Linha {{ item.row }}: {{ item.message }}</li>
          </ul>
        </div>
        <div v-if="result.errors.length">
          <p class="mb-1 font-medium text-error">Erros</p>
          <ul class="space-y-1 text-muted">
            <li v-for="item in result.errors" :key="`e${item.row}-${item.message}`">Linha {{ item.row }}: {{ item.message }}</li>
          </ul>
        </div>
      </div>
      <UFileUpload v-else v-model="file" accept=".xlsx,.csv" label="Arquivo .xlsx ou .csv" class="min-h-40 w-full" />
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton :label="result ? 'Fechar' : 'Cancelar'" color="neutral" variant="ghost" @click="open = false" />
        <UButton v-if="!result" label="Importar" :loading="loading" :disabled="!file" @click="submit" />
      </div>
    </template>
  </UModal>
</template>
