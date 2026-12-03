<script setup lang="ts">
import type { components } from '~/types/api'

type Config = components['schemas']['ZapSignConfigOut']
type State = Config & { api_token: string; saving: boolean }

const { api, unwrap, notifyError, notifySuccess } = useApi()
const toState = (c: Config): State => ({ ...c, api_token: '', saving: false })
const config = ref<State>()

async function load() {
  config.value = toState(await unwrap(api.GET('/api/integrations/zapsign')))
}
onMounted(() => load().catch(notifyError))

const copy = (text: string) => navigator.clipboard.writeText(text).then(() => notifySuccess('Copiado'))

async function save() {
  const c = config.value
  if (!c) return
  c.saving = true
  try {
    const saved = await unwrap(api.PUT('/api/integrations/zapsign', {
      body: { api_token: c.api_token || null, sandbox: c.sandbox, require_selfie: c.require_selfie, send_email: c.send_email, email_code: c.email_code },
    }))
    config.value = toState(saved)
    notifySuccess('Salvo')
  } catch (e) {
    notifyError(e)
  } finally {
    c.saving = false
  }
}
</script>

<template>
  <SPanel v-if="config" title="ZapSign">
    <div class="grid gap-4 md:grid-cols-2">
      <UFormField label="Token da API">
        <UInput v-model="config.api_token" type="password" autocomplete="off" :placeholder="config.has_token ? '••••••••' : ''" class="w-full" />
      </UFormField>
      <div class="flex flex-wrap items-end gap-6 pb-2">
        <USwitch v-model="config.sandbox" label="Sandbox" />
        <USwitch v-model="config.require_selfie" label="Exigir selfie" />
        <USwitch v-model="config.send_email" label="Enviar link por e-mail" />
        <USwitch v-model="config.email_code" label="Código por e-mail" />
      </div>
      <UFormField label="Webhook" class="md:col-span-2">
        <UInput :model-value="config.webhook_url" readonly class="w-full">
          <template #trailing>
            <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar URL" @click="copy(config.webhook_url)" />
          </template>
        </UInput>
      </UFormField>
    </div>
    <UButton label="Salvar" icon="i-lucide-check" class="mt-4" :loading="config.saving" @click="save" />
  </SPanel>
</template>
