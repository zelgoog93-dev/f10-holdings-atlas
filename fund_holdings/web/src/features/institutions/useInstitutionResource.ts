import { useEffect, useRef, useState } from 'react'
import type { InstitutionResource, InstitutionResourceStatus } from './types'

const initialResource = <T,>(status: InstitutionResourceStatus): InstitutionResource<T> => ({
  status,
  data: null,
  error: null,
})

export const useInstitutionResource = <T,>(
  enabled: boolean,
  key: string,
  loader: (signal: AbortSignal) => Promise<T>,
  isEmpty: (data: T) => boolean = () => false,
): InstitutionResource<T> => {
  const [resource, setResource] = useState<InstitutionResource<T>>(() => initialResource(enabled ? 'loading' : 'idle'))
  const loaderRef = useRef(loader)
  const isEmptyRef = useRef(isEmpty)
  loaderRef.current = loader
  isEmptyRef.current = isEmpty

  useEffect(() => {
    if (!enabled) {
      setResource(initialResource('idle'))
      return undefined
    }

    const controller = new AbortController()
    setResource((current) => ({ status: 'loading', data: current.data, error: null }))
    loaderRef.current(controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        setResource({ status: isEmptyRef.current(data) ? 'empty' : 'success', data, error: null })
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setResource({
          status: 'error',
          data: null,
          error: error instanceof Error ? error.message : '请求失败',
        })
      })

    return () => controller.abort()
  }, [enabled, key])

  return resource
}
