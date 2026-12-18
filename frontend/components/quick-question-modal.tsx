'use client'

import { FormEvent, ReactNode, useEffect, useMemo, useState } from 'react'
import { ArrowRight } from 'lucide-react'

import { ApiError, apiRequest, streamAskRequest } from '@/lib/api'
import { ChatHistoryItem } from '@/lib/types'

interface QuickQuestionModalProps {
  open: boolean
  onClose: () => void
}

interface ThreadTurn {
  id: string
  question: string
  answer?: string
  language?: string
  source?: 'bank' | 'draft' | null
  citations?: { file: string; unit: string }[]
  warnings?: string[]
  createdAt: string
}

const LANGUAGE_NAMES: Record<string, string> = {
  en: 'English',
  hi: 'Hindi',
  mr: 'Marathi',
  fr: 'French',
  es: 'Spanish',
  de: 'German',
}

function formatLangLabel(code?: string): string {
  if (!code) return 'English'
  const lower = code.trim().toLowerCase()
  return LANGUAGE_NAMES[lower] || lower.toUpperCase()
}

function isToday(iso: string): boolean {
  const dt = new Date(iso)
  const now = new Date()
  return (
    dt.getFullYear() === now.getFullYear() &&
    dt.getMonth() === now.getMonth() &&
    dt.getDate() === now.getDate()
  )
}

function stripUnsafePatterns(raw: string): string {
  return (raw || '')
    .replace(/\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b/g, '')
    .replace(/\b[0-9a-fA-F]{24,}\b/g, '')
    .replace(/[A-Za-z]:\\[^\s"'`<>|)\]]+/g, '')
    .replace(/(?:^|(?<=[\s("'``]))\/(?:[\w.\-]+\/)+[\w.\-]+/g, '')
    .replace(/\b(?:question_id|document_id|chunk_id|parent_section_id|parent_id|unit_id|paper_id|upload_id|source_hash|sha256|sha-256)\b(?:\s*[:=]\s*[^\s,;)\]]*)?/gi, '')
    .replace(/\b(?:sha|hash)\b(?:\s*[:=]\s*[^\s,;)\]]*)?/gi, '')
    .replace(/(?:\[\s*source[^\]]*\]|\bsource\s*[:=]\s*[^\n,;)\]]+)/gi, '')
}

function sanitizeAnswerText(raw: string): string {
  return stripUnsafePatterns(raw)
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

function formatCitation(file: string, unit: string): string {
  const cleanFile = file.replace(/^.*[\\/]/, '').trim() || 'Course material'
  const cleanUnit = sanitizeAnswerText(unit) || 'General'
  const unitLabel = /^unit\b/i.test(cleanUnit) ? cleanUnit : `Unit ${cleanUnit}`
  return `Source: ${cleanFile}, ${unitLabel}`
}

function renderInlineMarkdown(text: string): ReactNode[] {
  const parts: ReactNode[] = []
  const tokenRe = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let keyIdx = 0

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index))
    }
    const token = match[0]
    if (token.startsWith('**') && token.endsWith('**')) {
      parts.push(<strong key={`b-${keyIdx++}`}>{token.slice(2, -2)}</strong>)
    } else if (token.startsWith('*') && token.endsWith('*')) {
      parts.push(<em key={`i-${keyIdx++}`}>{token.slice(1, -1)}</em>)
    } else if (token.startsWith('`') && token.endsWith('`')) {
      parts.push(
        <span key={`e-${keyIdx++}`} className="quick-inline-emph">
          {token.slice(1, -1)}
        </span>,
      )
    }
    lastIndex = tokenRe.lastIndex
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex))
  }
  return parts.length > 0 ? parts : [text]
}

function splitTableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim())
}

function isTableSeparatorRow(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed.includes('-')) return false
  return /^\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$/.test(trimmed) || /^\|?\s*:?-{2,}:?\s*\|?$/.test(trimmed)
}

