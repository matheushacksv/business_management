<script setup lang="ts">
import type { components } from '~/types/api'

// NFs shared with the accountant: list + every file in one ZIP (with notas.csv)
definePageMeta({ layout: 'auth', public: true })
useHead({ meta: [{ name: 'robots', content: 'noindex' }] })

const { api, unwrap, raw, notifyError } = useApi()
const token = String(useRoute().params.token)
const password = ref('')
const loading = ref(false)
const items = ref<components['schemas']['PublicInvoiceOut'][] | null>(null)

async function open() {
  loading.value = true
  try {
    items.value = await unwrap(api.POST('/api/public/invoices/{token}', { params: { path: { token } }, body: { password: password.value } }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}

const downloading = ref(false)
async function downloadZip() {
  downloading.value = true
  try {
    const r = await raw(`/api/public/invoices/${token}/zip`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: password.value }),
    })
    const url = URL.createObjectURL(await r.blob())
    Object.assign(document.createElement('a'), { href: url, download: 'notas-fiscais.zip' }).click()
    URL.revokeObjectURL(url)
  } catch (e) {
    notifyError(e)
  } finally {
    downloading.value = false
  }
}
const total = computed(() => (items.value ?? []).reduce((s, i) => s + Number(i.transaction_amount), 0))
</script>

<template>
  <div v-if="items" class="w-full max-w-5xl py-8 flex flex-col gap-4">
    <div class="flex items-center gap-3">
      <h1 class="font-display text-xl font-semibold">Notas fiscais</h1>
      <span class="text-sm text-muted">{{ items.length }} nota(s) · {{ formatMoney(total) }}</span>
      <UButton label="Baixar todas (ZIP)" icon="i-lucide-download" class="ms-auto" :loading="downloading" @click="downloadZip" />
    </div>
    <div class="s-panel overflow-x-auto">
      <table class="w-full text-sm">
        <thead class="text-left text-xs uppercase text-dimmed">
          <tr>
            <th class="p-3">Emissão</th><th class="p-3">Nota</th><th class="p-3">Número</th><th class="p-3">Cliente/Fornecedor</th>
            <th class="p-3">Empresa</th><th class="p-3 text-right">Valor</th><th class="p-3">Arquivos</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-muted">
          <tr v-for="(i, n) in items" :key="n">
            <td class="p-3">{{ i.issue_date ? formatDate(i.issue_date) : 'Pendente' }}</td>
            <td class="p-3">
              <p>{{ LABELS.invoiceKind[i.kind] }}</p>
              <p class="text-xs text-dimmed">{{ i.direction === 'receive' ? 'Entrada' : 'Saída' }}</p>
            </td>
            <td class="p-3">{{ i.number || '—' }}</td>
            <td class="p-3">{{ i.contact_name ?? '—' }}</td>
            <td class="p-3 text-muted">{{ i.company_name }}</td>
            <td class="p-3 text-right tabular">{{ formatMoney(i.transaction_amount) }}</td>
            <td class="p-3 text-xs text-muted">{{ i.files.join(', ') || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
  <form v-else class="s-panel w-full max-w-sm p-6 flex flex-col gap-4" @submit.prevent="open">
    <h1 class="font-display text-xl font-semibold">Notas fiscais</h1>
    <UFormField label="Senha">
      <UInput v-model="password" type="password" autocomplete="off" autofocus class="w-full" />
    </UFormField>
    <UButton type="submit" label="Abrir" block :loading="loading" :disabled="!password" />
  </form>
</template>
