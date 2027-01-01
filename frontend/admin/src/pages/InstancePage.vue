<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import AuditChanges from '../components/AuditChanges.vue'
import DueText from '../components/DueText.vue'
import LoadGate from '../components/LoadGate.vue'
import UseBars from '../components/UseBars.vue'
import { bytes, clock, containerSsh, dateTime, duration, endpoint } from '../format'
import { locale } from '../i18n'
import type { Instance, Traffic } from '../types'
import { copy, useLoad } from '../ui'

/** Everything about one container: what it is, what it takes, how to reach it, until when. */
const props = defineProps<{ id: string; name: string }>()
const { t } = useI18n()
const { data: c, failed, reload } = useLoad(() => api.get<Instance>(`/servers/${props.id}/instances/${encodeURIComponent(props.name)}`))
watch(() => [props.id, props.name], reload)
const timer = setInterval(() => !document.hidden && reload(), 30_000)
onBeforeUnmount(() => clearInterval(timer))

const ssh = computed(() => (c.value?.seen ? containerSsh(c.value.seen.ports, c.value.server.ips) : null))
const share = (used: number, whole: number) => (whole ? (used / whole) * 100 : null)
const pair = (used: number, whole: number) => (whole ? `${bytes(used)} / ${bytes(whole)}` : bytes(used))
const both = (x: Traffic) => `↓ ${bytes(x.rx)} ↑ ${bytes(x.tx)}`
const bars = computed(() => {
  const u = c.value?.usage
  if (!u || c.value?.seen?.state !== 'running') return []
  const sums = c.value.traffic
  return [
    { label: t('use.cpu'), share: u.cpu, text: `${u.cpu === null ? '–' : `${u.cpu} %`} · ${t('use.cores', Math.round(u.cores * 10) / 10)}` },
    { label: t('use.memory'), share: share(u.memory, u.memory_limit), text: pair(u.memory, u.memory_limit) },
    { label: t('use.disk'), share: share(u.disk, u.disk_limit), text: pair(u.disk, u.disk_limit) },
    ...(sums ? [{ label: t('use.day'), share: null, text: both(sums.day) }, { label: t('use.week'), share: null, text: both(sums.week) }] : []),
    { label: t('use.connections'), share: null, text: u.connections.toLocaleString(locale.value) },
  ]
})
const about = computed(() => {
  const s = c.value?.seen
  if (!s) return []
  const started = c.value?.usage?.started_at
  const limit = (v: string) => v || t('instance.unlimited')
  return [
    [t('use.addresses'), s.addresses.join(', ')],
    [t('instance.image'), s.image],
    [t('instance.runtime'), `${s.runtime === 'lxd' ? 'LXD' : 'Incus'}${s.vm ? ' VM' : ''}`],
    [t('instance.created'), s.created_at && dateTime(s.created_at, locale.value)],
    [t('use.uptime'), s.state === 'running' && started && duration((Date.now() - Date.parse(started)) / 1000, locale.value)],
    [t('use.processes'), c.value?.usage?.processes],
    [t('instance.autostart'), t(s.autostart ? 'instance.yes' : 'instance.no')],
    [t('instance.limits'), `${t('use.cpu')} ${limit(s.limits.cpu)} · ${t('use.memory')} ${limit(s.limits.memory)} · ${t('use.disk')} ${limit(s.limits.disk)}`],
    [t('instance.speed'), (s.limits.ingress || s.limits.egress) && `${limit(s.limits.ingress)} / ${limit(s.limits.egress)}`],
  ].filter(([, v]) => v) as [string, string][]
})
const ports = computed(() => (c.value?.seen?.ports ?? []).map((p) => ({ ...p, outside: endpoint(p.listen), inside: endpoint(p.connect) })))
</script>

