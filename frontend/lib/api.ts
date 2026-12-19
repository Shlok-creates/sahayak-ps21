export type Role = 'admin' | 'super_admin'

export interface UserProfile {
  id: string
  username: string
  role: Role
  is_active: boolean
  institution_name: string
}

export interface ClosestUnit {
  id: string
  class_name: string
  subject: string
  unit_title: string
}

export class ApiError extends Error {
  status: number
  code?: string
  detail: unknown

  constructor(status: number, message: string, detail: unknown = null, code?: string) {
    super(message)
    this.status = status
    this.detail = detail
    this.code = code
  }
}

const API_BASE = (
  process.env.NEXT_PUBLIC_API_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  ''
).replace(/\/+$/, '')

// Tokens are kept strictly in memory (never localStorage or cookies); page reload signs out.
let accessToken: string | null = null
let securityToken: string | null = null

type AuthCallbacks = {
  onUnauthorized?: () => void
  onDeactivated?: () => void
}

let authCallbacks: AuthCallbacks = {}

export function setAuthCallbacks(callbacks: AuthCallbacks) {
  authCallbacks = callbacks
}

export function setAccessToken(token: string | null) {
  accessToken = token
  if (!token) {
    securityToken = null
  }
}

export function getAccessToken(): string | null {
  return accessToken
}

export function setSecurityToken(token: string | null) {
  securityToken = token
}

export function getSecurityToken(): string | null {
  return securityToken
}

export function clearAllTokens() {
  accessToken = null
  securityToken = null
}

function extractMessage(status: number, data: unknown): string {
  if (data && typeof data === 'object') {
    const rec = data as Record<string, unknown>
    if (typeof rec.error === 'string' && rec.error === 'account_deactivated') {
      return 'Account has been deactivated by a Super Admin.'
    }
    if (typeof rec.detail === 'string') return rec.detail
    if (rec.detail && typeof rec.detail === 'object') {
      const det = rec.detail as Record<string, unknown>
      if (typeof det.message === 'string') return det.message
    }
    if (typeof rec.message === 'string') return rec.message
  }

  switch (status) {
    case 401:
      return 'Your session has ended. Please sign in again.'
    case 403:
      return 'You do not have permission for this action.'
    case 404:
      return 'The requested item was not found.'
    case 409:
      return 'Please select an exact matching unit or download the draft first.'
    case 413:
      return 'The uploaded file is larger than the allowed size limit.'
    case 415:
      return 'Unsupported file type. Please upload a PDF, Word, or Excel file.'
    case 422:
      return 'This file or text could not be processed. Please check your input.'
    case 423:
      return 'Account is temporarily locked due to repeated failed attempts.'
    case 500:
      return 'Something went wrong while completing this request.'
    default:
      return `Unable to complete the request (${status}).`
  }
}

export interface ApiRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: unknown
  isFormData?: boolean
  responseType?: 'json' | 'blob'
  includeSecurityToken?: boolean
  skipAuthHandlers?: boolean
}

export interface BlobResult {
  blob: Blob
  headers: Headers
  fileName: string | null
}

function parseFilename(disposition: string | null): string | null {
  if (!disposition) return null
  const match = /filename="?([^";]+)"?/i.exec(disposition)
  return match ? match[1] : null
}

