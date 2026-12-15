<script setup lang="ts">
import type { NavigationMenuItem, DropdownMenuItem } from '@nuxt/ui'

const auth = useAuth()
const pageTabs = usePageTabs()

// Menu = only what the role can see (mirrors /api/me permissions)
const route = useRoute()
const keep = <T,>(list: (T | false | undefined)[]) => list.filter(Boolean) as T[]
const section = (label: string, list: (NavigationMenuItem | false)[]) => {
  const visible = keep(list)
  return visible.length ? [{ label, type: 'label' } as NavigationMenuItem, ...visible] : []
}
// Collapsible parent: closed by default, opens when the current route is inside it
const parent = (item: NavigationMenuItem, prefixes: string[], children: (NavigationMenuItem | false)[]) => {
  const visible = keep(children)
  return visible.length > 0 && { ...item, children: visible, defaultOpen: prefixes.some(p => route.path.startsWith(p)) }
}

const items = computed<NavigationMenuItem[][]>(() => {
  const can = auth.can
  const finance = [
    ...keep<NavigationMenuItem>([auth.landing() === '/' && { label: 'Início', icon: 'i-lucide-layout-dashboard', to: '/' }]),
    ...keep<NavigationMenuItem>([can('tasks') && { label: 'Tarefas', icon: 'i-lucide-list-todo', to: '/tasks' }]),
    ...section('Financeiro', [
      can('transactions') && { label: 'Lançamentos', icon: 'i-lucide-arrow-left-right', to: '/transactions' },
      can('transactions') && { label: 'Notas fiscais', icon: 'i-lucide-receipt-text', to: '/invoices' },
      can('investments') && { label: 'Investimentos', icon: 'i-lucide-piggy-bank', to: '/investments' },
      can('assets') && { label: 'Patrimônio', icon: 'i-lucide-package', to: '/assets' },
      parent({ label: 'Relatórios', icon: 'i-lucide-chart-column' }, ['/reports', '/sales/report'], [
        can('reports') && { label: 'DRE', to: '/reports/dre' },
        can('reports') && { label: 'Fluxo de caixa', to: '/reports/cash-flow' },
        can('reports') && { label: 'Análise', to: '/reports/analysis' },
        can('reports') && { label: 'Gerar relatório', to: '/reports/generator' },
        can('reports') && can('sales') && { label: 'Vendido × recebido', to: '/sales/report' },
      ]),
    ]),
  ]

  const sales = section('Comercial', [
    can('sales') && { label: 'Vendas e contratos', icon: 'i-lucide-handshake', to: '/sales', exact: true },
    can('sales') && { label: 'Catálogo', icon: 'i-lucide-package', to: '/sales/products', active: ['/sales/products', '/sales/plans', '/sales/contracts'].includes(route.path) || route.path.startsWith('/sales/contract-templates') },
    can('sales') && { label: 'Equipe', icon: 'i-lucide-users-round', to: '/sales/salespeople', active: ['/sales/salespeople', '/sales/commissions'].includes(route.path) },
    can('proposals') && { label: 'Propostas', icon: 'i-lucide-presentation', to: '/proposals' },
    can('traffic') && { label: 'Tráfego', icon: 'i-lucide-megaphone', to: '/traffic' },
  ])

  const dunning = section('Cobrança', [
    can('dunning') && { label: 'Funil', icon: 'i-lucide-phone-call', to: '/dunning', active: ['/dunning', '/dunning/stages', '/dunning/cadence'].includes(route.path) },
    can('dunning') && { label: 'Agenda', icon: 'i-lucide-calendar-days', to: '/dunning/agenda' },
    can('dunning') && { label: 'Produtividade', icon: 'i-lucide-gauge', to: '/dunning/productivity' },
  ])

  const legal = section('Jurídico', [
    can('legal') && { label: 'Funil', icon: 'i-lucide-scale', to: '/legal', active: route.path.startsWith('/legal') },
  ])

  const tools = keep<NavigationMenuItem>([
    parent({ label: 'Ferramentas', icon: 'i-lucide-calculator' }, ['/tools'], [
      { label: 'Lucro do contrato', to: '/tools/profit' },
      { label: 'Rescisão', to: '/tools/termination' },
    ]),
  ])

  const settings = keep<NavigationMenuItem>([
    can('automations') && { label: 'Automações', icon: 'i-lucide-workflow', to: '/automations', active: route.path.startsWith('/automations') },
    parent({ label: 'Cadastros', icon: 'i-lucide-folder-tree' }, ['/registers'], [
      can('contacts') && { label: 'Clientes e fornecedores', to: '/registers/contacts' },
      can('subgroups') && { label: 'Plano de contas', to: '/registers/subgroups' },
      can('accounts') && { label: 'Contas', to: '/registers/accounts' },
      can('companies') && { label: 'Empresas', to: '/registers/companies' },
    ]),
    !!auth.me.value?.is_admin && parent({ label: 'Administração', icon: 'i-lucide-settings' }, ['/admin'], [
      { label: 'Usuários', to: '/admin/users' },
      { label: 'Importar planilha', to: '/admin/import' },
      { label: 'Integrações', to: '/admin/integrations' },
      { label: 'Auditoria', to: '/admin/audit' },
    ]),
  ])

  return [finance, dunning, legal, sales, tools, settings].filter(group => group.length)
})

