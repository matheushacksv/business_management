<script setup lang="ts">
import type { components } from '~/types/api'

type Config = components['schemas']['WhatsAppConfigOut']
type State = Config & { api_key: string; saving: boolean }

const { api, unwrap, notifyError, notifySuccess } = useApi()
const toState = (c: Config): State => ({ ...c, api_key: '', saving: false })
const config = ref<State>()

async function load() {
  config.value = toState(await unwrap(api.GET('/api/integrations/whatsapp')))
}
onMounted(() => load().catch(notifyError))

async function save() {
  const c = config.value
  if (!c) return
  c.saving = true
  try {
    const { has_key, api_key, saving, ...rest } = c
    config.value = toState(await unwrap(api.PUT('/api/integrations/whatsapp', { body: { ...rest, api_key: api_key || null } })))
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    c.saving = false
  }
}

const test = reactive({ session: 'form' as 'form' | 'signature' | 'group', phone: '', sending: false, error: '' })
const SESSIONS = [{ label: 'Formulário', value: 'form' }, { label: 'Assinatura', value: 'signature' }, { label: 'Grupo', value: 'group' }]
async function sendTest() {
  test.sending = true
  test.error = ''
  try {
    await unwrap(api.POST('/api/integrations/whatsapp/test', { body: { session: test.session, phone: test.phone } }))
    notifySuccess('Mensagem enviada')
  } catch (e) {
    test.error = e instanceof ApiError ? e.message : String(e)
  } finally {
    test.sending = false
  }
}
</script>

<template>
  <SPanel v-if="config" title="WhatsApp">
    <div class="grid gap-4 md:grid-cols-2">
      <UFormField label="Endereço do OpenWA"><UInput v-model="config.base_url" class="w-full" /></UFormField>
      <UFormField label="Chave da API">
        <UInput v-model="config.api_key" type="password" autocomplete="off" :placeholder="config.has_key ? '••••••••' : ''" class="w-full" />
      </UFormField>
      <UFormField label="Sessão do formulário"><UInput v-model="config.form_session" class="w-full" /></UFormField>
      <UFormField label="Sessão da assinatura"><UInput v-model="config.signature_session" class="w-full" /></UFormField>
      <UFormField label="Sessão do grupo"><UInput v-model="config.group_session" class="w-full" /></UFormField>
      <UFormField label="Grupo de revisão"><UInput v-model="config.review_group" placeholder="120…@g.us" class="w-full" /></UFormField>
      <div class="flex flex-wrap gap-6 md:col-span-2">
        <USwitch v-model="config.auto_form" label="Enviar formulário automaticamente" />
        <USwitch v-model="config.auto_signature" label="Enviar link de assinatura automaticamente" />
      </div>
      <UFormField label="Mensagem do formulário" class="md:col-span-2"><UTextarea v-model="config.form_message" :rows="3" class="w-full" /></UFormField>
      <UFormField label="Aviso ao grupo" class="md:col-span-2"><UTextarea v-model="config.review_message" :rows="5" class="w-full" /></UFormField>
      <UFormField label="Mensagem da assinatura" class="md:col-span-2"><UTextarea v-model="config.signature_message" :rows="3" class="w-full" /></UFormField>
    </div>
    <UButton label="Salvar" icon="i-lucide-check" class="mt-4" :loading="config.saving" @click="save" />

    <div class="mt-6 flex flex-wrap items-end gap-3 border-t border-default pt-4">
      <UFormField label="Sessão"><USelect v-model="test.session" :items="SESSIONS" class="w-40" /></UFormField>
      <UFormField label="Telefone"><UInput v-model="test.phone" inputmode="tel" class="w-48" /></UFormField>
      <UButton label="Enviar teste" icon="i-lucide-send" color="neutral" variant="outline" :loading="test.sending" :disabled="!test.phone" @click="sendTest" />
    </div>
    <UAlert v-if="test.error" color="error" variant="subtle" :description="test.error" class="mt-3" />
  </SPanel>
</template>
