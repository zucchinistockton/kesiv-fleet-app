<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import AuditChanges from '../components/AuditChanges.vue'
import DueText from '../components/DueText.vue'
import LoadGate from '../components/LoadGate.vue'
import NodePanel from '../components/NodePanel.vue'
import RecordPanel from '../components/RecordPanel.vue'
import RenewActions from '../components/RenewActions.vue'
import SecretList from '../components/SecretList.vue'
import ServerForm from '../components/ServerForm.vue'
import StatusTag from '../components/StatusTag.vue'
import { clock, dateTime, day, money, place, specs, sshCommand, URL_HINT } from '../format'
import { locale } from '../i18n'
import { CONTAINER_CYCLES, EXPIRES_SOURCES, LIVE, SOURCE_KINDS, type Container, type Evaluation, type ServerDetail, type Source } from '../types'
import { confirm, copy, toast, useAction, useLoad } from '../ui'

const props = defineProps<{ id: string }>()
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const { data: s, failed, reload } = useLoad(() => api.get<ServerDetail>(`/servers/${props.id}`))
const { run } = useAction()
const editing = ref(false)
const focus = ref('')
const ssh = computed(() => (s.value ? sshCommand(s.value) : null))
const live = computed(() => s.value !== null && LIVE.includes(s.value.status))
watch(() => props.id, reload)

function edit(section = '') {
  focus.value = section
  editing.value = true
}
// Arriving from "missing data": open the form, except for credentials, which have their own panel.
watch(s, (now, before) => {
  const gap = route.query.fix
  if (!now || before || !gap) return
  if (gap !== 'credential') edit(gap === 'contract' ? 'contract' : '')
  void router.replace({ query: {} })
})

async function remove() {
  if (!s.value || !(await confirm(t('common.confirmDelete', { name: s.value.alias }), t('common.delete'), t('common.delete'), true))) return
  await run(async () => {
    await api.delete(`/servers/${props.id}`)
    toast(t('common.deleted'))
    await router.replace('/servers')
  })
}

const machine = computed(() => {
  const x = s.value
  if (!x) return []
  return [
    [t('servers.specs'), specs(x)],
    [t('servers.location'), [place(x), x.datacenter].filter(Boolean).join(' · ')],
    [t('form.virt'), x.virt_type && t(`virt.${x.virt_type}`)],
    [t('form.os'), x.os],
    [t('form.bandwidth'), x.bandwidth_mbps?.toLocaleString(locale.value)],
    [t('form.traffic'), x.traffic_quota_gb?.toLocaleString(locale.value)],
    [t('server.hostname'), x.hostname],
    [t('form.roleTags'), x.role_tags.join(', ')],
    [t('form.routeTags'), x.route_tags.join(', ')],
  ].filter(([, v]) => v) as [string, string][]
})

const blankBox: Omit<Container, 'id'> = {
  name: '', role: null, customer: null, expires_at: null, expires_source: null, cycle: 'none', auto_renew: false, grace_days: 3, freeze_days: 7, auto_destroy: true, notes: null,
} as Omit<Container, 'id'>
// The picker edits local time without an offset; the API reads that as the owner's time zone.
const boxForm = (c: Omit<Container, 'id'>) => ({ ...c, expires_at: c.expires_at && c.expires_at.slice(0, 19) })
const blankSource: Omit<Source, 'id'> = { kind: 'forum_post', url: null, title: null, note: null }
const blankRun: Omit<Evaluation, 'id'> = { tool: '', run_on: null, summary: null, score: null, raw_output: null }
</script>

