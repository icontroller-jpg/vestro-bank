import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Msg } from './ui.jsx'

const API_PATH = '/api/portal/staff/api-access'

const when = (iso) => (iso ? new Date(iso).toLocaleString('en-IN') : 'never')

const EVENT_LABEL = {
  machine_client_created: 'Client created',
  machine_client_revoked: 'Client revoked',
  machine_token_issued: 'Token issued',
  machine_auth_failed: 'Sign-in refused',
  machine_data_pull: 'Data read'
}

const STATE_PILL = { active: 'ok', expired: 'warn', revoked: 'bad' }

function detailText(d) {
  const parts = []
  if (d.client_id) parts.push(d.client_id)
  if (d.endpoint) parts.push(`/${d.endpoint}`)
  if (typeof d.returned === 'number') parts.push(`${d.returned} returned`)
  if (Array.isArray(d.scopes)) parts.push(d.scopes.join(', '))
  return parts.join(' · ')
}

function CopyField({ id, label, value }) {
  const ref = useRef(null)
  const [state, setState] = useState('')

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setState('Copied')
    } catch {
      ref.current?.focus()
      ref.current?.select()
      setState('Press Ctrl+C')
    }
    setTimeout(() => setState(''), 2500)
  }

  return (
    <div className="kv">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        ref={ref}
        className="secret"
        readOnly
        value={value}
        onFocus={(e) => e.target.select()}
      />
      <button type="button" className="btn sec sm" onClick={copy}>
        {state || 'Copy'}
      </button>
    </div>
  )
}

