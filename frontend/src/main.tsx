import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import './style.css'

type Case = {
  id: string; shipment_id: string; incident_id: string; brand: string | null; reason_code: string | null
  status: string; action_status: string | null; language: string; attempted_at: string; owner_name: string | null
  desk_request_id: string | null; request_revision: number | null; original_date: string | null
  original_slot: string | null; requested_date: string | null; requested_slot: string | null
  request_timestamp: string | null; review_kind: string | null; request_priority: number | null
  request_owner: string | null; request_status: string | null; outcome: string | null
  evidence: string | null; updated_date: string | null; updated_slot: string | null
}
type EventEntry = { event: string; time: string; sequence: string; text?: string; actor?: string; action?: string }
type Timeline = { case: Case; events: EventEntry[] }
type Metrics = { chat_ready: number; chat_opened: number; resolved: number; recovery_action_pct: number | null; median_resolution_seconds: number | null }
type Session = { operator: string; csrf_token: string }
type MenuOption = { label: string; text: string; intent: string; revision: number }
type Thread = { messages: EventEntry[]; can_reply: boolean; language: string; operator: string | null; handoff: boolean; options: MenuOption[] }

class ApiError extends Error {
  constructor(public status: number) { super(status === 503 ? 'The action is still pending. Try again shortly.' : 'This request could not be completed.') }
}
async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, { ...init, headers: { 'Content-Type': 'application/json', ...init.headers } })
  if (!response.ok) throw new ApiError(response.status)
  return response.status === 204 ? undefined as T : response.json()
}
const post = (body: unknown, headers = {}) => ({ method: 'POST', body: JSON.stringify(body), headers })
const states: Record<string, string> = {
  open: 'Open', awaiting_confirmation: 'Awaiting confirmation', write_pending: 'Write pending',
  handoff: 'Needs a person', human: 'Human owned', resolved: 'Resolved',
  resolved_with_desk_request: 'Change requested', suppressed: 'Opted out', superseded: 'Superseded',
}
const reasons: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: 'Unreachable', ADDRESS_ISSUE: 'Address issue',
  COD_NOT_READY: 'Cash unavailable', CUSTOMER_REFUSED: 'Refused', FUTURE_DELIVERY_REQUESTED: 'Requested another day',
}
const languages: Record<string, string> = { en: 'English', hi: 'Hindi', hinglish: 'Hinglish', ta: 'Tamil' }
const time = (value: string) => new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' }).format(new Date(value))
const short = (value: string) => value.slice(0, 8).toUpperCase()
const humanize = (value: string) => value.replaceAll('_', ' ')

function Brand() {
  return <div className="brand"><span aria-hidden="true" className="symbol">↗</span><span>Winster Relay</span></div>
}

function useRefresh(refresh: () => void) {
  useEffect(() => {
    refresh()
    const onTick = () => { if (document.visibilityState === 'visible') refresh() }
    const timer = window.setInterval(onTick, 5000)
    window.addEventListener('focus', onTick)
    return () => { window.clearInterval(timer); window.removeEventListener('focus', onTick) }
  }, [refresh])
}

function SignIn({ ready }: { ready: (session: Session) => void }) {
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    setWorking(true); setError('')
    try {
      ready(await api<Session>('/api/desk/login', post({ operator: fields.get('operator'), password: fields.get('password') })))
    } catch { setError('Check your operator name and password.') }
    finally { setWorking(false) }
  }
  return <main className="login"><section className="login-card">
    <Brand /><h1>Delivery recovery desk</h1>
    <p className="muted">Sign in to review failed deliveries and take over customer conversations.</p>
    <form onSubmit={login}>
      <label>Operator name<input name="operator" autoComplete="username" required /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
      {error && <p role="alert" className="error">{error}</p>}
      <button disabled={working} type="submit">{working ? 'Signing in…' : 'Sign in'}</button>
    </form>
  </section></main>
}

