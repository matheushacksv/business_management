<script setup lang="ts">
import type { components } from '~/types/api'

type Signer = components['schemas']['ContractSignerIn']
const props = defineProps<{ companyId: number }>()
const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('users').catch(notifyError)

const blank = (): Signer => ({ name: '', email: '', cpf: '', phone: '', require_selfie: false, email_code: false })
const contractor = ref<Signer>(blank())
const witnesses = ref<Signer[]>([])
const client = reactive({ contract_client_selfie: false, contract_client_email_code: false })
const userId = ref<number | undefined>()
const saving = ref(false)

onMounted(async () => {
  try {
    const [signers, company] = await Promise.all([
      unwrap(api.GET('/api/company/{company_id}/contract-signers', { params: { path: { company_id: props.companyId } } })),
      unwrap(api.GET('/api/company/{company_id}', { params: { path: { company_id: props.companyId } } })),
    ])
    contractor.value = signers.contractor ?? blank()
    witnesses.value = signers.witnesses
    Object.assign(client, { contract_client_selfie: company.contract_client_selfie, contract_client_email_code: company.contract_client_email_code })
  } catch (e) {
    notifyError(e)
  }
})

// The system user only fills the contractor's name and e-mail, both stay editable
watch(userId, (id) => {
  const user = lookups.cache.value.users?.find(u => u.id === id)
  if (user) Object.assign(contractor.value, { name: user.name || user.email, email: user.email })
})

async function save() {
  saving.value = true
  try {
    await unwrap(api.PUT('/api/company/{company_id}/contract-signers', {
      params: { path: { company_id: props.companyId } },
      body: { contractor: contractor.value.name.trim() ? contractor.value : null, witnesses: witnesses.value.filter(w => w.name.trim()) },
    }))
    await unwrap(api.PATCH('/api/company/{company_id}', { params: { path: { company_id: props.companyId } }, body: client }))
    notifySuccess('Assinaturas salvas')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="space-y-3 border-t border-default pt-4">
    <h3 class="text-sm font-medium text-highlighted">Assinaturas do contrato</h3>

    <div class="space-y-2">
      <p class="text-xs font-medium text-muted">Contratado</p>
      <div class="grid grid-cols-6 items-end gap-2">
        <USelectMenu v-model="userId" :items="lookups.options.users.value" value-key="value" placeholder="Usuário do sistema" class="col-span-6" />
        <UInput v-model="contractor.name" placeholder="Nome" class="col-span-3" />
        <UInput v-model="contractor.email" type="email" placeholder="E-mail" class="col-span-3" />
        <UInput v-model="contractor.cpf" placeholder="CPF" class="col-span-2" />
        <USwitch v-model="contractor.require_selfie" label="Selfie" class="col-span-2" />
        <USwitch v-model="contractor.email_code" label="Código por e-mail" class="col-span-2" />
      </div>
    </div>

    <div class="space-y-2">
      <div class="flex items-center justify-between">
        <p class="text-xs font-medium text-muted">Testemunhas</p>
        <UButton label="Adicionar" icon="i-lucide-plus" color="neutral" variant="ghost" size="xs" @click="witnesses.push(blank())" />
      </div>
      <div v-for="(w, index) in witnesses" :key="index" class="grid grid-cols-6 items-center gap-2">
        <UInput v-model="w.name" placeholder="Nome" class="col-span-3" />
        <UInput v-model="w.email" type="email" placeholder="E-mail" class="col-span-3" />
        <UInput v-model="w.cpf" placeholder="CPF" class="col-span-2" />
        <USwitch v-model="w.require_selfie" label="Selfie" class="col-span-1" />
        <USwitch v-model="w.email_code" label="Código por e-mail" class="col-span-2" />
        <UButton icon="i-lucide-trash-2" color="error" variant="ghost" size="xs" aria-label="Remover" @click="witnesses.splice(index, 1)" />
      </div>
    </div>

    <div class="space-y-2">
      <p class="text-xs font-medium text-muted">Contratante</p>
      <div class="flex gap-6">
        <USwitch v-model="client.contract_client_selfie" label="Selfie" />
        <USwitch v-model="client.contract_client_email_code" label="Código por e-mail" />
      </div>
    </div>

    <UButton label="Salvar assinaturas" icon="i-lucide-check" size="sm" :loading="saving" @click="save" />
  </section>
</template>