const colorMode = useColorMode()
const setTheme = (value: 'dark' | 'light') => (e: Event) => {
  e.preventDefault()  // keep the menu open to see the change
  colorMode.preference = value
}

const userMenu = computed<DropdownMenuItem[][]>(() => [
  [{ label: auth.me.value?.email ?? '', type: 'label' }],
  [
    { label: 'Tema escuro', icon: 'i-lucide-moon', type: 'checkbox', checked: colorMode.value === 'dark', onSelect: setTheme('dark') },
    { label: 'Tema claro', icon: 'i-lucide-sun', type: 'checkbox', checked: colorMode.value === 'light', onSelect: setTheme('light') },
  ],
  [
    { label: 'Alterar senha', icon: 'i-lucide-key-round', onSelect: () => { passwordOpen.value = true } },
    { label: 'Sair', icon: 'i-lucide-log-out', onSelect: () => auth.logout() },
  ],
])

const { api, unwrap, notifyError, notifySuccess } = useApi()
const passwordOpen = ref(false)
const password = reactive({ current_password: '', new_password: '', repeat_password: '' })
const saving = ref(false)
watch(passwordOpen, open => { if (open) Object.assign(password, { current_password: '', new_password: '', repeat_password: '' }) })
async function changePassword() {
  saving.value = true
  try {
    await unwrap(api.POST('/api/me/password', { body: password }))
    passwordOpen.value = false
    notifySuccess('Senha alterada')
  } catch (e) {
    notifyError(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <UDashboardGroup unit="rem" storage="local">
    <UDashboardSidebar
      collapsible
      resizable
      :default-size="16"
      :min-size="13"
      :max-size="22"
      :ui="{ root: 'bg-(--s-sidebar) border-default', footer: 'border-t border-default' }"
    >
      <template #header="{ collapsed }">
        <NuxtLink to="/" class="flex w-full min-w-0 items-center gap-2 px-1 py-1">
          <SLogo class="shrink-0" :class="collapsed ? 'w-full h-auto' : 'h-6 w-auto'" />
          <span v-if="!collapsed" class="min-w-0 font-display leading-tight tracking-tight">
            <span class="block text-xs text-muted">Grupo</span>
            <span class="block truncate font-semibold text-highlighted">Enriquecedor</span>
          </span>
        </NuxtLink>
      </template>

      <template #default="{ collapsed }">
        <UDashboardSearchButton :collapsed="collapsed" label="Buscar" class="mb-2" />
        <UNavigationMenu
          v-for="(group, i) in items"
          :key="i"
          :items="collapsed ? group.filter(item => item.type !== 'label') : group"
          :collapsed="collapsed"
          orientation="vertical"
          tooltip
          popover
          :class="i > 0 ? 'mt-2 pt-2 border-t border-default' : ''"
        />
      </template>

      <template #footer="{ collapsed }">
        <div class="flex w-full items-center gap-1" :class="collapsed ? 'flex-col' : ''">
          <AppNotifications :collapsed="collapsed" />
          <UDropdownMenu :items="userMenu" :content="{ align: 'start' }" :class="collapsed ? 'w-full' : 'min-w-0 flex-1'">
            <UButton
              color="neutral"
              variant="ghost"
              block
              :square="collapsed"
              icon="i-lucide-circle-user-round"
              :label="collapsed ? undefined : (auth.me.value?.name || auth.me.value?.email)"
              :class="collapsed ? '' : 'justify-start'"
            >
              <template v-if="!collapsed" #trailing>
                <UBadge :label="auth.me.value?.is_superuser ? 'Superusuário' : (LABELS.role[auth.me.value?.role ?? ''] ?? '')"
                        variant="subtle" size="sm" class="ms-auto" />
              </template>
            </UButton>
          </UDropdownMenu>
        </div>
      </template>
    </UDashboardSidebar>

    <slot />
    <AppGlobalSearch :menu="[...items, Object.values(pageTabs).map(g => ({ label: g.label, children: g.items }))]" />

    <UModal v-model:open="passwordOpen" title="Alterar senha">
      <template #body>
        <form id="change-password" class="flex flex-col gap-3" @submit.prevent="changePassword">
          <UFormField label="Senha atual" required>
            <UInput v-model="password.current_password" type="password" autocomplete="current-password" class="w-full" />
          </UFormField>
          <UFormField label="Nova senha" required>
            <UInput v-model="password.new_password" type="password" autocomplete="new-password" class="w-full" />
          </UFormField>
          <UFormField label="Repita a nova senha" required
                      :error="password.repeat_password && password.repeat_password !== password.new_password ? 'Senhas diferentes' : undefined">
            <UInput v-model="password.repeat_password" type="password" autocomplete="new-password" class="w-full" />
          </UFormField>
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton label="Cancelar" color="neutral" variant="ghost" @click="passwordOpen = false" />
          <UButton type="submit" form="change-password" label="Salvar" :loading="saving"
                   :disabled="!password.current_password || !password.new_password || password.new_password !== password.repeat_password" />
        </div>
      </template>
    </UModal>
    <AppFloatingActions />
    <AssistantPanel v-if="auth.me.value?.is_admin" />
  </UDashboardGroup>
</template>
