<script setup lang="ts">
import type { components } from '~/types/api'

type Asset = components['schemas']['AssetOut']
type AssetStatus = components['schemas']['AssetStatus']
const props = defineProps<{ asset: Asset | null, categories: string[], locations: string[] }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ saved: [] }>()
const { api, unwrap, notifyError, notifySuccess } = useApi()
const lookups = useLookups()
lookups.ensure('salespeople').catch(notifyError)

const state = reactive({
  name: '', category: '', model: '', purchase_date: '', value: 0,
  responsible_ids: [] as number[], location: '', status: 'active' as AssetStatus, notes: '',
})
const saving = ref(false)
const title = computed(() => props.asset ? `Editar ${props.asset.code}` : 'Novo item')

watch(open, (value) => {
  if (!value) return
  Object.assign(state, {
    name: props.asset?.name ?? '', category: props.asset?.category ?? '', model: props.asset?.model ?? '',
    purchase_date: props.asset?.purchase_date ?? '', value: Number(props.asset?.value ?? 0),
    responsible_ids: props.asset?.responsibles.map(person => person.id) ?? [], location: props.asset?.location ?? '',
    status: (props.asset?.status ?? 'active') as AssetStatus, notes: props.asset?.notes ?? '',
  })
})

async function save() {
  if (!state.name.trim()) {
    notifyError('Informe o Item', 'Dados incompletos')
    return
  }
  saving.value = true
  const body = {
    name: state.name.trim(), category: state.category.trim(), model: state.model.trim(),
    purchase_date: state.purchase_date || null, value: Number(state.value || 0).toFixed(2),
    responsible_ids: state.responsible_ids, location: state.location.trim(), status: state.status, notes: state.notes.trim(),
  }
  try {
    if (props.asset) {
      await unwrap(api.PUT('/api/assets/{asset_id}', { params: { path: { asset_id: props.asset.id! } }, body }))
    } else {
      await unwrap(api.POST('/api/assets', { body }))
    }
    notifySuccess(props.asset ? 'Item atualizado' : 'Item criado')
    open.value = false
    emit('saved')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" :title="title" :ui="{ content: 'max-w-2xl' }">
    <template #body>
      <UForm :state="state" class="grid gap-4 sm:grid-cols-2" @submit="save">
        <UFormField label="Item" name="name" required class="sm:col-span-2">
          <UInput v-model="state.name" class="w-full" autofocus />
        </UFormField>
        <UFormField label="Categoria" name="category">
          <UInputMenu v-model="state.category" :items="categories" mode="autocomplete" class="w-full" />
        </UFormField>
        <UFormField label="Localização" name="location">
          <UInputMenu v-model="state.location" :items="locations" mode="autocomplete" class="w-full" />
        </UFormField>
        <UFormField label="Marca/Modelo" name="model" class="sm:col-span-2">
          <UInput v-model="state.model" class="w-full" />
        </UFormField>
        <UFormField label="Data de compra" name="purchase_date">
          <UInput v-model="state.purchase_date" type="date" class="w-full" />
        </UFormField>
        <UFormField label="Valor" name="value">
          <UInputNumber v-model="state.value" :min="0" :step="0.01" :increment="false" :decrement="false"
                        :format-options="{ style: 'currency', currency: 'BRL' }" locale="pt-BR" class="w-full" />
        </UFormField>
        <UFormField label="Responsáveis" name="responsible_ids">
          <USelectMenu v-model="state.responsible_ids" :items="lookups.options.salespeople.value" value-key="value" multiple
                       class="w-full" />
        </UFormField>
        <UFormField label="Status" name="status" required>
          <USelect v-model="state.status" :items="ASSET_STATUS_OPTIONS" class="w-full" />
        </UFormField>
        <UFormField label="Observações" name="notes" class="sm:col-span-2">
          <UTextarea v-model="state.notes" :rows="3" class="w-full" />
        </UFormField>
        <div class="flex justify-end gap-2 sm:col-span-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="open = false" />
          <UButton type="submit" :label="asset ? 'Salvar' : 'Criar'" :loading="saving" />
        </div>
      </UForm>
    </template>
  </UModal>
</template>
