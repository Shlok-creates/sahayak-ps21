'use client'

import { FormEvent, Fragment, useCallback, useEffect, useState } from 'react'
import { Download } from 'lucide-react'

import { ApiError, BlobResult, apiRequest, getSecurityToken, setSecurityToken } from '@/lib/api'
import {
  AdminUserItem,
  AuditLogItem,
  OverviewPaperItem,
  SecurityAlertItem,
  SecuritySummary,
} from '@/lib/types'
import { QualityCardModal } from '@/components/quality-card-modal'

interface SuperAdminDeskProps {
  mode: 'default' | 'security'
  activeSection: string
  onRequestSecurityMode: () => void
  onSecurityExpired: (message: string) => void
  onBack: () => void
  onToast: (message: string) => void
}

type SecurityPanelKey =
  | 'prompt_injection'
  | 'locked_accounts'
  | 'audit_log'
  | 'alerts'
  | 'verify'
  | 'evidence'

interface VerifyResult {
  match: 'draft' | 'final' | 'none'
  paper_id: string | null
  hmac_valid: boolean
  approved_by: string | null
  approved_at: string | null
}

function triggerBlobDownload(result: BlobResult, fallbackName: string) {
  const url = URL.createObjectURL(result.blob)
  const link = document.createElement('a')
  link.href = url
  link.download = result.fileName || fallbackName
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return dt.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' })
}

function formatStatusLabel(paper: OverviewPaperItem): string {
  if (paper.status === 'pending_approval') {
    const dt = paper.escalated_at ? ` (${formatDate(paper.escalated_at)})` : ''
    return `Sent to Super Admin desk${dt}`
  }
  if (paper.status === 'approved') return 'Approved'
  if (paper.status === 'rejected') {
    const dt = paper.rejected_at ? ` (${formatDate(paper.rejected_at)})` : ''
    return `Rejected${dt}`
  }
  return 'Draft'
}

