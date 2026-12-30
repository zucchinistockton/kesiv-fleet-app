<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { clock, dateTime } from '../format'
import { locale } from '../i18n'
import type { NodeDetail, NodeDifference } from '../types'
import { confirm, copy, toast, useAction, useLoad } from '../ui'

/** What the agent on this server sees, next to what is on record. It reads only. */
const props = defineProps<{ serverId: string; name: string }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const { busy, run } = useAction()
const { data, reload } = useLoad(() => api.get<NodeDetail>(`/servers/${props.serverId}/node`))
const node = computed(() => data.value?.node ?? null)
const connected = computed(() => node.value !== null && node.value.state !== 'revoked')
const tone = { online: 'success', waiting: 'info', silent: 'danger', revoked: 'info' } as const

const command = ref('')
const connect = () =>
  run(async () => {
    command.value = (await api.post<{ command: string }>(`/servers/${props.serverId}/node`)).command
    await reload()
  })
async function cutOff() {
  if (!(await confirm(t('node.cutOffText', { name: props.name }), t('node.cutOff'), t('node.cutOff'), true))) return
  await run(async () => {
    await api.delete(`/servers/${props.serverId}/node`)
    toast(t('common.saved'))
    await reload()
  })
}
// While the command waits to be run, look every few seconds whether the server has come.
const timer = setInterval(async () => {
  if (!command.value) return
  await reload()
  if (node.value?.state === 'online') command.value = ''
}, 4000)
onBeforeUnmount(() => clearInterval(timer))

const takeOver = (names: string[]) =>
  run(async () => {
    const done = await api.post<{ created: number; updated: number }>(`/servers/${props.serverId}/node/records`, { names })
    toast(t('node.tookOver', done))
    await reload()
    emit('changed')
  })
type Row = NonNullable<NodeDetail['node']>['containers'][number]
const has = (c: Row, ...codes: NodeDifference[]) => c.differences.some((d) => codes.includes(d))
const unrecorded = computed(() => node.value?.containers.filter((c) => has(c, 'not_recorded')).map((c) => c.name) ?? [])
const days = (since: string) => Math.floor((Date.now() - Date.parse(since)) / 86400000)

const free = (part: number, whole: number) => (whole ? `${Math.round((part / whole) * 100)} %` : '–')
</script>

<template>
  <section class="panel">
    <header>
      <h2>{{ t('node.title') }}</h2>
      <el-tag v-if="node" :type="tone[node.state]" size="small">{{ t(`node.states.${node.state}`) }}</el-tag>
      <span class="spring" />
      <el-button v-if="data?.port_open" size="small" :loading="busy" @click="connect">{{ connected ? t('node.again') : t('node.connect') }}</el-button>
      <el-button v-if="connected" size="small" type="danger" plain :loading="busy" @click="cutOff">{{ t('node.cutOff') }}</el-button>
    </header>
    <p v-if="data && !data.port_open" class="muted pad">{{ t('node.portClosed') }}</p>
    <p v-else-if="data && !connected && !command" class="muted pad">{{ t('node.none') }}</p>
    <div v-if="command" class="command pad">
      <p>{{ t('node.runThis') }}</p>
      <pre class="mono">{{ command }}</pre>
      <el-button size="small" @click="copy(command)">{{ t('common.copy') }}</el-button>
    </div>
    <template v-if="node?.facts && node.last_seen_at">
      <p class="muted small pad">
        {{ t('node.seen', { at: dateTime(node.last_seen_at, locale), version: node.agent_version ?? '–' }) }} ·
        {{ node.facts.runtimes.map((r) => `${r.kind === 'lxd' ? 'LXD' : 'Incus'} ${r.version}`).join(', ') || '–' }} ·
        {{ t('node.free', { memory: free(node.facts.memory_free, node.facts.memory), disk: free(node.facts.disk_free, node.facts.disk) }) }}
      </p>
      <el-alert v-for="gap in node.facts.gaps" :key="gap" class="gap" type="warning" :closable="false" :title="t('node.gap', { gap })" />
      <ul class="items">
        <li v-for="c in node.containers" :key="c.name">
          <span class="name">{{ c.name }}</span>
          <el-button v-if="has(c, 'not_recorded')" link type="primary" size="small" :disabled="busy" @click="takeOver([c.name])">{{ t('node.record') }}</el-button>
          <el-button v-else-if="has(c, 'other_end', 'other_days')" link type="primary" size="small" :disabled="busy" @click="takeOver([c.name])">{{ t('node.useDates') }}</el-button>
          <span class="muted small">
            {{ c.seen ? [t(`node.run.${c.seen.state}`), c.seen.limits.cpu && `CPU ${c.seen.limits.cpu}`, c.seen.limits.memory, c.seen.limits.disk].filter(Boolean).join(' · ') : '–' }}
          </span>
          <div v-for="d in c.differences" :key="d" class="difference">
            {{ t(`node.differences.${d}`, { at: clock(c.guard?.expires_at ?? null) ?? '–', settings: c.seen?.secrets.join(', ') ?? '' }) }}
          </div>
          <div v-if="c.agrees_since" class="muted small">{{ t('node.agrees', { n: days(c.agrees_since) }) }}</div>
        </li>
      </ul>
      <el-button v-if="unrecorded.length > 1" class="all" size="small" :loading="busy" @click="takeOver(unrecorded)">{{ t('node.recordAll', { n: unrecorded.length }) }}</el-button>
      <p v-if="!node.containers.length" class="muted pad">{{ t('node.noContainers') }}</p>
    </template>
  </section>
</template>

<style scoped>
header { flex-wrap: wrap; gap: 8px; }
header .el-button { margin: 0; }
.pad { margin: 0; padding: 12px 16px; }
.command p { margin: 0 0 8px; }
.command pre { margin: 0 0 8px; padding: 10px; border-radius: 6px; background: var(--el-fill-color-light); white-space: pre-wrap; word-break: break-all; }
.gap { width: auto; margin: 0 16px 8px; }
.name { margin-right: 8px; }
.difference { color: var(--el-color-warning-dark-2); font-size: 13px; }
.all { margin: 0 16px 14px; }
.spring { flex: 1; }
</style>