function MarkdownAnswer({ content }: { content: string }) {
  const clean = sanitizeAnswerText(content)
  if (!clean) return null

  const lines = clean.split(/\r?\n/)
  const blocks: ReactNode[] = []
  let i = 0
  let keyIdx = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()
    if (!trimmed) {
      i += 1
      continue
    }

    // Markdown table
    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      isTableSeparatorRow(lines[i + 1])
    ) {
      const headers = splitTableCells(trimmed)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().includes('|')) {
        rows.push(splitTableCells(lines[i]))
        i += 1
      }
      blocks.push(
        <div key={`tbl-${keyIdx++}`} className="quick-table-wrap">
          <table className="quick-md-table">
            <thead>
              <tr>
                {headers.map((h, hIdx) => (
                  <th key={`h-${hIdx}`}>{renderInlineMarkdown(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rIdx) => (
                <tr key={`r-${rIdx}`}>
                  {headers.map((_, cIdx) => (
                    <td key={`c-${cIdx}`}>{renderInlineMarkdown(row[cIdx] ?? '')}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }

    // Headings
    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed)
    if (headingMatch) {
      const level = headingMatch[1].length
      const headingText = renderInlineMarkdown(headingMatch[2])
      if (level <= 2) {
        blocks.push(
          <h4 key={`hd-${keyIdx++}`} className="quick-md-h">
            {headingText}
          </h4>,
        )
      } else {
        blocks.push(
          <h5 key={`hd-${keyIdx++}`} className="quick-md-h5">
            {headingText}
          </h5>,
        )
      }
      i += 1
      continue
    }

    // Blockquote
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i += 1
      }
      blocks.push(
        <blockquote key={`bq-${keyIdx++}`} className="quick-md-quote">
          {renderInlineMarkdown(quoteLines.join(' '))}
        </blockquote>,
      )
      continue
    }

    // Unordered list
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ''))
        i += 1
      }
      blocks.push(
        <ul key={`ul-${keyIdx++}`} className="quick-md-list">
          {items.map((item, idx) => (
            <li key={`li-${idx}`}>{renderInlineMarkdown(item)}</li>
          ))}
        </ul>,
      )
      continue
    }

    // Ordered list
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\d+[.)]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+[.)]\s+/, ''))
        i += 1
      }
      blocks.push(
        <ol key={`ol-${keyIdx++}`} className="quick-md-list">
          {items.map((item, idx) => (
            <li key={`oli-${idx}`}>{renderInlineMarkdown(item)}</li>
          ))}
        </ol>,
      )
      continue
    }

    // Regular paragraph
    const paraLines: string[] = [trimmed]
    i += 1
    while (i < lines.length) {
      const nxt = lines[i].trim()
      if (
        !nxt ||
        /^(#{1,4})\s+/.test(nxt) ||
        nxt.startsWith('>') ||
        /^[-*•]\s+/.test(nxt) ||
        /^\d+[.)]\s+/.test(nxt) ||
        (nxt.includes('|') && i + 1 < lines.length && isTableSeparatorRow(lines[i + 1]))
      ) {
        break
      }
      paraLines.push(nxt)
      i += 1
    }
    blocks.push(
      <p key={`p-${keyIdx++}`} className="quick-md-p">
        {renderInlineMarkdown(paraLines.join(' '))}
      </p>,
    )
  }

  return <div className="quick-answer-body">{blocks}</div>
}

