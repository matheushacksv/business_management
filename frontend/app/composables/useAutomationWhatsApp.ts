import type { components } from '~/types/api'

type Session = components['schemas']['WhatsAppSessionOut']
type Group = components['schemas']['WhatsAppGroupOut']

type Lookup<T> = { items: T[]; loading: boolean; error: string; loadedAt: number }

function lookupState<T>(): Lookup<T> {
  return { items: [], loading: false, error: '', loadedAt: 0 }
}

async function loadLookup<T>(state: Lookup<T>, load: () => Promise<T[]>, force: boolean) {
  if (state.loading || (!force && Date.now() - state.loadedAt < 300_000)) return
  state.loading = true
  state.error = ''
  try {
    state.items = await load()
    state.loadedAt = Date.now()
  } catch (error) {
    state.error = error instanceof Error ? error.message : 'Não foi possível consultar o WhatsApp.'
  } finally {
    state.loading = false
  }
}

export function useAutomationWhatsApp() {
  const { api, unwrap } = useApi()
  const sessions = useState('automation-whatsapp-sessions', lookupState<Session>)
  const groups = useState<Record<string, Lookup<Group>>>('automation-whatsapp-groups', () => ({}))

  function loadSessions(force = false) {
    return loadLookup(sessions.value, () => unwrap(api.GET('/api/automations/whatsapp/sessions')), force)
  }

  function loadGroups(session: string, force = false) {
    // Prefix the gateway ID so it cannot collide with object properties.
    const key = `session:${session}`
    groups.value[key] ??= lookupState<Group>()
    return loadLookup(groups.value[key], () => unwrap(api.GET('/api/automations/whatsapp/sessions/{session_id}/groups', {
      params: { path: { session_id: session } },
    })), force)
  }

  return { sessions, groupsFor: (session: string) => groups.value[`session:${session}`], loadSessions, loadGroups }
}

export function whatsappDestination(params: Record<string, any>) {
  const legacy = !params.target && typeof params.to === 'string' && !!params.to.trim()
  if (!legacy) return { legacy, target: params.target, phone: params.phone }
  const to = params.to.trim()
  return { legacy, target: to === 'customer' ? 'customer' : 'phone', phone: to === 'customer' ? undefined : to }
}

export function useAutomationStickerImage() {
  const base = useRuntimeConfig().public.apiBase
  return (id: number) => `${base}/api/automations/stickers/${id}/image`
}
