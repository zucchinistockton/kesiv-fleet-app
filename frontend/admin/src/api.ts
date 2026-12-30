/** One fetch wrapper: CSRF header, JSON, typed errors, and a retry after step-up. */
export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
    readonly field?: string,
  ) {
    super(message)
  }
}

type Method = 'GET' | 'POST' | 'PUT' | 'DELETE'
let onSignedOut: () => void = () => {}
let confirmIdentity: () => Promise<boolean> = async () => false

/** Wired in main.ts, so this file knows nothing about routes or dialogs. */
export function connect(handlers: { signedOut: () => void; stepUp: () => Promise<boolean> }) {
  onSignedOut = handlers.signedOut
  confirmIdentity = handlers.stepUp
}

async function once<T>(method: Method, path: string, body?: unknown): Promise<T> {
  let r: Response
  try {
    r = await fetch(`/api/v1${path}`, {
      method,
      headers: { 'X-Requested-With': 'fetch', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? null : JSON.stringify(body),
    })
  } catch {
    throw new ApiError('network', 'network', 0)
  }
  if (r.status === 204) return undefined as T
  const data = await r.json().catch(() => null)
  if (r.ok) return data as T
  const e = data?.error ?? { code: 'internal', message: r.statusText }
  throw new ApiError(e.code, e.message, r.status, e.field)
}

/** The user closed the step-up dialog: not an error, nothing to show. */
export class Dismissed extends Error {}

async function call<T>(method: Method, path: string, body?: unknown): Promise<T> {
  try {
    return await once<T>(method, path, body)
  } catch (e) {
    if (!(e instanceof ApiError)) throw e
    if (e.code === 'step_up_required') {
      if (!(await confirmIdentity())) throw new Dismissed()
      return once<T>(method, path, body)
    }
    if (e.code === 'unauthorized') onSignedOut()
    throw e
  }
}

export const api = {
  get: <T>(path: string) => call<T>('GET', path),
  post: <T = void>(path: string, body?: unknown) => call<T>('POST', path, body),
  put: <T = void>(path: string, body?: unknown) => call<T>('PUT', path, body),
  delete: (path: string) => call<void>('DELETE', path),
}
