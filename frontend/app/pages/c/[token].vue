<script setup lang="ts">
import type { components } from '~/types/api'

type Partner = components['schemas']['FormPartnerOut']

definePageMeta({ layout: 'auth', public: true })
useHead({ meta: [{ name: 'robots', content: 'noindex' }] })

const { api, notifyError } = useApi()
const token = String(useRoute().params.token)
const MARITAL = ['solteiro(a)', 'casado(a)', 'divorciado(a)', 'viúvo(a)', 'em união estável']
const digits = (value: string) => value.replace(/\D/g, '')
const blankPartner = (): Partner => ({ name: '', cpf: '', nationality: 'brasileira', marital_status: '', address: '', email: '', phone: '' })

const loading = ref(true)
const closed = ref(false)
const done = ref(false)
const missing = ref(false)
const companyName = ref('')
const planName = ref('')
const sending = ref(false)
const dueDays = ref<number[]>([])
const asksDueDay = ref(false)
const errors = ref<Record<string, string>>({})
const form = reactive({
  kind: 'company' as 'company' | 'person', name: '', document: '', email: '', phone: '', postal_code: '',
  address_street: '', address_number: '', address_complement: '', address_district: '', address_city: '', address_state: '',
  state_registration: '', no_state_registration: false,
  partners: [blankPartner()] as Partner[],
  due_day: undefined as number | undefined,
})

onMounted(async () => {
  const { data, response } = await api.GET('/api/public/contract-form/{token}', { params: { path: { token } } })
  loading.value = false
  if (!data) {
    missing.value = response.status === 404
    if (!missing.value) notifyError(new Error('Não foi possível carregar o formulário'))
    return
  }
  companyName.value = data.company_name
  planName.value = data.plan_name
  closed.value = data.closed
  if (data.closed) return
  const { partners, submitted, closed: _c, company_name, plan_name, due_days, asks_due_day, ...fields } = data
  dueDays.value = due_days ?? []
  asksDueDay.value = !!asks_due_day
  Object.assign(form, fields, { partners: partners?.length ? partners : [blankPartner()] })
})

const isCompany = computed(() => form.kind === 'company')
watch(() => form.state_registration, value => { if (value) form.no_state_registration = false })
watch(() => form.no_state_registration, checked => { if (checked) form.state_registration = '' })

// Receita: the CNPJ is checked when the field loses focus; the company name and address come prefilled
async function checkCnpj() {
  const document = digits(form.document)
  delete errors.value.document
  if (!isCompany.value || document.length !== 14) return
  const { data, error } = await api.POST('/api/public/contract-form/{token}/cnpj', { params: { path: { token } }, body: { document } })
  if (error) {
    Object.assign(errors.value, (error as any).errors ?? {})
    return
  }
  if (data?.checked) {
    form.name = data.name || form.name
    if (data.address) {
      Object.assign(form, {
        postal_code: data.address.postal_code, address_street: data.address.street, address_number: data.address.number,
        address_complement: data.address.complement, address_district: data.address.district, address_city: data.address.city,
        address_state: data.address.state,
      })
    }
  }
}

async function lookupCep() {
  const cep = digits(form.postal_code)
  if (cep.length !== 8) return
  const { data } = await api.GET('/api/public/contract-form/{token}/cep/{cep}', { params: { path: { token, cep } } })
  if (!data) {
    errors.value.postal_code = 'CEP não encontrado'
    return
  }
  delete errors.value.postal_code
  Object.assign(form, { address_street: data.street || form.address_street, address_district: data.district || form.address_district, address_city: data.city, address_state: data.state })
}

