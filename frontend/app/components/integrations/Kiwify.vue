<script setup lang="ts">
import type { components } from '~/types/api'

type Config = components['schemas']['KiwifyConfigOut']
type IdField = 'user_id' | 'company_id' | 'account_id' | 'revenue_subgroup_id' | 'fee_subgroup_id' | 'fee_contact_id' | 'product_id' | 'plan_id'
type State = Omit<Config, IdField> & { [K in IdField]?: number } & { token: string; saving: boolean }

const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('users', 'companies', 'accounts', 'subgroups', 'products', 'plans').catch(notifyError)

const toState = (c: Config): State => ({
  ...c, user_id: c.user_id ?? undefined, company_id: c.company_id ?? undefined, account_id: c.account_id ?? undefined,
  revenue_subgroup_id: c.revenue_subgroup_id ?? undefined, fee_subgroup_id: c.fee_subgroup_id ?? undefined,
  fee_contact_id: c.fee_contact_id ?? undefined, product_id: c.product_id ?? undefined, plan_id: c.plan_id ?? undefined,
  token: '', saving: false,
})
const config = ref<State>()
async function load() {
  config.value = toState(await unwrap(api.GET('/api/integrations/kiwify')))
}
onMounted(() => load().catch(notifyError))

const users = computed(() => (lookups.cache.value.users ?? []).filter(u => u.is_active)
  .map(u => ({ label: u.name || u.email, value: u.id! })))
const accounts = computed(() => (lookups.cache.value.accounts ?? [])
  .filter(a => a.company === config.value?.company_id).map(a => ({ label: a.name, value: a.id! })))
const revenueSubgroups = computed(() => (lookups.cache.value.subgroups ?? [])
  .filter(s => INFLOW_GROUPS.includes(s.group))
  .map(s => ({ label: s.name, value: s.id!, description: lookups.groupLabel(s.group) })))
const feeSubgroups = computed(() => (lookups.cache.value.subgroups ?? [])
  .filter(s => !INFLOW_GROUPS.includes(s.group) && s.group !== 'transfer')
  .map(s => ({ label: s.name, value: s.id!, description: lookups.groupLabel(s.group) })))
watch(() => config.value?.company_id, () => {
  const c = config.value
  if (lookups.cache.value.accounts && c?.account_id && !accounts.value.some(a => a.value === c.account_id)) c.account_id = undefined
})

async function save() {
  const c = config.value
  if (!c) return
  c.saving = true
  try {
    config.value = toState(await unwrap(api.PUT('/api/integrations/kiwify', {
      body: {
        token: c.token || null, user_id: c.user_id ?? null, company_id: c.company_id ?? null,
        account_id: c.account_id ?? null, revenue_subgroup_id: c.revenue_subgroup_id ?? null,
        fee_subgroup_id: c.fee_subgroup_id ?? null, fee_contact_id: c.fee_contact_id ?? null,
        product_id: c.product_id ?? null, plan_id: c.plan_id ?? null,
      },
    })))
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    c.saving = false
  }
}

async function copyWebhook() {
  if (!config.value) return
  await navigator.clipboard.writeText(config.value.webhook_url)
  notifySuccess('URL copiado')
}
</script>

<template>
  <SPanel v-if="config" title="Kiwify">
    <div class="grid gap-4 md:grid-cols-2">
      <UFormField label="URL do webhook" class="md:col-span-2">
        <UInput :model-value="config.webhook_url" readonly class="w-full">
          <template #trailing>
            <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar URL" @click="copyWebhook" />
          </template>
        </UInput>
      </UFormField>
      <UFormField label="Token do webhook" hint="Escreva um novo token para substituir; em branco, o atual é mantido.">
        <UInput v-model="config.token" type="password" autocomplete="off" :placeholder="config.has_token ? 'definido' : ''" class="w-full" />
      </UFormField>
      <UFormField label="Executa como">
        <USelectMenu v-model="config.user_id" :items="users" value-key="value" placeholder="Usuário ativo" clear class="w-full" />
      </UFormField>
      <UFormField label="Empresa">
        <USelectMenu v-model="config.company_id" :items="lookups.options.companies.value" value-key="value" clear class="w-full" />
      </UFormField>
      <UFormField label="Conta Kiwify">
        <USelectMenu v-model="config.account_id" :items="accounts" value-key="value" clear class="w-full" />
      </UFormField>
      <UFormField label="Subgrupo da receita bruta">
        <USelectMenu v-model="config.revenue_subgroup_id" :items="revenueSubgroups" value-key="value" clear class="w-full" />
      </UFormField>
      <UFormField label="Subgrupo da taxa Kiwify">
        <USelectMenu v-model="config.fee_subgroup_id" :items="feeSubgroups" value-key="value" clear class="w-full" />
      </UFormField>
      <UFormField label="Fornecedor da taxa (opcional)">
        <AppContactSelect v-model="config.fee_contact_id" :initial-label="config.fee_contact_name" />
      </UFormField>
      <UFormField label="Produto (opcional)">
        <USelectMenu v-model="config.product_id" :items="lookups.options.products.value" value-key="value" clear class="w-full" />
      </UFormField>
      <UFormField label="Plano">
        <USelectMenu v-model="config.plan_id" :items="lookups.options.plans.value" value-key="value" clear class="w-full" />
      </UFormField>
    </div>
    <p class="mt-4 text-sm text-muted">
      Na Kiwify: Apps → Webhooks → crie com os gatilhos Compra aprovada, Compra reembolsada e Chargeback,
      usando este URL e o token.
    </p>
    <UButton label="Salvar" icon="i-lucide-check" class="mt-4" :loading="config.saving" @click="save" />
  </SPanel>
</template>
