import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Hero } from '../components/Hero'
import { Flash } from '../components/Flash'
import {
  ApiError,
  getPeople,
  mergePeople,
  undoPeopleMerge,
  type PeopleGroup,
} from '../api/client'

type FlashState = { message: string; kind: 'success' | 'error' } | null

function GroupCard({
  group, busy, onMerge,
}: {
  group: PeopleGroup
  busy: boolean
  onMerge: (variants: string[], canonical: string) => void
}) {
  const [checked, setChecked] = useState<string[]>(group.variants.map((v) => v.name))
  const [canonical, setCanonical] = useState(group.canonical)
  const listId = `grp-${group.canonical.replace(/\W+/g, '-')}`

  function toggle(name: string) {
    setChecked((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]))
  }

  return (
    <div className="card" style={{ marginTop: 14 }}>
      <div className="hint">{group.documents} documents across {group.variants.length} spellings</div>
      <div style={{ margin: '8px 0' }}>
        {group.variants.map((v) => (
          <label key={v.name} style={{ display: 'block', margin: '4px 0' }}>
            <input type="checkbox" checked={checked.includes(v.name)} onChange={() => toggle(v.name)} />{' '}
            <strong>{v.name}</strong> <span className="hint">— {v.count} document{v.count === 1 ? '' : 's'}</span>
          </label>
        ))}
      </div>
      <form
        className="inline-form"
        onSubmit={(e) => { e.preventDefault(); if (canonical.trim() && checked.length) onMerge(checked, canonical.trim()) }}
      >
        <label htmlFor={listId}>Merge into</label>
        <input id={listId} list={`${listId}-opts`} value={canonical} onChange={(e) => setCanonical(e.target.value)} required />
        <datalist id={`${listId}-opts`}>
          {group.variants.map((v) => <option key={v.name} value={v.name} />)}
        </datalist>
        <button type="submit" disabled={busy || !canonical.trim() || checked.length === 0}>Merge</button>
      </form>
    </div>
  )
}

export default function People() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['people'], queryFn: getPeople })
  const [flash, setFlash] = useState<FlashState>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [target, setTarget] = useState('')

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ['people'] })
    queryClient.invalidateQueries({ queryKey: ['checklists'] })
    queryClient.invalidateQueries({ queryKey: ['documents'] })
  }

  const mergeMutation = useMutation({
    mutationFn: ({ variants, canonical }: { variants: string[]; canonical: string }) => mergePeople(variants, canonical),
    onSuccess: (res) => {
      refresh()
      setSelected([])
      setTarget('')
      setFlash({ message: `Renamed ${res.updated} document${res.updated === 1 ? '' : 's'} to ${res.canonical}`, kind: 'success' })
    },
    onError: (err) => setFlash({ message: err instanceof ApiError ? err.message : 'Merge failed', kind: 'error' }),
  })

  const undoMutation = useMutation({
    mutationFn: (id: number) => undoPeopleMerge(id),
    onSuccess: (res) => {
      refresh()
      setFlash({ message: `Restored ${res.restored} document${res.restored === 1 ? '' : 's'}`, kind: 'success' })
    },
    onError: (err) => setFlash({ message: err instanceof ApiError ? err.message : 'Undo failed', kind: 'error' }),
  })

  const people = data?.people ?? []
  const busy = mergeMutation.isPending

  function toggle(name: string) {
    setSelected((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]))
  }

  return (
    <>
      <Hero
        title="People"
        subtitle="Merge different spellings of the same person so Browse, search and checklists agree."
        active="people"
      />
      <Flash message={flash?.message ?? null} kind={flash?.kind} />

      <div className="card">
        <h1>Suggested merges</h1>
        <p className="hint">
          Names that look like the same person: different capitals or word order, a missing space, a small typo, or a
          first name that belongs to exactly one fuller name. Review each group, untick any spelling that is really
          someone else, and choose the name to keep. Future documents using a merged spelling are renamed automatically.
        </p>
        {data && data.suggestions.length === 0 && <div className="empty">No duplicate-looking names found.</div>}
        {data?.suggestions.map((g) => (
          <GroupCard
            key={g.variants.map((v) => v.name).join('|')}
            group={g}
            busy={busy}
            onMerge={(variants, canonical) => mergeMutation.mutate({ variants, canonical })}
          />
        ))}
      </div>

      <div className="card" style={{ marginTop: 18 }}>
        <h1>All people</h1>
        <p className="hint">
          Tick any names to merge them by hand, for example a misspelling or a stray value. Entries with several people
          in one value are shown with a badge; they still match each person on checklists, but merging them picks a
          single person for those documents.
        </p>
        <form
          className="inline-form"
          onSubmit={(e) => { e.preventDefault(); if (target.trim() && selected.length) mergeMutation.mutate({ variants: selected, canonical: target.trim() }) }}
        >
          <label htmlFor="people-target">Merge {selected.length} selected into</label>
          <input id="people-target" list="people-all" value={target} onChange={(e) => setTarget(e.target.value)} required />
          <datalist id="people-all">
            {people.map((p) => <option key={p.name} value={p.name} />)}
          </datalist>
          <button type="submit" disabled={busy || !target.trim() || selected.length === 0}>Merge selected</button>
        </form>
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table style={{ minWidth: 420 }}>
            <thead><tr><th></th><th>Name</th><th>Documents</th></tr></thead>
            <tbody>
              {people.map((p) => (
                <tr key={p.name}>
                  <td><input type="checkbox" checked={selected.includes(p.name)} onChange={() => toggle(p.name)} aria-label={`Select ${p.name}`} /></td>
                  <td>{p.name}{p.multi && <> <span className="badge st-archived">Several people</span></>}</td>
                  <td>{p.count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {data && people.length === 0 && <div className="empty">No people found yet.</div>}
      </div>

      {data && data.merges.length > 0 && (
        <div className="card" style={{ marginTop: 18 }}>
          <h1>Recent merges</h1>
          <p className="hint">Undo restores the original spellings on documents you have not edited since. Checklist assignments stay combined.</p>
          <div className="table-wrap">
            <table style={{ minWidth: 420 }}>
              <thead><tr><th>Merged into</th><th>Documents</th><th>When</th><th></th></tr></thead>
              <tbody>
                {data.merges.map((m) => (
                  <tr key={m.id}>
                    <td>{m.canonical}</td>
                    <td>{m.documents}</td>
                    <td className="nowrap">{m.created_at.replace('T', ' ')}</td>
                    <td><button className="btn subtle" disabled={undoMutation.isPending} onClick={() => undoMutation.mutate(m.id)}>Undo</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  )
}
