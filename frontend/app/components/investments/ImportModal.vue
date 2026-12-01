<script setup lang="ts">
import type { components } from '~/types/api'

// C6 Bank "Extrato de Aplicações" PDFs (one or many): investments, applications, redemptions and balances
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ imported: [] }>()
const { raw, notifyError } = useApi()

const files = ref<File[]>([])
const loading = ref(false)
const results = ref<components['schemas']['StatementImportOut'][] | null>(null)
watch(open, (v) => { if (v) { files.value = []; results.value = null } })

async function submit() {
  loading.value = true
  try {
    const form = new FormData()
    for (const f of files.value) form.append('files', f)
    results.value = await (await raw('/api/investment/import', { method: 'POST', body: form })).json()
    emit('imported')
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Importar extrato de investimentos" :ui="{ content: 'sm:max-w-2xl' }">
    <template #body>
      <ul v-if="results" class="flex flex-col gap-3 text-sm">
        <li v-for="r in results" :key="r.file" class="rounded-lg p-3 ring ring-default">
          <p class="font-medium text-highlighted">{{ r.file }}<span v-if="r.company" class="text-muted"> · {{ r.company }}</span></p>
          <p v-if="r.error" class="mt-1 text-error">{{ r.error }}</p>
          <div v-for="t in r.titles" :key="t.investment_id" class="mt-1 flex items-center gap-2">
            <UBadge :label="t.created ? 'Novo' : 'Atualizado'" :color="t.created ? 'primary' : 'neutral'" variant="subtle" size="sm" />
            <span class="min-w-0 flex-1 truncate">{{ t.title }}</span>
            <span class="text-dimmed">{{ t.movements }} novas · {{ t.matched }} já existiam</span>
            <span class="tabular">{{ formatMoney(t.balance) }}</span>
            <p v-if="t.warning" class="w-full text-xs text-warning">{{ t.warning }}</p>
          </div>
        </li>
      </ul>
      <UFileUpload v-else v-model="files" multiple accept="application/pdf" label="Extratos em PDF" class="min-h-40 w-full" />
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton :label="results ? 'Fechar' : 'Cancelar'" color="neutral" variant="ghost" @click="open = false" />
        <UButton v-if="!results" label="Importar" :loading="loading" :disabled="!files.length" @click="submit" />
      </div>
    </template>
  </UModal>
</template>
