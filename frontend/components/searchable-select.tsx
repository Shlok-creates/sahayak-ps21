'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'

import { RefOption } from '@/lib/types'

interface SearchableSelectProps {
  label: string
  placeholder: string
  options: RefOption[]
  value: string
  disabled?: boolean
  onChange: (value: string) => void
  onAddOption?: (name: string) => Promise<RefOption | null>
  addLabel?: string
}

export function SearchableSelect({
  label,
  placeholder,
  options,
  value,
  disabled = false,
  onChange,
  onAddOption,
  addLabel = 'Add course',
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [adding, setAdding] = useState(false)
  const containerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (disabled) setOpen(false)
  }, [disabled])

  useEffect(() => {
    function handleOutsideClick(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    if (open) document.addEventListener('mousedown', handleOutsideClick)
    return () => document.removeEventListener('mousedown', handleOutsideClick)
  }, [open])

  const selectedOption = useMemo(
    () => options.find((o) => String(o.id) === value) || null,
    [options, value],
  )

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return options
    return options.filter((o) => o.name.toLowerCase().includes(q))
  }, [options, search])

  const trimmedSearch = search.trim()
  const exactExists =
    trimmedSearch.length > 0 &&
    options.some((o) => o.name.toLowerCase() === trimmedSearch.toLowerCase())

  async function handleAddClick() {
    if (!onAddOption || !trimmedSearch || adding) return
    setAdding(true)
    try {
      const created = await onAddOption(trimmedSearch)
      if (created) {
        onChange(String(created.id))
        setSearch('')
        setOpen(false)
      }
    } finally {
      setAdding(false)
    }
  }

  return (
    <div className="sheet-field searchable-select-wrap" ref={containerRef}>
      <span>{label}</span>
      <button
        type="button"
        className={`searchable-trigger ${!selectedOption ? 'is-placeholder' : ''}`}
        disabled={disabled}
        aria-expanded={open}
        aria-label={label}
        onClick={() => {
          if (!disabled) setOpen((v) => !v)
        }}
      >
        <span className="searchable-trigger-text">
          {selectedOption ? selectedOption.name : placeholder}
        </span>
        <ChevronDown aria-hidden="true" />
      </button>

      {open && !disabled && (
        <div className="searchable-menu" role="listbox" aria-label={label}>
          <div className="searchable-search-row">
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={`Search ${label.toLowerCase()}...`}
              autoFocus
            />
            {value && (
              <button
                type="button"
                className="searchable-clear-btn"
                onClick={() => {
                  onChange('')
                  setSearch('')
                  setOpen(false)
                }}
              >
                Clear
              </button>
            )}
          </div>

          <div className="searchable-options-list">
            {filtered.map((opt) => (
              <button
                key={opt.id}
                type="button"
                role="option"
                aria-selected={String(opt.id) === value}
                className={`searchable-option ${String(opt.id) === value ? 'is-selected' : ''}`}
                onClick={() => {
                  onChange(String(opt.id))
                  setSearch('')
                  setOpen(false)
                }}
              >
                {opt.name}
              </button>
            ))}

            {filtered.length === 0 && (
              <p className="searchable-empty">No matching {label.toLowerCase()} found.</p>
            )}
          </div>

          {onAddOption && trimmedSearch && !exactExists && (
            <button
              type="button"
              className="searchable-add-btn"
              disabled={adding}
              onClick={handleAddClick}
            >
              {adding ? 'Saving...' : `${addLabel}: "${trimmedSearch}"`}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
