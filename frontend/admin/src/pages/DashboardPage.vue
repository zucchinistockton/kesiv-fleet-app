<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { api } from '../api'
import DueText from '../components/DueText.vue'
import LoadGate from '../components/LoadGate.vue'
import RenewActions from '../components/RenewActions.vue'
import ServerForm from '../components/ServerForm.vue'
import SpendBars from '../components/SpendBars.vue'
import { clock, dateTime, money } from '../format'
import { locale } from '../i18n'
import type { Contract, Dashboard, Gap } from '../types'
import { useLoad } from '../ui'

const { t } = useI18n()
const router = useRouter()
const { data, failed, reload } = useLoad(() => api.get<Dashboard>('/dashboard'))
const adding = ref(false)
const alarms = computed(() => Object.values(data.value?.abuse_open ?? {}).reduce((sum, n) => sum + n, 0))
const overdue = computed(() => data.value?.renewals.filter((r) => (r.contract.days_left ?? 0) < 0 && !r.contract.cancel_at_period_end).length ?? 0)

const fix = (id: string, gap: Gap) => router.push({ name: 'server', params: { id }, query: { fix: gap } })
const noteFor = (c: Contract) =>
  c.cancel_at_period_end ? t('due.expiring') : c.renewal_expected ? t('due.expected') : c.auto_renew ? t('due.auto') : ''
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ t('nav.dashboard') }}</h1>
      <el-button type="primary" @click="adding = true">{{ t('servers.add') }}</el-button>
    </div>
    <LoadGate :data="data" :failed="failed" @retry="reload">
      <section v-if="data && !data.servers_total" class="panel start">
        <h2>{{ t('dashboard.emptyTitle') }}</h2>
        <p class="muted">{{ t('dashboard.emptyNote') }}</p>
        <div class="row">
          <el-button type="primary" @click="adding = true">{{ t('servers.add') }}</el-button>
          <el-button @click="router.push('/import')">{{ t('dashboard.importList') }}</el-button>
        </div>
      </section>
      <template v-else-if="data">
        <section v-if="data.problems.length" class="panel problems" role="status">
          <h2>{{ t('problems.title') }}</h2>
          <p v-for="p in data.problems" :key="p.code">
            {{ t(`problems.${p.code}`, { time: p.since ? dateTime(p.since, locale) : t('problems.installation') }) }}
            <router-link v-if="p.code === 'reminders_off'" to="/settings">{{ t('problems.connect') }}</router-link>
            <code v-else>{{ p.code === 'offsite_off' ? 'fleetctl offsite' : 'fleetctl status' }}</code>
          </p>
        </section>
        <section v-if="alarms" class="panel problems" role="status">
          <h2><router-link to="/security">{{ t('dashboard.abuseOpen', { n: alarms }) }}</router-link></h2>
        </section>
        <dl class="tiles">
          <div class="panel">
            <dt>{{ t('dashboard.due30') }}</dt>
            <dd>{{ data.renewals.length }}</dd>
            <p :class="overdue ? 'late' : 'muted'">{{ overdue ? t('dashboard.overdueCount', { n: overdue }) : t('dashboard.noneOverdue') }}</p>
          </div>
          <div class="panel">
            <dt>{{ t('dashboard.monthly') }}</dt>
            <dd>{{ money(data.monthly, data.currency, locale) }}</dd>
            <p class="muted">{{ data.unpriced ? t('dashboard.unpriced', data.unpriced) : data.fx_date ? t('dashboard.fxNote', { date: data.fx_date }) : t('dashboard.fxMissing') }}</p>
          </div>
          <div class="panel">
            <dt>{{ t('dashboard.yearly') }}</dt>
            <dd>{{ money(data.yearly, data.currency, locale) }}</dd>
          </div>
          <div class="panel">
            <dt>{{ t('dashboard.liveServers') }}</dt>
            <dd>{{ data.servers_live }}</dd>
            <p class="muted">{{ t('dashboard.ofTotal', { n: data.servers_total }) }}</p>
          </div>
        </dl>

        <section class="panel">
          <header><h2>{{ t('dashboard.renewals') }}</h2></header>
          <p v-if="!data.renewals.length" class="empty">{{ t('dashboard.noRenewals') }}</p>
          <ul v-else class="items renewals">
            <li v-for="r in data.renewals" :key="r.id" class="renewal">
              <div class="who">
                <router-link :to="`/servers/${r.id}`"><strong>{{ r.alias }}</strong></router-link>
                <a v-if="r.provider?.panel_url" class="small" :href="r.provider.panel_url" target="_blank" rel="noopener noreferrer">{{ r.provider.name }} ↗</a>
                <span v-else class="muted small">{{ r.provider?.name }}</span>
              </div>
              <DueText :date="r.contract.next_due_on" :days="r.contract.days_left" :note="noteFor(r.contract)" :urgent="r.contract.renewal_expected" />
              <span class="num price">{{ money(r.contract.due_price, r.contract.currency, locale) }}</span>
              <RenewActions :id="r.id" :alias="r.alias" :contract="r.contract" size="small" @changed="reload" />
            </li>
          </ul>
        </section>

        <section v-if="data.differs.length" class="panel">
          <header><h2>{{ t('node.differ') }}</h2></header>
          <ul class="items">
            <li v-for="d in data.differs" :key="d.id">
              <RouterLink :to="`/servers/${d.id}`">{{ d.alias }}</RouterLink> <span class="muted small">{{ d.containers.join(', ') }}</span>
            </li>
          </ul>
        </section>
        <section v-if="data.at_risk.length" class="panel">
          <header><h2>{{ t('dashboard.atRisk') }}</h2></header>
          <ul class="items">
            <li v-for="r in data.at_risk" :key="r.id" class="gap">
              <span>
                <router-link :to="`/servers/${r.id}`"><strong>{{ r.alias }}</strong></router-link><br />
                <span class="small" :class="r.reason === 'unpaid' ? 'muted' : 'risk'">{{ t(`dashboard.risk.${r.reason}`, { date: r.paid_until ?? '' }) }}</span>
              </span>
              <span class="small boxes">{{ r.containers.map((c) => `${c.name} (${clock(c.expires_at) ?? t('dashboard.openEnd')})`).join(', ') }}</span>
            </li>
          </ul>
        </section>

        <div class="pair">
          <SpendBars :title="t('dashboard.byProvider')" :parts="data.by_provider" :total="data.monthly" :currency="data.currency" :unnamed="t('dashboard.noProvider')" />
          <SpendBars :title="t('dashboard.byRole')" :parts="data.by_role" :total="data.monthly" :currency="data.currency" :unnamed="t('dashboard.noRole')" />
          <SpendBars v-if="data.by_currency.length > 1" :title="t('dashboard.byCurrency')" :parts="data.by_currency" :total="data.monthly" :currency="data.currency" unnamed="" />
          <section class="panel">
            <header><h2>{{ t('dashboard.missing') }}</h2></header>
            <p v-if="!data.missing.length" class="empty">{{ t('dashboard.nothingMissing') }}</p>
            <ul v-else class="items">
              <li class="muted small">{{ t('dashboard.missingNote') }}</li>
              <li v-for="m in data.missing" :key="m.id" class="gap">
                <router-link :to="`/servers/${m.id}`">{{ m.alias }}</router-link>
                <span class="row"><el-button v-for="g in m.gaps" :key="g" size="small" round @click="fix(m.id, g)">{{ t(`gaps.${g}`) }}</el-button></span>
              </li>
            </ul>
          </section>
          <section v-if="data.containers.length" class="panel">
            <header><h2>{{ t('dashboard.containers') }}</h2></header>
            <ul class="items">
              <li v-for="c in data.containers" :key="c.id" class="gap">
                <span><router-link :to="`/servers/${c.server_id}`">{{ c.server }} / {{ c.name }}</router-link><br /><span class="muted small">{{ c.customer }}</span></span>
                <DueText :date="clock(c.expires_at)" :days="c.days_left" :note="c.state === 'active' ? '' : t(`containers.state.${c.state}`)" />
              </li>
            </ul>
          </section>
        </div>
      </template>
    </LoadGate>
    <ServerForm v-model="adding" :server="null" @saved="(id) => router.push(`/servers/${id}`)" />
  </div>
