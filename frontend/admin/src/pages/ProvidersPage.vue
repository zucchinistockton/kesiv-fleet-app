<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import LoadGate from '../components/LoadGate.vue'
import SecretList from '../components/SecretList.vue'
import { URL_HINT } from '../format'
import type { Account, Provider, Tristate } from '../types'
import { confirm, toast, useAction, useLoad } from '../ui'

const { t } = useI18n()
const { data, failed, reload } = useLoad(() => api.get<Provider[]>('/providers'))
const { busy, run } = useAction()

// ---- provider dialog
const providerDialog = ref(false)
const providerId = ref('')
const blankProvider = () => ({
  name: '', website: null as string | null, panel_url: null as string | null, affiliate_url: null as string | null, support_contact: null as string | null,
  rating: null as number | null, tos_allows_resale: 'unknown' as Tristate, tos_allows_proxy: 'unknown' as Tristate, notes: null as string | null,
})
const provider = reactive(blankProvider())
function editProvider(p: Provider | null) {
  providerId.value = p?.id ?? ''
  const blank = blankProvider()
  for (const k of Object.keys(blank) as (keyof typeof blank)[]) Object.assign(provider, { [k]: p ? p[k] : blank[k] })
  providerDialog.value = true
}
const saveProvider = () =>
  run(async () => {
    const body = { ...provider, rating: provider.rating || null } // the rating control uses 0 for "none"
    if (providerId.value) await api.put(`/providers/${providerId.value}`, body)
    else await api.post('/providers', body)
    providerDialog.value = false
    toast(t('common.saved'))
    await reload()
  })

// ---- account dialog
const accountDialog = ref(false)
const accountId = ref('')
const account = reactive({ provider_id: '', login: '', secret_ref: null as string | null, twofa_method: 'none' as Account['twofa_method'], payment_method: null as string | null, email_alias_used: null as string | null, notes: null as string | null })
function editAccount(p: Provider, a: Account | null) {
  accountId.value = a?.id ?? ''
  Object.assign(account, {
    provider_id: p.id, login: a?.login ?? '', secret_ref: a?.secret_ref ?? null, twofa_method: a?.twofa_method ?? 'none',
    payment_method: a?.payment_method ?? null, email_alias_used: a?.email_alias_used ?? null, notes: a?.notes ?? null,
  })
  accountDialog.value = true
}
const saveAccount = () =>
  run(async () => {
    if (accountId.value) await api.put(`/accounts/${accountId.value}`, account)
    else await api.post('/accounts', account)
    accountDialog.value = false
    toast(t('common.saved'))
    await reload()
  })

