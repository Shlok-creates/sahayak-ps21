'use client'

import { FormEvent, useEffect, useState } from 'react'
import { ArrowRight } from 'lucide-react'

import { ApiError, Role, apiRequest, setAccessToken } from '@/lib/api'
import { COUNTRIES } from '@/lib/countries'

interface SignInModalProps {
  open: boolean
  notice?: string
  onClose: () => void
  onBack: () => void
  onSwitchToRegister: () => void
  onSignedIn: () => Promise<void>
}

export function SignInModal({
  open,
  notice,
  onClose,
  onBack,
  onSwitchToRegister,
  onSignedIn,
}: SignInModalProps) {
  const [role, setRole] = useState<Role>('admin')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (open) {
      setRole('admin')
      setUsername('')
      setPassword('')
      setError('')
      setSubmitting(false)
    }
  }, [open])

  if (!open) return null

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    setError('')
    if (!username.trim() || !password) {
      setError('Please enter your email or username and password.')
      return
    }
    setSubmitting(true)
    try {
      const data = await apiRequest<{ access_token: string; token_type: string }>('/auth/login', {
        method: 'POST',
        body: {
          username: username.trim(),
          password,
          role,
        },
        skipAuthHandlers: true,
      })
      if (!data?.access_token) {
        setError('Unable to complete sign in. Please try again.')
        return
      }
      setAccessToken(data.access_token)
      setPassword('')
      await onSignedIn()
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === 'account_deactivated') {
          setError('Your account has been deactivated. Contact your Super Admin.')
        } else if (err.status === 423) {
          setError('This account is temporarily locked. Try again later or ask your Super Admin to unlock it.')
        } else if (err.status === 403) {
          setError(err.message || 'This account does not match the selected role.')
        } else if (err.status === 401) {
          setError('Invalid credentials. Please check your details and try again.')
        } else {
          setError(err.message)
        }
      } else {
        setError('Could not reach the Sahayak service. Please try again.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="auth-backdrop" role="dialog" aria-modal="true" aria-labelledby="signin-title">
      <div className="auth-stock-bg" aria-hidden="true">
        <img src="/images/exam-writing-bg.jpg" alt="" />
        <div className="auth-stock-scrim" />
      </div>

      <div className="auth-card">
        <div className="auth-card-bar">
          <button type="button" className="text-back-button" onClick={onBack}>
            Back
          </button>
          <button type="button" className="text-close-button" onClick={onClose} aria-label="Close">
            X
          </button>
        </div>

        <h2 id="signin-title" className="auth-heading">WELCOME TO SAHAYAK</h2>
        <p className="auth-subheading">Sign in to continue</p>

        {notice && <p className="auth-info-banner">{notice}</p>}
        {error && <p className="auth-error-banner" role="alert">{error}</p>}

        <form className="auth-form" autoComplete="off" onSubmit={handleSubmit}>
          <label className="auth-field">
            <span>Role</span>
            <select
              name="sahayak-signin-role"
              value={role}
              onChange={(e) => setRole(e.target.value as Role)}
            >
              <option value="admin">Admin</option>
              <option value="super_admin">Super Admin</option>
            </select>
          </label>

          <label className="auth-field">
            <span>Email or username</span>
            <input
              type="text"
              name="sahayak-signin-username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="name@institution.edu"
              autoComplete="off"
              required
            />
          </label>

          <label className="auth-field">
            <span>Password</span>
            <input
              type="password"
              name="sahayak-password-field"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter password"
              autoComplete="new-password"
              required
            />
          </label>

          <button type="submit" className="auth-navy-pill" disabled={submitting}>
            <span>{submitting ? 'Signing in...' : 'Sign in'}</span>
            <ArrowRight aria-hidden="true" />
          </button>
        </form>

        <p className="auth-switch-note">
          Haven&apos;t created an account?{' '}
          <button type="button" className="inline-link-button" onClick={onSwitchToRegister}>
            Register
          </button>
        </p>
      </div>
    </div>
  )
}

interface RegisterModalProps {
  open: boolean
  onClose: () => void
  onBack: () => void
  onRegistered: () => void
}

const REGISTER_STEPS = ['Account type', 'Details', 'Organization', 'Confirm']

const POLICY_BULLETS = [
  "Uploaded exam files are stored securely on Sahayak's server. They are used only to build your papers and are never shared with other users.",
  'Question text is sent to our AI provider only to create and translate questions.',
  'AI drafts need human approval before they are saved.',
  'Every action is written to an append-only audit log that cannot be edited or deleted.',
  'An account is locked for 15 minutes after 5 failed password attempts.',
  'Uploads and questions are screened for prompt injection.',
  'Papers carry a draft watermark and tamper-check hashes.',
  'The Super Admin receives an email alert for brute-force and prompt-injection attempts.',
  'Aligned with ISO/IEC 27001 controls and OWASP Top 10 guidance.',
]

