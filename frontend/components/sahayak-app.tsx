'use client'

import { FormEvent, Fragment, useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  ChevronDown,
  CircleHelp,
  Download,
  LockKeyhole,
  Menu,
  X,
} from 'lucide-react'

import { RegisterModal, SignInModal } from '@/components/auth-modals'
import { QualityCardModal } from '@/components/quality-card-modal'
import { QuickQuestionModal } from '@/components/quick-question-modal'
import { SearchableSelect } from '@/components/searchable-select'
import { SuperAdminDesk } from '@/components/super-admin-desk'
import {
  ApiError,
  BlobResult,
  UserProfile,
  apiRequest,
  clearAllTokens,
  getAccessToken,
  setAuthCallbacks,
  setSecurityToken,
} from '@/lib/api'
import {
  BlueprintResponse,
  OverviewPaperItem,
  QualityCardData,
  QuestionRow,
  RefOption,
  SyllabusUnit,
  UploadSummary,
  UploadedFileItem,
  YearLevelOption,
} from '@/lib/types'

type UploadStepState = 'idle' | 'Uploading' | 'Preparing questions' | 'Ready'

const UNIT_NUMBERS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11', '12']

function sanitizeNumericInput(raw: string): string {
  const digits = raw.replace(/[^\d]/g, '')
  if (!digits) return ''
  return digits.replace(/^0+(?=\d)/, '')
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

export function SahayakApp() {
  const [user, setUser] = useState<UserProfile | null>(null)
  const [mobileOpen, setMobileOpen] = useState(false)

  // Public reference lists
  const [courses, setCourses] = useState<RefOption[]>([])
  const [classes, setClasses] = useState<RefOption[]>([])
  const [divisions, setDivisions] = useState<RefOption[]>([])
  const [yearLevels, setYearLevels] = useState<YearLevelOption[]>([
    { id: 'FY', name: 'FY' },
    { id: 'SY', name: 'SY' },
    { id: 'TY', name: 'TY' },
  ])

  // Modals & popups
  const [signInOpen, setSignInOpen] = useState(false)
  const [signInNotice, setSignInNotice] = useState('')
  const [registerOpen, setRegisterOpen] = useState(false)
  const [quickQuestionOpen, setQuickQuestionOpen] = useState(false)
  const [deactivatedOpen, setDeactivatedOpen] = useState(false)
  const [toast, setToast] = useState('')

  // Navigation history for Back buttons
  const scrollHistoryRef = useRef<number[]>([])
  const [saMode, setSaMode] = useState<'default' | 'security'>('default')
  const [saSection, setSaSection] = useState<string>('sa-pending')

  // Workspace data (signed in)
  const [units, setUnits] = useState<SyllabusUnit[]>([])
  const [draftQuestions, setDraftQuestions] = useState<QuestionRow[]>([])
  const [uploads, setUploads] = useState<UploadedFileItem[]>([])
  const [overviewPapers, setOverviewPapers] = useState<OverviewPaperItem[]>([])

  // Upload section state (zero pre-selected values per spec)
  const [uploadKind, setUploadKind] = useState<
    '' | 'question_bank' | 'syllabus' | 'learning_objectives'
  >('')
  const [upCourseId, setUpCourseId] = useState<string>('')
  const [upYear, setUpYear] = useState<string>('')
  const [upClassId, setUpClassId] = useState<string>('')
  const [upDivisionId, setUpDivisionId] = useState<string>('')
  const [upSubject, setUpSubject] = useState<string>('')
  const [upUnitTitle, setUpUnitTitle] = useState<string>('')
  const [upClassOverride, setUpClassOverride] = useState<string>('')
  const [upFile, setUpFile] = useState<File | null>(null)
  const [upState, setUpState] = useState<UploadStepState>('idle')
  const [upError, setUpError] = useState<string>('')
  const [upCandidates, setUpCandidates] = useState<SyllabusUnit[]>([])
  const [upResult, setUpResult] = useState<UploadSummary | null>(null)

  // Generate paper section state (zero pre-selected values & empty marks fields)
  const [bpTitle, setBpTitle] = useState('')
  const [bpCourseId, setBpCourseId] = useState<string>('')
  const [bpYear, setBpYear] = useState<string>('')
  const [bpClassId, setBpClassId] = useState<string>('')
  const [bpDivisionId, setBpDivisionId] = useState<string>('')
  const [bpUnitNumber, setBpUnitNumber] = useState<string>('')
  const [bpTotalMarksStr, setBpTotalMarksStr] = useState<string>('')
  const [bpEasyStr, setBpEasyStr] = useState<string>('')
  const [bpMediumStr, setBpMediumStr] = useState<string>('')
  const [bpHardStr, setBpHardStr] = useState<string>('')
  const [bpSets, setBpSets] = useState<number>(1)
  const [bpLoading, setBpLoading] = useState(false)
  const [bpError, setBpError] = useState('')

  // One-time "Your paper is ready." popup & Quality Card state
  const [readyPromptPaperId, setReadyPromptPaperId] = useState<string | null>(null)
  const [readyPromptTitle, setReadyPromptTitle] = useState<string>('')
  const [readyPromptCard, setReadyPromptCard] = useState<QualityCardData | null>(null)
  const shownOncePaperIdsRef = useRef<Set<string>>(new Set())

  const [qcOpen, setQcOpen] = useState(false)
  const [qcPaperId, setQcPaperId] = useState<string | null>(null)
  const [qcTitle, setQcTitle] = useState('')
  const [qcData, setQcData] = useState<QualityCardData | null>(null)
  const [escalating, setEscalating] = useState(false)
  const [downloadedDraftPaperIds, setDownloadedDraftPaperIds] = useState<Set<string>>(new Set())

  const showToast = useCallback((msg: string) => {
    setToast(msg)
  }, [])

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(''), 4200)
    return () => clearTimeout(t)
  }, [toast])

  // Load public reference dropdowns once
  useEffect(() => {
    async function loadReferenceLists() {
      try {
        const cList = await apiRequest<RefOption[]>('/reference/courses')
        const clList = await apiRequest<RefOption[]>('/reference/classes')
        const dList = await apiRequest<RefOption[]>('/reference/divisions')
        const yList = await apiRequest<YearLevelOption[]>('/reference/year-levels')
        setCourses(cList || [])
        setClasses(clList || [])
        setDivisions(dList || [])
        if (yList && yList.length) setYearLevels(yList)
      } catch {
        // Fallback options stay clean if reference endpoint unreachable briefly
      }
    }
    loadReferenceLists()
  }, [])

  const loadWorkspaceData = useCallback(async () => {
    try {
      if (!getAccessToken()) return
      const unitList = await apiRequest<SyllabusUnit[]>('/units')
      if (!getAccessToken()) return
      const draftList = await apiRequest<QuestionRow[]>('/questions?status=draft')
      if (!getAccessToken()) return
      const uploadList = await apiRequest<UploadedFileItem[]>('/uploads')
      if (!getAccessToken()) return
      const paperList = await apiRequest<OverviewPaperItem[]>('/overview/papers')
      if (!getAccessToken()) return
      setUnits(unitList || [])
      setDraftQuestions(draftList || [])
      setUploads(uploadList || [])
      setOverviewPapers(paperList || [])

      const alreadyExported = new Set<string>()
      for (const p of paperList || []) {
        if (p.has_draft_export) alreadyExported.add(p.id)
      }
      setDownloadedDraftPaperIds((prev) => new Set([...prev, ...alreadyExported]))
    } catch {
      // Auth callbacks handle 401/403 cleanly
    }
  }, [])

  // Global auth error callbacks & 4s /api/me session polling
  useEffect(() => {
    setAuthCallbacks({
      onUnauthorized: () => {
        setUser(null)
        setSaMode('default')
        setQuickQuestionOpen(false)
        setSignInNotice('Your session has ended. Please sign in again.')
        setSignInOpen(true)
      },
      onDeactivated: () => {
        setUser(null)
        setSaMode('default')
        setQuickQuestionOpen(false)
        setDeactivatedOpen(true)
      },
    })
  }, [])

  useEffect(() => {
    if (!user) return
    const timer = setInterval(async () => {
      if (!getAccessToken()) return
      try {
        const me = await apiRequest<UserProfile>('/api/me')
        setUser(me)
      } catch {
        // Handled by global callbacks
      }
    }, 4000)
    return () => clearInterval(timer)
  }, [user])

  async function handleAfterSignIn() {
    const profile = await apiRequest<UserProfile>('/api/me')
    setUser(profile)
    setSignInOpen(false)
    setSignInNotice('')
    setSaMode('default')
    if (profile.role === 'super_admin') {
      window.scrollTo({ top: 0, behavior: 'smooth' })
    } else {
      await loadWorkspaceData()
      window.scrollTo({ top: 0, behavior: 'smooth' })
    }
  }

  async function handleSignOut() {
    try {
      await apiRequest('/auth/logout', { method: 'POST', skipAuthHandlers: true })
    } catch {
      // Clear local session regardless
    }
    clearAllTokens()
    setUser(null)
    setSaMode('default')
    setQuickQuestionOpen(false)
    setQcOpen(false)
    setQcPaperId(null)
    setQcTitle('')
    setQcData(null)
    setReadyPromptPaperId(null)
    setReadyPromptTitle('')
    setReadyPromptCard(null)
    setUnits([])
    setDraftQuestions([])
    setUploads([])
    setOverviewPapers([])
    setDownloadedDraftPaperIds(new Set())
    shownOncePaperIdsRef.current = new Set()
    setUploadKind('')
    setUpCourseId('')
    setUpYear('')
    setUpClassId('')
    setUpDivisionId('')
    setUpSubject('')
    setUpUnitTitle('')
    setUpClassOverride('')
    setUpFile(null)
    setUpState('idle')
    setUpError('')
    setUpCandidates([])
    setUpResult(null)
    setBpTitle('')
    setBpCourseId('')
    setBpYear('')
    setBpClassId('')
    setBpDivisionId('')
    setBpUnitNumber('')
    setBpTotalMarksStr('')
    setBpEasyStr('')
    setBpMediumStr('')
    setBpHardStr('')
    setBpSets(1)
    setBpError('')
    setSignInNotice('')
    setMobileOpen(false)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  function openSignInForLocked(promptText?: string) {
    setMobileOpen(false)
    setSignInNotice(promptText || 'Sign in to access this workspace feature.')
    setSignInOpen(true)
  }

  function navigateToSection(sectionId: string) {
    setMobileOpen(false)
    if (!user) {
      openSignInForLocked('Sign in to access this workspace feature.')
      return
    }
    scrollHistoryRef.current.push(window.scrollY)
    if (user.role === 'super_admin') {
      setSaSection(sectionId)
    }
    const target = document.getElementById(sectionId)
    if (target) {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }

  function handleBackStep() {
    const prevY = scrollHistoryRef.current.pop()
    window.scrollTo({ top: prevY !== undefined ? prevY : 0, behavior: 'smooth' })
  }

  async function handleAddCourse(courseName: string): Promise<RefOption | null> {
    try {
      const created = await apiRequest<RefOption>('/reference/courses', {
        method: 'POST',
        body: { name: courseName },
      })
      setCourses((prev) =>
        prev.some((c) => c.id === created.id) ? prev : [...prev, created],
      )
      showToast(`Added course "${created.name}".`)
      return created
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to add course.')
      return null
    }
  }

  async function performUpload(
    overrideClass?: string,
    overrideSubject?: string,
    overrideUnit?: string,
  ) {
    if (!uploadKind) {
      setUpError('Select a material type first.')
      return
    }
    if (!upFile) {
      setUpError('Choose a .pdf, .docx, or .xlsx file first.')
      return
    }
    const selectedClassObj = classes.find((c) => String(c.id) === upClassId)
    const selectedCourseObj = courses.find((c) => String(c.id) === upCourseId)

    const fallbackClass = selectedClassObj
      ? selectedClassObj.name
      : selectedCourseObj
      ? upYear
        ? `${selectedCourseObj.name} (${upYear})`
        : selectedCourseObj.name
      : ''
    const effectiveClass = (overrideClass ?? (upClassOverride || fallbackClass)).trim()
    const effectiveSubject = (overrideSubject ?? (upSubject || selectedCourseObj?.name || '')).trim()
    const effectiveUnit = (overrideUnit ?? upUnitTitle).trim()

    if (!effectiveClass || !effectiveSubject || !effectiveUnit) {
      setUpError('Select a course or class, enter a subject, and select a unit before uploading.')
      return
    }

    setUpError('')
    setUpCandidates([])
    setUpResult(null)
    setUpState('Uploading')

    const formData = new FormData()
    formData.append('file', upFile)
    formData.append('kind', uploadKind)
    formData.append('class_name', effectiveClass)
    formData.append('subject', effectiveSubject)
    formData.append('unit_title', effectiveUnit)
    if (upCourseId) formData.append('course_id', upCourseId)
    if (upYear) formData.append('year_level', upYear)
    if (upClassId) formData.append('class_id', upClassId)
    if (upDivisionId) formData.append('division_id', upDivisionId)

    try {
      setUpState('Preparing questions')
      const res = await apiRequest<UploadSummary>('/upload', {
        method: 'POST',
        body: formData,
        isFormData: true,
      })
      await loadWorkspaceData()
      setUpResult(res)
      setUpState('Ready')
      showToast(`${res.file_name} is ready (${res.questions_created} questions prepared).`)
    } catch (err) {
      setUpState('idle')
      if (err instanceof ApiError) {
        if (err.status === 422) {
          setUpError('This file contains text that is not allowed. Please upload a different file.')
        } else if (err.status === 409) {
          setUpError('Please choose an exact matching syllabus unit below:')
          const det = err.detail as { closest_units?: SyllabusUnit[] } | null
          setUpCandidates(det?.closest_units || [])
        } else {
          setUpError(err.message)
        }
      } else {
        setUpError('Could not upload this file right now.')
      }
    }
  }

  async function handleUploadSubmit(e: FormEvent) {
    e.preventDefault()
    await performUpload()
  }

  async function handleDownloadUpload(item: UploadedFileItem) {
    try {
      const res = await apiRequest<BlobResult>(`/uploads/${item.id}/download`, {
        responseType: 'blob',
      })
      triggerBlobDownload(res, `${item.file_name}_extract.pdf`)
      showToast(`Downloaded extract for ${item.file_name}.`)
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to download material extract.')
    }
  }

  async function handleApproveQuestion(qId: string) {
    try {
      await apiRequest(`/questions/${qId}/approve`, { method: 'POST' })
      await loadWorkspaceData()
      showToast('Question approved for exam paper generation.')
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to approve question.')
    }
  }

  async function handleApproveAllDrafts() {
    for (const q of draftQuestions) {
      try {
        await apiRequest(`/questions/${q.id}/approve`, { method: 'POST' })
      } catch {
        break
      }
    }
    await loadWorkspaceData()
    showToast('Draft questions approved.')
  }

  async function handleGeneratePaper(e: FormEvent) {
    e.preventDefault()
    setBpError('')
    if (!bpTitle.trim()) {
      setBpError('Enter a paper title.')
      return
    }
    if (!bpCourseId && !bpClassId) {
      setBpError('Select either a course or a class.')
      return
    }
    const totalMarksNum = Number(bpTotalMarksStr)
    const easyNum = Number(bpEasyStr || 0)
    const mediumNum = Number(bpMediumStr || 0)
    const hardNum = Number(bpHardStr || 0)
    if (!bpTotalMarksStr || Number.isNaN(totalMarksNum) || totalMarksNum < 10 || totalMarksNum > 300) {
      setBpError('Enter target marks per set between 10 and 300.')
      return
    }
    if (easyNum + mediumNum + hardNum !== 100) {
      setBpError('Easy, Medium, and Hard percentages must total 100%.')
      return
    }
    const selCourse = courses.find((c) => String(c.id) === bpCourseId)
    const selClass = classes.find((c) => String(c.id) === bpClassId)
    const resolvedClassName = selClass
      ? selClass.name
      : selCourse
      ? bpYear
        ? `${selCourse.name} (${bpYear})`
        : selCourse.name
      : 'Class 12'

    setBpLoading(true)
    try {
      const res = await apiRequest<BlueprintResponse>('/papers/blueprint', {
        method: 'POST',
        body: {
          title: bpTitle.trim(),
          class_name: resolvedClassName,
          subject: selCourse?.name || resolvedClassName,
          course_id: bpCourseId ? Number(bpCourseId) : null,
          year_level: bpCourseId && bpYear ? bpYear : null,
          class_id: bpClassId ? Number(bpClassId) : null,
          division_id: bpDivisionId ? Number(bpDivisionId) : null,
          unit_numbers: bpUnitNumber ? [bpUnitNumber] : null,
          total_marks: totalMarksNum,
          sets: Number(bpSets),
          difficulty: {
            easy: easyNum,
            medium: mediumNum,
            hard: hardNum,
          },
        },
      })

      await loadWorkspaceData()

      // One-time floating popup per built paper
      if (!shownOncePaperIdsRef.current.has(res.paper_id)) {
        shownOncePaperIdsRef.current.add(res.paper_id)
        setReadyPromptPaperId(res.paper_id)
        setReadyPromptTitle(res.title)
        setReadyPromptCard(res.quality_card)
      }
      showToast(`"${res.title}" is built.`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 422) {
        const det = err.detail as { missing_marks?: number; message?: string } | null
        setBpError(
          det?.missing_marks
            ? `Not enough approved questions to match target marks (${det.missing_marks} marks short). Approve or upload more questions first.`
            : det?.message || err.message,
        )
      } else {
        setBpError(err instanceof ApiError ? err.message : 'Unable to generate paper right now.')
      }
    } finally {
      setBpLoading(false)
    }
  }

  async function handleDownloadDraftPaper(paper: OverviewPaperItem) {
    try {
      const endpoint = paper.has_draft_export
        ? `/papers/${paper.id}/draft`
        : `/papers/${paper.id}/export`
      const method = paper.has_draft_export ? 'GET' : 'POST'
      const res = await apiRequest<BlobResult>(endpoint, {
        method,
        responseType: 'blob',
      })
      triggerBlobDownload(res, `${paper.title}_draft.pdf`)
      setDownloadedDraftPaperIds((prev) => new Set([...prev, paper.id]))
      await loadWorkspaceData()
      showToast(`Draft downloaded for "${paper.title}".`)
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to download draft PDF.')
    }
  }

  async function handleDownloadFinalPaper(paper: OverviewPaperItem) {
    try {
      const res = await apiRequest<BlobResult>(`/papers/${paper.id}/final`, {
        responseType: 'blob',
      })
      triggerBlobDownload(res, `${paper.title}_final.pdf`)
      showToast(`Final paper downloaded for "${paper.title}".`)
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to download final PDF.')
    }
  }

  function handleOpenQualityCard(paper: OverviewPaperItem) {
    setQcPaperId(paper.id)
    setQcTitle(paper.title)
    setQcData(paper.quality_card)
    setQcOpen(true)
  }

  async function handleEscalateFromCard() {
    if (!qcPaperId) return
    setEscalating(true)
    try {
      await apiRequest(`/papers/${qcPaperId}/escalate`, { method: 'POST' })
      await loadWorkspaceData()
      showToast('Sent to HOD (Super Admin desk).')
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Download the draft first.')
    } finally {
      setEscalating(false)
    }
  }

  function handleRegenerateFromRejected(paper: OverviewPaperItem) {
    setBpTitle(paper.title)
    if (paper.course_id) {
      setBpCourseId(String(paper.course_id))
      setBpClassId('')
      setBpYear(paper.year_level || 'FY')
    } else if (paper.class_id) {
      setBpClassId(String(paper.class_id))
      setBpCourseId('')
      setBpYear('')
    }
    setBpDivisionId(paper.division_id ? String(paper.division_id) : '')
    setBpTotalMarksStr(String(paper.total_marks))
    setBpSets(paper.sets || 1)
    scrollToAnchor('generate')
    showToast('Blueprint pre-filled from rejected paper. Adjust and generate a new paper.')
  }

  async function handleEnterSecurityMode() {
    try {
      const res = await apiRequest<{ security_token: string }>('/security/mode/enter', {
        method: 'POST',
      })
      if (res?.security_token) {
        setSecurityToken(res.security_token)
        setSaMode('security')
      }
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : 'Unable to enter Security mode.')
    }
  }

  function scrollToAnchor(anchorId: string) {
    scrollHistoryRef.current.push(window.scrollY)
    document.getElementById(anchorId)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const activeQcPaper = overviewPapers.find((p) => p.id === qcPaperId) || null
  const isSuperAdmin = user?.role === 'super_admin'

  return (
    <main className="public-site">
      {/* Sticky/top navy header */}
      <header className="public-header">
        <a
          className="sahayak-brand-chip"
          href="#home"
          onClick={(e) => {
            e.preventDefault()
            window.scrollTo({ top: 0, behavior: 'smooth' })
          }}
          aria-label="Sahayak home"
        >
          <img src="/images/sahayak-logo.png" alt="Sahayak" />
        </a>

        <button
          type="button"
          className="mobile-menu-toggle"
          aria-label={mobileOpen ? 'Close menu' : 'Open menu'}
          aria-expanded={mobileOpen}
          onClick={() => setMobileOpen(!mobileOpen)}
        >
          {mobileOpen ? <X /> : <Menu />}
        </button>

        <nav className={`public-nav ${mobileOpen ? 'is-open' : ''}`} aria-label="Main navigation">
          {isSuperAdmin ? (
            saMode === 'default' ? (
              <>
                <a
                  href="#sa-pending"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-pending')
                  }}
                >
                  Pending approvals <ChevronDown aria-hidden="true" />
                </a>
                <a
                  href="#sa-all-papers"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-all-papers')
                  }}
                >
                  All papers
                </a>
                <a
                  href="#sa-pending"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-pending')
                  }}
                >
                  Quick overview <ChevronDown aria-hidden="true" />
                </a>
              </>
            ) : (
              <>
                <a
                  href="#sa-security"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-security')
                  }}
                >
                  Security summary <ChevronDown aria-hidden="true" />
                </a>
                <a
                  href="#sa-security"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-security')
                  }}
                >
                  Alerts &amp; locks
                </a>
                <a
                  href="#sa-security"
                  onClick={(e) => {
                    e.preventDefault()
                    navigateToSection('sa-security')
                  }}
                >
                  Audit &amp; verify <ChevronDown aria-hidden="true" />
                </a>
              </>
            )
          ) : (
            <>
              <a
                href="#upload"
                onClick={(e) => {
                  e.preventDefault()
                  navigateToSection('upload')
                }}
              >
                Upload <ChevronDown aria-hidden="true" />
              </a>
              <a
                href="#generate"
                onClick={(e) => {
                  e.preventDefault()
                  navigateToSection('generate')
                }}
              >
                Generate exam papers
              </a>
              <a
                href="#overview"
                onClick={(e) => {
                  e.preventDefault()
                  navigateToSection('overview')
                }}
              >
                Overview <ChevronDown aria-hidden="true" />
              </a>
            </>
          )}
        </nav>

        <div className="public-actions">
          {!user ? (
            <>
              <button
                type="button"
                className="register-floating-btn"
                onClick={() => {
                  setMobileOpen(false)
                  setRegisterOpen(true)
                }}
              >
                Register
              </button>
              <button
                type="button"
                className="header-cta"
                onClick={() => {
                  setMobileOpen(false)
                  setSignInNotice('')
                  setSignInOpen(true)
                }}
              >
                <span>Sign in</span>
                <ArrowRight aria-hidden="true" />
              </button>
            </>
          ) : (
            <button type="button" className="header-cta" onClick={handleSignOut}>
              <span>Sign out</span>
              <ArrowRight aria-hidden="true" />
            </button>
          )}
        </div>
      </header>

      {/* If Super Admin is signed in, show Super Admin Desk at the top */}
      {isSuperAdmin ? (
        <SuperAdminDesk
          mode={saMode}
          activeSection={saSection}
          onRequestSecurityMode={() => {
            if (saMode !== 'security') {
              handleEnterSecurityMode()
            }
          }}
          onSecurityExpired={(msg) => {
            setSaMode('default')
            if (msg) showToast(msg)
          }}
          onBack={handleBackStep}
          onToast={showToast}
        />
      ) : (
        <>
          {/* HERO */}
          <section className="landing-hero" id="home">
            <div className="hero-curve" aria-hidden="true">
              <svg viewBox="0 0 1440 360" preserveAspectRatio="none" className="hero-curve-svg">
                <path
                  d="M 95 -28 C 460 178, 960 285, 1460 305"
                  fill="none"
                  stroke="var(--site-gold)"
                  strokeWidth="40"
                  vectorEffect="non-scaling-stroke"
                />
                <path
                  d="M 95 -28 C 460 178, 960 285, 1460 305 L 1460 -30 L 95 -30 Z"
                  fill="var(--site-ink)"
                />
              </svg>
            </div>
            <div className="hero-inner">
              <div className="hero-copy">
                <h1>
                  <strong>smart</strong>
                  <br />
                  <span className="assistant-regular mid-cut-word-yellow">assistant</span>{' '}
                  <span className="hero-sincere">SAHAYAK</span>
                  <br />
                  <span className="hero-sincere hero-subhead-big">EXAMINATION MANAGEMENT</span>
                </h1>
              </div>

              <div className="hero-paper-scene">
                <img
                  src="/images/paper-journey.png"
                  alt="Sahayak paper journey: upload, process, approve questions, generate paper, quality card, draft export, escalate to HOD, approval, verify and evidence."
                  className="hero-paper-image"
                />
              </div>
            </div>
          </section>

          {/* SECTION 4: UPLOAD (centred column max 720px) */}
          <section className="sheet-band" id="upload">
            <div className="sheet-centered">
              <div className="sheet-top-bar">
                <button type="button" className="text-back-button" onClick={handleBackStep}>
                  Back
                </button>
              </div>

              <div className="sheet-heading centered-heading">
                <h2>Upload course materials</h2>
                <p>
                  Bring your question banks, syllabi, and learning objectives into your course
                  library.
                </p>
              </div>

              {!user ? (
                <div
                  className="locked-sheet-card"
                  role="button"
                  tabIndex={0}
                  onClick={() => openSignInForLocked('Sign in to upload course materials.')}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      openSignInForLocked('Sign in to upload course materials.')
                    }
                  }}
                >
                  <LockKeyhole aria-hidden="true" />
                  <h3>Sign in required</h3>
                  <p>Sign in with your educator account to upload materials and prepare questions.</p>
                  <span className="hero-primary">Sign in to continue</span>
                </div>
              ) : (
                <>
                  <form className="sheet-form-card" onSubmit={handleUploadSubmit}>
                    <div className="sheet-grid-2">
                      <label className="sheet-field">
                        <span>Material type</span>
                        <select
                          value={uploadKind}
                          onChange={(e) =>
                            setUploadKind(
                              e.target.value as
                                | ''
                                | 'question_bank'
                                | 'syllabus'
                                | 'learning_objectives',
                            )
                          }
                        >
                          <option value="">Select material type</option>
                          <option value="question_bank">Question bank</option>
                          <option value="syllabus">Syllabus</option>
                          <option value="learning_objectives">Learning objectives</option>
                        </select>
                      </label>

                      <SearchableSelect
                        label="Course"
                        placeholder="Select or search course"
                        options={courses}
                        value={upCourseId}
                        disabled={Boolean(upClassId)}
                        onChange={(val) => {
                          setUpCourseId(val)
                          if (val) {
                            setUpClassId('')
                            setUpClassOverride('')
                          } else {
                            setUpYear('')
                          }
                        }}
                        onAddOption={handleAddCourse}
                        addLabel="Add course"
                      />

                      {upCourseId && (
                        <label className="sheet-field">
                          <span>Year</span>
                          <select value={upYear} onChange={(e) => setUpYear(e.target.value)}>
                            <option value="">Select year</option>
                            {yearLevels.map((y) => (
                              <option key={y.id} value={y.id}>
                                {y.name}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}

                      <SearchableSelect
                        label="Class"
                        placeholder="Select or search class"
                        options={classes}
                        value={upClassId}
                        disabled={Boolean(upCourseId)}
                        onChange={(val) => {
                          setUpClassId(val)
                          if (val) {
                            setUpCourseId('')
                            setUpYear('')
                            const found = classes.find((c) => String(c.id) === val)
                            setUpClassOverride(found ? found.name : '')
                          } else {
                            setUpClassOverride('')
                          }
                        }}
                      />

                      <label className="sheet-field">
                        <span>Division</span>
                        <select
                          value={upDivisionId}
                          onChange={(e) => setUpDivisionId(e.target.value)}
                        >
                          <option value="">Select division</option>
                          {divisions.map((d) => (
                            <option key={d.id} value={String(d.id)}>
                              Division {d.name}
                            </option>
                          ))}
                        </select>
                      </label>

                      <label className="sheet-field">
                        <span>Subject</span>
                        <input
                          type="text"
                          value={upSubject}
                          onChange={(e) => setUpSubject(e.target.value)}
                          placeholder="Enter subject"
                          required
                        />
                      </label>

                      <label className="sheet-field">
                        <span>Unit</span>
                        <select
                          value={upUnitTitle}
                          onChange={(e) => setUpUnitTitle(e.target.value)}
                          required
                        >
                          <option value="">Select unit</option>
                          {UNIT_NUMBERS.map((num) => (
                            <option key={num} value={num}>
                              {num}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    <label className="sheet-field">
                      <span>Choose file (.pdf, .docx, .xlsx)</span>
                      <input
                        type="file"
                        accept=".pdf,.docx,.xlsx"
                        onChange={(e) => {
                          setUpFile(e.target.files?.[0] || null)
                          setUpState('idle')
                          setUpError('')
                        }}
                      />
                    </label>

                    {upState !== 'idle' && (
                      <div className="upload-status-strip" role="status">
                        <span className={upState === 'Uploading' ? 'is-current' : 'is-done'}>
                          Uploading
                        </span>
                        <span
                          className={
                            upState === 'Preparing questions'
                              ? 'is-current'
                              : upState === 'Ready'
                              ? 'is-done'
                              : ''
                          }
                        >
                          Preparing questions
                        </span>
                        <span className={upState === 'Ready' ? 'is-current is-ready' : ''}>
                          Ready
                        </span>
                      </div>
                    )}

                    {upError && (
                      <div className="sheet-error-box" role="alert">
                        <p>{upError}</p>
                        {upCandidates.length > 0 && (
                          <div className="candidate-list">
                            {upCandidates.map((u) => (
                              <button
                                key={u.id}
                                type="button"
                                className="candidate-btn"
                                onClick={() => {
                                  setUpClassOverride(u.class_name)
                                  setUpSubject(u.subject)
                                  setUpUnitTitle(u.unit_title)
                                  performUpload(u.class_name, u.subject, u.unit_title)
                                }}
                              >
                                {u.class_name} · {u.subject} · {u.unit_title}
                              </button>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    {upResult && (
                      <div className="sheet-success-box">
                        <p>
                          <strong>{upResult.file_name}</strong> — Ready ({upResult.row_count} items
                          processed, {upResult.questions_created} questions prepared,{' '}
                          {upResult.duplicates_skipped} duplicates skipped,{' '}
                          {upResult.yellow_flagged} flagged for review).
                        </p>
                      </div>
                    )}

                    <div className="sheet-form-actions">
                      <button
                        type="submit"
                        className="hero-primary"
                        disabled={upState === 'Uploading' || upState === 'Preparing questions'}
                      >
                        {upState === 'Uploading' || upState === 'Preparing questions'
                          ? upState
                          : 'Upload material'}
                      </button>

                      <button
                        type="button"
                        className="hero-secondary"
                        onClick={() => scrollToAnchor('upload-downloads')}
                      >
                        <Download aria-hidden="true" />
                        <span>Download</span>
                      </button>
                    </div>
                  </form>

                  {/* Draft questions quick approval before generating paper */}
                  {draftQuestions.length > 0 && (
                    <div className="sheet-subcard">
                      <div className="subcard-head">
                        <div>
                          <h3>Questions awaiting approval ({draftQuestions.length})</h3>
                          <p>Approve uploaded questions so they can be included in exam papers.</p>
                        </div>
                        <button
                          type="button"
                          className="table-btn-primary"
                          onClick={handleApproveAllDrafts}
                        >
                          Approve all
                        </button>
                      </div>
                      <ul className="draft-q-list">
                        {draftQuestions.slice(0, 8).map((q) => (
                          <li key={q.id}>
                            <span>
                              {q.question_text}{' '}
                              <em>({q.difficulty})</em>
                            </span>
                            <button
                              type="button"
                              className="table-btn"
                              onClick={() => handleApproveQuestion(q.id)}
                            >
                              Approve
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Upload Downloads target */}
                  <div className="sheet-subcard" id="upload-downloads">
                    <h3>Downloads — Uploaded materials</h3>
                    {uploads.length === 0 ? (
                      <p className="sheet-empty">No uploaded files available for download yet.</p>
                    ) : (
                      <ul className="download-list">
                        {uploads.map((u) => (
                          <li key={u.id}>
                            <div>
                              <strong>{u.file_name}</strong>
                              <span>
                                {u.course_name || u.subject}
                                {u.year_level ? ` · ${u.year_level}` : ''}
                                {u.school_class_name ? ` · ${u.school_class_name}` : ''}
                                {u.division_name ? ` · Div ${u.division_name}` : ''} · {u.unit_title}
                              </span>
                            </div>
                            <button
                              type="button"
                              className="table-btn"
                              onClick={() => handleDownloadUpload(u)}
                            >
                              Download
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </>
              )}
            </div>
          </section>

          {/* SECTION 5: GENERATE EXAM PAPERS (centred column max 720px) */}
          <section className="sheet-band" id="generate">
            <div className="sheet-centered">
              <div className="sheet-top-bar">
                <button type="button" className="text-back-button" onClick={handleBackStep}>
                  Back
                </button>
              </div>

              <div className="sheet-heading centered-heading">
                <h2>Generate exam papers</h2>
                <p>
                  Configure marks, difficulty balance, and units to assemble balanced question paper
                  sets from your approved bank.
                </p>
              </div>

              {!user ? (
                <div
                  className="locked-sheet-card"
                  role="button"
                  tabIndex={0}
                  onClick={() => openSignInForLocked('Sign in to generate exam papers.')}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      openSignInForLocked('Sign in to generate exam papers.')
                    }
                  }}
                >
                  <LockKeyhole aria-hidden="true" />
                  <h3>Sign in required</h3>
                  <p>Sign in with your educator account to build balanced question papers.</p>
                  <span className="hero-primary">Sign in to continue</span>
                </div>
              ) : (
                <>
                  <form className="sheet-form-card" onSubmit={handleGeneratePaper}>
                    <label className="sheet-field">
                      <span>Paper title</span>
                      <input
                        type="text"
                        value={bpTitle}
                        onChange={(e) => setBpTitle(e.target.value)}
                        placeholder="Enter paper title"
                        required
                      />
                    </label>

                    <div className="sheet-grid-2">
                      <SearchableSelect
                        label="Course"
                        placeholder="Select or search course"
                        options={courses}
                        value={bpCourseId}
                        disabled={Boolean(bpClassId)}
                        onChange={(val) => {
                          setBpCourseId(val)
                          if (val) {
                            setBpClassId('')
                          } else {
                            setBpYear('')
                          }
                        }}
                        onAddOption={handleAddCourse}
                        addLabel="Add course"
                      />

                      {bpCourseId && (
                        <label className="sheet-field">
                          <span>Year</span>
                          <select value={bpYear} onChange={(e) => setBpYear(e.target.value)}>
                            <option value="">Select year</option>
                            {yearLevels.map((y) => (
                              <option key={y.id} value={y.id}>
                                {y.name}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}

                      <SearchableSelect
                        label="Class"
                        placeholder="Select or search class"
                        options={classes}
                        value={bpClassId}
                        disabled={Boolean(bpCourseId)}
                        onChange={(val) => {
                          setBpClassId(val)
                          if (val) {
                            setBpCourseId('')
                            setBpYear('')
                          }
                        }}
                      />

                      <label className="sheet-field">
                        <span>Division</span>
                        <select
                          value={bpDivisionId}
                          onChange={(e) => setBpDivisionId(e.target.value)}
                        >
                          <option value="">Select division</option>
                          {divisions.map((d) => (
                            <option key={d.id} value={String(d.id)}>
                              Division {d.name}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    <label className="sheet-field">
                      <span>Unit</span>
                      <select
                        value={bpUnitNumber}
                        onChange={(e) => setBpUnitNumber(e.target.value)}
                      >
                        <option value="">Select unit</option>
                        {UNIT_NUMBERS.map((num) => (
                          <option key={num} value={num}>
                            {num}
                          </option>
                        ))}
                      </select>
                    </label>

                    <div className="sheet-grid-2">
                      <label className="sheet-field">
                        <span>Marks per set (target)</span>
                        <input
                          type="number"
                          min={0}
                          max={300}
                          placeholder="0"
                          value={bpTotalMarksStr}
                          onChange={(e) => setBpTotalMarksStr(sanitizeNumericInput(e.target.value))}
                        />
                      </label>

                      <label className="sheet-field">
                        <span>Number of sets</span>
                        <select value={bpSets} onChange={(e) => setBpSets(Number(e.target.value))}>
                          <option value={1}>Set A (1 set)</option>
                          <option value={2}>Set A, Set B (2 sets)</option>
                          <option value={3}>Set A, Set B, Set C (3 sets)</option>
                        </select>
                      </label>
                    </div>

                    <div className="sheet-grid-3">
                      <label className="sheet-field">
                        <span>Easy (%)</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          placeholder="0"
                          value={bpEasyStr}
                          onChange={(e) => setBpEasyStr(sanitizeNumericInput(e.target.value))}
                        />
                      </label>
                      <label className="sheet-field">
                        <span>Medium (%)</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          placeholder="0"
                          value={bpMediumStr}
                          onChange={(e) => setBpMediumStr(sanitizeNumericInput(e.target.value))}
                        />
                      </label>
                      <label className="sheet-field">
                        <span>Hard (%)</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          placeholder="0"
                          value={bpHardStr}
                          onChange={(e) => setBpHardStr(sanitizeNumericInput(e.target.value))}
                        />
                      </label>
                    </div>

                    {bpLoading && (
                      <p className="sheet-progress" role="status">
                        Building your paper
                      </p>
                    )}

                    {bpError && (
                      <p className="sheet-error-text" role="alert">
                        {bpError}
                      </p>
                    )}

                    <div className="sheet-form-actions">
                      <button type="submit" className="hero-primary" disabled={bpLoading}>
                        {bpLoading ? 'Building your paper' : 'Generate paper'}
                      </button>

                      <button
                        type="button"
                        className="hero-secondary"
                        onClick={() => scrollToAnchor('paper-downloads')}
                      >
                        <Download aria-hidden="true" />
                        <span>Download</span>
                      </button>
                    </div>
                  </form>

                  {/* Paper Downloads area directly below Generate section */}
                  <div className="sheet-subcard" id="paper-downloads">
                    <h3>Downloads — Generated exam papers</h3>
                    {overviewPapers.length === 0 ? (
                      <p className="sheet-empty">No generated papers yet.</p>
                    ) : (
                      <ul className="download-list">
                        {overviewPapers.map((p) => (
                          <li key={p.id}>
                            <div>
                              <strong>{p.title}</strong>
                              <span>
                                {p.course_name} · {p.school_class_name} · {p.total_marks} marks (
                                {p.sets} {p.sets === 1 ? 'set' : 'sets'})
                              </span>
                            </div>
                            <div className="row-actions">
                              {p.quality_card && (
                                <button
                                  type="button"
                                  className="table-btn"
                                  onClick={() => handleOpenQualityCard(p)}
                                >
                                  View quality card
                                </button>
                              )}
                              <button
                                type="button"
                                className="table-btn-primary"
                                onClick={() => handleDownloadDraftPaper(p)}
                              >
                                Download draft
                              </button>
                              {p.status === 'approved' && (
                                <button
                                  type="button"
                                  className="table-btn-primary"
                                  onClick={() => handleDownloadFinalPaper(p)}
                                >
                                  Download final
                                </button>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </>
              )}
            </div>
          </section>

          {/* SECTION 6: OVERVIEW */}
          <section className="sheet-band" id="overview">
            <div className="sheet-centered-wide">
              <div className="sheet-top-bar">
                <button type="button" className="text-back-button" onClick={handleBackStep}>
                  Back
                </button>
              </div>

              <div className="sheet-heading centered-heading">
                <h2>Overview</h2>
                <p>
                  Track every generated examination paper, its quality review, and its approval
                  status.
                </p>
              </div>

              {!user ? (
                <div
                  className="locked-sheet-card"
                  role="button"
                  tabIndex={0}
                  onClick={() => openSignInForLocked('Sign in to view your paper overview.')}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      openSignInForLocked('Sign in to view your paper overview.')
                    }
                  }}
                >
                  <LockKeyhole aria-hidden="true" />
                  <h3>Sign in required</h3>
                  <p>Sign in with your educator account to review generated papers and status.</p>
                  <span className="hero-primary">Sign in to continue</span>
                </div>
              ) : overviewPapers.length === 0 ? (
                <p className="sheet-empty centered-empty">
                  No papers yet. Generate your first paper.
                </p>
              ) : (
                <div className="sheet-table-wrap">
                  <table className="sheet-table">
                    <thead>
                      <tr>
                        <th>Paper title</th>
                        <th>Course</th>
                        <th>Year</th>
                        <th>Class</th>
                        <th>Division</th>
                        <th>Created on</th>
                        <th>Status</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {overviewPapers.map((p) => (
                        <Fragment key={p.id}>
                          <tr>
                            <td>
                              <strong>{p.title}</strong>
                            </td>
                            <td>{p.course_name || p.subject}</td>
                            <td>{p.year_level || '—'}</td>
                            <td>{p.school_class_name || p.class_name}</td>
                            <td>{p.division_name ? `Div ${p.division_name}` : '—'}</td>
                            <td>{formatDate(p.created_at)}</td>
                            <td>
                              {p.status === 'pending_approval'
                                ? `Sent to Super Admin desk${
                                    p.escalated_at ? ` (${formatDate(p.escalated_at)})` : ''
                                  }`
                                : p.status === 'approved'
                                ? 'Approved'
                                : p.status === 'rejected'
                                ? `Rejected${p.rejected_at ? ` (${formatDate(p.rejected_at)})` : ''}`
                                : 'Draft'}
                            </td>
                            <td className="row-actions">
                              {p.quality_card && (
                                <button
                                  type="button"
                                  className="table-btn"
                                  onClick={() => handleOpenQualityCard(p)}
                                >
                                  View quality card
                                </button>
                              )}
                              <button
                                type="button"
                                className="table-btn"
                                onClick={() => handleDownloadDraftPaper(p)}
                              >
                                Download draft
                              </button>
                              {p.status === 'rejected' && (
                                <button
                                  type="button"
                                  className="table-btn"
                                  onClick={() => handleRegenerateFromRejected(p)}
                                >
                                  Regenerate
                                </button>
                              )}
                              {p.status === 'approved' && (
                                <button
                                  type="button"
                                  className="table-btn-primary"
                                  onClick={() => handleDownloadFinalPaper(p)}
                                >
                                  Download final
                                </button>
                              )}
                            </td>
                          </tr>
                          {p.status === 'rejected' && p.rejection_feedback && (
                            <tr className="feedback-subrow">
                              <td colSpan={8}>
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
          </section>
        </>
      )}

      {/* SECTION 8: TRUST ROW AND FOOTER */}
      <section className="trust-band" aria-label="Platform highlights">
        <div className="hero-trust trust-band-inner">
          <div className="trust-block">
            <img
              className="trust-image-icon"
              src="/images/padlock-folder.png"
              alt=""
              aria-hidden="true"
            />
            <span>
              <strong>Secured by design</strong>
              <small>Keep exam work organized and reviewable</small>
            </span>
          </div>

          <span className="trust-separator" />

          <div className="trust-block">
            <img
              className="trust-image-icon trust-image-rounded"
              src="/images/book-lightbulb.jpg"
              alt=""
              aria-hidden="true"
            />
            <span>
              <strong>Built for smooth educational evaluation</strong>
              <small>Flexible materials and workflows</small>
            </span>
          </div>
        </div>
      </section>

      <footer className="public-footer">
        <a
          className="footer-brand"
          href="#home"
          onClick={(e) => {
            e.preventDefault()
            window.scrollTo({ top: 0, behavior: 'smooth' })
          }}
        >
          <img src="/images/sahayak-logo.png" alt="Sahayak" />
        </a>
        <span>Smart assistant for examination management</span>
      </footer>

      {/* Bottom-right Blue ? + AI Quick Question buttons */}
      <div className="floating-chat-launchers">
        <button
          type="button"
          className="help-launcher"
          aria-label="Open Quick Question"
          onClick={() => {
            if (!user) {
              openSignInForLocked('Sign in to ask questions about your course materials.')
              return
            }
            setQuickQuestionOpen(true)
          }}
        >
          <CircleHelp aria-hidden="true" />
        </button>

        <button
          type="button"
          className="ai-launcher"
          aria-label="Open Quick Question AI"
          onClick={() => {
            if (!user) {
              openSignInForLocked('Sign in to ask questions about your course materials.')
              return
            }
            setQuickQuestionOpen(true)
          }}
        >
          <img src="/images/ai-icon.png" alt="AI" />
        </button>
      </div>

      {/* One-time floating "Your paper is ready." popup */}
      {readyPromptPaperId && readyPromptCard && (
        <aside className="ready-float-card" role="status" aria-live="polite">
          <p>Your paper is ready.</p>
          <div className="ready-float-actions">
            <button
              type="button"
              className="hero-primary"
              onClick={() => {
                setQcPaperId(readyPromptPaperId)
                setQcTitle(readyPromptTitle)
                setQcData(readyPromptCard)
                setReadyPromptPaperId(null)
                setQcOpen(true)
              }}
            >
              View quality card
            </button>
            <button
              type="button"
              className="hero-secondary"
              onClick={() => setReadyPromptPaperId(null)}
            >
              Not now
            </button>
          </div>
        </aside>
      )}

      {/* Quality card modal */}
      <QualityCardModal
        open={qcOpen}
        title={qcTitle}
        qualityCard={qcData}
        paper={activeQcPaper}
        canEscalate={!isSuperAdmin}
        hasDownloadedDraft={Boolean(
          qcPaperId && (downloadedDraftPaperIds.has(qcPaperId) || activeQcPaper?.has_draft_export),
        )}
        escalating={escalating}
        onEscalate={handleEscalateFromCard}
        onClose={() => setQcOpen(false)}
      />

      {/* Sign-in & Register modals */}
      <SignInModal
        open={signInOpen}
        notice={signInNotice}
        onClose={() => setSignInOpen(false)}
        onBack={() => setSignInOpen(false)}
        onSwitchToRegister={() => {
          setSignInOpen(false)
          setRegisterOpen(true)
        }}
        onSignedIn={handleAfterSignIn}
      />

      <RegisterModal
        open={registerOpen}
        onClose={() => setRegisterOpen(false)}
        onBack={() => setRegisterOpen(false)}
        onRegistered={() => {
          setRegisterOpen(false)
          setSignInNotice('Account created. Sign in to continue.')
          setSignInOpen(true)
        }}
      />

      {/* Quick Question full-screen chatbot */}
      <QuickQuestionModal open={quickQuestionOpen} onClose={() => setQuickQuestionOpen(false)} />

      {/* Account deactivated freeze modal */}
      {deactivatedOpen && (
        <div className="sheet-modal-backdrop" role="alertdialog" aria-modal="true">
          <div className="sheet-modal-card sheet-modal-narrow">
            <LockKeyhole aria-hidden="true" />
            <h2 className="modal-heading">Account deactivated</h2>
            <p className="sheet-note">
              Your account has been deactivated by a Super Admin. Your session has been closed.
            </p>
            <button
              type="button"
              className="hero-primary"
              onClick={() => {
                setDeactivatedOpen(false)
                setSignInOpen(true)
              }}
            >
              Return to sign in
            </button>
          </div>
        </div>
      )}

      {toast && (
        <div className="sahayak-toast" role="status">
          <Check aria-hidden="true" />
          <span>{toast}</span>
        </div>
      )}
    </main>
  )
}
