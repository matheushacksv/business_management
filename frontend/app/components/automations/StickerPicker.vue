<script setup lang="ts">
import type { components } from '~/types/api'

type Sticker = components['schemas']['AutomationStickerOut']

defineProps<{ readonly?: boolean }>()
const model = defineModel<number[]>({ default: () => [] })
const auth = useAuth()
const { api, unwrap, raw, notifyError, notifySuccess } = useApi()
const confirm = useConfirm()
const imageUrl = useAutomationStickerImage()

const stickers = ref<Sticker[]>([])
const loading = ref(false)
const uploading = ref(false)
const deleting = ref<number>()
const showUpload = ref(false)
const name = ref('')
const file = ref<File>()

async function load() {
  loading.value = true
  try {
    stickers.value = await unwrap(api.GET('/api/automations/stickers'))
  } catch (error) {
    notifyError(error, 'Falha ao carregar figurinhas')
  } finally {
    loading.value = false
  }
}

async function upload() {
  if (!file.value || !name.value.trim() || uploading.value) return
  uploading.value = true
  const body = new FormData()
  body.set('name', name.value.trim())
  body.set('file', file.value)
  try {
    const response = await raw('/api/automations/stickers', { method: 'POST', body })
    const sticker: Sticker = await response.json()
    await load()
    model.value = [...model.value, sticker.id]
    showUpload.value = false
    name.value = ''
    file.value = undefined
    notifySuccess('Figurinha enviada')
  } catch (error) {
    notifyError(error, 'Falha ao enviar a figurinha')
  } finally {
    uploading.value = false
  }
}

function toggle(id: number) {
  model.value = model.value.includes(id) ? model.value.filter(item => item !== id) : [...model.value, id]
}

async function remove(sticker: Sticker) {
  if (deleting.value || !await confirm({ title: 'Excluir figurinha?', description: sticker.name })) return
  deleting.value = sticker.id
  try {
    await unwrap(api.DELETE('/api/automations/stickers/{sticker_id}', { params: { path: { sticker_id: sticker.id } } }))
    stickers.value = stickers.value.filter(item => item.id !== sticker.id)
    model.value = model.value.filter(item => item !== sticker.id)
    notifySuccess('Figurinha excluída')
  } catch (error) {
    notifyError(error, 'Falha ao excluir a figurinha')
  } finally {
    deleting.value = undefined
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-2">
    <div class="flex flex-wrap gap-1">
      <UButton label="Limpar seleção" :variant="model.length ? 'ghost' : 'soft'" color="neutral" size="xs"
               :disabled="readonly || !model.length" @click="model = []" />
      <span v-if="model.length" class="self-center text-xs text-muted">
        {{ model.length }} {{ model.length === 1 ? 'selecionada' : 'selecionadas' }}
      </span>
      <UButton v-if="!readonly && auth.can('automations', 'create')" label="Enviar figurinha" icon="i-lucide-upload"
               color="neutral" variant="outline" size="xs" @click="showUpload = true" />
    </div>
    <p class="text-xs text-muted">Com mais de uma, uma é sorteada a cada envio.</p>
    <USkeleton v-if="loading" class="h-16 w-full" />
    <div v-else-if="stickers.length" class="grid grid-cols-3 gap-1.5">
      <div v-for="sticker in stickers" :key="sticker.id" class="relative min-w-0">
        <button type="button" :title="sticker.name" :aria-pressed="model.includes(sticker.id)" :disabled="readonly"
                class="flex w-full flex-col items-center gap-1 rounded-md border border-default p-1 text-xs hover:bg-elevated"
                :class="{ 'ring-2 ring-primary': model.includes(sticker.id) }" @click="toggle(sticker.id)">
          <UIcon v-if="model.includes(sticker.id)" name="i-lucide-circle-check"
                 class="absolute left-1 top-1 size-4 text-primary" />
          <img :src="imageUrl(sticker.id)" alt="" loading="lazy" class="size-12 object-contain">
          <span class="max-w-full truncate">{{ sticker.name }}</span>
        </button>
        <UButton v-if="!readonly && auth.can('automations', 'delete')" icon="i-lucide-trash-2" size="xs" color="error"
                 variant="soft" class="absolute right-0.5 top-0.5" :aria-label="`Excluir ${sticker.name}`"
                 :loading="deleting === sticker.id" :disabled="deleting != null" @click="remove(sticker)" />
      </div>
    </div>

    <UModal v-model:open="showUpload" title="Enviar figurinha" description="PNG, JPG, GIF ou WebP de até 2 MB.">
      <template #body>
        <form id="automation-sticker-upload" class="space-y-3" @submit.prevent="upload">
          <UFormField label="Nome" required>
            <UInput v-model="name" maxlength="160" required class="w-full" />
          </UFormField>
          <UFormField label="Imagem" required>
            <UFileUpload v-model="file" accept="image/png,image/jpeg,image/gif,image/webp"
                         label="Selecione a imagem" class="min-h-28 w-full" />
          </UFormField>
        </form>
      </template>
      <template #footer>
        <UButton label="Cancelar" color="neutral" variant="ghost" :disabled="uploading" @click="showUpload = false" />
        <UButton label="Enviar" type="submit" form="automation-sticker-upload" :loading="uploading"
                 :disabled="!name.trim() || !file" />
      </template>
    </UModal>
  </div>
</template>
