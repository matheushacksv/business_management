<script setup lang="ts">
import { h, resolveComponent } from 'vue'
import type { TableColumn } from '@nuxt/ui'
import type { components } from '~/types/api'

type Event = components['schemas']['EventOut']
definePageMeta({ permission: ['users', 'change'] })

const { api, unwrap, notifyError, notifySuccess } = useApi()
const confirm = useConfirm()
const lookups = useLookups()
lookups.ensure('subgroups').catch(notifyError)
const UBadge = resolveComponent('UBadge')
const UButton = resolveComponent('UButton')

const webhookUrl = computed(() => `${location.origin}/api/webhooks/pipedrive/deal/`)
const copy = (text: string) => navigator.clipboard.writeText(text).then(() => notifySuccess('Copiado'))

// Settings
const config = ref<components['schemas']['PipedriveConfigOut'] | null>(null)
const pipedriveApi = reactive({ company_domain: '', api_token: '' })
const savingPipedriveApi = ref(false)
unwrap(api.GET('/api/integrations/pipedrive')).then((c) => {
  config.value = c
  pipedriveApi.company_domain = c.company_domain
}).catch(notifyError)
const revenueSubgroups = computed(() => (lookups.cache.value.subgroups ?? [])
  .filter(s => INFLOW_GROUPS.includes(s.group))
  .map(s => ({ label: s.name, value: s.id!, description: lookups.groupLabel(s.group) })))
async function saveSubgroup(subgroupId: number | undefined) {
  try {
    config.value = await unwrap(api.PUT('/api/integrations/pipedrive', { body: { subgroup_id: subgroupId ?? null } }))
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  }
}

async function savePipedriveApi() {
  savingPipedriveApi.value = true
  try {
    const updated = await unwrap(api.PUT('/api/integrations/pipedrive', { body: {
      company_domain: pipedriveApi.company_domain,
      api_token: pipedriveApi.api_token || undefined,
    } }))
    config.value = updated
    pipedriveApi.company_domain = updated.company_domain
    pipedriveApi.api_token = ''
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    savingPipedriveApi.value = false
  }
}

// Credentials: shown once; generating again invalidates the previous ones
const creds = reactive({ open: false, username: '', password: '' })
async function generate() {
  if (config.value?.username && !await confirm({
    title: 'Gerar novas credenciais?', confirmLabel: 'Gerar', color: 'warning',
    description: 'As atuais param de funcionar: atualize a automação no Pipedrive.',
  })) return
  try {
    Object.assign(creds, await unwrap(api.POST('/api/integrations/pipedrive/credentials')), { open: true })
    config.value = await unwrap(api.GET('/api/integrations/pipedrive'))
  } catch (e) {
    notifyError(e)
  }
}

const BODY_TEMPLATE = JSON.stringify({
  deal_id: 0, person_id: 0, person_name: '', person_email: '', person_phone: '', client_document: '', client_postal_code: '', client_address_number: '',
  client_address_complement: '', client_district: '', advisor_name: '', advisor_percent: '', scheduler_name: '', scheduler_amount: '', crm: '',
  company_document: '', proposal_value: '', product: '', owner_name: '', installments: '', payment_method: '',
  plan: '', notes: '', signed_date: '', down_payment: '', down_payment_date: '', first_installment_date: '',
}, null, 2)

const TABS = [{ label: 'Pipedrive', value: 'pipedrive' }, { label: 'Kiwify', value: 'kiwify' }, { label: 'Asaas', value: 'asaas' }, { label: 'Bling', value: 'bling' }, { label: 'API4COM', value: 'api4com' }, { label: 'ZapSign', value: 'zapsign' }, { label: 'Meta Ads', value: 'meta-ads' }, { label: 'WhatsApp', value: 'whatsapp' }]
const route = useRoute()
const tab = ref(String(route.query.tab ?? 'pipedrive'))  // ?tab=bling: back from the Bling authorization

