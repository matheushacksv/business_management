<script setup lang="ts">
import type { components } from '~/types/api'

type Sale = components['schemas']['SaleOut']
type Attachment = components['schemas']['AttachmentOut']
type Contact = components['schemas']['ContactOut']
type Draft = components['schemas']['ContractOut']
type PartnerRow = { id?: number; name: string; cpf: string; nationality: string; marital_status: string; address: string; email: string; phone: string; saving?: boolean }
const props = defineProps<{ sale: Sale; editable: boolean }>()
const emit = defineEmits<{ changed: [] }>()

const { api, unwrap, raw, download, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const confirm = useConfirm()
const toast = useToast()

const signature = computed(() => props.sale.contract_signature)
const status = computed(() => {
  if (props.sale.contract_signed_at) return { label: `Assinado em ${formatDate(props.sale.contract_signed_at)}`, color: 'success' as const }
  if (signature.value?.status === 'pending') return { label: 'Pendente', color: 'warning' as const }
  if (signature.value?.status === 'refused') return { label: 'Recusado', color: 'error' as const }
  return { label: 'Não enviado', color: 'neutral' as const }
})
const signedOn = computed(() => (props.sale.contract_signed_at ? new Date(props.sale.contract_signed_at).toLocaleDateString('sv-SE') : ''))

// Customer data the contract needs
const ADDRESS = ['postal_code', 'address_street', 'address_number', 'address_complement', 'address_district', 'address_city', 'address_state'] as const
const address = reactive<Record<(typeof ADDRESS)[number], string>>(Object.fromEntries(ADDRESS.map(k => [k, ''])) as any)
const extras = ref('')
const stateRegistration = ref('')
const noStateRegistration = ref(false)
const partners = ref<PartnerRow[]>([])
const savingData = ref(false)
const canEditContact = computed(() => props.editable && auth.can('contacts', 'change'))
const blankPartner = (): PartnerRow => ({ name: '', cpf: '', nationality: '', marital_status: '', address: '', email: '', phone: '' })

async function loadData() {
  extras.value = props.sale.contract_extras ?? ''
  stateRegistration.value = ''
  noStateRegistration.value = false
  if (!props.sale.contact_id) {
    partners.value = []
    return
  }
  try {
    const [contact, list] = await Promise.all([
      auth.can('contacts') ? unwrap(api.GET('/api/contact/{contact_id}', { params: { path: { contact_id: props.sale.contact_id } } })) as Promise<Contact> : undefined,
      unwrap(api.GET('/api/sale/{sale_id}/partners', { params: { path: { sale_id: props.sale.id! } } })),
    ])
    if (contact) {
      ADDRESS.forEach(k => (address[k] = contact[k] ?? ''))
      stateRegistration.value = contact.state_registration ?? ''
      noStateRegistration.value = contact.no_state_registration ?? false
    }
    partners.value = list.map(p => ({ id: p.id ?? undefined, name: p.name, cpf: p.cpf, nationality: p.nationality ?? '', marital_status: p.marital_status ?? '', address: p.address ?? '', email: p.email ?? '', phone: p.phone ?? '' }))
  } catch (e) {
    notifyError(e)
  }
}
watch(() => [props.sale.id, props.sale.contact_id], loadData, { immediate: true })

async function saveData() {
  savingData.value = true
  try {
    if (canEditContact.value && props.sale.contact_id) {
      await unwrap(api.PATCH('/api/contact/{contact_id}', {
        params: { path: { contact_id: props.sale.contact_id } },
        body: { ...address, address_state: address.address_state.toUpperCase() },
      }))
    }
    await unwrap(api.PATCH('/api/sale/{sale_id}', { params: { path: { sale_id: props.sale.id! } }, body: { contract_extras: extras.value } }))
    notifySuccess('Salvo')
    emit('changed')
  } catch (e) {
    notifyError(e)
  } finally {
    savingData.value = false
  }
}

async function savePartner(row: PartnerRow) {
  row.saving = true
  try {
    const { id, saving, ...body } = row
    const saved = id
      ? await unwrap(api.PATCH('/api/sale/{sale_id}/partners/{partner_id}', { params: { path: { sale_id: props.sale.id!, partner_id: id } }, body }))
      : await unwrap(api.POST('/api/sale/{sale_id}/partners', { params: { path: { sale_id: props.sale.id! } }, body }))
    Object.assign(row, saved)
    notifySuccess('Sócio salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    row.saving = false
  }
}

async function removePartner(row: PartnerRow) {
  if (row.id) {
    if (!await confirm({ title: `Remover ${row.name}?`, confirmLabel: 'Remover' })) return
    try {
      await unwrap(api.DELETE('/api/sale/{sale_id}/partners/{partner_id}', { params: { path: { sale_id: props.sale.id!, partner_id: row.id } } }))
    } catch (e) {
      return notifyError(e)
    }
  }
  partners.value = partners.value.filter(p => p !== row)
}

// Customer form
type Form = components['schemas']['ContractFormOut']
const form = ref<Form | null>(null)
const formBusy = ref(false)
const formStatus = computed(() => {
  if (form.value?.submitted_at) return `Respondido em ${formatDateTime(form.value.submitted_at)}${form.value.due_day ? ` · vencimento dia ${form.value.due_day}` : ''}`
  if (form.value?.sent_at) return `Enviado em ${formatDateTime(form.value.sent_at)}`
  return 'Não enviado'
})
const formLink = (token: string) => `${location.origin}/c/${token}`
async function loadForm() {
  try {
    form.value = (await unwrap(api.GET('/api/sale/{sale_id}/contract/form', { params: { path: { sale_id: props.sale.id! } } }))) ?? null
  } catch (e) {
    notifyError(e)
  }
}
watch(() => props.sale.id, loadForm, { immediate: true })
async function sendForm() {
  formBusy.value = true
  try {
    form.value = await unwrap(api.POST('/api/sale/{sale_id}/contract/form/send', { params: { path: { sale_id: props.sale.id! } } }))
    notifySuccess('Formulário enviado')
  } catch (e) {
    notifyError(e)
  } finally {
    formBusy.value = false
  }
}
async function copyForm() {
  try {
    form.value = await unwrap(api.POST('/api/sale/{sale_id}/contract/form', { params: { path: { sale_id: props.sale.id! } } }))
    await navigator.clipboard.writeText(formLink(form.value.token))
    notifySuccess('Copiado')
  } catch (e) {
    notifyError(e)
  }
}

// Generated contract
type Template = components['schemas']['ContractTemplateListOut']
const draft = ref<Draft | null>(null)
const editing = ref(false)
const editedHtml = ref('')
const generating = ref(false)
const savingDraft = ref(false)
const keys = ref<string[]>([])
const templates = ref<Template[]>([])
const templateId = ref<number | undefined>()
const foreign = (t: Template) => t.company_id !== props.sale.company_id
const templateItems = computed(() => templates.value.map(t => ({ label: foreign(t) ? `${t.name} · ${t.company_name}` : t.name, value: t.id })))
const previewUrl = ref('')

async function loadTemplates() {
  try {
    const [list, names] = await Promise.all([unwrap(api.GET('/api/contract-template')), unwrap(api.GET('/api/contract-key'))])
    // The sale's company first; the others stay available for special contracts
    templates.value = [...list].sort((a, b) => Number(foreign(a)) - Number(foreign(b)))
    keys.value = names
    templateId.value = draft.value?.template_id ?? templates.value.find(t => t.is_default && !foreign(t))?.id
  } catch (e) {
    notifyError(e)
  }
}
// The PDF is what gets signed: the preview is the rendered file
async function loadPreview() {
  URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = ''
  if (!draft.value) return
  try {
    previewUrl.value = URL.createObjectURL(await (await raw(`/api/sale/${props.sale.id}/contract/pdf`)).blob())
  } catch (e) {
    notifyError(e)
  }
}
onBeforeUnmount(() => URL.revokeObjectURL(previewUrl.value))

async function loadDraft() {
  try {
    draft.value = await unwrap(api.GET('/api/sale/{sale_id}/contract', { params: { path: { sale_id: props.sale.id! } } })) ?? null
  } catch (e) {
    notifyError(e)
  }
  await Promise.all([loadTemplates(), loadPreview()])
}
watch(() => props.sale.id, () => { editing.value = false; loadDraft() }, { immediate: true })

async function generate() {
  const template = templates.value.find(t => t.id === templateId.value)
  const warnings = [
    template && foreign(template) && `O modelo é da empresa ${template.company_name}, diferente da empresa da venda. Confira os dados da contratada.`,
    draft.value?.edited && 'As edições feitas no contrato serão perdidas.',
  ].filter(Boolean)
  if (warnings.length && !await confirm({ title: 'Gerar contrato?', description: warnings.join(' '), confirmLabel: 'Gerar' })) return
  generating.value = true
  try {
    draft.value = await unwrap(api.POST('/api/sale/{sale_id}/contract/generate', {
      params: { path: { sale_id: props.sale.id! }, query: { template_id: templateId.value } },
    }))
    editing.value = false
    source.value = 'generated'
    await loadPreview()
  } catch (e) {
    notifyError(e)
  } finally {
    generating.value = false
  }
}
function startEdit() {
  editedHtml.value = draft.value!.html
  editing.value = true
}
async function saveDraft(html: string) {
  savingDraft.value = true
  try {
    draft.value = await unwrap(api.PUT('/api/sale/{sale_id}/contract', { params: { path: { sale_id: props.sale.id! } }, body: { html } }))
    editing.value = false
    await loadPreview()
  } catch (e) {
    notifyError(e)
  } finally {
    savingDraft.value = false
  }
}

const pdfs = ref<Attachment[]>([])
const source = ref<'generated' | number | undefined>()  // what "Enviar para assinatura" sends
const sources = computed(() => [
  ...(draft.value ? [{ label: 'Contrato gerado', value: 'generated' as const }] : []),
  ...pdfs.value.map(a => ({ label: a.name, value: a.id! })),
])
async function loadPdfs() {
  try {
    const items = await unwrap(api.GET('/api/attachment', { params: { query: { target: 'sale', target_id: props.sale.id! } } }))
    pdfs.value = items.filter(a => a.name.toLowerCase().endsWith('.pdf'))
  } catch (e) {
    notifyError(e)
  }
}
watch(() => props.sale.id, loadPdfs, { immediate: true })
watch(sources, (items) => {
  if (!items.some(i => i.value === source.value)) source.value = items[0]?.value
}, { immediate: true })

const busy = ref(false)
async function run(action: () => Promise<unknown>) {
  busy.value = true
  try {
    await action()
    emit('changed')
  } catch (e) {
    notifyError(e)
  } finally {
    busy.value = false
  }
}

const resend = computed(() => !!signature.value && signature.value.status !== 'revoked')
const revocable = computed(() => signature.value?.status === 'pending' || signature.value?.status === 'signed')
async function send() {
  if (resend.value && !await confirm({ title: 'Reenviar para assinatura?', description: 'O link anterior deixa de valer.', confirmLabel: 'Reenviar' })) return
  await run(async () => {
    const sent = await unwrap(api.POST('/api/sale/{sale_id}/contract/signature', {
      params: { path: { sale_id: props.sale.id! } }, body: { attachment_id: source.value === 'generated' ? null : source.value },
    }))
    if (sent.warnings?.length) toast.add({ title: 'Link por WhatsApp', description: sent.warnings.join('\n'), color: 'warning', icon: 'i-lucide-triangle-alert' })
  })
  await loadPdfs()
}
async function revoke() {
  if (!await confirm({ title: 'Revogar assinatura?', confirmLabel: 'Revogar' })) return
  await run(() => unwrap(api.POST('/api/sale/{sale_id}/contract/signature/revoke', { params: { path: { sale_id: props.sale.id! } } })))
}
async function refreshSignature() {
  await run(() => unwrap(api.POST('/api/sale/{sale_id}/contract/signature/refresh', { params: { path: { sale_id: props.sale.id! } } })))
}
const copyLink = () => navigator.clipboard.writeText(signature.value?.sign_url ?? '').then(() => notifySuccess('Copiado'))
// The tab opens on the click itself (a window.open after an await is blocked as a pop-up), then gets the file
async function downloadSigned() {
  const tab = window.open('', '_blank')
  try {
    tab!.location.href = (await unwrap(api.GET('/api/sale/{sale_id}/contract/signature/file', { params: { path: { sale_id: props.sale.id! } } }))).url
  } catch (e) {
    tab?.close()
    notifyError(e)
  }
}
function setSignedOn(date: string) {
  if (date === signedOn.value) return
  return run(() => unwrap(api.PUT('/api/sale/{sale_id}/contract/signed', { params: { path: { sale_id: props.sale.id! } }, body: { signed_on: date || null } })))
}
</script>

<template>
  <div class="space-y-6">
    <section class="flex flex-wrap items-center gap-2">
      <h3 class="mr-2 text-sm font-medium text-highlighted">Formulário do cliente</h3>
      <UBadge :label="formStatus" :color="form?.submitted_at ? 'success' : 'neutral'" variant="subtle" />
      <UButton v-if="editable && !form?.closed" label="Enviar pelo WhatsApp" icon="i-lucide-send" color="neutral" variant="outline" size="sm"
               :loading="formBusy" @click="sendForm" />
      <UButton v-if="editable && !form?.closed" label="Copiar link" icon="i-lucide-link" color="neutral" variant="outline" size="sm" @click="copyForm" />
    </section>

    <section class="space-y-3">
      <h3 class="text-sm font-medium text-highlighted">Dados do cliente</h3>
      <div class="grid gap-3 sm:grid-cols-6">
        <UFormField label="CEP" class="sm:col-span-2"><UInput v-model="address.postal_code" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="Rua" class="sm:col-span-4"><UInput v-model="address.address_street" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="Número" class="sm:col-span-2"><UInput v-model="address.address_number" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="Complemento" class="sm:col-span-2"><UInput v-model="address.address_complement" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="Bairro" class="sm:col-span-2"><UInput v-model="address.address_district" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="Cidade" class="sm:col-span-4"><UInput v-model="address.address_city" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField label="UF" class="sm:col-span-2"><UInput v-model="address.address_state" maxlength="2" :disabled="!canEditContact" class="w-full" /></UFormField>
        <UFormField v-if="stateRegistration || noStateRegistration" label="Inscrição Estadual" class="sm:col-span-2">
          <UInput :model-value="noStateRegistration ? 'Sem IE' : stateRegistration" readonly class="w-full" />
        </UFormField>
        <UFormField label="Bônus e itens adicionais" class="sm:col-span-6"><UTextarea v-model="extras" :rows="3" :disabled="!editable" class="w-full" /></UFormField>
      </div>
      <UButton v-if="editable" label="Salvar dados" icon="i-lucide-check" size="sm" :loading="savingData" @click="saveData" />
    </section>

    <section class="space-y-3">
      <div class="flex items-center justify-between">
        <h3 class="text-sm font-medium text-highlighted">Sócios</h3>
        <UButton v-if="editable && sale.contact_id" label="Adicionar sócio" icon="i-lucide-plus" color="neutral" variant="outline" size="sm"
                 @click="partners.push(blankPartner())" />
      </div>
      <div v-for="(row, index) in partners" :key="row.id ?? `new-${index}`" class="grid gap-3 rounded-lg border border-default p-3 sm:grid-cols-6">
        <UFormField label="Nome" class="sm:col-span-3"><UInput v-model="row.name" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="CPF" class="sm:col-span-3"><UInput v-model="row.cpf" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="Nacionalidade" class="sm:col-span-2"><UInput v-model="row.nationality" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="Estado civil" class="sm:col-span-2"><UInput v-model="row.marital_status" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="E-mail" class="sm:col-span-2"><UInput v-model="row.email" type="email" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="Telefone" class="sm:col-span-2"><UInput v-model="row.phone" inputmode="tel" :disabled="!editable" class="w-full" /></UFormField>
        <UFormField label="Endereço" class="sm:col-span-6"><UInput v-model="row.address" :disabled="!editable" class="w-full" /></UFormField>
        <div v-if="editable" class="flex justify-end gap-2 sm:col-span-6">
          <UButton label="Remover" icon="i-lucide-trash-2" color="error" variant="outline" size="sm" @click="removePartner(row)" />
          <UButton label="Salvar sócio" icon="i-lucide-check" size="sm" :loading="row.saving" @click="savePartner(row)" />
        </div>
      </div>
    </section>

    <section class="space-y-3">
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="mr-2 text-sm font-medium text-highlighted">Contrato</h3>
        <USelect v-if="editable && templates.length" v-model="templateId" :items="templateItems" size="sm" class="w-64" />
        <UButton v-if="editable" :label="draft ? 'Gerar novamente' : 'Gerar contrato'" icon="i-lucide-wand-sparkles" color="neutral" variant="outline" size="sm"
                 :loading="generating" @click="generate" />
        <UButton v-if="editable && draft && !editing" label="Editar" icon="i-lucide-pencil" color="neutral" variant="outline" size="sm" @click="startEdit" />
        <UButton v-if="draft" label="Baixar PDF" icon="i-lucide-download" color="neutral" variant="outline" size="sm"
                 @click="download(`/api/sale/${sale.id}/contract/pdf`, 'contrato.pdf').catch(notifyError)" />
      </div>
      <template v-if="draft">
        <iframe v-if="previewUrl" :src="previewUrl" title="Contrato" class="h-[70vh] w-full rounded-lg border border-default bg-white" />
      </template>
      <SalesContractEditModal v-model:open="editing" :html="editedHtml" :keys="keys" :title="sale.contact_name ?? undefined" :saving="savingDraft" @save="saveDraft" />
    </section>

    <section class="space-y-4">
      <div class="flex flex-wrap items-center gap-2">
        <UBadge :label="status.label" :color="status.color" variant="subtle" />
        <USelect v-if="editable && sources.length > 1" v-model="source" :items="sources" size="sm" class="w-56" />
        <UButton v-if="editable && sources.length" :label="resend ? 'Reenviar para assinatura' : 'Enviar para assinatura'" icon="i-lucide-file-signature"
                 color="neutral" variant="outline" size="sm" :loading="busy" @click="send" />
        <UButton v-if="editable && revocable" label="Revogar assinatura" icon="i-lucide-undo-2" color="error" variant="outline" size="sm" :loading="busy" @click="revoke" />
        <UButton v-if="editable && signature?.status === 'pending'" label="Verificar agora" icon="i-lucide-refresh-cw" color="neutral" variant="outline" size="sm" :loading="busy" @click="refreshSignature" />
        <UButton v-if="signature?.status === 'pending'" label="Copiar link" icon="i-lucide-link" color="neutral" variant="outline" size="sm" @click="copyLink" />
        <UButton v-if="signature?.status === 'signed'" label="Baixar assinado" icon="i-lucide-download" color="neutral" variant="outline" size="sm" @click="downloadSigned" />
      </div>
      <UFormField label="Assinado em" class="w-44">
        <UInput :model-value="signedOn" type="date" :disabled="!editable || busy"
                @change="(e: Event) => setSignedOn((e.target as HTMLInputElement).value)" />
      </UFormField>
      <AppAttachments target="sale" :target-id="sale.id!" :editable="editable" @changed="loadPdfs" />
    </section>
  </div>
</template>
