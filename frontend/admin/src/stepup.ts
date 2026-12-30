import { ref } from 'vue'

/** A promise-based dialog: api.ts awaits it, StepUpDialog.vue answers it. */
export const stepUpOpen = ref(false)
let answer: ((confirmed: boolean) => void) | null = null
let pending: Promise<boolean> | null = null

export function askStepUp(): Promise<boolean> {
  // Two requests that need it at the same time share one dialog.
  pending ??= new Promise<boolean>((resolve) => {
    answer = resolve
    stepUpOpen.value = true
  })
  return pending
}

export function closeStepUp(confirmed: boolean) {
  stepUpOpen.value = false
  answer?.(confirmed)
  answer = pending = null
}
