import { reactive } from 'vue'
import { api } from './api'

interface Status {
  signed_in: boolean
  needs_setup: boolean
  email?: string
  recovery_codes_left?: number
}

export const session = reactive({ known: false, signedIn: false, needsSetup: false, email: '', codesLeft: 0 })

export async function loadSession() {
  const s = await api.get<Status>('/auth/status')
  Object.assign(session, {
    known: true,
    signedIn: s.signed_in,
    needsSetup: s.needs_setup,
    email: s.email ?? '',
    codesLeft: s.recovery_codes_left ?? 0,
  })
}

/** How the owner reaches a shell on the controller; shown wherever a command must be run there. */
export const SETUP_COMMAND = 'fleetctl setup-link'
