import { onMounted, ref, type Ref } from 'vue'
import { ApiError, Dismissed } from './api'
import { i18n } from './i18n'

const { t, te } = i18n.global

/** API field names whose label is not simply `form.<name>`, `server.<name>` and so on. */
const FIELD_LABELS: Record<string, string> = {
  alias: 'servers.alias', ip: 'servers.ip', name: 'providers.name', login: 'providers.login', website: 'providers.website', panel_url: 'providers.panel',
  affiliate_url: 'providers.affiliate', url: 'sources.url', tool: 'evaluations.tool', label: 'secrets.label', value: 'secrets.value', port_range: 'form.ipPort',
  ssh_port: 'form.sshPort', ssh_user: 'form.sshUser', secret_ref: 'form.secretRef', country: 'form.country', city: 'form.city', currency: 'form.currency',
  role_tags: 'form.roleTags', route_tags: 'form.routeTags', price: 'server.price', renewal_price: 'server.renewalPrice', started_on: 'server.started',
  next_due_on: 'server.nextDue', invoice_urls: 'server.invoices', amount: 'renew.amount', expires_at: 'containers.expires', email: 'login.email', password: 'setup.password',
}

export function errorText(e: unknown): string {
  if (!(e instanceof ApiError)) return t('errors.internal')
  if (e.code === 'validation' && e.field) {
    const name = e.field.split('.').filter((p) => !/^\d+$/.test(p)).pop() ?? e.field
    return t('errors.validationField', { field: FIELD_LABELS[name] ? t(FIELD_LABELS[name]) : name, message: e.message })
  }
  return te(`errors.${e.code}`) ? t(`errors.${e.code}`) : e.message
}

export const toast = (message: string) => ElMessage({ type: 'success', message })

export function toastError(e: unknown) {
  if (!(e instanceof Dismissed)) ElMessage({ type: 'error', message: errorText(e), duration: 6000, showClose: true })
}

/** Run an action with its own busy flag; failures become a message, never an unhandled error. */
export function useAction() {
  const busy = ref(false)
  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy.value) return false
    busy.value = true
    try {
      await work()
      return true
    } catch (e) {
      toastError(e)
      return false
    } finally {
      busy.value = false
    }
  }
  return { busy, run }
}

/** Load data on mount; `reload` keeps the old data on screen while fetching. */
export function useLoad<T>(load: () => Promise<T>) {
  const data = ref(null) as Ref<T | null>
  const failed = ref('')
  async function reload() {
    try {
      data.value = await load()
      failed.value = ''
    } catch (e) {
      failed.value = errorText(e)
    }
  }
  onMounted(reload)
  return { data, failed, reload }
}

export async function confirm(message: string, title: string, action: string, danger = false): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, {
      confirmButtonText: action,
      cancelButtonText: t('common.cancel'),
      confirmButtonType: danger ? 'danger' : 'primary',
      autofocus: !danger,
    })
    return true
  } catch {
    return false
  }
}

export async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast(t('common.copied'))
  } catch {
    ElMessage({ type: 'error', message: t('errors.clipboard') })
  }
}
