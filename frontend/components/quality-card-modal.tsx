'use client'

import { OverviewPaperItem, QualityCardData } from '@/lib/types'

interface QualityCardModalProps {
  open: boolean
  title: string
  qualityCard: QualityCardData | null
  paper?: OverviewPaperItem | null
  canEscalate?: boolean
  hasDownloadedDraft?: boolean
  escalating?: boolean
  onEscalate?: () => void
  onClose: () => void
}

export function QualityCardModal({
  open,
  title,
  qualityCard,
  paper,
  canEscalate = false,
  hasDownloadedDraft = false,
  escalating = false,
  onEscalate,
  onClose,
}: QualityCardModalProps) {
  if (!open || !qualityCard) return null

  const setEntries = Object.entries(qualityCard.marks_total.sets || {})
  const marksLine = setEntries.length
    ? setEntries
        .map(
          ([label, total]) =>
            `Set ${label}: ${total} / ${qualityCard.marks_total.target} (${
              total === qualityCard.marks_total.target ? 'Matches target' : 'Off target'
            })`,
        )
        .join(' · ')
    : `Target ${qualityCard.marks_total.target}`

  const isSentOrApproved = paper && (paper.status === 'pending_approval' || paper.status === 'approved')

  return (
    <div className="sheet-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="qc-modal-title">
      <div className="sheet-modal-card">
        <div className="modal-top-bar">
          <button type="button" className="text-back-button" onClick={onClose}>
            Back
          </button>
          <span className="modal-paper-label">{title}</span>
        </div>

        <h2 id="qc-modal-title" className="modal-heading">
          Paper quality card
        </h2>

        <dl className="quality-rows">
          <div className="quality-item">
            <dt>Coverage</dt>
            <dd>{qualityCard.coverage_pct}% of selected units covered</dd>
          </div>

          <div className="quality-item">
            <dt>Difficulty match</dt>
            <dd>
              Easy: {qualityCard.difficulty_match.easy} pts off · Medium: {qualityCard.difficulty_match.medium} pts off · Hard: {qualityCard.difficulty_match.hard} pts off (smaller is better)
            </dd>
          </div>

          <div className="quality-item">
            <dt>Repeat rate</dt>
            <dd>{qualityCard.repeat_rate}% repeated questions (zero is best)</dd>
          </div>

          <div className="quality-item">
            <dt>Marks total</dt>
            <dd>{marksLine}</dd>
          </div>

          <div className="quality-item">
            <dt>Source mix</dt>
            <dd>
              {qualityCard.source_mix.bank_pct}% from approved question bank · {qualityCard.source_mix.draft_pct}% from AI drafts
            </dd>
          </div>
        </dl>

        {canEscalate && paper?.status !== 'rejected' && (
          <div className="quality-escalate-bar">
            {!isSentOrApproved && !hasDownloadedDraft && (
              <p className="escalate-hint">Download the draft first.</p>
            )}
            <button
              type="button"
              className="hero-primary"
              disabled={Boolean(isSentOrApproved) || !hasDownloadedDraft || escalating}
              onClick={onEscalate}
            >
              {isSentOrApproved ? 'Sent to HOD' : escalating ? 'Sending...' : 'Escalate to HOD'}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