export function QuickQuestionModal({ open, onClose }: QuickQuestionModalProps) {
  const [historyRows, setHistoryRows] = useState<ChatHistoryItem[]>([])
  const [turns, setTurns] = useState<ThreadTurn[]>([])
  const [query, setQuery] = useState('')
  const [loadingHistory, setLoadingHistory] = useState(false)
  const [asking, setAsking] = useState(false)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [mobileHistoryOpen, setMobileHistoryOpen] = useState(false)

  async function loadHistory() {
    setLoadingHistory(true)
    try {
      const rows = await apiRequest<ChatHistoryItem[]>('/ask/history')
      setHistoryRows(rows || [])
    } catch {
      // Auth callback handles expired sessions cleanly
    } finally {
      setLoadingHistory(false)
    }
  }

  useEffect(() => {
    if (open) {
      setError('')
      loadHistory()
    }
  }, [open])

  // Pair newest-first user questions with their immediately newer assistant answers
  const pairedHistory = useMemo(() => {
    const chronological = [...historyRows].reverse()
    const pairs: ThreadTurn[] = []
    for (let i = 0; i < chronological.length; i++) {
      const item = chronological[i]
      if (item.role === 'user') {
        const next = chronological[i + 1]
        if (next && next.role === 'assistant') {
          pairs.push({
            id: item.id,
            question: item.content,
            answer: next.content,
            language: next.language || item.language,
            source: next.source,
            citations: next.citations,
            createdAt: item.created_at,
          })
          i += 1
        } else {
          pairs.push({
            id: item.id,
            question: item.content,
            language: item.language,
            createdAt: item.created_at,
          })
        }
      }
    }
    return pairs.reverse()
  }, [historyRows])

  const todayPairs = useMemo(() => pairedHistory.filter((p) => isToday(p.createdAt)), [pairedHistory])
  const earlierPairs = useMemo(() => pairedHistory.filter((p) => !isToday(p.createdAt)), [pairedHistory])

  if (!open) return null

  async function handleAsk(e: FormEvent) {
    e.preventDefault()
    const trimmed = query.trim()
    if (!trimmed || asking) return

    setError('')
    setAsking(true)
    const pendingId = `pending-${Date.now()}`
    setTurns((prev) => [
      ...prev,
      { id: pendingId, question: trimmed, createdAt: new Date().toISOString() },
    ])
    setQuery('')

    try {
      await streamAskRequest(
        { query: trimmed, include_drafts: false },
        {
          onMeta: (meta) => {
            setTurns((prev) =>
              prev.map((t) =>
                t.id === pendingId
                  ? {
                      ...t,
                      language: meta.answer_language || meta.detected_language,
                      source: meta.source,
                      citations: meta.citations,
                      warnings: meta.warnings,
                    }
                  : t,
              ),
            )
          },
          onDelta: (deltaText) => {
            setTurns((prev) =>
              prev.map((t) =>
                t.id === pendingId
                  ? {
                      ...t,
                      answer: stripUnsafePatterns((t.answer || '') + deltaText),
                    }
                  : t,
              ),
            )
          },
          onDone: (done) => {
            setTurns((prev) =>
              prev.map((t) =>
                t.id === pendingId
                  ? {
                      ...t,
                      answer: sanitizeAnswerText(done.answer || ''),
                      language: done.detected_language || done.answer_language,
                      source: done.source,
                      citations: done.citations,
                      warnings: done.warnings,
                    }
                  : t,
              ),
            )
          },
        },
      )
      await loadHistory()
    } catch (err) {
      setTurns((prev) => prev.filter((t) => t.id !== pendingId))
      if (err instanceof ApiError) {
        if (err.status === 422) {
          setError('Your question contains restricted phrasing. Please rephrase cleanly.')
        } else {
          setError(err.message)
        }
      } else {
        setError('Unable to check your course material right now.')
      }
    } finally {
      setAsking(false)
    }
  }

  async function handleCopyAnswer(turnId: string, answerText: string) {
    try {
      await navigator.clipboard.writeText(sanitizeAnswerText(answerText))
      setCopiedId(turnId)
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === turnId ? null : prev))
      }, 2000)
    } catch {
      // Ignore if clipboard permission unavailable
    }
  }

  function handleSelectHistoryItem(pair: ThreadTurn) {
    setTurns([pair])
    setMobileHistoryOpen(false)
    setError('')
  }

  function handleNewChat() {
    setTurns([])
    setQuery('')
    setError('')
    setMobileHistoryOpen(false)
  }

  return (
    <div className="quick-chat-overlay" role="dialog" aria-modal="true" aria-labelledby="qq-title">
      <header className="quick-chat-header">
        <button type="button" className="quick-back-btn" onClick={onClose}>
          Back
        </button>
        <h2 id="qq-title">Quick Question</h2>
        <button
          type="button"
          className="quick-history-toggle"
          onClick={() => setMobileHistoryOpen((v) => !v)}
        >
          {mobileHistoryOpen ? 'Close history' : 'History'}
        </button>
      </header>

      <div className="quick-chat-shell">
        <aside className={`quick-chat-sidebar ${mobileHistoryOpen ? 'is-open' : ''}`}>
          <button type="button" className="quick-new-chat" onClick={handleNewChat}>
            New chat
          </button>

          {loadingHistory ? (
            <p className="quick-empty-side">Loading past questions...</p>
          ) : pairedHistory.length === 0 ? (
            <p className="quick-empty-side">Your past questions will appear here.</p>
          ) : (
            <div className="quick-history-groups">
              {todayPairs.length > 0 && (
                <div className="quick-group">
                  <span className="quick-group-label">Today</span>
                  {todayPairs.map((pair) => (
                    <button
                      key={pair.id}
                      type="button"
                      className="quick-history-item"
                      onClick={() => handleSelectHistoryItem(pair)}
                    >
                      {pair.question}
                    </button>
                  ))}
                </div>
              )}

              {earlierPairs.length > 0 && (
                <div className="quick-group">
                  <span className="quick-group-label">Earlier</span>
                  {earlierPairs.map((pair) => (
                    <button
                      key={pair.id}
                      type="button"
                      className="quick-history-item"
                      onClick={() => handleSelectHistoryItem(pair)}
                    >
                      {pair.question}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
        </aside>

        <section className="quick-chat-main">
          <div className="quick-thread">
            {turns.length === 0 ? (
              <div className="quick-welcome">
                <h3>Ask anything about your uploaded course materials</h3>
                <p>
                  Answers come directly from your approved question bank and syllabus documents, with sources listed alongside each reply.
                </p>
              </div>
            ) : (
              turns.map((turn) => (
                <div key={turn.id} className="quick-exchange">
                  <div className="quick-user-bubble">
                    <span>{turn.question}</span>
                  </div>

                  {turn.answer ? (
                    <div className="quick-assistant-card">
                      <div className="quick-meta-row">
                        <span className="quick-lang-pill">{formatLangLabel(turn.language)}</span>
                        <span className="quick-source-pill">
                          {turn.source === 'bank' ? 'From approved question bank' : 'AI draft'}
                        </span>
                        <button
                          type="button"
                          className="quick-copy-btn"
                          onClick={() => handleCopyAnswer(turn.id, turn.answer || '')}
                        >
                          {copiedId === turn.id ? 'Copied' : 'Copy answer'}
                        </button>
                      </div>

                      <MarkdownAnswer content={turn.answer} />

                      {turn.citations && turn.citations.length > 0 && (
                        <ul className="quick-citations">
                          {turn.citations.map((c, idx) => (
                            <li key={`${c.file}-${c.unit}-${idx}`}>
                              {formatCitation(c.file, c.unit)}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ) : (
                    <div className="quick-assistant-card">
                      <p className="quick-checking">Checking your course material...</p>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {error && (
            <p className="quick-error" role="alert">
              {error}
            </p>
          )}

          <form className="quick-composer" onSubmit={handleAsk}>
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Ask a question from your course materials..."
              disabled={asking}
            />
            <button type="submit" className="hero-primary" disabled={asking || !query.trim()}>
              <span>Send</span>
              <ArrowRight aria-hidden="true" />
            </button>
          </form>
        </section>
      </div>
    </div>
  )
}