// Event log of the current tab
const status = ref<string>()
const page = ref(1)
const events = ref<Event[]>([])
const count = ref(0)
const loading = ref(false)
async function load() {
  loading.value = true
  try {
    const data = await unwrap(api.GET('/api/integrations/events', { params: { query: { source: tab.value, status: status.value, page: page.value } } }))
    events.value = data.items
    count.value = data.count
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch([tab, status], () => { page.value = 1 })
watch([tab, status, page], load, { immediate: true })

async function reprocess(e: Event) {
  try {
    const r = await unwrap(api.POST('/api/integrations/events/{event_id}/reprocess', { params: { path: { event_id: e.id } } }))
    r.status === 'error' ? notifyError(r.message) : notifySuccess(LABEL[r.status]!.label)
    load()
  } catch (err) {
    notifyError(err)
  }
}
const viewing = ref<Event | null>(null)
// failed Pipedrive deal: fields fixed by hand, then reprocessed (the automation does not resend)
const editable = computed(() => viewing.value?.source === 'pipedrive' && viewing.value.status === 'error')
const draft = ref<Record<string, string>>({})
watch(viewing, e => { draft.value = Object.fromEntries(Object.entries(e?.payload ?? {}).map(([k, v]) => [k, v == null ? '' : String(v)])) })
const saving = ref(false)
async function saveAndReprocess() {
  saving.value = true
  try {
    const r = await unwrap(api.PUT('/api/integrations/events/{event_id}', { params: { path: { event_id: viewing.value!.id } }, body: { payload: draft.value } }))
    if (r.status === 'error') notifyError(r.message)
    else { notifySuccess(LABEL[r.status]!.label); viewing.value = null }
    load()
  } catch (err) {
    notifyError(err)
  } finally {
    saving.value = false
  }
}

const LABEL: Record<string, { label: string; color: 'success' | 'neutral' | 'error' }> = {
  processed: { label: 'Processado', color: 'success' },
  ignored: { label: 'Ignorado', color: 'neutral' },
  error: { label: 'Erro', color: 'error' },
}
const columns: TableColumn<Event>[] = [
  { accessorKey: 'received_at', header: 'Recebido', cell: ({ row }) => formatDateTime(row.original.received_at) },
  { accessorKey: 'key', header: 'Origem', cell: ({ row }) => h('div', [
    h('p', { class: 'text-highlighted' }, row.original.source === 'asaas' ? `Asaas · ${row.original.payload.event ?? '—'}`
      : row.original.source === 'api4com' ? `API4COM · ${row.original.payload.called ?? '—'}`
      : row.original.source === 'bling' ? `Bling · ${row.original.payload.event ?? '—'}`
      : row.original.source === 'kiwify' ? `Kiwify · ${row.original.payload.webhook_event_type ?? row.original.payload.status ?? row.original.payload.order_status ?? '—'}`
      : String(row.original.payload.person_name ?? '—')),
    h('p', { class: 'text-xs text-dimmed' }, `#${row.original.key}`),
  ]) },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => h(UBadge, { ...LABEL[row.original.status], variant: 'subtle' }) },
  { accessorKey: 'message', header: 'Mensagem', cell: ({ row }) => h('p', { class: 'max-w-md whitespace-pre-line text-xs text-muted' }, row.original.message || '—') },
  { id: 'actions', header: '', cell: ({ row }) => h('div', { class: 'flex justify-end gap-1' }, [
    h(UButton, { icon: row.original.source === 'pipedrive' && row.original.status === 'error' ? 'i-lucide-pencil' : 'i-lucide-braces',
      size: 'xs', color: 'neutral', variant: 'ghost', 'aria-label': 'Ver payload',
      onClick: () => (viewing.value = row.original) }),
    row.original.status === 'error' && h(UButton, { label: 'Reprocessar', icon: 'i-lucide-rotate-cw', size: 'xs', variant: 'soft',
      onClick: () => reprocess(row.original) }),
    row.original.sale_id && h(UButton, { icon: 'i-lucide-handshake', size: 'xs', color: 'neutral', variant: 'ghost',
      'aria-label': 'Abrir venda', to: { path: '/sales', query: { sale: row.original.sale_id } } }),
  ]) },
]
</script>

<template>
  <AppPage title="Integrações">
    <UTabs v-model="tab" :items="TABS" :content="false" class="w-fit" />
    <SPanel v-if="tab === 'pipedrive'" title="Pipedrive">
      <div class="grid gap-4 md:grid-cols-2">
        <UFormField label="URL (POST)">
          <UInput :model-value="webhookUrl" readonly class="w-full">
            <template #trailing>
              <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar URL" @click="copy(webhookUrl)" />
            </template>
          </UInput>
        </UFormField>
        <UFormField label="Usuário">
          <div class="flex gap-2">
            <UInput :model-value="config?.username || '—'" readonly class="flex-1" />
            <UButton :label="config?.username ? 'Gerar novas' : 'Gerar credenciais'" icon="i-lucide-key-round" color="neutral"
                     variant="outline" @click="generate" />
          </div>
        </UFormField>
        <UFormField label="Subgrupo das parcelas">
          <USelectMenu :model-value="config?.subgroup_id ?? undefined" :items="revenueSubgroups" value-key="value"
                       placeholder="Nenhum" class="w-full" @update:model-value="(v: any) => saveSubgroup(v)" />
        </UFormField>
        <UFormField label="Executa como">
          <UInput :model-value="config?.user_email ?? '—'" readonly class="w-full" />
        </UFormField>
      </div>
      <UButton label="Copiar modelo do JSON" icon="i-lucide-braces" color="neutral" variant="outline" size="sm" class="mt-4"
               @click="copy(BODY_TEMPLATE)" />
      <form v-if="config" class="mt-5 grid gap-4 border-t border-muted pt-5 md:grid-cols-2" @submit.prevent="savePipedriveApi">
        <UFormField label="Domínio da conta Pipedrive">
          <UInput v-model="pipedriveApi.company_domain" placeholder="empresa.pipedrive.com" maxlength="100" class="w-full" />
        </UFormField>
        <UFormField label="Token da API do Pipedrive">
          <UInput v-model="pipedriveApi.api_token" type="password" autocomplete="new-password" maxlength="200"
                  :placeholder="config.has_api_token ? 'Token configurado' : 'Informe o token'" class="w-full" />
        </UFormField>
        <div>
          <UButton type="submit" label="Salvar configuração da API" :loading="savingPipedriveApi" />
        </div>
      </form>
    </SPanel>
    <IntegrationsKiwify v-else-if="tab === 'kiwify'" />
    <IntegrationsAsaas v-else-if="tab === 'asaas'" />
    <IntegrationsBling v-else-if="tab === 'bling'" />
    <IntegrationsApi4com v-else-if="tab === 'api4com'" />
    <IntegrationsZapSign v-else-if="tab === 'zapsign'" />
    <IntegrationsMetaAds v-else-if="tab === 'meta-ads'" />
    <IntegrationsWhatsApp v-else />

    <template #toolbar>
      <USelect v-model="status" :items="Object.entries(LABEL).map(([value, l]) => ({ label: l.label, value }))"
               placeholder="Status" class="w-40" />
      <UButton v-if="status" icon="i-lucide-x" color="neutral" variant="ghost" aria-label="Limpar status" @click="status = undefined" />
      <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" aria-label="Atualizar" class="ms-auto" @click="load" />
    </template>

    <div class="s-panel overflow-hidden" :class="{ 'opacity-70': loading }">
      <UTable :data="events" :columns="columns" :loading="loading" empty="Nenhuma chamada recebida" />
    </div>
    <div class="flex items-center justify-between text-sm text-muted">
      <span>{{ count }} chamada(s)</span>
      <UPagination v-if="count > 50" v-model:page="page" :total="count" :items-per-page="50" />
    </div>

    <UModal v-model:open="creds.open" title="Credenciais do webhook">
      <template #body>
        <div class="flex flex-col gap-3">
          <UFormField v-for="[label, value] in [['Nome de usuário autent. HTTP', creds.username], ['Senha autent. HTTP', creds.password]]"
                      :key="label" :label="label">
            <UInput :model-value="value" readonly class="w-full font-mono">
              <template #trailing>
                <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" :aria-label="`Copiar ${label}`" @click="copy(value!)" />
              </template>
            </UInput>
          </UFormField>
        </div>
      </template>
    </UModal>

    <UModal :open="!!viewing" :title="editable ? 'Corrigir negócio' : 'Payload recebido'" :ui="{ content: editable ? 'sm:max-w-3xl' : undefined }"
            @update:open="(v: boolean) => { if (!v) viewing = null }">
      <template #body>
        <div v-if="editable" class="grid gap-3 sm:grid-cols-2">
          <UFormField v-for="k in Object.keys(draft)" :key="k" :label="k">
            <UInput v-model="draft[k]" class="w-full" />
          </UFormField>
        </div>
        <pre v-else class="max-h-[60dvh] overflow-auto rounded-lg bg-elevated p-3 text-xs">{{ JSON.stringify(viewing?.payload, null, 2) }}</pre>
      </template>
      <template v-if="editable" #footer>
        <UButton label="Salvar e reprocessar" icon="i-lucide-rotate-cw" :loading="saving" @click="saveAndReprocess" />
      </template>
    </UModal>
  </AppPage>
</template>
