<script setup lang="ts">
// Assistant reply (markdown, possibly still streaming) split into segments: markdown text, GFM tables and fenced
// ```cards / ```chart JSON blocks. Text is escaped first; only app links, bold, code, lists and paragraphs become HTML.
type Card = { title: string; subtitle?: string; amount?: string | number; status?: string; link?: string }
type Chart = { title?: string; unit?: 'money' | 'number' | 'percent'; series: { label: string; value: number; compare?: number }[] }
type Segment =
  | { kind: 'text'; html: string }
  | { kind: 'table'; head: string[]; rows: string[][] }
  | { kind: 'cards'; cards: Card[] }
  | { kind: 'chart'; chart: Chart }
  | { kind: 'code'; code: string }
  | { kind: 'pending' }

const props = defineProps<{ text: string }>()

const escape = (s: string) => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', '\'': '&#39;' })[c]!)
const inline = (s: string) => s
  .replace(/\[([^\]]+)\]\((\/(?!\/)[^)\s]*)\)/g, '<a href="$2" class="font-medium text-primary hover:underline">$1</a>')
  .replace(/\*\*([^*]+)\*\*/g, '<strong class="text-highlighted">$1</strong>')
  .replace(/`([^`]+)`/g, '<code class="rounded bg-muted px-1 text-xs">$1</code>')
const cellHtml = (s: string) => inline(escape(s))

function markdown(text: string) {
  return escape(text).split(/\n{2,}/).map((block) => {
    const lines = block.split('\n')
    if (lines.every(l => /^\s*([-*•]|\d+[.)])\s/.test(l))) {
      const ordered = /^\s*\d/.test(lines[0]!)
      const items = lines.map(l => `<li>${inline(l.replace(/^\s*([-*•]|\d+[.)])\s/, ''))}</li>`).join('')
      return ordered ? `<ol class="list-decimal ps-5 space-y-1">${items}</ol>` : `<ul class="list-disc ps-5 space-y-1">${items}</ul>`
    }
    return `<p>${lines.map(l => inline(l.replace(/^#+\s*/, ''))).join('<br>')}</p>`
  }).join('')
}

const cells = (line: string) => line.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim())
const isSeparator = (line?: string) => !!line && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(line)

// Markdown text with GFM tables (header row + separator row + "|" rows) pulled out
function textSegments(text: string): Segment[] {
  const out: Segment[] = []
  const lines = text.split('\n')
  let buffer: string[] = []
  const flush = () => {
    const md = buffer.join('\n').trim()
    if (md) out.push({ kind: 'text', html: markdown(md) })
    buffer = []
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!
    const next = lines[i + 1]
    if (line.includes('|') && next?.includes('|') && isSeparator(next)) {
      flush()
      const rows: string[][] = []
      for (i += 2; i < lines.length && lines[i]!.trim() !== '' && lines[i]!.includes('|'); i++) rows.push(cells(lines[i]!))
      i--
      out.push({ kind: 'table', head: cells(line), rows })
    }
    else buffer.push(line)
  }
  flush()
  return out
}

function parseBlock(lang: string, body: string): Segment | null {
  try {
    const data = JSON.parse(body)
    if (lang === 'cards' && Array.isArray(data)) {
      const cards = data.filter((c): c is Card => typeof c?.title === 'string')
      return cards.length ? { kind: 'cards', cards } : null
    }
    if (lang === 'chart' && Array.isArray(data?.series)) {
      const series = data.series
        .filter((s: any) => typeof s?.label === 'string' && typeof s?.value === 'number' && Number.isFinite(s.value))
        .map((s: any) => ({
          label: s.label as string,
          value: s.value as number,
          compare: typeof s.compare === 'number' && Number.isFinite(s.compare) ? s.compare : undefined,
        }))
      if (!series.length) return null
      const unit = data.unit === 'money' || data.unit === 'number' || data.unit === 'percent' ? data.unit : undefined
      const title = typeof data.title === 'string' ? data.title : undefined
      return { kind: 'chart', chart: { title, unit, series } }
    }
  }
  catch { /* invalid JSON: block ignored */ }
  return null
}

const segments = computed(() => {
  const out: Segment[] = []
  const normalized = props.text.replace(/\r\n/g, '\n')
  const fence = /^[ \t]*```([^\s`\n]*)[^`\n]*(?:\n([\s\S]*?)(^[ \t]*```[ \t]*(?=\n|$)|(?![\s\S]))|(?![\s\S]))/gm
  let last = 0
  for (const m of normalized.matchAll(fence)) {
    out.push(...textSegments(normalized.slice(last, m.index)))
    last = m.index + m[0].length
    const [, lang = '', body = '', closed = ''] = m
    const special = lang === 'cards' || lang === 'chart'
    if (!closed) { if (special) out.push({ kind: 'pending' }); else if (body.trim()) out.push({ kind: 'code', code: body }) }
    else if (special) { const seg = parseBlock(lang, body); if (seg) out.push(seg) }
    else if (body.trim()) out.push({ kind: 'code', code: body.replace(/\n$/, '') })
  }
  out.push(...textSegments(normalized.slice(last)))
  return out
})