</template>

<style scoped>
.start { padding: 32px 24px; display: grid; gap: 12px; justify-items: start; }
.start h2 { font-size: 18px; }
.problems { display: grid; gap: 6px; padding: 14px 16px; border-left: 4px solid var(--serious); }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 16px; margin: 0; }
.risk { color: var(--critical); font-weight: 650; }
.boxes { text-align: right; overflow-wrap: anywhere; }
.tiles > div { padding: 16px; container-type: inline-size; }
.tiles dt { color: var(--ink-2); }
/* Scales with the tile, so a large total still fits on a phone. */
.tiles dd { margin: 2px 0; font-size: clamp(16px, 14cqi, 28px); font-weight: 650; line-height: 1.25; }
.tiles p { font-size: 13px; }
.late { color: var(--critical); font-weight: 650; }
.pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(420px, 100%), 1fr)); gap: 20px; align-items: start; }
/* One grid for the whole list, so dates and prices line up whatever the buttons say. */
.renewals { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1.4fr) auto auto; column-gap: 20px; }
.renewal { display: grid; grid-column: 1 / -1; grid-template-columns: subgrid; row-gap: 8px; align-items: center; }
.who { display: grid; justify-items: start; min-width: 0; overflow-wrap: anywhere; }
.price { text-align: right; }
.gap { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; }
@media (max-width: 900px) {
  .renewals { grid-template-columns: minmax(0, 1fr) auto; }
  .renewal > :last-child { grid-column: 1 / -1; }
  .price { grid-row: 1; grid-column: 2; }
}
</style>
