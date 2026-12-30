<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Delete, Plus } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { CYCLES, STATUSES, VIRTS, type Provider, type Server } from '../types'
import { confirm, toast, toastError, useAction } from '../ui'

const props = defineProps<{ modelValue: boolean; server: Server | null; focus?: string }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; saved: [id: string] }>()
const { t } = useI18n()
const { busy, run } = useAction()

const providers = ref<Provider[]>([])
const currencies = ref<string[]>(['USD', 'EUR', 'CNY', 'JPY'])
const blank = () => ({
  alias: '', provider: '', account: '', hostname: '', status: 'active' as Server['status'], virt_type: '' as string,
  country: '', city: '', datacenter: '', vcpu: undefined as number | undefined, ram_mb: undefined as number | undefined,
  disk_gb: undefined as number | undefined, bandwidth_mbps: undefined as number | undefined, traffic_quota_gb: undefined as number | undefined,
  os: '', role_tags: [] as string[], route_tags: [] as string[], ssh_port: undefined as number | undefined, ssh_user: '',
  secret_ref: '', notes: '', ips: [] as { ip: string; is_nat: boolean; port_range: string }[],
  hasContract: true, cycle: 'annual' as string, currency: 'USD', price: '', renewal_price: '', started_on: '', next_due_on: '',
  auto_renew: false, promo_code: '', order_ref: '', invoices: '',
})
const form = reactive(blank())
let original = ''

function fill() {
  const s = props.server
  Object.assign(form, blank())
  if (s) {
    const c = s.contract
    for (const k of ['hostname', 'virt_type', 'country', 'city', 'datacenter', 'os', 'ssh_user', 'secret_ref', 'notes'] as const) form[k] = s[k] ?? ''
    for (const k of ['vcpu', 'ram_mb', 'disk_gb', 'bandwidth_mbps', 'traffic_quota_gb', 'ssh_port'] as const) form[k] = s[k] ?? undefined
    Object.assign(form, {
      alias: s.alias, status: s.status, provider: s.provider?.id ?? '', account: s.account?.id ?? '',
      role_tags: [...s.role_tags], route_tags: [...s.route_tags],
      ips: s.ips.map((i) => ({ ip: i.ip, is_nat: i.is_nat, port_range: i.port_range ?? '' })),
      hasContract: Boolean(c) || props.focus === 'contract',
    })
    if (c) {
      for (const k of ['price', 'renewal_price', 'started_on', 'next_due_on', 'promo_code', 'order_ref'] as const) form[k] = c[k] ?? ''
      Object.assign(form, { cycle: c.cycle, currency: c.currency, auto_renew: c.auto_renew, invoices: c.invoice_urls.join('\n') })
    }
  }
  if (!form.ips.length) form.ips.push({ ip: '', is_nat: false, port_range: '' })
  original = JSON.stringify(form)
}

watch(
  () => props.modelValue,
  async (open) => {
    if (!open) return
    fill()
    try {
      const [list, settings] = await Promise.all([api.get<Provider[]>('/providers'), api.get<{ currencies: string[] }>('/settings')])
      providers.value = list
      currencies.value = [...new Set([...settings.currencies, 'USDT', form.currency])].sort()
    } catch (e) {
      toastError(e)
    }
  },
)

const accounts = computed(() => providers.value.find((p) => p.id === form.provider)?.accounts ?? [])
function providerChanged() {
  form.account = ''
}

async function close(done?: () => void) {
  if (JSON.stringify(form) !== original && !(await confirm(t('common.discard'), t('common.cancel'), t('common.close')))) return
  done?.()
  emit('update:modelValue', false)
}

/** Select boxes accept new names; create those records first and use their ids. */
async function resolveProvider(): Promise<string | null> {
  const name = form.provider.trim()
  if (!name) return null
  const known = providers.value.find((p) => p.id === name || p.name.toLowerCase() === name.toLowerCase())
  if (known) return known.id
  const { id } = await api.post<{ id: string }>('/providers', { name })
  providers.value.push({ id, name, accounts: [] as Provider['accounts'] } as Provider)
  form.provider = id
  return id
}
async function resolveAccount(provider: string | null): Promise<string | null> {
  const login = form.account.trim()
  if (!login || !provider) return null
  const known = accounts.value.find((a) => a.id === login || a.login === login)
  if (known) return known.id
  const { id } = await api.post<{ id: string }>('/accounts', { provider_id: provider, login })
  accounts.value.push({ id, login } as Provider['accounts'][number])
  form.account = id
  return id
}

