<script setup lang="ts">
import type { components } from '~/types/api'

type Config = components['schemas']['MetaAdsConfigOut']
type Optional = 'company_id' | 'account_id' | 'subgroup_id' | 'contact_id' | 'start_date'
type State = Omit<Config, Optional> & { company_id?: number; account_id?: number; subgroup_id?: number; contact_id?: number; start_date?: string
  access_token: string; saving: boolean; syncing: boolean }

const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('companies', 'subgroups', 'accounts').catch(notifyError)
const toState = (c: Config): State => ({
  ...c, company_id: c.company_id ?? undefined, account_id: c.account_id ?? undefined, subgroup_id: c.subgroup_id ?? undefined,
  contact_id: c.contact_id ?? undefined, start_date: c.start_date ?? undefined, access_token: '', saving: false, syncing: false,
})
const config = ref<State>()

async function load() {
  config.value = toState(await unwrap(api.GET('/api/integrations/meta-ads')))
}
onMounted(() => load().catch(notifyError))

const accounts = computed(() => (lookups.cache.value.accounts ?? [])
  .filter(a => a.company === config.value?.company_id).map(a => ({ label: a.name, value: a.id! })))
const subgroups = computed(() => lookups.options.subgroups.value.filter(o => o.group !== 'transfer'))
watch(() => config.value?.company_id, () => {
  const c = config.value
  if (lookups.cache.value.accounts && c?.account_id && !accounts.value.some(a => a.value === c.account_id)) c.account_id = undefined
})

async function save() {
  const c = config.value
  if (!c) return
  c.saving = true
  try {
    config.value = toState(await unwrap(api.PUT('/api/integrations/meta-ads', {
      body: {
        access_token: c.access_token || null, ad_account_id: c.ad_account_id, company_id: c.company_id ?? null, account_id: c.account_id ?? null,
        subgroup_id: c.subgroup_id ?? null, contact_id: c.contact_id ?? null, tax_rate: String(c.tax_rate), start_date: c.start_date || null,
      },
    })))
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    c.saving = false
  }
}

async function sync() {
  const c = config.value
  if (!c) return
  c.syncing = true
  try {
    const { created } = await unwrap(api.POST('/api/integrations/meta-ads/sync'))
    notifySuccess(`${created} cobrança(s) lançada(s)`)
  } catch (e) {
    notifyError(e)
  } finally {
    await load().catch(notifyError)
  }
}
</script>

<template>
  <SPanel v-if="config" title="Meta Ads">
    <div class="grid gap-4 md:grid-cols-2">
      <UFormField label="Token de acesso">
        <UInput v-model="config.access_token" type="password" autocomplete="off" :placeholder="config.has_token ? '••••••••' : ''" class="w-full" />
      </UFormField>
      <UFormField label="Conta de anúncios">
        <UInput v-model="config.ad_account_id" placeholder="act_1234567890" class="w-full" />
      </UFormField>
      <UFormField label="Empresa">
        <USelect v-model="config.company_id" :items="lookups.options.companies.value" class="w-full" />
      </UFormField>
      <UFormField label="Conta">
        <USelect v-model="config.account_id" :items="accounts" class="w-full" />
      </UFormField>
      <UFormField label="Subgrupo">
        <USelectMenu v-model="config.subgroup_id" :items="subgroups" value-key="value" class="w-full" />
      </UFormField>
      <UFormField label="Contato">
        <AppContactSelect v-model="config.contact_id" :initial-label="config.contact_name" />
      </UFormField>
      <UFormField label="Imposto (%)">
        <UInput v-model="config.tax_rate" type="number" step="0.01" min="0" max="99.99" class="w-full" />
      </UFormField>
      <UFormField label="Lançar cobranças a partir de">
        <UInput v-model="config.start_date" type="date" class="w-full" />
      </UFormField>
    </div>
    <div class="mt-4 flex flex-wrap items-center gap-3">
      <UButton label="Salvar" icon="i-lucide-check" :loading="config.saving" @click="save" />
      <UButton label="Sincronizar agora" icon="i-lucide-refresh-cw" color="neutral" variant="outline" :loading="config.syncing" @click="sync" />
      <span v-if="config.last_sync_at" class="text-sm text-muted">Última sincronização: {{ formatDateTime(config.last_sync_at) }}</span>
    </div>
    <p v-if="config.last_error" class="mt-3 text-sm text-error">{{ config.last_error }}</p>
  </SPanel>
</template>
