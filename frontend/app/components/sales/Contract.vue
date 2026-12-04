<script setup lang="ts">
import type { components } from '~/types/api'

type Sale = components['schemas']['SaleOut']
type Attachment = components['schemas']['AttachmentOut']
const props = defineProps<{ sale: Sale; editable: boolean }>()
const emit = defineEmits<{ changed: [] }>()

const { api, unwrap, notifyError, notifySuccess } = useApi()
const confirm = useConfirm()

const signature = computed(() => props.sale.contract_signature)
const status = computed(() => {
  if (props.sale.contract_signed_at) return { label: `Assinado em ${formatDate(props.sale.contract_signed_at)}`, color: 'success' as const }
  if (signature.value?.status === 'pending') return { label: 'Pendente', color: 'warning' as const }
  if (signature.value?.status === 'refused') return { label: 'Recusado', color: 'error' as const }
  return { label: 'Não enviado', color: 'neutral' as const }
})
const signedOn = computed(() => (props.sale.contract_signed_at ? new Date(props.sale.contract_signed_at).toLocaleDateString('sv-SE') : ''))

const pdfs = ref<Attachment[]>([])
const attachmentId = ref<number | undefined>()
async function loadPdfs() {
  try {
    const items = await unwrap(api.GET('/api/attachment', { params: { query: { target: 'sale', target_id: props.sale.id! } } }))
    pdfs.value = items.filter(a => a.name.toLowerCase().endsWith('.pdf'))
    if (!pdfs.value.some(a => a.id === attachmentId.value)) attachmentId.value = pdfs.value[0]?.id ?? undefined
  } catch (e) {
    notifyError(e)
  }
}
watch(() => props.sale.id, loadPdfs, { immediate: true })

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
  await run(() => unwrap(api.POST('/api/sale/{sale_id}/contract/signature', {
    params: { path: { sale_id: props.sale.id! } }, body: { attachment_id: attachmentId.value! },
  })))
}
async function revoke() {
  if (!await confirm({ title: 'Revogar assinatura?', confirmLabel: 'Revogar' })) return
  await run(() => unwrap(api.POST('/api/sale/{sale_id}/contract/signature/revoke', { params: { path: { sale_id: props.sale.id! } } })))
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
  <div class="space-y-4">
    <div class="flex flex-wrap items-center gap-2">
      <UBadge :label="status.label" :color="status.color" variant="subtle" />
      <USelect v-if="editable && pdfs.length > 1" v-model="attachmentId" :items="pdfs.map(a => ({ label: a.name, value: a.id! }))" size="sm" class="w-56" />
      <UButton v-if="editable && pdfs.length" :label="resend ? 'Reenviar para assinatura' : 'Enviar para assinatura'" icon="i-lucide-file-signature"
               color="neutral" variant="outline" size="sm" :loading="busy" @click="send" />
      <UButton v-if="editable && revocable" label="Revogar assinatura" icon="i-lucide-undo-2" color="error" variant="outline" size="sm" :loading="busy" @click="revoke" />
      <UButton v-if="signature?.status === 'pending'" label="Copiar link" icon="i-lucide-link" color="neutral" variant="outline" size="sm" @click="copyLink" />
      <UButton v-if="signature?.status === 'signed'" label="Baixar assinado" icon="i-lucide-download" color="neutral" variant="outline" size="sm" @click="downloadSigned" />
    </div>
    <UFormField label="Assinado em" class="w-44">
      <UInput :model-value="signedOn" type="date" :disabled="!editable || busy"
              @change="(e: Event) => setSignedOn((e.target as HTMLInputElement).value)" />
    </UFormField>
    <AppAttachments target="sale" :target-id="sale.id!" :editable="editable" @changed="loadPdfs" />
  </div>
</template>