<template>
  <LoadGate :data="s" :failed="failed" @retry="reload">
    <div v-if="s" class="page">
      <div class="page-head">
        <div>
          <h1>{{ s.alias }}</h1>
          <div class="row"><StatusTag :status="s.status" /><span v-if="s.provider" class="muted">{{ s.provider.name }}</span></div>
        </div>
        <div class="row">
          <el-button @click="edit()">{{ t('common.edit') }}</el-button>
          <el-tooltip :disabled="!live" :content="t('server.deleteLive')">
            <span><el-button :disabled="live" @click="remove">{{ t('common.delete') }}</el-button></span>
          </el-tooltip>
        </div>
      </div>

      <div class="columns">
        <div class="col">
          <NodePanel v-if="live" :server-id="s.id" :name="s.alias" :quota-gb="s.traffic_quota_gb" @changed="reload" />

          <section class="panel">
            <header><h2>{{ t('server.connect') }}</h2></header>
            <div class="body">
              <template v-if="ssh">
                <div class="ssh"><code class="block">{{ ssh }}</code><el-button @click="copy(ssh)">{{ t('common.copy') }}</el-button></div>
                <ul v-if="s.ips.length > 1 || s.ips[0]?.is_nat" class="ips mono">
                  <li v-for="i in s.ips" :key="i.ip">{{ i.ip }} <span v-if="i.is_nat" class="muted">{{ t('server.nat') }}<template v-if="i.port_range">, {{ t('server.ports', { range: i.port_range }) }}</template></span></li>
                </ul>
              </template>
              <p v-else class="muted">{{ t('server.noIp') }}</p>
            </div>
          </section>

          <section class="panel">
            <header><h2>{{ t('secrets.title') }}</h2></header>
            <SecretList :secrets="s.secrets" owner="servers" :owner-id="s.id" :elsewhere="s.secret_ref" @changed="reload" />
          </section>

          <section v-if="machine.length || s.notes" class="panel">
            <header><h2>{{ t('server.specsTitle') }}</h2></header>
            <div class="body">
              <dl class="facts"><template v-for="[k, v] in machine" :key="k"><dt>{{ k }}</dt><dd>{{ v }}</dd></template></dl>
              <p v-if="s.notes" class="pre" :style="machine.length ? 'margin-top: 16px' : ''">{{ s.notes }}</p>
            </div>
          </section>

          <RecordPanel path="containers" :server-id="s.id" :rows="s.containers" :blank="blankBox" :name-of="(c) => c.name" :note="t('containers.note')" :to-form="boxForm" @changed="reload">
            <template #row="{ row }">
              <router-link :to="`/servers/${s.id}/containers/${encodeURIComponent(row.name)}`"><strong>{{ row.name }}</strong></router-link> <span class="muted">{{ row.role }}</span>
              <div v-if="row.customer" class="small">{{ t('containers.customer') }}: {{ row.customer }}</div>
              <DueText v-if="row.expires_at" :date="clock(row.expires_at)" :days="row.days_left" :note="row.state === 'active' ? '' : t(`containers.state.${row.state}`)" />
              <div v-if="row.state === 'grace' && row.frozen_from" class="small">{{ t('containers.frozenFrom', { at: clock(row.frozen_from) }) }}</div>
              <div v-if="row.state === 'frozen' && row.deleted_from" class="small">{{ t('containers.deletedFrom', { at: clock(row.deleted_from) }) }}</div>
              <div v-if="row.notes" class="small pre">{{ row.notes }}</div>
            </template>
            <template #form="{ form }">
              <el-form-item :label="t('containers.name')" required><el-input v-model="form.name" maxlength="64" placeholder="c1" /></el-form-item>
              <el-form-item :label="t('containers.role')"><el-input v-model="form.role" /></el-form-item>
              <el-form-item :label="t('containers.customer')"><el-input v-model="form.customer" /></el-form-item>
              <el-form-item :label="t('containers.expires')"><el-date-picker v-model="form.expires_at" type="datetime" format="YYYY-MM-DD HH:mm" value-format="YYYY-MM-DDTHH:mm:ss" /></el-form-item>
              <el-form-item :label="t('containers.source')"><el-select v-model="form.expires_source" clearable><el-option v-for="x in EXPIRES_SOURCES" :key="x" :value="x" :label="t(`containers.sources.${x}`)" /></el-select></el-form-item>
              <el-form-item :label="t('containers.cycle')"><el-select v-model="form.cycle"><el-option v-for="x in CONTAINER_CYCLES" :key="x" :value="x" :label="x === 'none' ? t('containers.noCycle') : t(`cycle.${x}`)" /></el-select></el-form-item>
              <el-form-item :label="t('containers.grace')"><el-input-number v-model="form.grace_days" :min="0" :max="365" /></el-form-item>
              <el-form-item :label="t('containers.freeze')"><el-input-number v-model="form.freeze_days" :min="0" :max="365" /></el-form-item>
              <el-form-item class="wide"><el-switch v-model="form.auto_destroy" :active-text="t('containers.autoDestroy')" /></el-form-item>
              <el-form-item :label="t('common.notes')" class="wide"><el-input v-model="form.notes" type="textarea" :rows="2" /></el-form-item>
            </template>
          </RecordPanel>
        </div>

        <div class="col">
          <section class="panel">
            <header><h2>{{ t('server.contractTitle') }}</h2></header>
            <div v-if="s.contract" class="body contract">
              <DueText :date="s.contract.next_due_on" :days="s.contract.days_left" :note="s.contract.cancel_at_period_end ? t('due.expiring') : s.contract.renewal_expected ? t('due.expected') : s.contract.auto_renew ? t('due.auto') : ''" :urgent="s.contract.renewal_expected" />
              <RenewActions :id="s.id" :alias="s.alias" :contract="s.contract" @changed="reload" />
              <dl class="facts">
                <dt>{{ t('server.renewalPrice') }}</dt><dd>{{ money(s.contract.due_price, s.contract.currency, locale) }} · {{ t(`cycle.${s.contract.cycle}`) }}</dd>
                <template v-if="s.contract.monthly_cost"><dt>{{ t('server.monthlyCost') }}</dt><dd>{{ money(s.contract.monthly_cost, s.currency, locale) }}</dd></template>
                <template v-if="s.contract.price && s.contract.price !== s.contract.due_price"><dt>{{ t('server.price') }}</dt><dd>{{ money(s.contract.price, s.contract.currency, locale) }}</dd></template>
                <template v-if="s.contract.started_on"><dt>{{ t('server.started') }}</dt><dd>{{ s.contract.started_on }}</dd></template>
                <template v-if="s.account"><dt>{{ t('server.account') }}</dt><dd>{{ s.account.login }}</dd></template>
                <template v-if="s.contract.promo_code"><dt>{{ t('server.promo') }}</dt><dd>{{ s.contract.promo_code }}</dd></template>
                <template v-if="s.contract.order_ref"><dt>{{ t('server.order') }}</dt><dd>{{ s.contract.order_ref }}</dd></template>
                <template v-if="s.contract.invoice_urls.length">
                  <dt>{{ t('server.invoices') }}</dt>
                  <dd><a v-for="(u, n) in s.contract.invoice_urls" :key="u" class="invoice" :href="u" target="_blank" rel="noopener noreferrer">{{ n + 1 }} ↗</a></dd>
                </template>
              </dl>
              <a v-if="s.provider?.panel_url" :href="s.provider.panel_url" target="_blank" rel="noopener noreferrer">{{ t('server.openPanel') }} ↗</a>
            </div>
            <div v-else class="body contract">
              <p class="muted">{{ t('server.noContract') }}</p>
              <el-button @click="edit('contract')">{{ t('server.addContract') }}</el-button>
            </div>
          </section>

          <section v-if="s.contract" class="panel">
            <header><h2>{{ t('server.history') }}</h2></header>
            <p v-if="!s.history.length" class="empty">{{ t('server.noHistory') }}</p>
            <ul v-else class="items">
              <li v-for="e in s.history" :key="e.id">
                <strong>{{ t(`event.${e.kind}`) }}</strong>
                <template v-if="e.due_after"> {{ t('event.until', { date: e.due_after }) }}</template>
                <template v-if="e.amount && e.currency"> · {{ money(e.amount, e.currency, locale) }}</template>
                <div class="muted small">{{ day(e.at, locale) }}<template v-if="e.automatic"> · {{ t('event.automatic') }}</template><template v-if="e.note"> · {{ e.note }}</template></div>
              </li>
            </ul>
          </section>

          <RecordPanel path="sources" :server-id="s.id" :rows="s.sources" :blank="blankSource" :name-of="(x) => x.title ?? x.url ?? t(`sources.kinds.${x.kind}`)" @changed="reload">
            <template #row="{ row }">
              <a v-if="row.url" :href="row.url" target="_blank" rel="noopener noreferrer">{{ row.title ?? row.url }} ↗</a><span v-else>{{ row.title }}</span>
              <div class="muted small">{{ t(`sources.kinds.${row.kind}`) }}</div>
              <div v-if="row.note" class="small pre">{{ row.note }}</div>
            </template>
            <template #form="{ form }">
              <el-form-item :label="t('sources.kind')"><el-select v-model="form.kind"><el-option v-for="k in SOURCE_KINDS" :key="k" :value="k" :label="t(`sources.kinds.${k}`)" /></el-select></el-form-item>
              <el-form-item :label="t('sources.name')"><el-input v-model="form.title" maxlength="200" /></el-form-item>
              <el-form-item :label="t('sources.url')" class="wide"><el-input v-model="form.url" :placeholder="URL_HINT" /></el-form-item>
              <el-form-item :label="t('common.notes')" class="wide"><el-input v-model="form.note" type="textarea" :rows="3" /></el-form-item>
            </template>
          </RecordPanel>

          <RecordPanel path="evaluations" :server-id="s.id" :rows="s.evaluations" :blank="blankRun" :name-of="(x) => x.tool" @changed="reload">
            <template #row="{ row }">
              <strong>{{ row.tool }}</strong><span v-if="row.score"> · {{ row.score }}/10</span> <span class="muted small">{{ row.run_on }}</span>
              <div v-if="row.summary" class="pre">{{ row.summary }}</div>
              <details v-if="row.raw_output"><summary class="small">{{ t('evaluations.showRaw') }}</summary><pre class="mono raw">{{ row.raw_output }}</pre></details>
            </template>
            <template #form="{ form }">
              <el-form-item :label="t('evaluations.tool')" required><el-input v-model="form.tool" maxlength="64" placeholder="yabs" /></el-form-item>
              <el-form-item :label="t('evaluations.date')"><el-date-picker v-model="form.run_on" type="date" value-format="YYYY-MM-DD" /></el-form-item>
              <el-form-item :label="t('evaluations.score')"><el-input-number v-model="form.score" :min="1" :max="10" :value-on-clear="null" /></el-form-item>
              <el-form-item :label="t('evaluations.summary')" class="wide"><el-input v-model="form.summary" type="textarea" :rows="2" /></el-form-item>
              <el-form-item :label="t('evaluations.raw')" class="wide"><el-input v-model="form.raw_output" class="mono" type="textarea" :rows="6" /></el-form-item>
            </template>
          </RecordPanel>

                    <section v-if="s.audit.length" class="panel">
            <header><h2>{{ t('server.changes') }}</h2></header>
            <ul class="items">
              <li v-for="a in s.audit" :key="a.id">
                <span class="mono">{{ a.action }}</span> <span class="muted small">{{ dateTime(a.at, locale) }}</span>
                <AuditChanges :entry="a" />
              </li>
            </ul>
          </section>
        </div>
      </div>
      <ServerForm v-model="editing" :server="s" :focus="focus" @saved="reload" />
    </div>
  </LoadGate>
</template>

<style scoped>
.columns { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 20px; align-items: start; }
.col { display: grid; gap: 20px; min-width: 0; }
.contract { display: grid; gap: 16px; justify-items: start; }
.contract > .due { font-size: 20px; font-weight: 650; }
.ssh { display: flex; gap: 8px; align-items: stretch; }
.ssh code { flex: 1; }
.ssh .el-button { height: auto; }
.ips { list-style: none; margin: 12px 0 0; padding: 0; }
.invoice + .invoice { margin-left: 10px; }
.raw { max-height: 320px; overflow: auto; margin: 8px 0 0; padding: 12px; background: var(--bg); border-radius: 6px; }
summary { cursor: pointer; color: var(--el-color-primary); }
@media (max-width: 1000px) { .columns { grid-template-columns: minmax(0, 1fr); } }
</style>