const isNumeric = (s: string) => /^[-+]?\s*(?:R\$\s*)?[-+]?\d[\d.,]*\s*%?$/.test(s.replace(/[*`]/g, '').trim())
const isNumericCol = (rows: string[][], col: number) =>
  rows.some(r => r[col] && isNumeric(r[col]!)) && rows.every(r => !r[col]?.trim() || r[col]!.trim() === '—' || isNumeric(r[col]!))

const STATUS: Record<string, { label: string; color: 'error' | 'info' | 'success' | 'warning' | 'neutral' }> = {
  late: { label: 'Atrasado', color: 'error' },
  planned: { label: 'Previsto', color: 'info' },
  realized: { label: 'Realizado', color: 'success' },
  legal: { label: 'Jurídico', color: 'warning' },
  ok: { label: 'Ok', color: 'success' },
  warning: { label: 'Atenção', color: 'warning' },
}
const appLink = (link?: string) => (link?.startsWith('/') && !link.startsWith('//') ? link : undefined)
const hasAmount = (v?: string | number) => v !== undefined && v !== null && v !== ''
const cardAmount = (v: string | number) => (Number.isFinite(Number(v)) ? formatMoney(v) : String(v))

const number = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 2 })
function chartValue(chart: Chart, v: number) {
  if (chart.unit === 'money') return formatMoney(v)
  if (chart.unit === 'percent') return formatPercent(v / 100)  // series values are percentage points (12.5 = 12,5%)
  return number.format(v)
}
const chartMax = (chart: Chart) => Math.max(...chart.series.flatMap(s => [Math.abs(s.value), Math.abs(s.compare ?? 0)]), 1e-9)
const width = (v: number, max: number) => `${Math.max((Math.abs(v) / max) * 100, v ? 1 : 0)}%`
</script>

<template>
  <div class="min-w-0 space-y-2 leading-relaxed">
    <template v-for="(seg, i) in segments" :key="i">
      <!-- eslint-disable-next-line vue/no-v-html -- escaped before formatting: only app links, bold, code and lists -->
      <div v-if="seg.kind === 'text'" class="space-y-2" v-html="seg.html" />

      <div v-else-if="seg.kind === 'table'" class="overflow-x-auto rounded-md ring ring-default">
        <table class="w-full text-xs">
          <thead class="bg-elevated">
            <tr>
              <!-- eslint-disable-next-line vue/no-v-html -->
              <th v-for="(h, j) in seg.head" :key="j" class="px-2 py-1 font-medium whitespace-nowrap text-highlighted"
                  :class="isNumericCol(seg.rows, j) ? 'text-right' : 'text-left'" v-html="cellHtml(h)" />
            </tr>
          </thead>
          <tbody class="divide-y divide-default">
            <tr v-for="(row, r) in seg.rows" :key="r">
              <!-- eslint-disable-next-line vue/no-v-html -->
              <td v-for="(c, j) in row" :key="j" class="px-2 py-1" :class="isNumeric(c) ? 'text-right tabular-nums whitespace-nowrap' : ''" v-html="cellHtml(c)" />
            </tr>
          </tbody>
        </table>
      </div>

      <div v-else-if="seg.kind === 'cards'" class="grid grid-cols-1 gap-1.5">
        <component :is="appLink(card.link) ? 'a' : 'div'" v-for="(card, j) in seg.cards" :key="j" :href="appLink(card.link)"
                   class="flex min-w-0 items-center gap-2 rounded-md px-2.5 py-1.5 ring ring-default"
                   :class="{ 'hover:bg-elevated': appLink(card.link) }">
          <div class="min-w-0 flex-1">
            <p class="truncate font-medium text-highlighted">{{ card.title }}</p>
            <p v-if="card.subtitle" class="truncate text-xs text-muted">{{ card.subtitle }}</p>
          </div>
          <div v-if="hasAmount(card.amount) || (card.status && STATUS[card.status])" class="flex shrink-0 flex-col items-end gap-0.5">
            <span v-if="hasAmount(card.amount)" class="tabular-nums font-medium">{{ cardAmount(card.amount!) }}</span>
            <UBadge v-if="card.status && STATUS[card.status]" :color="STATUS[card.status]!.color" variant="subtle" size="sm"
                    :label="STATUS[card.status]!.label" />
          </div>
        </component>
      </div>

      <div v-else-if="seg.kind === 'chart'" class="min-w-0 space-y-1.5 rounded-md p-2.5 ring ring-default">
        <p v-if="seg.chart.title" class="text-xs font-medium text-highlighted">{{ seg.chart.title }}</p>
        <div v-for="(s, j) in seg.chart.series" :key="j">
          <div class="flex justify-between gap-2 text-xs">
            <span class="truncate text-muted">{{ s.label }}</span>
            <span class="shrink-0 tabular-nums" :class="{ 'text-error': s.value < 0 }">
              {{ chartValue(seg.chart, s.value) }}
              <span v-if="s.compare !== undefined" class="text-dimmed">· {{ chartValue(seg.chart, s.compare) }}</span>
            </span>
          </div>
          <div class="mt-0.5 h-2 overflow-hidden rounded-full bg-elevated">
            <div class="h-full rounded-full" :class="s.value < 0 ? 'bg-error' : 'bg-primary'"
                 :style="{ width: width(s.value, chartMax(seg.chart)) }" />
          </div>
          <div v-if="s.compare !== undefined" class="mt-0.5 h-1 overflow-hidden rounded-full bg-elevated">
            <div class="h-full rounded-full bg-inverted/30" :style="{ width: width(s.compare, chartMax(seg.chart)) }" />
          </div>
        </div>
      </div>

      <pre v-else-if="seg.kind === 'code'" class="overflow-x-auto rounded-md bg-muted p-2 text-xs">{{ seg.code }}</pre>

      <USkeleton v-else class="h-14 w-full" />
    </template>
  </div>
</template>
