import { useEffect, useRef, useState } from 'react'
import type { Resource } from './domain'

const initial = <T,>(status: Resource<T>['status'] = 'idle'): Resource<T> => ({ status, data: null, error: null })

export const useResource = <T,>(enabled: boolean, key: string, loader: () => Promise<T>): Resource<T> => {
  const [resource, setResource] = useState<Resource<T>>(() => initial(enabled ? 'loading' : 'idle'))
  const loaderRef = useRef(loader)
  loaderRef.current = loader

  useEffect(() => {
    if (!enabled) {
      setResource(initial('idle'))
      return undefined
    }
    let current = true
    setResource(initial('loading'))
    loaderRef.current()
      .then((data) => {
        if (!current) return
        const empty = Array.isArray(data) ? data.length === 0 : false
        setResource({ status: empty ? 'empty' : 'success', data, error: null })
      })
      .catch((error: unknown) => {
        if (!current) return
        setResource({ status: 'error', data: null, error: error instanceof Error ? error.message : '请求失败' })
      })
    return () => { current = false }
  }, [enabled, key])

  return resource
}