export async function apiRequest<T = unknown>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const {
    method = 'GET',
    body,
    isFormData = false,
    responseType = 'json',
    includeSecurityToken = false,
    skipAuthHandlers = false,
  } = options

  const headers = new Headers()
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }
  if (includeSecurityToken && securityToken) {
    headers.set('X-Security-Token', securityToken)
  }

  let requestBody: BodyInit | undefined
  if (body !== undefined) {
    if (isFormData) {
      requestBody = body as FormData
    } else {
      headers.set('Content-Type', 'application/json')
      requestBody = JSON.stringify(body)
    }
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: requestBody,
    })
  } catch {
    throw new ApiError(
      0,
      'Unable to reach the authentication service. Make sure the server is running and try again.',
      null,
      'network_error',
    )
  }

  if (!response.ok) {
    let parsed: unknown = null
    try {
      const text = await response.text()
      parsed = text ? JSON.parse(text) : null
    } catch {
      parsed = null
    }

    const rec = (parsed && typeof parsed === 'object' ? parsed : {}) as Record<string, unknown>
    if (response.status === 403 && rec.error === 'account_deactivated') {
      clearAllTokens()
      if (!skipAuthHandlers) {
        authCallbacks.onDeactivated?.()
      }
      throw new ApiError(403, extractMessage(403, parsed), parsed, 'account_deactivated')
    }

    if (response.status === 401) {
      if (!skipAuthHandlers) {
        clearAllTokens()
        authCallbacks.onUnauthorized?.()
      }
      throw new ApiError(401, extractMessage(401, parsed), parsed, 'unauthorized')
    }

    throw new ApiError(response.status, extractMessage(response.status, parsed), parsed)
  }

  if (responseType === 'blob') {
    const blob = await response.blob()
    return {
      blob,
      headers: response.headers,
      fileName: parseFilename(response.headers.get('Content-Disposition')),
    } as T
  }

  const text = await response.text()
  return (text ? JSON.parse(text) : null) as T
}

export interface AskStreamPayload {
  query: string
  include_drafts?: boolean
}

export interface AskStreamMeta {
  source: 'bank' | 'draft'
  citations: { file: string; unit: string }[]
  detected_language?: string
  answer_language?: string
  warnings?: string[]
}

export interface AskStreamDone extends AskStreamMeta {
  answer: string
}

export async function streamAskRequest(
  payload: AskStreamPayload,
  handlers: {
    onMeta?: (meta: AskStreamMeta) => void
    onDelta?: (deltaText: string) => void
    onDone?: (done: AskStreamDone) => void
  },
): Promise<AskStreamDone | null> {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE}/ask/stream`, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
    })
  } catch {
    throw new ApiError(
      0,
      'Unable to reach the assistant service. Make sure the server is running and try again.',
      null,
      'network_error',
    )
  }

  if (!response.ok) {
    let parsed: unknown = null
    try {
      const text = await response.text()
      parsed = text ? JSON.parse(text) : null
    } catch {
      parsed = null
    }
    const rec = (parsed && typeof parsed === 'object' ? parsed : {}) as Record<string, unknown>
    if (response.status === 403 && rec.error === 'account_deactivated') {
      clearAllTokens()
      authCallbacks.onDeactivated?.()
      throw new ApiError(403, extractMessage(403, parsed), parsed, 'account_deactivated')
    }
    if (response.status === 401) {
      clearAllTokens()
      authCallbacks.onUnauthorized?.()
      throw new ApiError(401, extractMessage(401, parsed), parsed, 'unauthorized')
    }
    throw new ApiError(response.status, extractMessage(response.status, parsed), parsed)
  }

  if (!response.body) {
    return null
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let donePayload: AskStreamDone | null = null

  const processBlock = (block: string) => {
    const lines = block.split(/\r?\n/)
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim())
      }
    }
    if (dataLines.length === 0) return
    const rawJson = dataLines.join('\n')
    try {
      const parsed = JSON.parse(rawJson)
      if (eventName === 'meta') {
        handlers.onMeta?.(parsed as AskStreamMeta)
      } else if (eventName === 'delta' && typeof parsed?.text === 'string') {
        handlers.onDelta?.(parsed.text)
      } else if (eventName === 'done') {
        donePayload = parsed as AskStreamDone
        handlers.onDone?.(donePayload)
      }
    } catch {
      // Ignore partial or malformed keepalive chunks
    }
  }

  while (true) {
    const { done, value } = await reader.read()
    if (value) {
      buffer += decoder.decode(value, { stream: true })
      let sepIndex = buffer.indexOf('\n\n')
      while (sepIndex !== -1) {
        const block = buffer.slice(0, sepIndex)
        buffer = buffer.slice(sepIndex + 2)
        if (block.trim()) {
          processBlock(block)
        }
        sepIndex = buffer.indexOf('\n\n')
      }
    }
    if (done) {
      buffer += decoder.decode()
      if (buffer.trim()) {
        processBlock(buffer)
      }
      break
    }
  }

  return donePayload
}
