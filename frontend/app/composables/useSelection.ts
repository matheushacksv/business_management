import { h } from 'vue'
import { UCheckbox } from '#components'
import type { TableColumn } from '@nuxt/ui'

/** Checkbox column for UTable; picks are kept by id, so they survive paging and filters. */
export function useSelection<T extends { id?: number | null }>(pageRows: () => T[], total?: () => number) {
  const picked = ref(new Map<number, T>()) as Ref<Map<number, T>>
  const allMatching = ref(false)
  const pageSelected = computed(() => {
    const rows = pageRows()
    return rows.length > 0 && (allMatching.value || rows.every(row => picked.value.has(row.id!)))
  })
  const canSelectAll = computed(() => !!total && pageSelected.value && !allMatching.value && total() > pageRows().length)
  const count = computed(() => allMatching.value && total ? total() : picked.value.size)

  function set(rows: T[], on: boolean) {
    const next = new Map(picked.value)
    if (allMatching.value) {
      // Leaving the global mode keeps the current page picked, except for the row/page just unchecked.
      for (const row of pageRows()) next.set(row.id!, row)
      allMatching.value = false
    }
    for (const row of rows) on ? next.set(row.id!, row) : next.delete(row.id!)
    picked.value = next
  }

  const column: TableColumn<T> = {
    id: 'pick',
    header: () => {
      const rows = pageRows()
      const n = rows.filter(row => picked.value.has(row.id!)).length
      return h(UCheckbox, {
        modelValue: allMatching.value || (n && n === rows.length) ? true : n ? 'indeterminate' : false,
        'onUpdate:modelValue': (value: unknown) => set(rows, value === true),
        'aria-label': 'Selecionar página',
      })
    },
    // stopPropagation: ticking the box must not open the row
    cell: ({ row }) => h('div', { onClick: (event: Event) => event.stopPropagation() }, h(UCheckbox, {
      modelValue: allMatching.value || picked.value.has(row.original.id!),
      'onUpdate:modelValue': (value: unknown) => set([row.original], value === true),
      'aria-label': 'Selecionar',
    })),
    meta: { class: { th: 'w-8', td: 'w-8' } },
  }

  const rows = computed(() => [...picked.value.values()])
  const ids = computed(() => [...picked.value.keys()])
  const selectAllMatching = () => { if (canSelectAll.value) allMatching.value = true }
  const resetAllMatching = () => { allMatching.value = false }
  const clear = () => {
    picked.value = new Map()
    allMatching.value = false
  }
  return { picked, rows, ids, column, count, allMatching, pageSelected, canSelectAll, selectAllMatching, resetAllMatching, clear }
}
