import { AlertTriangle, DatabaseZap, LoaderCircle, RefreshCw } from 'lucide-react'
import type { ReactNode } from 'react'
import type { Resource } from '../domain'

interface StatePanelProps {
  resource: Resource<unknown>
  title: string
  onRetry?: () => void
  children: ReactNode
}

export const StatePanel = ({ resource, title, onRetry, children }: StatePanelProps) => {
  if (resource.status === 'loading' || resource.status === 'idle') {
    return <section className="panel state-panel" aria-label={`${title}加载中`} aria-live="polite">
      <LoaderCircle className="spinner" size={20} />
      <div className="state-copy"><strong>{title}</strong><span>加载中</span></div>
    </section>
  }
  if (resource.status === 'error') {
    return <section className="panel state-panel is-error" aria-label={`${title}请求失败`}>
      <AlertTriangle size={20} />
      <div className="state-copy"><strong>{title}加载失败</strong><span>{resource.error || '请求失败'}</span></div>
      {onRetry && <button className="icon-button" type="button" title="重新加载" aria-label="重新加载" onClick={onRetry}><RefreshCw size={16} /></button>}
    </section>
  }
  if (resource.status === 'empty') {
    return <section className="panel state-panel" aria-label={`${title}无数据`}><DatabaseZap size={20} /><div className="state-copy"><strong>{title}</strong><span>当前筛选无数据</span></div></section>
  }
  return <>{children}</>
}