export function SuperAdminDesk({
  mode,
  activeSection,
  onRequestSecurityMode,
  onSecurityExpired,
  onBack,
  onToast,
}: SuperAdminDeskProps) {
  const [papers, setPapers] = useState<OverviewPaperItem[]>([])
  const [loadingPapers, setLoadingPapers] = useState(false)
  const [approvingId, setApprovingId] = useState<string | null>(null)
  const [qcPaper, setQcPaper] = useState<OverviewPaperItem | null>(null)
  const [paperFilter, setPaperFilter] = useState<'all' | 'pending_approval' | 'approved' | 'rejected'>('all')
  const [rejectTarget, setRejectTarget] = useState<OverviewPaperItem | null>(null)
  const [rejectFeedback, setRejectFeedback] = useState('')
  const [rejectError, setRejectError] = useState('')
  const [rejecting, setRejecting] = useState(false)

  const [secPanel, setSecPanel] = useState<SecurityPanelKey>('prompt_injection')
  const [summary, setSummary] = useState<SecuritySummary | null>(null)
  const [injectionAlerts, setInjectionAlerts] = useState<SecurityAlertItem[]>([])
  const [allAlerts, setAllAlerts] = useState<SecurityAlertItem[]>([])
  const [auditRows, setAuditRows] = useState<AuditLogItem[]>([])
  const [users, setUsers] = useState<AdminUserItem[]>([])

  const [verifyFile, setVerifyFile] = useState<File | null>(null)
  const [verifyHash, setVerifyHash] = useState('')
  const [verifyResult, setVerifyResult] = useState<VerifyResult | null>(null)
  const [verifying, setVerifying] = useState(false)

  const loadPapers = useCallback(async () => {
    setLoadingPapers(true)
    try {
      const list = await apiRequest<OverviewPaperItem[]>('/overview/papers')
      setPapers(list || [])
    } catch {
      // Auth callbacks handle expiry
    } finally {
      setLoadingPapers(false)
    }
  }, [])

  const ensureSecurityToken = useCallback(async () => {
    if (!getSecurityToken()) {
      const res = await apiRequest<{ security_token: string }>('/security/mode/enter', {
        method: 'POST',
      })
      if (res?.security_token) {
        setSecurityToken(res.security_token)
      }
    }
  }, [])

  const loadSecurityData = useCallback(async () => {
    try {
      await ensureSecurityToken()
      const sum = await apiRequest<SecuritySummary>('/security/summary', { includeSecurityToken: true })
      const allAl = await apiRequest<SecurityAlertItem[]>('/security/alerts', {
        includeSecurityToken: true,
      })
      const aud = await apiRequest<AuditLogItem[]>('/security/audit-log', {
        includeSecurityToken: true,
      })
      const usr = await apiRequest<AdminUserItem[]>('/admin/users')
      setSummary(sum)
      setAllAlerts(allAl || [])
      setInjectionAlerts((allAl || []).filter((a) => a.alert_type === 'prompt_injection'))
      setAuditRows(aud || [])
      setUsers(usr || [])
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setSecurityToken(null)
        onSecurityExpired('Unable to open Security mode right now.')
      }
    }
  }, [ensureSecurityToken, onSecurityExpired])

  useEffect(() => {
    loadPapers()
  }, [loadPapers])

  useEffect(() => {
    if (mode === 'security') {
      loadSecurityData()
    }
  }, [mode, loadSecurityData])

  async function handleDownloadDraft(paper: OverviewPaperItem) {
    try {
      const res = await apiRequest<BlobResult>(`/papers/${paper.id}/draft`, {
        responseType: 'blob',
      })
      triggerBlobDownload(res, `${paper.title}_draft.pdf`)
      onToast('Draft PDF downloaded.')
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Unable to download draft.')
    }
  }

  async function handleDownloadFinal(paper: OverviewPaperItem) {
    try {
      const res = await apiRequest<BlobResult>(`/papers/${paper.id}/final`, {
        responseType: 'blob',
      })
      triggerBlobDownload(res, `${paper.title}_final.pdf`)
      onToast('Final PDF downloaded.')
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Unable to download final paper.')
    }
  }

  async function handleApprovePaper(paper: OverviewPaperItem) {
    setApprovingId(paper.id)
    try {
      await apiRequest(`/papers/${paper.id}/approve`, { method: 'POST' })
      onToast(`Approved "${paper.title}". Final paper is now ready.`)
      await loadPapers()
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Unable to approve paper.')
    } finally {
      setApprovingId(null)
    }
  }

  function handleOpenRejectModal(paper: OverviewPaperItem) {
    setRejectTarget(paper)
    setRejectFeedback('')
    setRejectError('')
  }

  async function handleRejectSubmit(e: FormEvent) {
    e.preventDefault()
    if (!rejectTarget) return
    const trimmed = rejectFeedback.trim()
    if (trimmed.length < 10) {
      setRejectError('Feedback must be at least 10 characters.')
      return
    }
    setRejectError('')
    setRejecting(true)
    try {
      await apiRequest(`/papers/${rejectTarget.id}/reject`, {
        method: 'POST',
        body: { feedback: trimmed },
      })
      onToast(`Rejected "${rejectTarget.title}" with feedback.`)
      setRejectTarget(null)
      setRejectFeedback('')
      await loadPapers()
    } catch (err) {
      setRejectError(err instanceof ApiError ? err.message : 'Unable to reject paper.')
    } finally {
      setRejecting(false)
    }
  }

  async function handleUnlockUser(userId: string) {
    try {
      await apiRequest(`/admin/users/${userId}/unlock`, { method: 'POST' })
      onToast('Account unlocked.')
      await loadSecurityData()
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Unable to unlock account.')
    }
  }

  async function handleDownloadEvidence() {
    try {
      await ensureSecurityToken()
      const res = await apiRequest<BlobResult>('/security/evidence.csv', {
        responseType: 'blob',
        includeSecurityToken: true,
      })
      triggerBlobDownload(res, 'sahayak_evidence.csv')
      onToast('Evidence file downloaded.')
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setSecurityToken(null)
        onSecurityExpired('Unable to access Security mode right now.')
      } else {
        onToast('Unable to download evidence file right now.')
      }
    }
  }

  async function handleVerifyPaper(e: FormEvent) {
    e.preventDefault()
    if (!verifyFile && !verifyHash.trim()) {
      onToast('Select a PDF file or enter a paper checksum first.')
      return
    }
    setVerifying(true)
    try {
      const formData = new FormData()
      if (verifyFile) formData.append('file', verifyFile)
      else formData.append('sha256', verifyHash.trim())

      const res = await apiRequest<VerifyResult>('/papers/verify', {
        method: 'POST',
        body: formData,
        isFormData: true,
      })
      setVerifyResult(res)
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Verification failed.')
    } finally {
      setVerifying(false)
    }
  }

  const pendingPapers = papers.filter((p) => p.status === 'pending_approval')
  const filteredPapers =
    paperFilter === 'all' ? papers : papers.filter((p) => p.status === paperFilter)
  const nowMs = Date.now()
  const lockedUsers = users.filter(
    (u) => u.locked_until && new Date(u.locked_until).getTime() > nowMs,
  )

  return (
    <section className="sheet-band desk-section" id="super-admin-desk">
      <div className="sheet-centered-wide">
        <div className="sheet-top-bar">
          <button type="button" className="text-back-button" onClick={onBack}>
            Back
          </button>

          <div className="mode-pill-switch" role="group" aria-label="Super Admin desk mode">
            <button
              type="button"
              className={mode === 'default' ? 'is-selected' : ''}
              onClick={() => {
                if (mode === 'security') {
                  onSecurityExpired('')
                }
              }}
            >
              Default
            </button>
            <button
              type="button"
              className={mode === 'security' ? 'is-selected' : ''}
              onClick={onRequestSecurityMode}
            >
              Security
            </button>
          </div>
        </div>

        {mode === 'default' ? (
          <div className="desk-body">
            <div className="desk-block" id="sa-pending">
              <div className="sheet-heading">
                <h2>Pending approvals</h2>
                <p>Papers sent by faculty and awaiting your final review.</p>
              </div>

              {loadingPapers ? (
                <p className="sheet-note">Loading papers...</p>
              ) : pendingPapers.length === 0 ? (
                <p className="sheet-empty">No papers awaiting approval right now.</p>
              ) : (
                <div className="sheet-table-wrap">
                  <table className="sheet-table">
                    <thead>
                      <tr>
                        <th>Paper title</th>
                        <th>Course</th>
                        <th>Class</th>
                        <th>Sent by</th>
                        <th>Sent on</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pendingPapers.map((p) => (
                        <tr key={p.id}>
                          <td><strong>{p.title}</strong></td>
                          <td>{p.course_name || p.subject}</td>
                          <td>{p.school_class_name || p.class_name}</td>
                          <td>{p.created_by_name || 'Faculty'}</td>
                          <td>{formatDate(p.escalated_at || p.created_at)}</td>
                          <td className="row-actions">
                            {p.quality_card && (
                              <button
                                type="button"
                                className="table-btn"
                                onClick={() => setQcPaper(p)}
                              >
                                View quality card
                              </button>
                            )}
                            <button
                              type="button"
                              className="table-btn"
                              onClick={() => handleDownloadDraft(p)}
                            >
                              Download draft
                            </button>
                            <button
                              type="button"
                              className="table-btn-primary"
                              disabled={approvingId === p.id}
                              onClick={() => handleApprovePaper(p)}
                            >
                              {approvingId === p.id ? 'Approving...' : 'Approve'}
                            </button>
                            <button
                              type="button"
                              className="table-btn"
                              onClick={() => handleOpenRejectModal(p)}
                            >
                              Reject
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="desk-block" id="sa-all-papers">
              <div className="section-filter-row">
                <div className="sheet-heading">
                  <h2>All papers</h2>
                  <p>Complete examination paper record across all administrators.</p>
                </div>

                <div className="mode-pill-switch" role="group" aria-label="Filter papers by status">
                  {(
                    [
                      ['all', 'All'],
                      ['pending_approval', 'Pending'],
                      ['approved', 'Approved'],
                      ['rejected', 'Rejected'],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      className={paperFilter === val ? 'is-selected' : ''}
                      onClick={() => setPaperFilter(val)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {filteredPapers.length === 0 ? (
                <p className="sheet-empty">
                  {paperFilter === 'rejected'
                    ? 'No rejected papers recorded.'
                    : 'No papers match this filter yet.'}
                </p>
              ) : (
                <div className="sheet-table-wrap">
                  <table className="sheet-table">
                    <thead>
                      <tr>
                        <th>Paper title</th>
                        <th>Course</th>
                        <th>Class</th>
                        <th>Created by</th>
                        <th>Status</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredPapers.map((p) => (
                        <Fragment key={p.id}>
                          <tr>
                            <td><strong>{p.title}</strong></td>
                            <td>{p.course_name || p.subject}</td>
                            <td>{p.school_class_name || p.class_name}</td>
                            <td>{p.created_by_name || 'Faculty'}</td>
                            <td>{formatStatusLabel(p)}</td>
                            <td className="row-actions">
                              {p.quality_card && (
                                <button
                                  type="button"
                                  className="table-btn"
                                  onClick={() => setQcPaper(p)}
                                >
                                  View quality card
                                </button>
                              )}
                              {p.has_draft_export && (
                                <button
                                  type="button"
                                  className="table-btn"
                                  onClick={() => handleDownloadDraft(p)}
                                >
                                  Download draft
                                </button>
                              )}
                              {p.status === 'approved' && (
                                <button
                                  type="button"
                                  className="table-btn-primary"
                                  onClick={() => handleDownloadFinal(p)}
                                >
                                  Download final
                                </button>
                              )}
                            </td>
                          </tr>
                          {p.status === 'rejected' && p.rejection_feedback && (
                            <tr className="feedback-subrow">
                              <td colSpan={6}>
                                <strong>Feedback from Super Admin:</strong> {p.rejection_feedback}
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="desk-body" id="sa-security">
            <div className="sheet-heading">
              <h2>Security desk</h2>
              <p>Review alerts, locked accounts, audit activity, and verify exam documents.</p>
            </div>

            <div className="shortcut-grid">
              <button
                type="button"
                className={`shortcut-card ${secPanel === 'prompt_injection' ? 'is-active' : ''}`}
                onClick={() => setSecPanel('prompt_injection')}
              >
                <span>Prompt injection attempts</span>
                <strong>{summary?.prompt_injection_attempts ?? 0}</strong>
              </button>

              <button
                type="button"
                className={`shortcut-card ${secPanel === 'locked_accounts' ? 'is-active' : ''}`}
                onClick={() => setSecPanel('locked_accounts')}
              >
                <span>Password attempts exceeded</span>
                <strong>{summary?.locked_accounts ?? lockedUsers.length}</strong>
              </button>

              <button
                type="button"
                className={`shortcut-card ${secPanel === 'audit_log' ? 'is-active' : ''}`}
                onClick={() => setSecPanel('audit_log')}
              >
                <span>Audit log</span>
                <strong>{summary?.audit_log_count ?? auditRows.length}</strong>
              </button>

              <button
                type="button"
                className={`shortcut-card ${secPanel === 'alerts' ? 'is-active' : ''}`}
                onClick={() => setSecPanel('alerts')}
              >
                <span>Security alerts</span>
                <strong>{summary?.security_alerts_count ?? allAlerts.length}</strong>
              </button>

              <button
                type="button"
                className={`shortcut-card ${secPanel === 'verify' ? 'is-active' : ''}`}
                onClick={() => setSecPanel('verify')}
              >
                <span>Paper verification</span>
                <strong>{summary?.verified_papers_count ?? 0}</strong>
              </button>

              <button
                type="button"
                className={`shortcut-card ${secPanel === 'evidence' ? 'is-active' : ''}`}
                onClick={() => {
                  setSecPanel('evidence')
                  handleDownloadEvidence()
                }}
              >
                <span>Evidence download</span>
                <strong>{summary?.evidence_controls_count ?? 0}</strong>
              </button>
            </div>

            {secPanel === 'prompt_injection' && (
              <div className="security-panel-box">
                <h3>Prompt injection attempts</h3>
                {injectionAlerts.length === 0 ? (
                  <p className="sheet-empty">No blocked prompt injection attempts recorded.</p>
                ) : (
                  <div className="sheet-table-wrap">
                    <table className="sheet-table">
                      <thead>
                        <tr>
                          <th>Source</th>
                          <th>Notification status</th>
                          <th>Recorded on</th>
                        </tr>
                      </thead>
                      <tbody>
                        {injectionAlerts.map((a) => (
                          <tr key={a.id}>
                            <td>{a.escaped_source_id}</td>
                            <td>{a.status === 'email_sent' ? 'Email sent' : 'Recorded'}</td>
                            <td>{formatDate(a.created_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}

            {secPanel === 'locked_accounts' && (
              <div className="security-panel-box">
                <h3>Password attempts exceeded</h3>
                {lockedUsers.length === 0 ? (
                  <p className="sheet-empty">No accounts are currently locked.</p>
                ) : (
                  <div className="sheet-table-wrap">
                    <table className="sheet-table">
                      <thead>
                        <tr>
                          <th>User</th>
                          <th>Role</th>
                          <th>Failed attempts</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {lockedUsers.map((u) => (
                          <tr key={u.id}>
                            <td>{u.username}</td>
                            <td>{u.role === 'super_admin' ? 'Super Admin' : 'Admin'}</td>
                            <td>{u.failed_login_count}</td>
                            <td>
                              <button
                                type="button"
                                className="table-btn-primary"
                                onClick={() => handleUnlockUser(u.id)}
                              >
                                Unlock
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}

            {secPanel === 'audit_log' && (
              <div className="security-panel-box">
                <h3>Audit log</h3>
                {auditRows.length === 0 ? (
                  <p className="sheet-empty">No audit events recorded yet.</p>
                ) : (
                  <div className="sheet-table-wrap">
                    <table className="sheet-table">
                      <thead>
                        <tr>
                          <th>Action</th>
                          <th>Target</th>
                          <th>Recorded on</th>
                        </tr>
                      </thead>
                      <tbody>
                        {auditRows.slice(0, 30).map((row) => (
                          <tr key={row.id}>
                            <td><strong>{row.action}</strong></td>
                            <td>{row.target}</td>
                            <td>{formatDate(row.created_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}

            {secPanel === 'alerts' && (
              <div className="security-panel-box">
                <h3>Security alerts</h3>
                {allAlerts.length === 0 ? (
                  <p className="sheet-empty">No security alerts recorded.</p>
                ) : (
                  <div className="sheet-table-wrap">
                    <table className="sheet-table">
                      <thead>
                        <tr>
                          <th>Type</th>
                          <th>Source</th>
                          <th>Status</th>
                          <th>Recorded on</th>
                        </tr>
                      </thead>
                      <tbody>
                        {allAlerts.map((a) => (
                          <tr key={a.id}>
                            <td>{a.alert_type.replaceAll('_', ' ')}</td>
                            <td>{a.escaped_source_id}</td>
                            <td>{a.status === 'email_sent' ? 'Email sent' : 'Recorded'}</td>
                            <td>{formatDate(a.created_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}

            {secPanel === 'verify' && (
              <div className="security-panel-box">
                <h3>Paper verification</h3>
                <form className="verify-form" onSubmit={handleVerifyPaper}>
                  <label className="sheet-field">
                    <span>Upload PDF paper</span>
                    <input
                      type="file"
                      accept=".pdf,application/pdf"
                      onChange={(e) => setVerifyFile(e.target.files?.[0] || null)}
                    />
                  </label>
                  <label className="sheet-field">
                    <span>Or paste document checksum</span>
                    <input
                      type="text"
                      value={verifyHash}
                      onChange={(e) => setVerifyHash(e.target.value)}
                      placeholder="64-character SHA-256 checksum"
                    />
                  </label>
                  <button type="submit" className="hero-primary" disabled={verifying}>
                    {verifying ? 'Checking...' : 'Verify document'}
                  </button>
                </form>

                {verifyResult && (
                  <div className="verify-result-box">
                    <p>
                      <strong>Match:</strong>{' '}
                      {verifyResult.match === 'final'
                        ? 'Final approved paper'
                        : verifyResult.match === 'draft'
                        ? 'Draft paper'
                        : 'No matching paper found'}
                    </p>
                    <p>
                      <strong>Authenticity signature:</strong>{' '}
                      {verifyResult.hmac_valid ? 'Valid' : 'Not verified'}
                    </p>
                    {verifyResult.approved_at && (
                      <p>
                        <strong>Approved on:</strong> {formatDate(verifyResult.approved_at)}
                      </p>
                    )}
                  </div>
                )}
              </div>
            )}

            {secPanel === 'evidence' && (
              <div className="security-panel-box">
                <h3>Evidence download</h3>
                <p className="sheet-note">
                  Export the compliance evidence record covering activity history, safety checks, and controls.
                </p>
                <button type="button" className="hero-primary" onClick={handleDownloadEvidence}>
                  <Download aria-hidden="true" />
                  <span>Download evidence CSV</span>
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      <QualityCardModal
        open={Boolean(qcPaper)}
        title={qcPaper?.title || ''}
        qualityCard={qcPaper?.quality_card || null}
        paper={qcPaper}
        onClose={() => setQcPaper(null)}
      />

      {rejectTarget && (
        <div
          className="sheet-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="reject-modal-title"
        >
          <div className="sheet-modal-card sheet-modal-narrow">
            <h2 id="reject-modal-title" className="modal-heading">
              Reject this paper
            </h2>
            <p className="sheet-note">Tell the admin what needs to change.</p>
            {rejectError && (
              <p className="sheet-error-text" role="alert">
                {rejectError}
              </p>
            )}
            <form className="auth-form" onSubmit={handleRejectSubmit}>
              <label className="sheet-field">
                <span>Feedback</span>
                <textarea
                  rows={4}
                  minLength={10}
                  maxLength={500}
                  value={rejectFeedback}
                  onChange={(e) => setRejectFeedback(e.target.value)}
                  placeholder="Describe the changes needed before resubmission..."
                />
                <small className="char-counter">
                  {rejectFeedback.trim().length} / 500 characters (minimum 10)
                </small>
              </label>

              <div className="wizard-actions">
                <button
                  type="button"
                  className="table-btn"
                  disabled={rejecting}
                  onClick={() => {
                    setRejectTarget(null)
                    setRejectFeedback('')
                    setRejectError('')
                  }}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="table-btn-primary"
                  disabled={rejectFeedback.trim().length < 10 || rejecting}
                >
                  {rejecting ? 'Sending...' : 'Send feedback and reject'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Keep reference to activeSection for accessibility/focus cues */}
      {activeSection === 'hidden' ? null : null}
    </section>
  )
}