const save = () =>
  run(async () => {
    const provider_id = await resolveProvider()
    const account_id = await resolveAccount(provider_id)
    const { provider: _p, account: _a, hasContract, cycle, currency, price, renewal_price, started_on, next_due_on, auto_renew, promo_code, order_ref, invoices, ips, ...rest } = form
    const body = {
      ...rest,
      provider_id,
      account_id,
      ips: ips.filter((i) => i.ip.trim()),
      contract: hasContract
        ? {
            cycle, currency, price: price || null, renewal_price: renewal_price || null, started_on: started_on || null,
            next_due_on: next_due_on || null, auto_renew, promo_code, order_ref,
            invoice_urls: invoices.split('\n').map((x) => x.trim()).filter(Boolean),
          }
        : null,
    }
    let id = props.server?.id
    if (id) await api.put(`/servers/${id}`, body)
    else id = (await api.post<{ id: string }>('/servers', body)).id
    toast(t('common.saved'))
    emit('update:modelValue', false)
    emit('saved', id)
  })
</script>

<template>
  <el-drawer
    :model-value="modelValue" :title="server ? t('form.editTitle', { name: server.alias }) : t('form.addTitle')"
    size="min(620px, 100vw)" :before-close="close" append-to-body destroy-on-close
  >
    <el-form id="server-form" label-position="top" @submit.prevent="save">
      <h2>{{ t('form.basics') }}</h2>
      <div class="form-grid">
        <el-form-item :label="t('servers.alias')" required>
          <el-input v-model="form.alias" maxlength="64" :autofocus="!server" /><p class="hint">{{ t('form.aliasHint') }}</p>
        </el-form-item>
        <el-form-item :label="t('servers.status')">
          <el-select v-model="form.status"><el-option v-for="s in STATUSES" :key="s" :value="s" :label="t(`status.${s}`)" /></el-select>
        </el-form-item>
        <el-form-item :label="t('servers.provider')">
          <el-select v-model="form.provider" filterable allow-create default-first-option clearable @change="providerChanged">
            <el-option v-for="p in providers" :key="p.id" :value="p.id" :label="p.name" />
          </el-select>
          <p class="hint">{{ t('form.providerHint') }}</p>
        </el-form-item>
        <el-form-item :label="t('server.account')">
          <el-select v-model="form.account" filterable allow-create default-first-option clearable :disabled="!form.provider">
            <el-option v-for="a in accounts" :key="a.id" :value="a.id" :label="a.login" />
          </el-select>
          <p class="hint">{{ t('form.accountHint') }}</p>
        </el-form-item>
      </div>

      <h2>{{ t('form.access') }}</h2>
      <el-form-item :label="t('form.ips')">
        <div v-for="(ip, n) in form.ips" :key="n" class="ip">
          <el-input v-model="ip.ip" class="mono" placeholder="198.51.100.10" :aria-label="t('servers.ip')" />
          <el-checkbox v-model="ip.is_nat">{{ t('server.nat') }}</el-checkbox>
          <el-input v-if="ip.is_nat" v-model="ip.port_range" class="mono" placeholder="20000-20020" :aria-label="t('form.ipPort')" />
          <el-button text :icon="Delete" :aria-label="t('common.delete')" @click="form.ips.splice(n, 1)" />
        </div>
        <el-button text size="small" :icon="Plus" @click="form.ips.push({ ip: '', is_nat: false, port_range: '' })">{{ t('form.addIp') }}</el-button>
      </el-form-item>
      <div class="form-grid">
        <el-form-item :label="t('form.sshPort')"><el-input-number v-model="form.ssh_port" :min="1" :max="65535" :controls="false" placeholder="22" /></el-form-item>
        <el-form-item :label="t('form.sshUser')"><el-input v-model="form.ssh_user" placeholder="root" /></el-form-item>
        <el-form-item :label="t('form.secretRef')" class="wide">
          <el-input v-model="form.secret_ref" maxlength="200" /><p class="hint">{{ t('form.secretRefHint') }}</p>
        </el-form-item>
      </div>

      <h2>{{ t('form.contract') }}</h2>
      <el-form-item v-if="!server?.contract"><el-switch v-model="form.hasContract" :active-text="t('form.hasContract')" /></el-form-item>
      <div v-if="form.hasContract" class="form-grid">
        <el-form-item :label="t('server.cycle')">
          <el-select v-model="form.cycle"><el-option v-for="c in CYCLES" :key="c" :value="c" :label="t(`cycle.${c}`)" /></el-select>
        </el-form-item>
        <el-form-item :label="t('form.currency')">
          <el-select v-model="form.currency" filterable default-first-option><el-option v-for="c in currencies" :key="c" :value="c" :label="c" /></el-select>
        </el-form-item>
        <el-form-item :label="t('server.price')"><el-input v-model="form.price" inputmode="decimal" /></el-form-item>
        <el-form-item :label="t('server.renewalPrice')"><el-input v-model="form.renewal_price" inputmode="decimal" :placeholder="form.price" /></el-form-item>
        <el-form-item :label="t('server.started')"><el-date-picker v-model="form.started_on" type="date" value-format="YYYY-MM-DD" /></el-form-item>
        <el-form-item :label="t('server.nextDue')">
          <el-date-picker v-model="form.next_due_on" type="date" value-format="YYYY-MM-DD" /><p class="hint">{{ t('form.nextDueHint') }}</p>
        </el-form-item>
        <el-form-item class="wide"><el-switch v-model="form.auto_renew" :active-text="t('form.autoRenew')" /></el-form-item>
        <el-form-item :label="t('server.promo')"><el-input v-model="form.promo_code" /></el-form-item>
        <el-form-item :label="t('server.order')"><el-input v-model="form.order_ref" /></el-form-item>
        <el-form-item :label="t('server.invoices')" class="wide">
          <el-input v-model="form.invoices" type="textarea" :autosize="{ minRows: 1, maxRows: 6 }" /><p class="hint">{{ t('form.invoiceHint') }}</p>
        </el-form-item>
      </div>

      <h2>{{ t('form.machine') }}</h2>
      <div class="form-grid">
        <el-form-item :label="t('form.roleTags')"><el-input-tag v-model="form.role_tags" :placeholder="t('form.tagHint')" /></el-form-item>
        <el-form-item :label="t('form.routeTags')"><el-input-tag v-model="form.route_tags" :placeholder="t('form.tagHint')" /></el-form-item>
        <el-form-item :label="t('form.country')"><el-input v-model="form.country" maxlength="2" placeholder="US" /></el-form-item>
        <el-form-item :label="t('form.city')"><el-input v-model="form.city" /></el-form-item>
        <el-form-item :label="t('form.datacenter')"><el-input v-model="form.datacenter" /></el-form-item>
        <el-form-item :label="t('server.hostname')"><el-input v-model="form.hostname" /></el-form-item>
        <el-form-item :label="t('form.virt')">
          <el-select v-model="form.virt_type" clearable><el-option v-for="v in VIRTS" :key="v" :value="v" :label="t(`virt.${v}`)" /></el-select>
        </el-form-item>
        <el-form-item :label="t('form.os')"><el-input v-model="form.os" placeholder="Debian 13" /></el-form-item>
        <el-form-item v-for="k in (['vcpu', 'ram_mb', 'disk_gb', 'bandwidth_mbps', 'traffic_quota_gb'] as const)" :key="k" :label="t(`form.${{ vcpu: 'vcpu', ram_mb: 'ram', disk_gb: 'disk', bandwidth_mbps: 'bandwidth', traffic_quota_gb: 'traffic' }[k]}`)">
          <el-input-number v-model="form[k]" :min="0" :precision="0" :controls="false" />
        </el-form-item>
        <el-form-item :label="t('common.notes')" class="wide"><el-input v-model="form.notes" type="textarea" :autosize="{ minRows: 2, maxRows: 12 }" /></el-form-item>
      </div>
    </el-form>
    <template #footer>
      <div class="row" style="justify-content: flex-end">
        <el-button @click="close()">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" native-type="submit" form="server-form" :loading="busy" :disabled="!form.alias.trim()">{{ t('common.save') }}</el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
h2 { margin: 8px 0 12px; padding-top: 16px; border-top: 1px solid var(--line); }
h2:first-child { margin-top: 0; padding-top: 0; border: 0; }
.ip { display: flex; align-items: center; gap: 10px; width: 100%; margin-bottom: 6px; }
.ip > .el-input { flex: 1; }
</style>
