<script setup lang="ts">
import type { components } from '~/types/api'

type Statement = components['schemas']['StatementOut']
type AdjustmentKind = components['schemas']['AdjustmentKind']
definePageMeta({ permission: ['sales', 'view'] })

const { api, unwrap, raw, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const route = useRoute()
const router = useRouter()
const lookups = useLookups()
lookups.ensure('companies', 'salespeople', 'subgroups').catch(notifyError)

// Month = payment month (commissions of the previous month's sales), as on the commissions page
const monthItems = monthOptions()
const filters = reactive({
  salesperson: route.query.salesperson ? Number(route.query.salesperson) : undefined as number | undefined,
  month: String(route.query.month ?? today().slice(0, 7)),
})
watch(filters, f => router.replace({ query: { salesperson: f.salesperson, month: f.month } }))

const data = ref<Statement | null>(null)
const loading = ref(false)
async function load() {
  if (!filters.salesperson) return (data.value = null)
  loading.value = true
  try {
    data.value = await unwrap(api.GET('/api/commission/statement', {
      params: { query: { salesperson_id: filters.salesperson, month: `${filters.month}-01` } },
    }))
  } catch (e) {
    notifyError(e)
  } finally {
    loading.value = false
  }
}
watch(filters, load, { immediate: true })

const salary = computed(() => Number(data.value?.salary ?? 0))

// Public link: new token + password each time (the previous link stops working)
const share = reactive({ open: false, loading: false, url: '', password: '', expires: '' })
async function createShare() {
  share.loading = true
  try {
    const r = await unwrap(api.POST('/api/commission/statement/share', {
      body: { salesperson_id: filters.salesperson!, month: `${filters.month}-01` },
    }))
    Object.assign(share, { open: true, url: `${location.origin}/s/${r.token}`, password: r.password, expires: r.expires_at })
  } catch (e) {
    notifyError(e)
  } finally {
    share.loading = false
  }
}

// Electronic signature (ZapSign): a new send replaces the previous link of the month
const signing = reactive({ open: false, sending: false, revoking: false })
const signatureStatus = computed(() => data.value?.signature?.status)
// A revoked one counts as no signature: the next send is a first send, without the resend confirmation
const resend = computed(() => !!signatureStatus.value && signatureStatus.value !== 'revoked')
const revocable = computed(() => signatureStatus.value === 'pending' || signatureStatus.value === 'signed')
async function sendSignature() {
  if (resend.value && !await confirm({ title: 'Reenviar para assinatura?', description: 'O link anterior deixa de valer.', confirmLabel: 'Reenviar' })) return
  signing.sending = true
  try {
    await unwrap(api.POST('/api/commission/statement/signature', {
      body: { salesperson_id: filters.salesperson!, month: `${filters.month}-01` },
    }))
    await load()
    signing.open = !!data.value?.signature
  } catch (e) {
    notifyError(e)
  } finally {
    signing.sending = false
  }
}
async function revokeSignature() {
  if (!await confirm({ title: 'Revogar assinatura?', confirmLabel: 'Revogar' })) return
  signing.revoking = true
  try {
    await unwrap(api.POST('/api/commission/statement/signature/revoke', {
      body: { salesperson_id: filters.salesperson!, month: `${filters.month}-01` },
    }))
    await load()
  } catch (e) {
    notifyError(e)
  } finally {
    signing.revoking = false
  }
}
const copySignUrl = () => navigator.clipboard.writeText(data.value?.signature?.sign_url ?? '').then(() => notifySuccess('Copiado'))
// The tab opens on the click itself (a window.open after an await is blocked as a pop-up), then gets the file
async function openInTab(url: () => Promise<string>) {
  const tab = window.open('', '_blank')
  try {
    tab!.location.href = await url()
  } catch (e) {
    tab?.close()
    notifyError(e)
  }
}
const downloadSigned = () => openInTab(async () => (await unwrap(api.GET('/api/commission/statement/signature/file', {
  params: { query: { salesperson_id: filters.salesperson!, month: `${filters.month}-01` } },
}))).url)

// Pay what is still open: fixed pay (one outflow) + pending commissions (one outflow per company)
const pendingCommissions = computed(() => (data.value?.commissions ?? []).filter(c => !c.payment_id))
const salaryOpen = computed(() => !!data.value && !data.value.salary_payment_id && salary.value > 0)
const pendingAdjustments = computed(() => (data.value?.adjustments ?? []).filter(a => !a.payment_id))
// open deductions are netted in the fixed pay outflow
const payAdjustments = computed(() => salaryOpen.value ? pendingAdjustments.value.filter(a => Number(a.amount) > 0) : pendingAdjustments.value)
const canPay = computed(() => auth.can('sales', 'change') && auth.can('transactions', 'create'))
const subgroupItems = computed(() => (lookups.cache.value.subgroups ?? [])
  .filter(s => !INFLOW_GROUPS.includes(s.group) && s.group !== 'transfer')
  .map(s => ({ label: s.name, value: s.id!, description: lookups.groupLabel(s.group) })))
const findSubgroup = (re: RegExp) => (lookups.cache.value.subgroups ?? []).find(s => re.test(s.name))?.id ?? undefined
const pay = reactive({
  open: false, saving: false, date: today(),
  company_id: undefined as number | undefined,
  salary_subgroup_id: undefined as number | undefined,
  commission_subgroup_id: undefined as number | undefined,
  adjustment_subgroup_id: undefined as number | undefined,
})
function openPay() {
  pay.date = today()
  pay.company_id ??= lookups.cache.value.companies?.[0]?.id ?? undefined
  pay.salary_subgroup_id ??= findSubgroup(/sal[aá]rio|fixo|folha|pr[oó]-?labore/i)
  pay.commission_subgroup_id ??= findSubgroup(/comiss/i)
  pay.adjustment_subgroup_id ??= findSubgroup(/b[oô]nus|bonifica|ajuste|premia/i)
  pay.open = true
}
const payReady = computed(() => !!pay.date
  && (!salaryOpen.value || (pay.company_id && pay.salary_subgroup_id))
  && (!payAdjustments.value.length || (pay.company_id && pay.adjustment_subgroup_id))
  && (!pendingCommissions.value.length || pay.commission_subgroup_id))
async function confirmPay() {
  pay.saving = true
  try {
    if (salaryOpen.value) {
      await unwrap(api.POST('/api/salary/pay', { body: {
        salesperson_id: filters.salesperson!, month: `${filters.month}-01`, date: pay.date,
        company_id: pay.company_id!, subgroup_id: pay.salary_subgroup_id!,
      } }))
    }
    if (payAdjustments.value.length) {
      await unwrap(api.POST('/api/adjustment/pay', { body: {
        salesperson_id: filters.salesperson!, month: `${filters.month}-01`, date: pay.date,
        company_id: pay.company_id!, subgroup_id: pay.adjustment_subgroup_id!,
      } }))
    }
    if (pendingCommissions.value.length) {
      await unwrap(api.POST('/api/commission/pay', { body: {
        ids: pendingCommissions.value.map(c => c.id), date: pay.date, subgroup_id: pay.commission_subgroup_id!, month: `${filters.month}-01`,
      } }))
    }
    notifySuccess('Pagamento lançado')
    pay.open = false
  } catch (e) {
    notifyError(e)
  } finally {
    pay.saving = false
    load()
  }
}
const openTotal = computed(() => (salaryOpen.value ? salary.value : 0)
  + pendingAdjustments.value.reduce((s, a) => s + Number(a.amount), 0)
  + pendingCommissions.value.reduce((s, c) => s + Number(c.amount), 0))
const printPage = () => openInTab(async () => URL.createObjectURL(await (await raw(
  `/api/commission/statement/pdf?salesperson_id=${filters.salesperson}&month=${filters.month}-01`)).blob()))

// Adjustments: bonus/other credit (+) or deduction (−) of the month
const adj = reactive({ open: false, saving: false, description: '', amount: 0, kind: 'bonus' as AdjustmentKind })
function openAdjustment() {
  Object.assign(adj, { open: true, description: '', amount: 0, kind: 'bonus' })
}
async function saveAdjustment() {
  adj.saving = true
  try {
    await unwrap(api.POST('/api/adjustment', { body: {
      salesperson_id: filters.salesperson!, month: `${filters.month}-01`, description: adj.description, kind: adj.kind,
      amount: (adj.kind === 'deduction' ? -adj.amount : adj.amount).toFixed(2),
    } }))
    adj.open = false
    load()
  } catch (e) {
    notifyError(e)
  } finally {
    adj.saving = false
  }
}
async function removeAdjustment(a: { id: number; description: string }) {
  if (!await confirm({ title: `Remover "${a.description}"?`, confirmLabel: 'Remover', color: 'error' })) return
  try {
    await unwrap(api.DELETE('/api/adjustment/{adjustment_id}', { params: { path: { adjustment_id: a.id } } }))
    load()
  } catch (e) {
    notifyError(e)
  }
}
</script>

<template>
  <AppPage title="Demonstrativo">
    <template #actions>
      <UBadge v-if="data?.signature?.status === 'pending'" label="Aguardando assinatura" color="warning" variant="subtle" size="sm" />
      <UBadge v-else-if="data?.signature?.status === 'signed'" :label="`Assinado ${formatDate(data.signature.signed_at)}`" color="success" variant="subtle" size="sm" />
      <UBadge v-else-if="data?.signature?.status === 'refused'" label="Recusado" color="error" variant="subtle" size="sm" />
      <UBadge v-else-if="data?.signature?.status === 'revoked'" label="Revogado" color="neutral" variant="subtle" size="sm" />
      <UButton v-if="auth.can('sales', 'change')" label="Link público" icon="i-lucide-link" color="neutral" variant="outline"
               :disabled="!data" :loading="share.loading" @click="createShare" />
      <UButton v-if="auth.can('sales', 'change')" :label="resend ? 'Reenviar para assinatura' : 'Enviar para assinatura'"
               icon="i-lucide-file-signature" color="neutral" variant="outline" :disabled="!data" :loading="signing.sending" @click="sendSignature" />
      <UButton v-if="auth.can('sales', 'change') && revocable" label="Revogar assinatura" icon="i-lucide-undo-2"
               color="error" variant="outline" :loading="signing.revoking" @click="revokeSignature" />
      <UButton v-if="auth.can('sales', 'change') && data?.signature?.status === 'pending'" label="Link de assinatura" icon="i-lucide-link"
               color="neutral" variant="outline" @click="signing.open = true" />
      <UButton v-if="data?.signature?.status === 'signed'" label="Baixar assinado" icon="i-lucide-download" color="neutral" variant="outline" @click="downloadSigned" />
      <UButton label="Imprimir" icon="i-lucide-printer" color="neutral" variant="outline" :disabled="!data" @click="printPage" />
      <UButton v-if="canPay && (salaryOpen || pendingAdjustments.length || pendingCommissions.length)" :label="`Pagar ${formatMoney(openTotal)}`" icon="i-lucide-banknote" @click="openPay" />
    </template>
    <template #toolbar>
      <USelectMenu v-model="filters.salesperson" :items="lookups.options.salespeople.value" value-key="value"
                   placeholder="Profissional" class="w-56" />
      <USelect v-model="filters.month" :items="monthItems" class="w-32" aria-label="Mês de pagamento" />
    </template>

    <SalesStatementSheet v-if="data" :data="data" :loading="loading" :editable="auth.can('sales', 'change')"
                         @add="openAdjustment" @remove="removeAdjustment" />
    <p v-else-if="!filters.salesperson" class="text-sm text-dimmed">Selecione um profissional.</p>

    <UModal v-model:open="adj.open" title="Ajuste">
      <template #body>
        <div class="grid gap-3 sm:grid-cols-2">
          <UFormField label="Tipo">
            <USelect v-model="adj.kind" :items="Object.entries(LABELS.adjustmentKind).map(([value, label]) => ({ label, value }))" class="w-full" />
          </UFormField>
          <UFormField label="Valor">
            <UInputNumber v-model="adj.amount" :min="0" :step="0.01" :increment="false" :decrement="false"
                          :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
          </UFormField>
          <UFormField label="Descrição" class="sm:col-span-2">
            <UInput v-model="adj.description" placeholder="Meta batida, vale adiantado…" class="w-full" />
          </UFormField>
        </div>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="adj.open = false" />
          <UButton label="Adicionar" :loading="adj.saving" :disabled="!adj.amount || !adj.description.trim()" @click="saveAdjustment" />
        </div>
      </template>
    </UModal>

    <UModal v-model:open="pay.open" :title="`Pagar ${formatMoney(openTotal)}`">
      <template #body>
        <div class="grid gap-3 sm:grid-cols-2">
          <UFormField label="Data do pagamento">
            <UInput v-model="pay.date" type="date" class="w-full" />
          </UFormField>
          <UFormField v-if="salaryOpen || payAdjustments.length" label="Empresa (fixo e ajustes)">
            <USelectMenu v-model="pay.company_id" :items="lookups.options.companies.value" value-key="value" class="w-full" />
          </UFormField>
          <UFormField v-if="salaryOpen" label="Subgrupo do fixo">
            <USelectMenu v-model="pay.salary_subgroup_id" :items="subgroupItems" value-key="value" class="w-full" />
          </UFormField>
          <UFormField v-if="payAdjustments.length" label="Subgrupo dos ajustes">
            <USelectMenu v-model="pay.adjustment_subgroup_id" :items="subgroupItems" value-key="value" class="w-full" />
          </UFormField>
          <UFormField v-if="pendingCommissions.length" label="Subgrupo das comissões">
            <USelectMenu v-model="pay.commission_subgroup_id" :items="subgroupItems" value-key="value" class="w-full" />
          </UFormField>
        </div>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="pay.open = false" />
          <UButton label="Pagar" :loading="pay.saving" :disabled="!payReady" @click="confirmPay" />
        </div>
      </template>
    </UModal>
    <AppShareModal v-model:open="share.open" :url="share.url" :password="share.password" :expires="share.expires" />

    <UModal v-model:open="signing.open" title="Assinatura">
      <template #body>
        <UFormField label="Link">
          <UInput :model-value="data?.signature?.sign_url" readonly class="w-full">
            <template #trailing>
              <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar link" @click="copySignUrl" />
            </template>
          </UInput>
        </UFormField>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Fechar" color="neutral" variant="ghost" @click="signing.open = false" />
        </div>
      </template>
    </UModal>
  </AppPage>
</template>
