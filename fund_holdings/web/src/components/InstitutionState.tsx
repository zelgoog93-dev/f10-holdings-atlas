import { AlertTriangle, DatabaseZap, LoaderCircle, RefreshCw } from 'lucide-react'
import type { ReactNode } from 'react'
import type { InstitutionResourceStatus } from '../features/institutions/types'

interface InstitutionStateProps {
  status: InstitutionResourceStatus
  title: string
  error?: string | null
  emptyMessage?: string
  onRetry?: () => void
  children: ReactNode
}

export const InstitutionState = ({ status, title, error, emptyMessage = '当前筛选无数据', onRetry, children }: InstitutionStateProps) => {
  if (status === 'idle' || status === 'loading') {
    return <section className="institution-state" aria-label={`${title}加载中`} aria-live="polite" aria-busy="true">
      <LoaderCircle className="institution-spinner" size={20} />
      <span><strong>{title}</strong><small>加载中</small></span>
    </section>
  }
  if (status === 'error') {
    return <section className="institution-state is-error" role="alert" aria-label={`${title}请求失败`}>
      <AlertTriangle size={20} />
      <span><strong>{title}加载失败</strong><small>{error || '请求失败'}</small></span>
      {onRetry && <button className="institution-icon-button" type="button" title="重新加载" aria-label="重新加载" onClick={onRetry}><RefreshCw size={16} /></button>}
    </section>
  }
  if (status === 'empty') {
    return <section className="institution-state" aria-label={`${title}无数据`}><DatabaseZap size={20} /><span><strong>{title}</strong><small>{emptyMessage}</small></span></section>
  }
  return <>{children}</>
}
