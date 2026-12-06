import { useEffect, useRef, useState } from 'react'
import { Search } from 'lucide-react'
import { api, type StockSearchItem } from '../api'

interface StockSearchInputProps {
  value: string
  disabled: boolean
  onChange: (stock: string) => void
}

const DEBOUNCE_MS = 250

/**
 * Stock search with code/name/pinyin-initials suggestions.  Selecting a
 * suggestion commits the full exchange-suffixed code; committing free text
 * falls back to the historical substring filter behaviour.
 */
export const StockSearchInput = ({ value, disabled, onChange }: StockSearchInputProps) => {
  const [candidates, setCandidates] = useState<StockSearchItem[]>([])
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const abortRef = useRef<AbortController | null>(null)
  const blurTimerRef = useRef<number | undefined>(undefined)

  useEffect(() => {
    const needle = value.trim()
    abortRef.current?.abort()
    if (needle.length < 2 || disabled) {
      setCandidates([])
      setOpen(false)
      return undefined
    }
    const controller = new AbortController()
    abortRef.current = controller
    const timer = window.setTimeout(() => {
      api.searchStocks(needle, controller.signal)
        .then((items) => {
          if (controller.signal.aborted) return
          setCandidates(items)
          setOpen(items.length > 0)
          setActiveIndex(items.length > 0 ? 0 : -1)
        })
        .catch(() => {
          if (controller.signal.aborted) return
          setCandidates([])
          setOpen(false)
        })
    }, DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [value, disabled])

  useEffect(() => () => {
    abortRef.current?.abort()
    window.clearTimeout(blurTimerRef.current)
  }, [])

  const commit = (stock: string) => {
    onChange(stock)
    setOpen(false)
    setActiveIndex(-1)
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' && candidates.length > 0) {
      event.preventDefault()
      setOpen(true)
      setActiveIndex((index) => (index + 1) % candidates.length)
    } else if (event.key === 'ArrowUp' && candidates.length > 0) {
      event.preventDefault()
      setActiveIndex((index) => (index <= 0 ? candidates.length - 1 : index - 1))
    } else if (event.key === 'Enter') {
      if (open && activeIndex >= 0 && candidates[activeIndex]) {
        event.preventDefault()
        commit(candidates[activeIndex].stockCode)
      } else {
        setOpen(false)
      }
    } else if (event.key === 'Escape') {
      setOpen(false)
      setActiveIndex(-1)
    }
  }

  return <div className="stock-search" role="combobox" aria-expanded={open} aria-haspopup="listbox" aria-owns="stock-search-listbox">
    <div className="input-icon">
      <Search size={15} />
      <input
        value={value}
        disabled={disabled}
        placeholder="代码 / 名称 / 拼音首字母"
        aria-autocomplete="list"
        aria-controls="stock-search-listbox"
        aria-activedescendant={activeIndex >= 0 ? `stock-search-option-${activeIndex}` : undefined}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={handleKeyDown}
        onFocus={() => { if (candidates.length > 0) setOpen(true) }}
        onBlur={() => { blurTimerRef.current = window.setTimeout(() => setOpen(false), 150) }}
      />
    </div>
    {open && candidates.length > 0 && <ul className="stock-search-listbox" id="stock-search-listbox" role="listbox">
      {candidates.map((item, index) => (
        <li
          key={item.stockCode}
          id={`stock-search-option-${index}`}
          role="option"
          aria-selected={index === activeIndex}
          className={index === activeIndex ? 'is-active' : ''}
          onMouseEnter={() => setActiveIndex(index)}
          onMouseDown={(event) => {
            event.preventDefault()
            commit(item.stockCode)
          }}
        >
          <strong>{item.stockName}</strong>
          <span className="stock-search-code">{item.stockCode}</span>
          <span className="stock-search-match">{item.matchType === 'code' ? '代码' : item.matchType === 'pinyin' ? '拼音' : '名称'}</span>
        </li>
      ))}
    </ul>}
  </div>
}
