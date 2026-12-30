<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import AuditChanges from '../components/AuditChanges.vue'
import { dateTime } from '../format'
import { locale } from '../i18n'
import type { AuditEntry } from '../types'
import { useAction } from '../ui'

const { t } = useI18n()
const { busy, run } = useAction()
const PAGE = 50
const ACTORS: Record<string, string> = { system: 'audit.system', anonymous: 'audit.anonymous', 'server console': 'audit.console' }
const q = ref('')
const rows = ref<AuditEntry[]>([])
const more = ref(false)

const page = (limit: number, before?: number) =>
  api.get<AuditEntry[]>(`/audit?${new URLSearchParams({ q: q.value, limit: String(limit), ...(before ? { before_id: String(before) } : {}) })}`)
const load = (append = false) =>
  run(async () => {
    const got = await page(PAGE, append ? rows.value.at(-1)?.id : undefined)
    rows.value = append ? [...rows.value, ...got] : got
    more.value = got.length === PAGE
  })
onMounted(() => load())

const download = () =>
  run(async () => {
    const all: AuditEntry[] = []
    for (let got = await page(1000); got.length; got = await page(1000, all.at(-1)!.id)) {
      all.push(...got)
      if (got.length < 1000) break
    }
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([JSON.stringify(all, null, 2)], { type: 'application/json' }))
    link.download = `fleet-audit-${new Date().toISOString().slice(0, 10)}.json`
    link.click()
    URL.revokeObjectURL(link.href)
  })
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ t('nav.audit') }}</h1>
      <el-button :disabled="busy || !rows.length" @click="download">{{ t('audit.export') }}</el-button>
    </div>
    <form @submit.prevent="load()"><el-input v-model="q" :prefix-icon="Search" clearable :placeholder="t('audit.search')" :aria-label="t('audit.search')" @change="load()" /></form>
    <section class="panel">
      <el-table :data="rows" :empty-text="t('audit.empty')">
        <el-table-column :label="t('audit.time')" width="165"><template #default="{ row }">{{ dateTime(row.at, locale) }}</template></el-table-column>
        <el-table-column :label="t('audit.action')" min-width="170"><template #default="{ row }"><span class="mono">{{ row.action }}</span></template></el-table-column>
        <el-table-column :label="t('audit.target')" min-width="135">
          <template #default="{ row }">
            <router-link v-if="row.target_type === 'server' && row.action !== 'server.deleted'" :to="`/servers/${row.target_id}`">{{ row.target_label }}</router-link>
            <template v-else>{{ row.target_label }}</template>
          </template>
        </el-table-column>
        <el-table-column :label="t('audit.changes')" min-width="250"><template #default="{ row }"><AuditChanges :entry="row as AuditEntry" /></template></el-table-column>
        <el-table-column :label="t('audit.actor')" min-width="165"><template #default="{ row }">{{ ACTORS[row.actor] ? t(ACTORS[row.actor]!) : row.actor }}</template></el-table-column>
        <el-table-column :label="t('audit.ip')" width="125"><template #default="{ row }"><span class="mono">{{ row.ip }}</span></template></el-table-column>
      </el-table>
    </section>
    <el-button v-if="more" :loading="busy" style="justify-self: center" @click="load(true)">{{ t('audit.more') }}</el-button>
  </div>
</template>