async function submit() {
  sending.value = true
  errors.value = {}
  try {
    const { response, error } = await api.POST('/api/public/contract-form/{token}', {
      params: { path: { token } },
      body: {
        ...form, document: digits(form.document), phone: digits(form.phone), postal_code: digits(form.postal_code),
        address_state: form.address_state.toUpperCase(), due_day: asksDueDay.value ? form.due_day : null,
        partners: isCompany.value ? form.partners.map(p => ({ ...p, cpf: digits(p.cpf), phone: digits(p.phone) })) : [],
      },
    })
    if (response.status === 204) {
      done.value = true
    } else if (response.status === 422 && (error as any)?.errors) {
      errors.value = (error as any).errors
      await nextTick()
      document.querySelector('[data-error]')?.scrollIntoView({ block: 'center' })
    } else if (response.status === 400) {
      closed.value = true
    } else {
      notifyError(new Error('Confira os dados e tente de novo'))
    }
  } finally {
    sending.value = false
  }
}
const err = (key: string) => errors.value[key]
</script>

<template>
  <div class="w-full max-w-2xl py-6 flex flex-col gap-4">
    <SLogo class="mx-auto h-10 w-auto" />
    <div v-if="loading" class="text-center text-muted">Carregando…</div>
    <div v-else-if="missing" class="s-panel p-6 text-center">Link não encontrado</div>
    <div v-else-if="closed" class="s-panel p-6 text-center">
      <h1 class="font-display text-xl font-semibold">Formulário encerrado</h1>
    </div>
    <div v-else-if="done" class="s-panel p-6 text-center">
      <h1 class="font-display text-xl font-semibold">Obrigado!</h1>
      <p class="mt-2 text-muted">Recebemos os seus dados.</p>
    </div>
    <form v-else class="s-panel p-4 sm:p-6 flex flex-col gap-4" novalidate @submit.prevent="submit">
      <div>
        <h1 class="font-display text-xl font-semibold">{{ companyName }}</h1>
        <p v-if="planName" class="text-muted">{{ planName }}</p>
      </div>

      <UFormField label="Tipo">
        <URadioGroup v-model="form.kind" orientation="horizontal" :items="[{ label: 'Pessoa jurídica', value: 'company' }, { label: 'Pessoa física', value: 'person' }]" />
      </UFormField>

      <div class="grid gap-3 sm:grid-cols-2">
        <UFormField :label="isCompany ? 'CNPJ' : 'CPF'" :error="err('document')" :data-error="err('document') ? '' : undefined">
          <UInput v-model="form.document" inputmode="numeric" autocomplete="off" class="w-full" @blur="checkCnpj" />
        </UFormField>
        <UFormField :label="isCompany ? 'Razão social' : 'Nome completo'" :error="err('name')" :data-error="err('name') ? '' : undefined">
          <UInput v-model="form.name" class="w-full" />
        </UFormField>
        <UFormField label="E-mail" :error="err('email')" :data-error="err('email') ? '' : undefined"><UInput v-model="form.email" type="email" class="w-full" /></UFormField>
        <UFormField label="Telefone" :error="err('phone')" :data-error="err('phone') ? '' : undefined"><UInput v-model="form.phone" inputmode="tel" class="w-full" /></UFormField>
      </div>

      <div v-if="isCompany" class="grid gap-3 sm:grid-cols-2">
        <UFormField label="Inscrição Estadual" :error="err('state_registration')" :data-error="err('state_registration') ? '' : undefined">
          <UInput v-model="form.state_registration" :disabled="form.no_state_registration" maxlength="30" class="w-full" />
        </UFormField>
        <div class="flex items-end pb-2">
          <UCheckbox v-model="form.no_state_registration" label="Empresa sem Inscrição Estadual" />
        </div>
      </div>

      <div class="grid gap-3 sm:grid-cols-6">
        <UFormField label="CEP" class="sm:col-span-2" :error="err('postal_code')" :data-error="err('postal_code') ? '' : undefined">
          <UInput v-model="form.postal_code" inputmode="numeric" class="w-full" @blur="lookupCep" />
        </UFormField>
        <UFormField label="Rua" class="sm:col-span-4" :error="err('address_street')" :data-error="err('address_street') ? '' : undefined"><UInput v-model="form.address_street" class="w-full" /></UFormField>
        <UFormField label="Número" class="sm:col-span-2" :error="err('address_number')" :data-error="err('address_number') ? '' : undefined"><UInput v-model="form.address_number" class="w-full" /></UFormField>
        <UFormField label="Complemento" class="sm:col-span-4"><UInput v-model="form.address_complement" class="w-full" /></UFormField>
        <UFormField label="Bairro" class="sm:col-span-2" :error="err('address_district')" :data-error="err('address_district') ? '' : undefined"><UInput v-model="form.address_district" class="w-full" /></UFormField>
        <UFormField label="Cidade" class="sm:col-span-3" :error="err('address_city')" :data-error="err('address_city') ? '' : undefined"><UInput v-model="form.address_city" class="w-full" /></UFormField>
        <UFormField label="UF" class="sm:col-span-1" :error="err('address_state')" :data-error="err('address_state') ? '' : undefined"><UInput v-model="form.address_state" maxlength="2" class="w-full" /></UFormField>
      </div>

      <section v-if="isCompany" class="flex flex-col gap-3">
        <div class="flex items-center justify-between">
          <h2 class="font-medium">Sócios</h2>
          <UButton label="Adicionar sócio" icon="i-lucide-plus" color="neutral" variant="outline" size="sm" @click="form.partners.push(blankPartner())" />
        </div>
        <p v-if="err('partners')" class="text-sm text-error" data-error>{{ err('partners') }}</p>
        <div v-for="(partner, i) in form.partners" :key="i" class="grid gap-3 rounded-lg border border-default p-3 sm:grid-cols-2">
          <UFormField label="Nome" :error="err(`partners.${i}.name`)" :data-error="err(`partners.${i}.name`) ? '' : undefined"><UInput v-model="partner.name" class="w-full" /></UFormField>
          <UFormField label="CPF" :error="err(`partners.${i}.cpf`)" :data-error="err(`partners.${i}.cpf`) ? '' : undefined"><UInput v-model="partner.cpf" inputmode="numeric" class="w-full" /></UFormField>
          <UFormField label="Nacionalidade" :error="err(`partners.${i}.nationality`)" :data-error="err(`partners.${i}.nationality`) ? '' : undefined"><UInput v-model="partner.nationality" class="w-full" /></UFormField>
          <UFormField label="Estado civil" :error="err(`partners.${i}.marital_status`)" :data-error="err(`partners.${i}.marital_status`) ? '' : undefined">
            <USelect v-model="partner.marital_status" :items="MARITAL" class="w-full" />
          </UFormField>
          <UFormField label="Endereço residencial" class="sm:col-span-2" :error="err(`partners.${i}.address`)" :data-error="err(`partners.${i}.address`) ? '' : undefined"><UInput v-model="partner.address" class="w-full" /></UFormField>
          <UFormField label="E-mail" :error="err(`partners.${i}.email`)" :data-error="err(`partners.${i}.email`) ? '' : undefined"><UInput v-model="partner.email" type="email" class="w-full" /></UFormField>
          <UFormField label="Telefone (WhatsApp)" :error="err(`partners.${i}.phone`)" :data-error="err(`partners.${i}.phone`) ? '' : undefined"><UInput v-model="partner.phone" inputmode="tel" class="w-full" /></UFormField>
          <div v-if="form.partners.length > 1" class="sm:col-span-2 flex justify-end">
            <UButton label="Remover" icon="i-lucide-trash-2" color="error" variant="outline" size="sm" @click="form.partners.splice(i, 1)" />
          </div>
        </div>
      </section>

      <UFormField v-if="asksDueDay" label="Dia de vencimento das parcelas" required :error="err('due_day')" :data-error="err('due_day') ? '' : undefined">
        <USelect v-model="form.due_day" :items="dueDays.map(d => ({ label: `Dia ${d}`, value: d }))" class="w-full" />
      </UFormField>

      <UButton type="submit" label="Enviar" size="lg" block :loading="sending" />
    </form>
  </div>
</template>