function Filter({ label, options, value, change }: { label: string; options: Record<string, string>; value: string; change: (value: string) => void }) {
  return <label className="filter">{label}<select value={value} onChange={event => change(event.target.value)}>
    <option value="">All</option>{Object.entries(options).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
  </select></label>
}

function Ops({ session, logout }: { session: Session; logout: () => void }) {
  const [cases, setCases] = useState<Case[] | null>(null)
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [detail, setDetail] = useState<Timeline | null>(null)
  const [selected, setSelected] = useState('')
  const [status, setStatus] = useState('')
  const [reason, setReason] = useState('')
  const [language, setLanguage] = useState('')
  const [brand, setBrand] = useState('')
  const [next, setNext] = useState<string | null>(null)
  const [pages, setPages] = useState<string[]>([])
  const [revision, setRevision] = useState(0)
  const [updated, setUpdated] = useState('')
  const [error, setError] = useState('')
  const [actionError, setActionError] = useState<{ caseId: string; text: string } | null>(null)
  const [link, setLink] = useState<{ caseId: string; href: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const fetchID = useRef(0)
  const filters = new URLSearchParams(Object.fromEntries(Object.entries({
    status, reason, language, brand, cursor: pages.at(-1) ?? '',
  }).filter(([, value]) => value))).toString()
  const csrf = { 'X-CSRF-Token': session.csrf_token }
  const refresh = useCallback(async () => {
    const id = ++fetchID.current
    try {
      const [page, stats, timeline] = await Promise.all([
        api<{ cases: Case[]; next_cursor: string | null }>(`/api/desk/cases?${filters}`),
        api<Metrics>('/api/desk/metrics'),
        selected ? api<Timeline>(`/api/desk/cases/${selected}`) : Promise.resolve(null),
      ])
      if (id !== fetchID.current) return
      setCases(page.cases); setNext(page.next_cursor); setMetrics(stats); setDetail(timeline)
      setUpdated(new Date().toISOString()); setError('')
      if (!selected && page.cases.length) setSelected(page.cases[0].id)
    } catch (err) {
      if (id !== fetchID.current) return
      if (err instanceof ApiError && err.status === 401) logout()
      else setError('Could not refresh. Showing the last successful result.')
    }
  }, [filters, selected, logout, revision])
  useRefresh(refresh)
  function filter(change: (value: string) => void, value: string) {
    fetchID.current++
    change(value); setPages([]); setSelected(''); setDetail(null); setLink(null)
  }
  async function act(kind: 'takeover' | 'chat-link' | 'messages' | 'request' | 'request/decision', body = {}) {
    const caseId = detail?.case.id
    if (!caseId || caseId !== selected) return false
    setBusy(true); setActionError(null)
    try {
      const response = await api<{ token?: string } | undefined>(`/api/desk/cases/${caseId}/${kind}`, post(body, csrf))
      if (kind === 'chat-link' && response?.token) {
        setLink({ caseId, href: `${location.origin}/#chat=${encodeURIComponent(response.token)}` }); setCopied(false)
      }
      setRevision(value => value + 1)
      return true
    } catch {
      setActionError({ caseId, text: 'The action could not be completed. Refresh the case and try again.' })
      return false
    }
    finally { setBusy(false) }
  }
  const visibleDetail = detail?.case.id === selected ? detail : null
  const caseData = visibleDetail?.case
  const duration = metrics?.median_resolution_seconds
  return <main className="desk">
    <header className="top"><Brand /><div className="top-actions"><span>{session.operator}</span>
      <button className="secondary" onClick={async () => {
        try { await api('/api/desk/logout', post({}, csrf)); logout() }
        catch { setError('Could not sign out. Try again.') }
      }}>Sign out</button></div></header>
    <section className="board">
      <div className="headline"><div><h1>Recovery desk</h1><p className="muted">NDR queue and shipment history</p></div>
        <span className="freshness">{updated ? `Updated ${time(updated)} IST` : 'Waiting for updates'}</span></div>
      {error && <p role="alert" className="error">{error}</p>}
      <div className="metrics">
        <Metric name="Chats ready" value={metrics?.chat_ready} />
        <Metric name="Chats opened" value={metrics?.chat_opened} />
        <Metric name="Resolved" value={metrics?.resolved} />
        <Metric name="Rescue action rate" value={metrics?.recovery_action_pct == null ? undefined : `${Math.round(metrics.recovery_action_pct)}%`} />
        <Metric name="Median time to resolve" value={duration == null ? undefined : `${Math.max(1, Math.round(duration / 60))} min`} />
      </div>
      <p className="muted">Rescue action rate is the share of chats with a TMS-confirmed rebooking, address correction, or prepaid request. Outbound contact and verified delivery rates are unavailable in this web-chat pilot.
        {metrics && ` Chats without an acknowledged outcome: ${metrics.chat_ready - metrics.resolved}.`}
      </p>
      <div className="work">
        <section className="cases" aria-label="NDR queue">
          <div className="panel-head"><h2>Cases</h2></div>
          <div className="filters">
            <Filter label="Status" options={states} value={status} change={value => filter(setStatus, value)} />
            <Filter label="Reason" options={reasons} value={reason} change={value => filter(setReason, value)} />
            <Filter label="Language" options={languages} value={language} change={value => filter(setLanguage, value)} />
            <label className="filter">Brand<input value={brand} onChange={event => filter(setBrand, event.target.value)} placeholder="All brands" /></label>
          </div>
          {cases === null ? <p className="empty">Loading cases…</p> : !cases.length ? <p className="empty">No cases match these filters.</p> :
            <ul className="case-list">{cases.map(item =>
              <li key={item.id}><button className={item.id === selected ? 'case selected' : 'case'} onClick={() => {
                fetchID.current++
                setSelected(item.id); setDetail(null); setLink(null); setActionError(null)
              }}>
                <span><strong>{reasons[item.reason_code ?? ''] ?? 'Delivery issue'}</strong><small>{item.brand ?? 'Brand unavailable'} · {languages[item.language]}</small></span>
                <span><span className={`badge ${item.status}`}>{states[item.status] ?? item.status}</span><small>#{short(item.incident_id)}</small></span>
              </button></li>
            )}</ul>}
          {pages.length > 0 && <button className="secondary more" onClick={() => setPages(values => values.slice(0, -1))}>Previous cases</button>}
          {next && <button className="secondary more" onClick={() => setPages(values => [...values, next])}>Next cases</button>}
        </section>
        <section className="detail" aria-label="Selected shipment">
          {caseData && visibleDetail ? <>
            <div className="panel-head case-head"><div><h2>Shipment #{short(caseData.shipment_id)}</h2>
              <p className="muted">{caseData.brand} · {states[caseData.status] ?? caseData.status}</p></div>
              <div className="case-actions">
                <button className="secondary" disabled={busy || ['suppressed', 'superseded', 'resolved'].includes(caseData.status)} onClick={() => void act('chat-link')}>Chat link</button>
                <button disabled={busy || !!caseData.owner_name || ['suppressed', 'superseded', 'resolved'].includes(caseData.status)} onClick={() => void act('takeover')}>
                  {caseData.owner_name ? `Owned by ${caseData.owner_name}` : 'Take over'}</button>
              </div>
            </div>
            {actionError?.caseId === caseData.id && <p className="error inset" role="alert">{actionError.text}</p>}
            {link?.caseId === caseData.id && <div className="link inset"><span>Private customer link</span>
              <button className="secondary" onClick={async () => {
                try { await navigator.clipboard.writeText(link.href); setCopied(true) }
                catch { setActionError({ caseId: caseData.id, text: 'Could not copy the link. You can open the chat instead.' }) }
              }}>{copied ? 'Copied' : 'Copy link'}</button>
              <a href={link.href} target="_blank" rel="noreferrer">Open chat ↗</a></div>}
            <div className="detail-grid">
              <div className="conversation"><h3>Conversation</h3><Messages events={visibleDetail.events.filter(item => item.text !== undefined)} /></div>
              <div className="timeline"><h3>Timeline</h3><ol>
                {visibleDetail.events.filter(item => item.text === undefined).map(item => <li key={`${item.event}-${item.sequence}`}>
                  <strong>{humanize(item.event)}{item.action ? ` · ${humanize(item.action)}` : ''}</strong>
                  <small>{time(item.time)}{item.actor ? ` · ${item.actor}` : ''}</small>
                </li>)}</ol></div>
            </div>
            {caseData.desk_request_id && caseData.request_status === 'pending' &&
              <DeskRequestPanel key={`${caseData.desk_request_id}:${caseData.request_revision}`} item={caseData}
                owned={caseData.owner_name === session.operator} busy={busy}
                act={(kind, body) => act(kind, body)} />}
            {caseData.owner_name === session.operator &&
              ['human', 'handoff', 'resolved_with_desk_request'].includes(caseData.status) &&
              <div>{caseData.action_status !== 'acknowledged' && <p className="muted inset">Booking unconfirmed. Check the timeline before promising a delivery window.</p>}<Composer key={caseData.id} submit={text => act('messages', { text })} disabled={busy} /></div>}
          </> : <p className="empty">{selected ? 'Loading shipment…' : 'Select a case to see its conversation and timeline.'}</p>}
        </section>
      </div>
    </section>
  </main>
}

function Metric({ name, value }: { name: string; value?: number | string }) {
  return <div className="metric"><span>{name}</span><strong>{value ?? '—'}</strong></div>
}

function Messages({ events }: { events: EventEntry[] }) {
  return <ol className="messages" aria-label="Messages">
    {events.map(event => <li key={`${event.event}-${event.sequence}`} className={event.event === 'customer' ? 'bubble customer' : 'bubble'}>
      <small>{event.event === 'customer' ? 'Customer' : event.event === 'operator' ? 'Operator' : 'Delivery desk'} · {time(event.time)}</small>
      <div>{event.text}</div>
    </li>)}
  </ol>
}

function Composer({ submit, disabled, placeholder = 'Write a message' }: { submit: (text: string) => Promise<boolean>; disabled: boolean; placeholder?: string }) {
  const [text, setText] = useState('')
  async function send(event: FormEvent) {
    event.preventDefault()
    const value = text.trim()
    if (value && !disabled && await submit(value)) setText('')
  }
  return <form className="composer" onSubmit={send}>
    <input aria-label={placeholder} placeholder={placeholder} value={text} onChange={event => setText(event.target.value)} maxLength={4000} />
    <button disabled={disabled || !text.trim()} type="submit">Send</button>
  </form>
}

function DeskRequestPanel({ item, owned, busy, act }: {
  item: Case; owned: boolean; busy: boolean
  act: (kind: 'request' | 'request/decision', body: Record<string, unknown>) => Promise<boolean>
}) {
  const [requestedDate, setRequestedDate] = useState(item.requested_date ?? '')
  const [requestedSlot, setRequestedSlot] = useState(item.requested_slot ?? '')
  const [status, setStatus] = useState<'approved' | 'rejected' | 'cancelled'>('approved')
  const [evidence, setEvidence] = useState('')
  const [outcome, setOutcome] = useState('')
  const [updatedDate, setUpdatedDate] = useState(item.original_date ?? '')
  const [updatedSlot, setUpdatedSlot] = useState(item.original_slot ?? '')
  const [error, setError] = useState('')
  const revision = item.request_revision ?? 1
  const approved = status === 'approved'
  async function revise(event: FormEvent) {
    event.preventDefault()
    setError('')
    await act('request', {
      requested_date: requestedDate || null, requested_slot: requestedSlot || null, expected_revision: revision,
    })
  }
  async function decide(event: FormEvent) {
    event.preventDefault()
    setError('')
    if (approved && (!evidence.trim() || !updatedDate || !updatedSlot)) {
      setError('Approval needs dispatch evidence and the updated date and slot.'); return
    }
    if (!approved && !outcome.trim()) {
      setError('Record the outcome before closing this request.'); return
    }
    await act('request/decision', {
      status,
      evidence: approved ? evidence.trim() : null,
      outcome: approved ? null : outcome.trim(),
      updated_date: approved ? updatedDate : null,
      updated_slot: approved ? updatedSlot : null,
      expected_revision: revision,
    })
  }
  return <section className="request-panel" aria-label="Confirmed booking change request">
    <div className="request-head"><h3>Change request · {humanize(item.review_kind ?? 'standard')} review</h3>
      <small>Revision {revision} · priority {item.request_priority ?? 0} · {item.request_owner ?? 'Unassigned'}</small></div>
    <div className="request-summary">
      <span><small>Original acknowledged booking</small><strong>{item.original_date ?? '—'} · {item.original_slot ?? '—'}</strong></span>
      <span><small>Customer requested</small><strong>{item.requested_date ?? 'Any day'} · {item.requested_slot ?? 'Any slot'}</strong></span>
    </div>
    <p className="muted inset">Review only. The original booking stays in place; Dellivery must confirm any amendment.</p>
    {!owned && <p className="muted inset">Take over this case before reviewing the request.</p>}
    {error && <p role="alert" className="error inset">{error}</p>}
    {owned && <div className="request-forms">
      <form className="request-form" onSubmit={revise}>
        <h3>Revise requested replacement</h3>
        <div className="form-row"><label>Date<input type="date" value={requestedDate} onChange={e => setRequestedDate(e.target.value)} /></label>
          <label>Slot<select value={requestedSlot} onChange={e => setRequestedSlot(e.target.value)}>
            <option value="">Any slot</option><option value="morning">Morning</option>
            <option value="afternoon">Afternoon</option><option value="evening">Evening</option></select></label></div>
        <button className="secondary" disabled={busy} type="submit">Save revision</button>
      </form>
      <form className="request-form" onSubmit={decide}>
        <h3>Record review outcome</h3>
        <div className="form-row"><label>Decision<select value={status} onChange={e => setStatus(e.target.value as typeof status)}>
          <option value="approved">Approved with evidence</option>
          <option value="rejected">Rejected</option><option value="cancelled">Cancelled</option></select></label></div>
        {approved ? <>
          <div className="form-row"><label>Updated date<input type="date" value={updatedDate} onChange={e => setUpdatedDate(e.target.value)} required /></label>
            <label>Updated slot<select value={updatedSlot} onChange={e => setUpdatedSlot(e.target.value)}>
              <option value="morning">Morning</option><option value="afternoon">Afternoon</option>
              <option value="evening">Evening</option></select></label></div>
          <label>Dispatch evidence<input value={evidence} onChange={e => setEvidence(e.target.value)} placeholder="Dellivery confirmation reference" maxLength={1000} required /></label>
        </> : <label>Outcome<input value={outcome} onChange={e => setOutcome(e.target.value)} placeholder="Why the change could not be made" maxLength={1000} required /></label>}
        <button disabled={busy} type="submit">Close request</button>
      </form>
    </div>}
  </section>
}

function Chat({ token }: { token: string }) {
  const [thread, setThread] = useState<Thread | null>(null)
  const [loadError, setLoadError] = useState('')
  const [sendError, setSendError] = useState('')
  const [sending, setSending] = useState(false)
  const [composerVersion, setComposerVersion] = useState(0)
  const [pending, setPending] = useState<{
    text: string; client_message_id: string; after: string; proposal_revision?: number
  } | null>(null)
  const refresh = useCallback(async () => {
    try {
      setThread(await api<Thread>('/api/chat/state', { headers: { Authorization: `Bearer ${token}` } }))
      setLoadError('')
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setLoadError('This chat link is no longer available.'); setThread(null)
      } else setLoadError('Could not refresh the conversation.')
    }
  }, [token])
  useRefresh(refresh)
  useEffect(() => {
    if (pending && thread?.messages.some(message =>
      message.event === 'receipt' && BigInt(message.sequence) > BigInt(pending.after),
    )) {
      setPending(null); setSendError(''); setComposerVersion(value => value + 1)
    }
  }, [pending, thread])
  async function send(text: string, proposalRevision?: number) {
    setSending(true); setSendError('')
    const body = pending?.text === text && pending.proposal_revision === proposalRevision ? pending : {
      text, client_message_id: crypto.randomUUID(), after: thread?.messages.at(-1)?.sequence ?? '0',
      proposal_revision: proposalRevision,
    }
    setPending(body)
    try {
      await api('/api/chat/messages', post({
        text: body.text, client_message_id: body.client_message_id,
        ...(body.proposal_revision !== undefined ? { proposal_revision: body.proposal_revision } : {}),
      }, {
        Authorization: `Bearer ${token}`,
      }))
      setPending(null)
      await refresh()
      return true
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && proposalRevision !== undefined) {
        setPending(null)
        await refresh()
      }
      setSendError(err instanceof ApiError ? err.message : 'Could not send. Try again.')
      return false
    } finally { setSending(false) }
  }
  return <main className="chat"><section className="chat-card">
    <header className="chat-head"><Brand /><h1>Delivery chat</h1>
      <p>{thread?.operator ? `${thread.operator} · Delivery desk` :
        thread?.can_reply && thread.handoff ? 'Waiting for the delivery desk' : 'Delivery assistance'}</p></header>
    <div className="chat-body">
      {!thread && !loadError && <p className="empty">Loading conversation…</p>}
      {thread && <Messages events={thread.messages} />}
    </div>
    {loadError && <p className="error inset" role="alert">{loadError}</p>}
    {sendError && <p className="error inset" role="alert">{sendError}</p>}
    {thread?.can_reply && !!thread.options.length && <div className="quick-replies" aria-label="Quick replies">
      {thread.options.map(option => <button
        key={`${option.intent}:${option.text}`}
        className={`quick ${option.intent === 'confirm' ? '' : 'secondary'}`}
        disabled={sending} onClick={() => void send(option.text, option.revision)}
      >{option.label}</button>)}
    </div>}
    {thread?.can_reply && <Composer key={composerVersion} submit={text => send(text)} disabled={sending} />}
    {thread && !thread.can_reply && <p className="inset muted">This conversation is closed.</p>}
  </section></main>
}

function App() {
  const chat = new URLSearchParams(location.hash.slice(1)).get('chat')
  const [session, setSession] = useState<Session | null>(() => {
    try { return JSON.parse(sessionStorage.getItem('winster-session') ?? 'null') }
    catch { return null }
  })
  const logout = useCallback(() => { sessionStorage.removeItem('winster-session'); setSession(null) }, [])
  if (chat) return <Chat token={chat} />
  if (!session) return <SignIn ready={next => { sessionStorage.setItem('winster-session', JSON.stringify(next)); setSession(next) }} />
  return <Ops session={session} logout={logout} />
}

createRoot(document.getElementById('root')!).render(<App />)
