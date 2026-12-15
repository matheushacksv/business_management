import type { components } from '~/types/api'

type S = components['schemas']
export type Catalog = S['AutomationCatalogOut']
export type CatalogAction = S['CatalogAction']
export type CatalogParam = S['CatalogParam']
export type CatalogField = S['CatalogField']
export type RunStatus = S['AutomationRunOut']['status']

export const RUN_STATUS: Record<string, { label: string; color: 'neutral' | 'info' | 'warning' | 'success' | 'error' }> = {
  pending: { label: 'Pendente', color: 'neutral' },
  running: { label: 'Em execução', color: 'info' },
  waiting: { label: 'Em espera', color: 'warning' },
  succeeded: { label: 'Concluído', color: 'success' },
  failed: { label: 'Falhou', color: 'error' },
  skipped: { label: 'Ignorado', color: 'neutral' },
}

export const WAIT_UNITS = [
  { label: 'Minutos', value: 'minutes' }, { label: 'Horas', value: 'hours' }, { label: 'Dias', value: 'days' },
]

/** Catalog (triggers, fields, operators, actions) fetched once per session. */
export function useAutomationCatalog() {
  const { api, unwrap } = useApi()
  const catalog = useState<Catalog | null>('automation-catalog', () => null)
  async function ensure() {
    catalog.value ??= await unwrap(api.GET('/api/automations/catalog'))
    return catalog.value
  }
  const triggerLabel = (key?: string | null) => catalog.value?.triggers.find(t => t.key === key)?.label ?? key ?? ''
  const action = (key?: string | null) => catalog.value?.actions.find(a => a.key === key)
  const field = (name?: string | null) => catalog.value?.fields.find(f => f.name === name)
  return { catalog, ensure, triggerLabel, action, field }
}

export const ACTION_ICONS: Record<string, string> = {
  'pipedrive.move_stage': 'i-lucide-kanban',
  'pipedrive.add_note': 'i-lucide-sticky-note',
  'pipedrive.create_activity': 'i-lucide-calendar-plus',
  'pipedrive.update_field': 'i-lucide-pencil-line',
  'system.create_task': 'i-lucide-list-todo',
  'system.notify': 'i-lucide-bell',
  'system.whatsapp': 'i-lucide-message-circle',
}

/** Per-node highlight/status shown on the canvas while inspecting a run. */
export function useAutomationRunMarks() {
  return {
    statuses: useState<Record<string, string>>('automation-node-status', () => ({})),
    focus: useState<string | null>('automation-node-focus', () => null),
  }
}

type Lookup = 'stages' | 'deal-fields' | 'activity-types' | 'users'
type LookupState = { items: any[]; loading: boolean; error: string | null; loaded: boolean }

/** Pipedrive lookups (cached per editor session); `error` carries the readable backend message. */
export function usePipedriveLookup(kind: Lookup) {
  const { api, unwrap } = useApi()
  const state = useState<LookupState>(`pipedrive-${kind}`, () => ({ items: [], loading: false, error: null, loaded: false }))
  const paths = {
    stages: '/api/automations/pipedrive/stages',
    'deal-fields': '/api/automations/pipedrive/deal-fields',
    'activity-types': '/api/automations/pipedrive/activity-types',
    users: '/api/automations/pipedrive/users',
  } as const
  async function load(force = false) {
    if (state.value.loading || (state.value.loaded && !force)) return
    state.value.loading = true
    try {
      state.value.items = await unwrap(api.GET(paths[kind] as any, {} as any)) as any[]
      state.value.error = null
    } catch (e: any) {
      state.value.error = e?.message ?? 'Erro ao carregar do Pipedrive'
    } finally {
      state.value.loading = false
      state.value.loaded = true
    }
  }
  return { state, load }
}