export function RegisterModal({ open, onClose, onBack, onRegistered }: RegisterModalProps) {
  const [step, setStep] = useState(1)
  const [role, setRole] = useState<Role>('admin')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [country, setCountry] = useState('India')
  const [orgName, setOrgName] = useState('')
  const [orgWebsite, setOrgWebsite] = useState('')
  const [noWebsite, setNoWebsite] = useState(false)
  const [regCode, setRegCode] = useState('')
  const [policyModalOpen, setPolicyModalOpen] = useState(false)
  const [policyChecked, setPolicyChecked] = useState(false)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (open) {
      setStep(1)
      setRole('admin')
      setEmail('')
      setPassword('')
      setConfirmPassword('')
      setFullName('')
      setCountry('India')
      setOrgName('')
      setOrgWebsite('')
      setNoWebsite(false)
      setRegCode('')
      setPolicyModalOpen(false)
      setPolicyChecked(false)
      setError('')
      setSubmitting(false)
    }
  }, [open])

  if (!open) return null

  function handleNext() {
    setError('')
    if (step === 1) {
      setStep(2)
      return
    }
    if (step === 2) {
      if (!email.trim() || !fullName.trim() || !password || !confirmPassword) {
        setError('Please complete every field before continuing.')
        return
      }
      if (password !== confirmPassword) {
        setError('Passwords do not match.')
        return
      }
      setStep(3)
      return
    }
    if (step === 3) {
      if (!country.trim() || !orgName.trim()) {
        setError('Please choose your country and enter your organization name.')
        return
      }
      if (!noWebsite && !orgWebsite.trim()) {
        setError('Enter your organization website or tick the checkbox below.')
        return
      }
      setStep(4)
    }
  }

  function handleStepBack() {
    setError('')
    if (policyModalOpen) {
      setPolicyModalOpen(false)
      return
    }
    if (step > 1) {
      setStep(step - 1)
    } else {
      onBack()
    }
  }

  function handleStep4Submit(e: FormEvent) {
    e.preventDefault()
    setError('')
    if (!regCode.trim()) {
      setError(
        role === 'super_admin'
          ? 'Please enter your Super Admin registration code.'
          : 'Please enter your Admin registration code.',
      )
      return
    }
    setPolicyChecked(false)
    setPolicyModalOpen(true)
  }

  async function handleAcceptAndCreateAccount() {
    if (!policyChecked) return
    setError('')
    setSubmitting(true)
    try {
      await apiRequest('/auth/register', {
        method: 'POST',
        body: {
          username: email.trim(),
          password,
          login_code: regCode.trim(),
          role,
          policy_accepted: true,
          institution_name: orgName.trim(),
          full_name: fullName.trim(),
          country: country.trim(),
          organization_website: noWebsite ? '' : orgWebsite.trim(),
        },
        skipAuthHandlers: true,
      })
      setPolicyModalOpen(false)
      setPolicyChecked(false)
      setStep(1)
      setRole('admin')
      setEmail('')
      setPassword('')
      setConfirmPassword('')
      setFullName('')
      setOrgName('')
      setOrgWebsite('')
      setNoWebsite(false)
      setRegCode('')
      onRegistered()
    } catch (err) {
      setPolicyModalOpen(false)
      if (err instanceof ApiError) {
        if (err.status === 403) {
          setError('Invalid registration code or registration is disabled for this role.')
        } else if (err.status === 409) {
          setError('An account with this email or username already exists.')
        } else {
          setError(err.message)
        }
      } else {
        setError('Unable to create account right now.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="auth-backdrop" role="dialog" aria-modal="true" aria-labelledby="register-title">
      <div className="auth-stock-bg" aria-hidden="true">
        <img src="/images/exam-writing-bg.jpg" alt="" />
        <div className="auth-stock-scrim" />
      </div>

      {policyModalOpen ? (
        <div className="policy-card" role="dialog" aria-modal="true" aria-labelledby="policy-title">
          <div className="auth-card-bar">
            <button type="button" className="text-back-button" onClick={handleStepBack}>
              Back
            </button>
            <button type="button" className="text-close-button" onClick={onClose} aria-label="Close">
              X
            </button>
          </div>

          <h2 id="policy-title" className="policy-heading">
            Policy acceptance
          </h2>

          <ul className="policy-bullets">
            {POLICY_BULLETS.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>

          <label className="checkbox-row policy-checkbox">
            <input
              type="checkbox"
              checked={policyChecked}
              onChange={(e) => setPolicyChecked(e.target.checked)}
            />
            <span>I have read and accept this policy.</span>
          </label>

          <button
            type="button"
            className="auth-navy-pill policy-accept-btn"
            disabled={!policyChecked || submitting}
            onClick={handleAcceptAndCreateAccount}
          >
            <span>{submitting ? 'Creating account...' : 'Accept and continue'}</span>
            <ArrowRight aria-hidden="true" />
          </button>
        </div>
      ) : (
        <div className="auth-card auth-card-wide">
          <div className="auth-card-bar">
            <button type="button" className="text-back-button" onClick={handleStepBack}>
              Back
            </button>
            <button type="button" className="text-close-button" onClick={onClose} aria-label="Close">
              X
            </button>
          </div>

          <h2 id="register-title" className="auth-heading">WELCOME TO SAHAYAK</h2>
          <p className="auth-subheading">Register a new educator account</p>

          <ol className="wizard-steps" aria-label="Registration steps">
            {REGISTER_STEPS.map((label, idx) => {
              const num = idx + 1
              const active = num === step
              const completed = num < step
              return (
                <li
                  key={label}
                  className={`wizard-step ${active ? 'is-active' : ''} ${completed ? 'is-done' : ''}`}
                >
                  <span className="wizard-num">{num}</span>
                  <span className="wizard-label">{label}</span>
                </li>
              )
            })}
          </ol>

          <h3 className="wizard-section-title">REGISTER NEW ACCOUNT</h3>

          {error && <p className="auth-error-banner" role="alert">{error}</p>}

          {step === 1 && (
            <div className="auth-form">
              <label className="radio-row">
                <input type="radio" name="accountType" checked readOnly />
                <span>I am a teacher</span>
              </label>

              <label className="auth-field">
                <span>Role</span>
                <select value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  <option value="admin">Admin</option>
                  <option value="super_admin">Super Admin</option>
                </select>
              </label>

              <div className="wizard-actions">
                <button type="button" className="wizard-back-btn" onClick={handleStepBack}>
                  Back
                </button>
                <button type="button" className="auth-navy-pill" onClick={handleNext}>
                  <span>Next</span>
                  <ArrowRight aria-hidden="true" />
                </button>
              </div>
            </div>
          )}

          {step === 2 && (
            <form
              className="auth-form"
              autoComplete="off"
              onSubmit={(e) => {
                e.preventDefault()
                handleNext()
              }}
            >
              <label className="auth-field">
                <span>Email</span>
                <input
                  type="email"
                  name="sahayak-register-email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="teacher@school.edu"
                  autoComplete="off"
                />
              </label>
              <label className="auth-field">
                <span>Full name</span>
                <input
                  type="text"
                  name="sahayak-register-fullname"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Dr. Ananya Sharma"
                  autoComplete="off"
                />
              </label>
              <label className="auth-field">
                <span>Password</span>
                <input
                  type="password"
                  name="sahayak-password-field"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Choose a strong password"
                  autoComplete="new-password"
                />
              </label>
              <label className="auth-field">
                <span>Confirm password</span>
                <input
                  type="password"
                  name="sahayak-confirm-password-field"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="Re-enter password"
                  autoComplete="new-password"
                />
              </label>
              <div className="wizard-actions">
                <button type="button" className="wizard-back-btn" onClick={handleStepBack}>
                  Back
                </button>
                <button type="submit" className="auth-navy-pill">
                  <span>Next</span>
                  <ArrowRight aria-hidden="true" />
                </button>
              </div>
            </form>
          )}

          {step === 3 && (
            <form
              className="auth-form"
              autoComplete="off"
              onSubmit={(e) => {
                e.preventDefault()
                handleNext()
              }}
            >
              <label className="auth-field">
                <span>Country</span>
                <select
                  name="sahayak-org-country"
                  value={country}
                  onChange={(e) => setCountry(e.target.value)}
                >
                  {COUNTRIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </label>
              <label className="auth-field">
                <span>Organization name</span>
                <input
                  type="text"
                  name="sahayak-org-name"
                  value={orgName}
                  onChange={(e) => setOrgName(e.target.value)}
                  placeholder="School or college name"
                  autoComplete="off"
                />
              </label>
              <label className="auth-field">
                <span>Organization&apos;s web address</span>
                <input
                  type="text"
                  name="sahayak-org-website"
                  value={orgWebsite}
                  onChange={(e) => setOrgWebsite(e.target.value)}
                  placeholder="https://school.edu"
                  autoComplete="off"
                  disabled={noWebsite}
                />
              </label>
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={noWebsite}
                  onChange={(e) => {
                    const checked = e.target.checked
                    setNoWebsite(checked)
                    if (checked) setOrgWebsite('')
                  }}
                />
                <span>My organization doesn&apos;t have a website</span>
              </label>
              <div className="wizard-actions">
                <button type="button" className="wizard-back-btn" onClick={handleStepBack}>
                  Back
                </button>
                <button type="submit" className="auth-navy-pill">
                  <span>Next</span>
                  <ArrowRight aria-hidden="true" />
                </button>
              </div>
            </form>
          )}

          {step === 4 && (
            <form className="auth-form" autoComplete="off" onSubmit={handleStep4Submit}>
              <label className="auth-field">
                <span>
                  {role === 'super_admin'
                    ? 'Super Admin registration code'
                    : 'Admin registration code'}
                </span>
                <input
                  type="password"
                  name="sahayak-register-code"
                  value={regCode}
                  onChange={(e) => setRegCode(e.target.value)}
                  placeholder="Enter institution registration code"
                  autoComplete="new-password"
                  required
                />
              </label>
              <div className="wizard-actions">
                <button type="button" className="wizard-back-btn" onClick={handleStepBack}>
                  Back
                </button>
                <button type="submit" className="auth-navy-pill" disabled={submitting}>
                  <span>Create account</span>
                  <ArrowRight aria-hidden="true" />
                </button>
              </div>
            </form>
          )}
        </div>
      )}
    </div>
  )
}
