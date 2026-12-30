<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { clock, isLifecycle } from '../format'
import type { ImportLine, Server } from '../types'
import { toast, useAction } from '../ui'

// Not a translation: YAML reads the same in every language, and its braces mean something to i18n.
const EXAMPLE = `servers:
  - alias: la-1
    provider: RackNerd
    ips: [198.51.100.10]
    contract: { cycle: annual, price: 18.66, currency: USD, next_due: 2027-11-27 }`

const { t, te } = useI18n()
const { busy, run } = useAction()
const text = ref('')
const lines = ref<ImportLine[] | null>(null)
const picker = ref<HTMLInputElement | null>(null)
const adds = (l: ImportLine) => l.result === 'create' || l.result === 'update'
const fresh = computed(() => lines.value?.filter((l) => adds(l)).length ?? 0)
const servers = ref<Pick<Server, 'id' | 'alias'>[]>([])
const serverId = ref('')
const ofHost = computed(() => isLifecycle(text.value))
watch(ofHost, (yes) => {
  if (yes && !servers.value.length) run(async () => (servers.value = (await api.get<{ items: Server[] }>('/servers')).items))
})

function ending(c: NonNullable<ImportLine['container']>): string {
  if (!c.expires_at) return t('import.noEnd')
  const after = t(c.auto_destroy ? 'import.thenDeleted' : 'import.thenKept', { grace: c.grace_days, frozen: c.freeze_days })
  return `${t('import.ends', { at: clock(c.expires_at) })}, ${after}`
}
const details = (l: ImportLine) =>
  [
    l.error,
    l.password && t('import.toVault'),
    l.container && ending(l.container),
    l.filled.length && t('import.filled', { names: l.filled.map((f) => (te(`import.fields.${f}`) ? t(`import.fields.${f}`) : f)).join(', ') }),
    l.differs.length && t('import.differs', { names: l.differs.map((d) => t(`import.fields.${d}`)).join(', ') }),
    l.form && t(`import.forms.${l.form}`),
    l.unused.length && t('import.unused', { names: l.unused.join(', ') }),
  ]
    .filter(Boolean)
    .join(' · ')
watch([text, serverId], () => (lines.value = null)) // a preview is only valid for the text it was made from

async function choose(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) text.value = await file.text()
  input.value = ''
}
const send = (apply: boolean) => api.post<{ lines: ImportLine[] }>('/import', { text: text.value, apply, server_id: ofHost.value ? serverId.value || null : null })
const preview = () => run(async () => (lines.value = (await send(false)).lines))
const apply = () =>
  run(async () => {
    const done = await send(true)
    toast(t('import.done', done.lines.filter((l) => adds(l)).length))
    text.value = '' // it may hold passwords
  })
</script>

<template>
  <div class="page">
    <h1>{{ t('nav.import') }}</h1>
    <section class="panel">
      <div class="body stack">
        <p>{{ t('import.intro') }}</p>
        <el-input v-model="text" type="textarea" class="mono" :rows="12" spellcheck="false" :placeholder="EXAMPLE" :aria-label="t('nav.import')" />
        <p class="muted small">{{ t('import.passwords') }}</p>
        <label v-if="ofHost" class="host">
          <span>{{ t('import.whose') }}</span>
          <el-select v-model="serverId" filterable><el-option v-for="s in servers" :key="s.id" :value="s.id" :label="s.alias" /></el-select>
        </label>
        <div class="row">
          <el-button type="primary" :plain="lines !== null" :loading="busy" :disabled="!text.trim() || (ofHost && !serverId)" @click="preview">{{ t('import.preview') }}</el-button>
          <el-button @click="picker?.click()">{{ t('import.choose') }}</el-button>
          <input ref="picker" type="file" accept=".yaml,.yml,.json,.txt" hidden @change="choose" />
        </div>
      </div>
    </section>
    <section v-if="lines" class="panel">
      <header>
        <h2>{{ t('import.preview') }}</h2>
        <el-button type="primary" :loading="busy" :disabled="!fresh" @click="apply">{{ fresh ? t('import.apply', fresh) : t('import.nothing') }}</el-button>
      </header>
      <el-table :data="lines">
        <el-table-column :label="t('import.kind')" width="130"><template #default="{ row }">{{ t(`import.kinds.${row.kind}`) }}</template></el-table-column>
        <el-table-column :label="t('import.name')" prop="name" min-width="160" />
        <el-table-column :label="t('import.result')" width="140"><template #default="{ row }"><span :class="row.result">{{ t(`import.results.${row.result}`) }}</span></template></el-table-column>
        <el-table-column :label="t('import.detail')" min-width="260">
          <template #default="{ row }">{{ details(row as ImportLine) }}</template>
        </el-table-column>
      </el-table>
    </section>
  </div>
</template>

<style scoped>
.stack { display: grid; gap: 14px; }
.host { display: grid; gap: 6px; max-width: 320px; }
.error { color: var(--critical); font-weight: 650; }
.exists { color: var(--ink-2); }
.create { color: var(--good); }
</style>
