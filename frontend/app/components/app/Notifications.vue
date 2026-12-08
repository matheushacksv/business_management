<script setup lang="ts">
import type { components } from '~/types/api'

type Notification = components['schemas']['NotificationOut']
const props = withDefaults(defineProps<{ collapsed?: boolean }>(), { collapsed: false })
const { api, unwrap, notifyError, notifySuccess } = useApi()
const auth = useAuth()
const open = ref(false)
const items = ref<Notification[]>([])
const unreadCount = ref(0)
const markingAll = ref(false)
let poll: ReturnType<typeof setInterval> | undefined
let loading = false

async function load() {
  if (loading) return
  loading = true
  try {
    const data = await unwrap(api.GET('/api/notification'))
    items.value = data.items
    unreadCount.value = data.unread_count
  } catch {
    // Background polling must not repeatedly interrupt the user with toasts.
  } finally {
    loading = false
  }
}

const relative = new Intl.RelativeTimeFormat('pt-BR', { numeric: 'auto' })
function relativeDate(value: string) {
  const seconds = (new Date(value).getTime() - Date.now()) / 1000
  if (Math.abs(seconds) < 60) return 'agora'
  const units = [
    ['year', 365 * 86400], ['month', 30 * 86400], ['week', 7 * 86400], ['day', 86400],
    ['hour', 3600], ['minute', 60],
  ] as const
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit)
  }
  return formatDateTime(value)
}

async function openNotification(notification: Notification) {
  try {
    if (!notification.read_at) {
      await unwrap(api.POST('/api/notification/{notification_id}/read', {
        params: { path: { notification_id: notification.id } },
      }))
      notification.read_at = new Date().toISOString()
      unreadCount.value = Math.max(0, unreadCount.value - 1)
    }
    open.value = false
    if (notification.link) await navigateTo(notification.link)
  } catch (e) {
    notifyError(e)
  }
}

async function markAllRead() {
  markingAll.value = true
  try {
    await unwrap(api.POST('/api/notification/read-all'))
    const now = new Date().toISOString()
    items.value.forEach(item => { item.read_at ??= now })
    unreadCount.value = 0
    notifySuccess('Notificações marcadas como lidas')
  } catch (e) {
    notifyError(e)
  } finally {
    markingAll.value = false
  }
}

watch(() => auth.me.value?.id, id => {
  items.value = []
  unreadCount.value = 0
  if (id) load()
})

onMounted(() => {
  load()
  poll = setInterval(load, 60_000)
  window.addEventListener('focus', load)
})
onBeforeUnmount(() => {
  clearInterval(poll)
  window.removeEventListener('focus', load)
})
</script>

<template>
  <UPopover v-model:open="open" :content="{ side: props.collapsed ? 'right' : 'top', align: 'start' }" @update:open="value => value && load()">
    <UTooltip text="Notificações" :disabled="open">
      <UChip :text="unreadCount > 99 ? '99+' : String(unreadCount)" :show="unreadCount > 0" size="3xl" color="error" inset>
        <UButton
          icon="i-lucide-bell"
          color="neutral"
          variant="ghost"
          square
          :aria-label="unreadCount ? `Notificações (${unreadCount} não lidas)` : 'Notificações'"
          :class="props.collapsed ? 'w-full' : ''"
        />
      </UChip>
    </UTooltip>

    <template #content>
      <div class="flex max-h-[70dvh] w-[24rem] max-w-[calc(100vw-2rem)] flex-col">
        <div class="flex items-center justify-between gap-3 border-b border-default px-3 py-2">
          <h2 class="font-display text-sm font-semibold text-highlighted">Notificações</h2>
          <UButton
            label="Marcar todas como lidas"
            size="xs"
            color="neutral"
            variant="ghost"
            :loading="markingAll"
            :disabled="!unreadCount"
            @click="markAllRead"
          />
        </div>
        <div v-if="items.length" class="min-h-0 divide-y divide-default overflow-y-auto">
          <button
            v-for="notification in items"
            :key="notification.id"
            type="button"
            class="flex w-full cursor-pointer gap-3 px-3 py-3 text-left transition hover:bg-elevated/60"
            :class="!notification.read_at ? 'bg-primary/5' : ''"
            @click="openNotification(notification)"
          >
            <span class="mt-1.5 size-2 shrink-0 rounded-full" :class="!notification.read_at ? 'bg-primary' : 'bg-transparent'" />
            <span class="min-w-0 flex-1">
              <span class="block text-sm" :class="!notification.read_at ? 'font-semibold text-highlighted' : 'text-toned'">
                {{ notification.title }}
              </span>
              <span v-if="notification.body" class="mt-0.5 block whitespace-pre-line text-xs text-muted">{{ notification.body }}</span>
              <span class="mt-1 block text-xs text-dimmed" :title="formatDateTime(notification.created_at)">
                {{ relativeDate(notification.created_at) }}
              </span>
            </span>
            <UIcon v-if="notification.link" name="i-lucide-chevron-right" class="mt-1 size-4 shrink-0 text-dimmed" />
          </button>
        </div>
        <div v-else class="flex flex-col items-center gap-2 px-4 py-10 text-center text-sm text-muted">
          <UIcon name="i-lucide-bell-off" class="size-6 text-dimmed" />
          <span>Nenhuma notificação</span>
        </div>
      </div>
    </template>
  </UPopover>
</template>