<template>
  <LoadGate :data="c" :failed="failed" @retry="reload">
    <div v-if="c" class="page">
      <div class="page-head">
        <div>
          <h1><router-link :to="`/servers/${id}`">{{ c.server.alias }}</router-link> / {{ c.name }}</h1>
          <div class="row">
            <el-tag v-if="c.seen" size="small" :type="c.seen.state === 'running' ? 'success' : c.seen.state === 'error' ? 'danger' : 'info'">{{ t(`node.run.${c.seen.state}`) }}</el-tag>
            <span v-if="c.node?.last_seen_at" class="muted small">{{ t(`node.states.${c.node.state}`) }} · {{ dateTime(c.node.last_seen_at, locale) }}</span>
          </div>
        </div>
      </div>
      <el-alert v-if="!c.node" type="info" :closable="false" :title="t('instance.unwatched')" />
      <el-alert v-else-if="!c.seen && c.node.last_seen_at" type="warning" :closable="false" :title="t('instance.gone')" />
      <el-alert v-for="d in c.differences.filter((x) => x !== 'not_there')" :key="d" type="warning" :closable="false"
        :title="t(`node.differences.${d}`, { at: clock(c.guard?.expires_at ?? null) ?? '–', settings: c.seen?.secrets.join(', ') ?? '' })" />

      <div class="columns">
        <div class="col">
          <section v-if="c.seen" class="panel">
            <header><h2>{{ t('use.title') }}</h2></header>
            <UseBars v-if="bars.length" class="body" :items="bars" />
            <p v-else class="empty">{{ t('use.none') }}</p>
          </section>

          <section v-if="c.seen" class="panel">
            <header><h2>{{ t('instance.ports') }}</h2></header>
            <p v-if="!ports.length" class="empty">{{ t('instance.noPorts') }}</p>
            <el-table v-else :data="ports" size="small" max-height="460">
              <el-table-column :label="t('instance.protocol')" width="100"><template #default="{ row }">{{ row.protocol.toUpperCase() }}</template></el-table-column>
              <el-table-column :label="t('instance.external')" min-width="120"><template #default="{ row }"><span class="num">{{ row.outside.port }}</span></template></el-table-column>
              <el-table-column :label="t('instance.internal')" min-width="120"><template #default="{ row }"><span class="num">{{ row.inside.port }}</span></template></el-table-column>
              <el-table-column :label="t('instance.address')" min-width="140"><template #default="{ row }"><span class="mono small">{{ row.outside.host }}</span></template></el-table-column>
            </el-table>
          </section>
        </div>

        <div class="col">
          <section v-if="c.seen" class="panel">
            <header><h2>{{ t('instance.ssh') }}</h2></header>
            <div class="body">
              <div v-if="ssh" class="ssh"><code class="block">{{ ssh }}</code><el-button @click="copy(ssh)">{{ t('common.copy') }}</el-button></div>
              <p v-else class="muted">{{ t('instance.noSsh') }}</p>
            </div>
          </section>

          <section v-if="c.seen" class="panel">
            <header><h2>{{ t('instance.about') }}</h2></header>
            <dl class="facts body"><template v-for="[k, v] in about" :key="k"><dt>{{ k }}</dt><dd>{{ v }}</dd></template></dl>
          </section>

          <section class="panel">
            <header><h2>{{ t('instance.record') }}</h2></header>
            <div v-if="c.record" class="body">
              <DueText v-if="c.record.expires_at" :date="clock(c.record.expires_at)" :days="c.record.days_left" :note="c.record.state === 'active' ? '' : t(`containers.state.${c.record.state}`)" />
              <p v-if="c.record.customer">{{ t('containers.customer') }}: {{ c.record.customer }}</p>
              <p v-if="c.record.role" class="muted">{{ c.record.role }}</p>
              <p v-if="c.record.notes" class="pre">{{ c.record.notes }}</p>
            </div>
            <p v-else class="empty">{{ t('instance.notRecorded') }}</p>
          </section>

          <section v-if="c.cases.length" class="panel">
            <header><h2>{{ t('instance.cases') }}</h2></header>
            <ul class="items">
              <li v-for="x in c.cases" :key="x.id"><router-link to="/security">{{ t(`abuse.rule.${x.rule}`) }}</router-link> <span class="muted small">{{ t(`abuse.level.${x.level}`) }} · {{ dateTime(x.last_seen_at, locale) }}</span></li>
            </ul>
          </section>

          <section v-if="c.events.length" class="panel">
            <header><h2>{{ t('instance.history') }}</h2></header>
            <ul class="items">
              <li v-for="e in c.events" :key="e.id">
                <strong>{{ t(`instance.events.${e.kind}`) }}</strong> <span class="muted small">{{ dateTime(e.at, locale) }}</span>
                <AuditChanges v-if="e.kind !== 'created'" :entry="e" />
              </li>
            </ul>
          </section>
        </div>
      </div>
    </div>
  </LoadGate>
</template>

<style scoped>
.columns { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); gap: 20px; align-items: start; }
.col { display: grid; gap: 20px; min-width: 0; }
.ssh { display: flex; gap: 8px; align-items: stretch; }
.ssh code { flex: 1; }
.ssh .el-button { height: auto; }
.facts.body { padding: 16px; }
@media (max-width: 1000px) { .columns { grid-template-columns: minmax(0, 1fr); } }
</style>
