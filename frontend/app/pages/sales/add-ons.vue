<script setup lang="ts">
import { h } from 'vue'
import type { components } from '~/types/api'

type AddOn = components['schemas']['AddOnOut']
definePageMeta({ permission: ['sales', 'view'] })
const { api, unwrap } = useApi()
const lookups = useLookups()

const columns = [
  { accessorKey: 'name', header: 'Adicional' },
  { accessorKey: 'active', header: 'Situação', cell: ({ row }: any) => h('span', { class: row.original.active ? 'text-success' : 'text-dimmed' }, row.original.active ? 'Ativo' : 'Inativo') },
]
const fields = [
  { key: 'name', label: 'Nome', required: true },
  { key: 'active', label: 'Ativo', type: 'switch' as const },
  { key: 'deliverables', label: 'Entregáveis do contrato', type: 'textarea' as const },
]
</script>

<template>
  <AppCrud
    title="Catálogo" tabs="catalog" module="sales" singular="Adicional"
    :columns="columns" :fields="fields" :search-keys="['name']"
    :load="() => unwrap(api.GET('/api/add-on', { params: { query: {} } })) as Promise<AddOn[]>"
    :create="(d) => unwrap(api.POST('/api/add-on', { body: { name: d.name, deliverables: d.deliverables } }))"
    :update="(id, d) => unwrap(api.PATCH('/api/add-on/{add_on_id}', { params: { path: { add_on_id: id } }, body: d }))"
    :remove="(id) => unwrap(api.DELETE('/api/add-on/{add_on_id}', { params: { path: { add_on_id: id } } }))"
    @changed="lookups.refresh('addOns')"
  />
</template>