export default function ApiAccessSection({ rh, offline, X }) {
  const [data, setData] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [msg, setMsg] = useState(null)
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState([])
  const [days, setDays] = useState('90')
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState(null)
  const [confirming, setConfirming] = useState(null)
  const formRef = useRef(null)

  const load = useCallback(async () => {
    try {
      setData(await X('GET', API_PATH))
      setLoadError('')
    } catch (e) {
      setLoadError(e.message)
    }
  }, [])

  useEffect(() => {
    if (rh && !offline) load()
  }, [rh, offline, load])

  // The secret lives only in this component's state and is dropped on leave.
  useEffect(() => () => setCreated(null), [])

  const toggleScope = (s) =>
    setScopes((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]))

  const create = async (e) => {
    e.preventDefault()
    setBusy(true)
    setMsg(null)
    try {
      const r = await X('POST', API_PATH, {
        name,
        scopes,
        days: Number(days)
      })
      setCreated({
        client_id: r.client.client_id,
        client_secret: r.client_secret,
        name: r.client.name
      })
      setName('')
      setScopes([])
      await load()
    } catch (err) {
      setMsg({ text: err.message, kind: 'bad' })
    }
    setBusy(false)
  }

  const revoke = async (clientId) => {
    setMsg(null)
    try {
      await X('POST', `${API_PATH}/${clientId}/revoke`, {})
      setConfirming(null)
      setMsg({ text: `${clientId} revoked. Its tokens stopped working immediately.`, kind: 'warn' })
      await load()
    } catch (err) {
      setMsg({ text: err.message, kind: 'bad' })
    }
  }

  const rotate = (c) => {
    setName(c.name)
    setScopes(c.scopes)
    setCreated(null)
    setMsg({
      text: `Creating a replacement for ${c.name}. Switch the integration to the new credential, then revoke ${c.client_id}.`,
      kind: 'warn'
    })
    formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  const origin = typeof window !== 'undefined' ? window.location.origin : ''

  if (offline) {
    return (
      <section className="p w" id="api">
        <h2>API access</h2>
        <p className="mut">
          API credentials are issued by the live backend only. This offline
          demonstration does not simulate them.
        </p>
      </section>
    )
  }

  if (!rh) {
    return (
      <section className="p w" id="api">
        <h2>API access</h2>
        <p className="mut">
          Only a regional head can issue, view and revoke API credentials for
          connected platforms.
        </p>
      </section>
    )
  }

  return (
    <section className="p w" id="api">
      <h2>
        API access for connected platforms
        <span className="mut">Regional head only · every action is written to the audit trail</span>
      </h2>

      <p className="mut">
        Credentials let an approved platform (for example a compliance
        service) read pseudonymised, read-only data. They cannot move money,
        change settings or see customer names, balances or full account
        numbers.
      </p>

      {loadError && <Msg m={{ text: loadError, kind: 'bad' }} />}

      {created && (
        <div className="once" role="alert">
          <b>Copy this secret now. It is shown only once.</b>
          <div className="mut">
            Vestro stores a one-way hash and cannot show it again. If it is
            lost, revoke the client and create a new one. Do not send it by
            email or chat.
          </div>
          <CopyField id="api-client-id" label="Client ID" value={created.client_id} />
          <CopyField id="api-client-secret" label="Client secret" value={created.client_secret} />
          <CopyField id="api-token-url" label="Token URL" value={`${origin}/api/rebel/v1/oauth/token`} />
          <div className="row" style={{ marginTop: 8 }}>
            <button className="btn" type="button" onClick={() => setCreated(null)}>
              I have stored the secret
            </button>
          </div>
        </div>
      )}

      <h3 className="mut" style={{ margin: '14px 0 6px', textTransform: 'uppercase', fontSize: '.75rem' }}>
        Clients
      </h3>

      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Client ID</th>
            <th>Access</th>
            <th>Status</th>
            <th>Expires</th>
            <th>Last used</th>
            <th className="n">Reads 24h</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {(data?.clients ?? []).map((c) => (
            <tr key={c.client_id}>
              <td><b>{c.name}</b><div className="mut">by {c.created_by}</div></td>
              <td className="secret">{c.client_id}</td>
              <td>
                {c.scopes.map((s) => (
                  <span key={s} className="pill" style={{ marginRight: 4 }}>{s}</span>
                ))}
              </td>
              <td><span className={`pill ${STATE_PILL[c.state]}`}>{c.state}</span></td>
              <td>{when(c.expires_at)}</td>
              <td>{when(c.last_used_at)}</td>
              <td className="n">{c.pulls_24h}</td>
              <td>
                <div className="row">
                  <button className="btn sec sm" type="button" onClick={() => rotate(c)}>
                    Rotate
                  </button>
                  {c.state === 'active' && (
                    confirming === c.client_id ? (
                      <>
                        <button className="btn bad sm" type="button" onClick={() => revoke(c.client_id)}>
                          Confirm revoke
                        </button>
                        <button className="btn sec sm" type="button" onClick={() => setConfirming(null)}>
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button className="btn sec sm" type="button" onClick={() => setConfirming(c.client_id)}>
                        Revoke
                      </button>
                    )
                  )}
                </div>
              </td>
            </tr>
          ))}
          {data && data.clients.length === 0 && (
            <tr>
              <td colSpan="8" className="mut">No API clients yet.</td>
            </tr>
          )}
        </tbody>
      </table>

      <Msg m={msg} />

      <form onSubmit={create} ref={formRef} style={{ marginTop: 18 }}>
        <h3 className="mut" style={{ margin: '0 0 6px', textTransform: 'uppercase', fontSize: '.75rem' }}>
          Issue a new credential
        </h3>

        <div className="g">
          <div>
            <label htmlFor="api-name">Platform or purpose</label>
            <input
              id="api-name"
              value={name}
              maxLength={80}
              placeholder="e.g. Rebel compliance, production"
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="api-days">Valid for</label>
            <select id="api-days" value={days} onChange={(e) => setDays(e.target.value)}>
              <option value="30">30 days</option>
              <option value="90">90 days</option>
              <option value="180">180 days</option>
              <option value="365">365 days (maximum)</option>
            </select>
          </div>
        </div>

        <fieldset style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="mut">Data this credential may read (choose only what is needed)</legend>
          <div className="scopes">
            {Object.entries(data?.scopes ?? {}).map(([s, text]) => (
              <label key={s}>
                <input
                  type="checkbox"
                  checked={scopes.includes(s)}
                  onChange={() => toggleScope(s)}
                />
                <span><b>{s}</b><br /><span className="mut">{text}</span></span>
              </label>
            ))}
          </div>
        </fieldset>

        <div className="row">
          <button className="btn" type="submit" disabled={busy || name.trim().length < 3 || scopes.length === 0}>
            {busy ? 'Issuing…' : 'Issue credential'}
          </button>
          <span className="mut">
            Up to {data?.max_active ?? 10} active clients. Credentials expire automatically.
          </span>
        </div>
      </form>

      <h3 className="mut" style={{ margin: '18px 0 6px', textTransform: 'uppercase', fontSize: '.75rem' }}>
        Recent API activity
      </h3>

      <table>
        <thead>
          <tr><th>Time</th><th>Event</th><th>By</th><th>Detail</th></tr>
        </thead>
        <tbody>
          {(data?.activity ?? []).map((a, i) => (
            <tr key={`${a.ts}-${i}`}>
              <td>{when(a.ts)}</td>
              <td>
                <span className={`pill ${a.severity === 'warn' ? 'warn' : ''}`}>
                  {EVENT_LABEL[a.type] || a.type}
                </span>
              </td>
              <td>{a.actor}</td>
              <td className="mut">{detailText(a.detail)}</td>
            </tr>
          ))}
          {data && data.activity.length === 0 && (
            <tr><td colSpan="4" className="mut">No API activity yet.</td></tr>
          )}
        </tbody>
      </table>

      <p className="mut" style={{ marginTop: 10 }}>
        To connect a platform: use OAuth 2.0 client credentials with the token
        URL <code>{origin}/api/rebel/v1/oauth/token</code>, send the client
        ID and secret in an HTTP Basic header, and use{' '}
        <code>/api/rebel/v1/whoami</code> as the connection test.
      </p>
    </section>
  )
}
