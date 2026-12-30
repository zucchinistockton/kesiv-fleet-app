<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import LoadGate from '../components/LoadGate.vue'
import { dateTime } from '../format'
import { locale } from '../i18n'
import type { AbuseCase, AbuseCaseDetail, AbuseException, AbuseLimits, CaseState, Server } from '../types'
import { confirm, toast, useAction, useLoad } from '../ui'

const { t } = useI18n()
const { busy, run } = useAction()
const done = ref(false)
const { data, failed, reload } = useLoad(async () => {
  const [cases, exceptions, limits] = await Promise.all([
    api.get<AbuseCase[]>(`/abuse/cases?done=${done.value}`),
    api.get<AbuseException[]>('/abuse/exceptions'),
    api.get<{ now: AbuseLimits; default: AbuseLimits }>('/abuse/limits'),
  ])
  return { cases, exceptions, limits }
})
watch(done, reload)

const when = (iso: string) => dateTime(iso, locale.value)
const facts = (c: AbuseCase) => (c.rule === 'report' ? t('abuse.reportFacts', { address: c.evidence.address ?? '–', port: c.port ?? '–' }) : t(`abuse.facts.${c.rule}`, c.evidence as Record<string, string>))

// ---- one case
const open = ref<AbuseCaseDetail | null>(null)
const words = ref('')
const show = (id: string) => run(async () => void (open.value = await api.get<AbuseCaseDetail>(`/abuse/cases/${id}`)))
const refresh = async () => {
  if (open.value) open.value = await api.get<AbuseCaseDetail>(`/abuse/cases/${open.value.id}`)
  words.value = ''
  await reload()
}
const move = (state: CaseState) =>
  run(async () => {
    await api.post(`/abuse/cases/${open.value!.id}/state`, { state, reason: words.value })
    toast(t('common.saved'))
    await refresh()
  })
const say = (kind: 'note' | 'appeal' | 'answer') =>
  run(async () => {
    await api.post(`/abuse/cases/${open.value!.id}/words`, { kind, text: words.value })
    toast(t('common.saved'))
    await refresh()
  })
const needsReason = (state: CaseState) => state === 'dismissed' || state === 'closed'

// ---- exceptions
const excepting = ref(false)
const exception = ref({ container_id: '', rule: '', port: null as number | null, reason: '', days: 30 })
function exceptFrom(c: AbuseCaseDetail) {
  exception.value = { container_id: c.container_id!, rule: c.rule, port: c.port, reason: '', days: 30 }
  excepting.value = true
}
const addException = () =>
  run(async () => {
    const { days, ...body } = exception.value
    await api.post('/abuse/exceptions', { ...body, until: new Date(Date.now() + days * 86400000).toISOString() })
    excepting.value = false
    toast(t('common.saved'))
    await reload()
  })
async function removeException(e: AbuseException) {
  if (!(await confirm(t('abuse.exceptionEnd', { name: e.name }), t('abuse.exceptions'), t('common.delete'), true))) return
  await run(async () => {
    await api.delete(`/abuse/exceptions/${e.id}`)
    await reload()
  })
}

// ---- a report from outside
const reporting = ref(false)
const servers = ref<Server[]>([])
const report = ref({ server_id: '', address: '', port: null as number | null, at: null as Date | null, text: '' })
const startReport = () =>
  run(async () => {
    servers.value = (await api.get<{ items: Server[] }>('/servers')).items
    report.value = { server_id: '', address: '', port: null, at: null, text: '' }
    reporting.value = true
  })
const addReport = () =>
  run(async () => {
    const r = report.value
    await api.post('/abuse/cases', { ...r, address: r.address || null, at: r.at?.toISOString() ?? null })
    reporting.value = false
    done.value = false
    await reload()
  })

