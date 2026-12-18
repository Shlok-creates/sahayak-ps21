export interface RefOption {
  id: number
  name: string
}

export interface YearLevelOption {
  id: string
  name: string
}

export interface SyllabusUnit {
  id: string
  class_name: string
  subject: string
  unit_title: string
}

export interface UploadSummary {
  upload_id: string
  file_name: string
  file_sha256: string
  row_count: number
  parent_sections: number
  chunks_created: number
  questions_created: number
  duplicates_skipped: number
  yellow_flagged: number
  tagging_sources: string[]
}

export interface UploadedFileItem {
  id: string
  file_name: string
  kind: string
  class_name: string
  subject: string
  unit_title: string
  course_name: string | null
  year_level: string | null
  school_class_name: string | null
  division_name: string | null
  row_count: number
  created_at: string
}

export interface QuestionRow {
  id: string
  question_text: string
  status: 'draft' | 'approved'
  unit_id: string
  difficulty: 'easy' | 'medium' | 'hard'
  needs_review: boolean
}

export interface QualityCardData {
  coverage_pct: number
  difficulty_match: {
    easy: number
    medium: number
    hard: number
  }
  repeat_rate: number
  marks_total: {
    sets: Record<string, number>
    target: number
    matches_target: boolean
  }
  source_mix: {
    bank_pct: number
    draft_pct: number
  }
}

export interface BlueprintResponse {
  paper_id: string
  title: string
  status: string
  method: string
  per_set_totals: Record<string, number>
  quality_card: QualityCardData
}

export interface OverviewPaperItem {
  id: string
  title: string
  status: 'draft' | 'pending_approval' | 'approved' | 'rejected'
  class_name: string
  subject: string
  course_id: number | null
  course_name: string
  year_level: string
  class_id: number | null
  school_class_name: string
  division_id: number | null
  division_name: string
  total_marks: number
  sets: number
  created_by: string
  created_by_name: string
  created_at: string
  escalated_at: string | null
  approved_at: string | null
  rejected_at?: string | null
  rejection_feedback?: string | null
  has_draft_export: boolean
  has_final_export: boolean
  quality_card: QualityCardData | null
}

export interface CitationItem {
  file: string
  unit: string
}

export interface AskResponse {
  answer: string
  source: 'bank' | 'draft'
  citations: CitationItem[]
  question_id: string | null
  detected_language: string
  answer_language: string
  map_reduce_used: boolean
  latency_ms: number
  warnings: string[]
}

export interface ChatHistoryItem {
  id: string
  role: 'user' | 'assistant'
  content: string
  language: string
  source: 'bank' | 'draft' | null
  question_id: string | null
  citations: CitationItem[]
  created_at: string
}

export interface SecuritySummary {
  prompt_injection_attempts: number
  locked_accounts: number
  failed_login_alerts: number
  audit_log_count: number
  security_alerts_count: number
  verified_papers_count: number
  evidence_controls_count: number
}

export interface SecurityAlertItem {
  id: string
  alert_type: string
  escaped_source_id: string
  source_hash: string
  status: string
  created_at: string
}

export interface AuditLogItem {
  id: number
  actor_id: string | null
  action: string
  target: string
  details: Record<string, unknown>
  created_at: string
}

export interface AdminUserItem {
  id: string
  username: string
  role: 'admin' | 'super_admin'
  is_active: boolean
  institution_name: string
  full_name: string | null
  locked_until: string | null
  failed_login_count: number
}
