<script setup lang="ts">
// Public link + password (shown once): commission statements, NFs for the accountant
const open = defineModel<boolean>('open', { default: false })
defineProps<{ url: string, password: string, expires: string }>()
const { notifySuccess } = useApi()
const copy = (text: string) => navigator.clipboard.writeText(text).then(() => notifySuccess('Copiado'))
</script>

<template>
  <UModal v-model:open="open" title="Link público">
    <template #body>
      <div class="flex flex-col gap-3">
        <UFormField label="Link">
          <UInput :model-value="url" readonly class="w-full">
            <template #trailing>
              <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar link" @click="copy(url)" />
            </template>
          </UInput>
        </UFormField>
        <UFormField label="Senha">
          <UInput :model-value="password" readonly class="w-full font-mono">
            <template #trailing>
              <UButton icon="i-lucide-copy" color="neutral" variant="link" size="sm" aria-label="Copiar senha" @click="copy(password)" />
            </template>
          </UInput>
        </UFormField>
        <p class="text-xs text-muted">Expira em {{ formatDate(expires) }}</p>
      </div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton label="Copiar link e senha" icon="i-lucide-copy" @click="copy(`${url}\nSenha: ${password}`)" />
      </div>
    </template>
  </UModal>
</template>
