export const PLANNED_INVOICE_ISSUE_MESSAGE = 'NF de cliente só pode ser emitida quando o lançamento estiver Realizado. Realize o recebimento antes de emitir.'

export function canIssueInvoice(invoice: {
  direction: string
  done: boolean
  transaction_status: 'planned' | 'realized'
}) {
  return invoice.direction === 'issue' && !invoice.done && invoice.transaction_status === 'realized'
}

export function isPlannedInvoiceIssue(invoice: {
  direction: string
  done: boolean
  transaction_status: 'planned' | 'realized'
}) {
  return invoice.direction === 'issue' && !invoice.done && invoice.transaction_status === 'planned'
}
