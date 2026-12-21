import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Hero } from '../components/Hero'
import { Flash } from '../components/Flash'
import {
  ApiError,
  getChecklists,
  setChecklistAssignment,
  type Checklist,
  type ChecklistDoc,
  type ChecklistItem,
  type ChecklistStatus,
  type ChecklistTemplate,
} from '../api/client'

const STATUS_LABEL: Record<ChecklistStatus, string> = {
  valid: 'Valid',
  expiring: 'Expiring soon',
  expired: 'Expired',
  missing: 'Missing',
  undated: 'Needs review',
}

function describe(item: ChecklistItem): string {
  if (item.status === 'missing') return 'No matching document found'
  if (item.status === 'undated') return 'Found, but no expiry date to check'
  if (!item.expires) return 'On file'
  const days = item.days_left ?? 0
  if (days < 0) return `Expired ${-days} day${days === -1 ? '' : 's'} ago`
  return `Expires in ${days} day${days === 1 ? '' : 's'}${item.document?.expiry_date ? ` (${item.document.expiry_date})` : ''}`
}

function templateLabel(key: string, templates: ChecklistTemplate[]): string {
  return templates.find((t) => t.key === key)?.label ?? key
}

function ChecklistCard({
  checklist, templates, onEdit, onRemove,
}: {
  checklist: Checklist
  templates: ChecklistTemplate[]
  onEdit: () => void
  onRemove: () => void
}) {
  const { summary } = checklist
  const attention = summary.expired + summary.missing + summary.expiring + summary.undated
  // Most urgent first so problems are at the top.
  const order: ChecklistStatus[] = ['expired', 'missing', 'undated', 'expiring', 'valid']
  const items = [...checklist.items].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status))
  const [showArchived, setShowArchived] = useState(false)
  const [open, setOpen] = useState<Set<string>>(new Set())

  // Other matching files besides the one the status is based on.
  function others(item: ChecklistItem): ChecklistDoc[] {
    return item.documents.filter((d) => d.id !== item.document?.id && (showArchived || !d.archived))
  }
  function toggleOpen(id: string) {
    setOpen((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n })
  }

  return (
    <div className="card" style={{ marginTop: 18 }}>
      <div className="inline-form" style={{ justifyContent: 'space-between' }}>
        <div>
          <h1 style={{ marginBottom: 4 }}>{checklist.person}</h1>
          <div className="hint">
            {checklist.templates.map((k) => templateLabel(k, templates)).join(' + ') || 'No templates'}
            {' · '}{checklist.document_count} document{checklist.document_count === 1 ? '' : 's'} found
          </div>
        </div>
        <div className="inline-form">
          <button className="btn subtle" onClick={onEdit}>Edit</button>
          <button className="btn subtle" onClick={onRemove}>Remove</button>
        </div>
      </div>

      <p style={{ margin: '12px 0' }}>
        {attention === 0
          ? <span className="badge cl-valid">All {summary.valid} items in order</span>
          : (['expired', 'missing', 'undated', 'expiring', 'valid'] as ChecklistStatus[])
              .filter((s) => summary[s] > 0)
              .map((s) => <span key={s} className={`badge cl-${s}`} style={{ marginRight: 8 }}>{summary[s]} {STATUS_LABEL[s].toLowerCase()}</span>)}
      </p>

      <label style={{ display: 'block', margin: '0 0 10px' }}>
        <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />{' '}
        Show archived documents in the older-documents lists
      </label>

      <div className="table-wrap">
        <table style={{ minWidth: 640 }}>
          <thead>
            <tr><th>Document</th><th>Status</th><th>Detail</th><th>Matched file</th></tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const extra = others(item)
              const isOpen = open.has(item.id)
              return (
                <Fragment key={item.id}>
                  <tr>
                    <td>{item.label}</td>
                    <td><span className={`badge cl-${item.status}`}>{STATUS_LABEL[item.status]}</span></td>
                    <td className="nowrap">{describe(item)}</td>
                    <td className="filename-col">
                      {item.document
                        ? <Link to={`/documents/${item.document.id}`}>{item.document.filename}</Link>
                        : <span className="hint">—</span>}
                      {item.document?.archived && <> <span className="badge st-archived">Archived</span></>}
                      {extra.length > 0 && (
                        <div>
                          <button className="btn subtle" style={{ padding: '2px 8px', marginTop: 4 }}
                                  aria-expanded={isOpen} onClick={() => toggleOpen(item.id)}>
                            {isOpen ? 'Hide' : 'Show'} {extra.length} older/other document{extra.length === 1 ? '' : 's'}
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                  {isOpen && extra.map((d) => (
                    <tr key={`${item.id}-${d.id}`} className="hint">
                      <td colSpan={2} style={{ paddingLeft: 28 }}>↳ {item.label}</td>
                      <td className="nowrap">{d.expiry_date ? `Expires ${d.expiry_date}` : 'No expiry date'}</td>
                      <td className="filename-col">
                        <Link to={`/documents/${d.id}`}>{d.filename}</Link>
                        {d.archived && <> <span className="badge st-archived">Archived</span></>}
                      </td>
                    </tr>
                  ))}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export default function Checklists() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['checklists'], queryFn: getChecklists })
  const [person, setPerson] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [flash, setFlash] = useState<{ message: string; kind: 'success' | 'error' } | null>(null)

  const saveMutation = useMutation({
    mutationFn: ({ p, t }: { p: string; t: string[] }) => setChecklistAssignment(p, t),
    onSuccess: (_res, vars) => {
      queryClient.invalidateQueries({ queryKey: ['checklists'] })
      setFlash({ message: vars.t.length ? `Checklist saved for ${vars.p}` : `Checklist removed for ${vars.p}`, kind: 'success' })
      if (vars.t.length) { setPerson(''); setSelected([]) }
    },
    onError: (err) => setFlash({ message: err instanceof ApiError ? err.message : 'Save failed', kind: 'error' }),
  })

  const templates = data?.templates ?? []

  function toggle(key: string) {
    setSelected((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]))
  }

  return (
    <>
      <Hero
        title="Checklists"
        subtitle="Which documents each person should have on file, and whether they are still valid."
        active="checklists"
      />
      <Flash message={flash?.message ?? null} kind={flash?.kind} />

      <div className="card">
        <h1>Assign a checklist</h1>
        <p className="hint">
          Pick a person and one or more templates. Templates build on each other (for example, a work permit holder
          includes the worker and identity items), and repeated items are merged. Documents are matched by the person
          name and document type the AI extracted; fix a type on the document page if a match is wrong. These templates
          are only a starting point — requirements vary by situation and change, so confirm them with the official
          source.
        </p>
        <p className="hint">Seeing the same person under several spellings? <Link to="/people">Merge them on the People page</Link>.</p>
        <form
          onSubmit={(e) => { e.preventDefault(); if (person.trim() && selected.length) saveMutation.mutate({ p: person.trim(), t: selected }) }}
        >
          <div className="field">
            <label htmlFor="cl-person">Person</label>
            <input
              id="cl-person"
              list="cl-people"
              type="text"
              placeholder="Name as it appears on documents"
              value={person}
              onChange={(e) => setPerson(e.target.value)}
              required
            />
            <datalist id="cl-people">
              {data?.people.map((p) => <option key={p} value={p} />)}
            </datalist>
          </div>
          <div style={{ margin: '12px 0' }}>
            {templates.map((t) => (
              <label key={t.key} style={{ display: 'block', margin: '4px 0' }}>
                <input type="checkbox" checked={selected.includes(t.key)} onChange={() => toggle(t.key)} />{' '}
                <strong>{t.label}</strong>
                <span className="hint"> — {t.item_count} items{t.extends.length ? `, builds on ${t.extends.join(', ')}` : ''}</span>
              </label>
            ))}
          </div>
          <button type="submit" disabled={!person.trim() || selected.length === 0 || saveMutation.isPending}>
            Save checklist
          </button>
        </form>
      </div>

      {data && data.checklists.length === 0 && (
        <div className="card" style={{ marginTop: 18 }}>
          <div className="empty">No checklists yet. Assign one above to see what is on file and what is missing.</div>
        </div>
      )}
      {data?.checklists.map((c) => (
        <ChecklistCard
          key={c.person}
          checklist={c}
          templates={templates}
          onEdit={() => { setPerson(c.person); setSelected(c.templates); window.scrollTo({ top: 0, behavior: 'smooth' }) }}
          onRemove={() => saveMutation.mutate({ p: c.person, t: [] })}
        />
      ))}
    </>
  )
}