async function remove(path: string, name: string) {
  if (!(await confirm(t('common.confirmDelete', { name }), t('common.delete'), t('common.delete'), true))) return
  await run(async () => {
    await api.delete(path)
    toast(t('common.deleted'))
    await reload()
  })
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ t('nav.providers') }}</h1>
      <el-button type="primary" @click="editProvider(null)">{{ t('providers.add') }}</el-button>
    </div>
    <LoadGate :data="data" :failed="failed" @retry="reload">
      <p v-if="!data?.length" class="panel empty">{{ t('providers.empty') }}</p>
      <section v-for="p in data" :key="p.id" class="panel">
        <header>
          <div class="row">
            <h2>{{ p.name }}</h2>
            <router-link class="small" :to="{ name: 'servers', query: { provider: p.name, status: 'all' } }">{{ t('servers.count', p.servers) }}</router-link>
            <el-rate v-if="p.rating" :model-value="p.rating" disabled size="small" />
          </div>
          <div class="row">
            <el-button size="small" text @click="editProvider(p)">{{ t('common.edit') }}</el-button>
            <el-button size="small" text type="danger" @click="remove(`/providers/${p.id}`, p.name)">{{ t('common.delete') }}</el-button>
          </div>
        </header>
        <div class="body">
          <dl class="facts">
            <template v-for="[label, url] in ([[t('providers.panel'), p.panel_url], [t('providers.website'), p.website], [t('providers.affiliate'), p.affiliate_url]] as [string, string | null][])" :key="label">
              <template v-if="url"><dt>{{ label }}</dt><dd><a :href="url" target="_blank" rel="noopener noreferrer">{{ url }} ↗</a></dd></template>
            </template>
            <template v-if="p.support_contact"><dt>{{ t('providers.support') }}</dt><dd>{{ p.support_contact }}</dd></template>
            <dt>{{ t('providers.resale') }}</dt><dd>{{ t(`providers.tristate.${p.tos_allows_resale}`) }}</dd>
            <dt>{{ t('providers.proxy') }}</dt><dd>{{ t(`providers.tristate.${p.tos_allows_proxy}`) }}</dd>
          </dl>
          <p v-if="p.notes" class="pre notes">{{ p.notes }}</p>
        </div>
        <div class="accounts">
          <div class="row between"><h3>{{ t('providers.accounts') }}</h3><el-button size="small" @click="editAccount(p, null)">{{ t('providers.addAccount') }}</el-button></div>
          <p v-if="!p.accounts.length" class="muted">{{ t('providers.noAccounts') }}</p>
          <details v-for="a in p.accounts" :key="a.id">
            <summary><strong>{{ a.login }}</strong> <span class="muted small">{{ t('servers.count', a.servers) }}</span></summary>
            <div class="account">
              <dl class="facts">
                <dt>{{ t('providers.twofa') }}</dt><dd>{{ t(`providers.twofaKinds.${a.twofa_method}`) }}</dd>
                <template v-if="a.payment_method"><dt>{{ t('providers.payment') }}</dt><dd>{{ a.payment_method }}</dd></template>
                <template v-if="a.email_alias_used"><dt>{{ t('providers.emailAlias') }}</dt><dd>{{ a.email_alias_used }}</dd></template>
                <template v-if="a.notes"><dt>{{ t('common.notes') }}</dt><dd class="pre">{{ a.notes }}</dd></template>
              </dl>
              <div class="row">
                <el-button size="small" text @click="editAccount(p, a)">{{ t('common.edit') }}</el-button>
                <el-button size="small" text type="danger" @click="remove(`/accounts/${a.id}`, a.login)">{{ t('common.delete') }}</el-button>
              </div>
            </div>
            <SecretList :secrets="a.secrets" owner="accounts" :owner-id="a.id" :elsewhere="a.secret_ref" @changed="reload" />
          </details>
        </div>
      </section>
    </LoadGate>

    <el-dialog v-model="providerDialog" :title="providerId ? t('providers.edit') : t('providers.add')" width="560" destroy-on-close>
      <el-form label-position="top" @submit.prevent="saveProvider">
        <div class="form-grid">
          <el-form-item :label="t('providers.name')" required><el-input v-model="provider.name" maxlength="64" /></el-form-item>
          <el-form-item :label="t('providers.support')"><el-input v-model="provider.support_contact" /></el-form-item>
          <el-form-item :label="t('providers.panel')" class="wide"><el-input v-model="provider.panel_url" :placeholder="URL_HINT" /></el-form-item>
          <el-form-item :label="t('providers.website')"><el-input v-model="provider.website" :placeholder="URL_HINT" /></el-form-item>
          <el-form-item :label="t('providers.affiliate')"><el-input v-model="provider.affiliate_url" :placeholder="URL_HINT" /></el-form-item>
          <el-form-item v-for="k in (['tos_allows_resale', 'tos_allows_proxy'] as const)" :key="k" :label="t(k === 'tos_allows_resale' ? 'providers.resale' : 'providers.proxy')">
            <el-select v-model="provider[k]"><el-option v-for="x in (['unknown', 'yes', 'no'] as const)" :key="x" :value="x" :label="t(`providers.tristate.${x}`)" /></el-select>
          </el-form-item>
          <el-form-item :label="t('providers.rating')"><el-rate v-model="provider.rating as number" clearable /></el-form-item>
          <el-form-item :label="t('common.notes')" class="wide"><el-input v-model="provider.notes" type="textarea" :rows="3" /></el-form-item>
        </div>
        <div class="row" style="justify-content: flex-end">
          <el-button @click="providerDialog = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!provider.name.trim()">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>

    <el-dialog v-model="accountDialog" :title="accountId ? t('providers.editAccount') : t('providers.addAccount')" width="560" destroy-on-close>
      <el-form label-position="top" @submit.prevent="saveAccount">
        <div class="form-grid">
          <el-form-item :label="t('providers.login')" required><el-input v-model="account.login" autocomplete="off" /></el-form-item>
          <el-form-item :label="t('providers.twofa')">
            <el-select v-model="account.twofa_method"><el-option v-for="x in (['none', 'totp', 'email', 'sms'] as const)" :key="x" :value="x" :label="t(`providers.twofaKinds.${x}`)" /></el-select>
          </el-form-item>
          <el-form-item :label="t('providers.payment')"><el-input v-model="account.payment_method" /></el-form-item>
          <el-form-item :label="t('providers.emailAlias')"><el-input v-model="account.email_alias_used" /></el-form-item>
          <el-form-item :label="t('form.secretRef')" class="wide"><el-input v-model="account.secret_ref" /><p class="hint">{{ t('form.secretRefHint') }}</p></el-form-item>
          <el-form-item :label="t('common.notes')" class="wide"><el-input v-model="account.notes" type="textarea" :rows="3" /></el-form-item>
        </div>
        <div class="row" style="justify-content: flex-end">
          <el-button @click="accountDialog = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!account.login.trim()">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>
  </div>
</template>

<style scoped>
.notes { margin-top: 12px; }
.between { justify-content: space-between; }
.accounts { border-top: 1px solid var(--line); padding: 12px 16px 16px; display: grid; gap: 10px; }
h3 { font-size: 14px; font-weight: 650; }
details { border: 1px solid var(--line); border-radius: 8px; }
summary { padding: 10px 14px; cursor: pointer; overflow-wrap: anywhere; }
.account { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px 16px; padding: 8px 14px 12px; border-bottom: 1px solid var(--line); }
</style>