// ---- limits
const editing = ref(false)
const limits = ref({} as AbuseLimits)
const keys = computed(() => Object.keys(data.value?.limits.default ?? {}) as (keyof AbuseLimits)[])
function editLimits() {
  limits.value = { ...data.value!.limits.now }
  editing.value = true
}
const saveLimits = () =>
  run(async () => {
    await api.put('/abuse/limits', limits.value)
    editing.value = false
    toast(t('common.saved'))
    await reload()
  })
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ t('nav.abuse') }}</h1>
      <div class="row">
        <el-button @click="startReport">{{ t('abuse.addReport') }}</el-button>
        <el-button :disabled="!data" @click="editLimits">{{ t('abuse.limits') }}</el-button>
      </div>
    </div>
    <p class="muted">{{ t('abuse.intro') }}</p>
    <LoadGate :data="data" :failed="failed" @retry="reload">
      <template v-if="data">
        <section class="panel">
          <header>
            <h2>{{ t('abuse.cases') }}</h2>
            <el-radio-group v-model="done" size="small">
              <el-radio-button :value="false">{{ t('abuse.active') }}</el-radio-button>
              <el-radio-button :value="true">{{ t('abuse.done') }}</el-radio-button>
            </el-radio-group>
          </header>
          <p v-if="!data.cases.length" class="empty">{{ t(done ? 'abuse.noneDone' : 'abuse.none') }}</p>
          <ul v-else class="items">
            <li v-for="c in data.cases" :key="c.id" class="case">
              <div class="content">
                <strong>{{ c.server }}<template v-if="c.name"> / {{ c.name }}</template></strong>
                <span class="small level" :data-level="c.level">{{ t(`abuse.level.${c.level}`) }}</span>
                <span class="small muted">{{ t(`abuse.state.${c.state}`) }}</span>
                <div>{{ t(`abuse.rule.${c.rule}`) }}: {{ facts(c) }}</div>
                <div class="small muted">{{ t('abuse.seen', { first: when(c.opened_at), last: when(c.last_seen_at) }) }}</div>
              </div>
              <el-button size="small" :disabled="busy" @click="show(c.id)">{{ t('abuse.look') }}</el-button>
            </li>
          </ul>
        </section>
        <section class="panel">
          <header><h2>{{ t('abuse.exceptions') }}</h2></header>
          <p v-if="!data.exceptions.length" class="empty">{{ t('abuse.noExceptions') }}</p>
          <ul v-else class="items">
            <li v-for="e in data.exceptions" :key="e.id" class="case">
              <div class="content">
                <strong>{{ e.server }} / {{ e.name }}</strong>
                <div>{{ t(`abuse.rule.${e.rule}`) }}<template v-if="e.port !== null">, {{ t('abuse.onPort', { port: e.port }) }}</template>: {{ e.reason }}</div>
                <div class="small" :class="e.over ? 'over' : 'muted'">{{ t(e.over ? 'abuse.over' : 'abuse.until', { date: when(e.until) }) }}</div>
              </div>
              <el-button size="small" text type="danger" @click="removeException(e)">{{ t('common.delete') }}</el-button>
            </li>
          </ul>
        </section>
      </template>
    </LoadGate>

    <el-drawer :model-value="!!open" :title="open ? [open.server, open.name].filter(Boolean).join(' / ') : ''" size="560" @close="open = null">
      <div v-if="open" class="detail">
        <p>
          <strong>{{ t(`abuse.rule.${open.rule}`) }}</strong>: {{ facts(open) }}<br />
          <span class="small muted">{{ t('abuse.count', { n: open.signals }) }} · {{ t(`abuse.level.${open.level}`) }} · {{ t(`abuse.state.${open.state}`) }}</span>
        </p>
        <p v-if="open.evidence.examples?.length" class="small">{{ t('abuse.examples') }}: <span class="mono">{{ open.evidence.examples.join(', ') }}</span></p>
        <p class="small muted">{{ t('abuse.advice') }}</p>
        <el-input v-model="words" type="textarea" :rows="3" :placeholder="t('abuse.words')" :aria-label="t('abuse.words')" />
        <div class="row">
          <el-button size="small" :disabled="busy || !words.trim()" @click="say('note')">{{ t('abuse.say.note') }}</el-button>
          <el-button v-if="open.state === 'appealed'" size="small" type="primary" :disabled="busy || !words.trim()" @click="say('answer')">{{ t('abuse.say.answer') }}</el-button>
          <el-button v-else-if="!needsReason(open.state)" size="small" :disabled="busy || !words.trim()" @click="say('appeal')">{{ t('abuse.say.appeal') }}</el-button>
        </div>
        <div class="row">
          <el-button v-for="m in open.moves" :key="m" size="small" :disabled="busy || (needsReason(m) && !words.trim())" @click="move(m)">{{ t(`abuse.move.${m}`) }}</el-button>
          <el-button v-if="open.container_id && open.rule !== 'report'" size="small" text @click="exceptFrom(open)">{{ t('abuse.addException') }}</el-button>
        </div>
        <ul class="items history">
          <li v-for="e in open.events" :key="e.id">
            <span class="small muted">{{ when(e.at) }} · {{ e.actor === 'system' ? t('audit.system') : e.actor }}</span>
            <div>
              {{ t(`abuse.event.${e.kind}`) }}<template v-if="e.kind === 'state'">: {{ t(`abuse.state.${e.after as CaseState}`) }}</template>
              <template v-if="e.text"><br />{{ e.text }}</template>
            </div>
          </li>
        </ul>
      </div>
    </el-drawer>

    <el-dialog v-model="excepting" :title="t('abuse.addException')" width="480" append-to-body>
      <el-form label-position="top" @submit.prevent="addException">
        <p class="muted small">{{ t('abuse.exceptionNote') }}</p>
        <div class="form-grid">
          <el-form-item :label="t('abuse.port')"><el-input-number v-model="exception.port" :min="0" :max="65535" :controls="false" :placeholder="t('abuse.anyPort')" /></el-form-item>
          <el-form-item :label="t('abuse.days')"><el-input-number v-model="exception.days" :min="1" :max="90" /></el-form-item>
          <el-form-item class="wide" :label="t('abuse.reason')" required><el-input v-model="exception.reason" maxlength="64" /></el-form-item>
        </div>
        <div class="row end">
          <el-button @click="excepting = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!exception.reason.trim()">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>

    <el-dialog v-model="reporting" :title="t('abuse.addReport')" width="520" append-to-body>
      <el-form label-position="top" @submit.prevent="addReport">
        <p class="muted small">{{ t('abuse.reportNote') }}</p>
        <div class="form-grid">
          <el-form-item :label="t('nav.servers')" required>
            <el-select v-model="report.server_id" filterable><el-option v-for="s in servers" :key="s.id" :value="s.id" :label="s.alias" /></el-select>
          </el-form-item>
          <el-form-item :label="t('abuse.address')"><el-input v-model="report.address" /></el-form-item>
          <el-form-item :label="t('abuse.port')"><el-input-number v-model="report.port" :min="1" :max="65535" :controls="false" /></el-form-item>
          <el-form-item :label="t('audit.time')"><el-date-picker v-model="report.at" type="datetime" /></el-form-item>
          <el-form-item class="wide" :label="t('abuse.reportText')" required><el-input v-model="report.text" type="textarea" :rows="5" /></el-form-item>
        </div>
        <div class="row end">
          <el-button @click="reporting = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!report.server_id || !report.text.trim()">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>

    <el-dialog v-model="editing" :title="t('abuse.limits')" width="640" append-to-body>
      <el-form label-position="top" @submit.prevent="saveLimits">
        <p class="muted small">{{ t('abuse.limitsNote') }}</p>
        <div class="form-grid">
          <el-form-item v-for="k in keys" :key="k" :label="t(`abuse.limit.${k}`)">
            <el-input-number v-model="limits[k]" :min="1" :controls="false" />
            <div class="hint">{{ t('abuse.default', { n: data?.limits.default[k] ?? '' }) }}</div>
          </el-form-item>
        </div>
        <div class="row end">
          <el-button @click="editing = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>
  </div>
</template>

<style scoped>
.case { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 4px 16px; }
.content { flex: 1 1 260px; min-width: 0; overflow-wrap: anywhere; }
.content > .small { margin-left: 8px; }
.content > div.small { margin-left: 0; }
.level { font-weight: 650; }
.level[data-level='critical'], .level[data-level='high'] { color: var(--critical); }
.level[data-level='medium'] { color: var(--warn); }
.over { color: var(--warn); }
.detail { display: grid; gap: 12px; align-content: start; }
.detail p { margin: 0; overflow-wrap: anywhere; }
.history > li { padding: 10px 0; overflow-wrap: anywhere; }
.end { justify-content: flex-end; }
</style>
