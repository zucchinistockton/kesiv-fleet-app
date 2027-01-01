<script setup lang="ts">
import { computed, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import DueText from '../components/DueText.vue'
import LoadGate from '../components/LoadGate.vue'
import ServerForm from '../components/ServerForm.vue'
import StatusTag from '../components/StatusTag.vue'
import { filterServers, type Filters } from '../filter'
import { money, place, specs } from '../format'
import { locale } from '../i18n'
import { STATUSES, type NodeLine, type Server } from '../types'
import { useLoad } from '../ui'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const { data, failed, reload } = useLoad(() => api.get<{ currency: string; items: Server[] }>('/servers'))
const { data: nodes } = useLoad(() => api.get<NodeLine[]>('/nodes'))
const adding = ref(false)
const node = (s: Server) => nodes.value?.find((n) => n.server_id === s.id && n.state !== 'revoked')
const used = (whole: number, free: number) => (whole ? `${Math.round(((whole - free) / whole) * 100)} %` : '–')

// Filters live in the address, so "back" and bookmarks keep them.
const field = (name: keyof Filters, fallback = '') =>
  computed({
    get: () => String(route.query[name] ?? fallback),
    set: (v) => void router.replace({ query: { ...route.query, [name]: v === fallback ? undefined : v } }),
  })
const q = field('q')
const status = field('status', 'live')
const provider = field('provider')
const tag = field('tag')
const rows = computed(() => filterServers(data.value?.items ?? [], { q: q.value, status: status.value, provider: provider.value, tag: tag.value }))
const providers = computed(() => [...new Set(data.value?.items.flatMap((s) => s.provider?.name ?? []))].sort())
const tags = computed(() => [...new Set(data.value?.items.flatMap((s) => [...s.role_tags, ...s.route_tags]))].sort())
const filtered = computed(() => Object.keys(route.query).length > 0)

// Servers without a due date go last in either direction.
const byDue = (a: Server, b: Server) => (a.contract?.days_left ?? 1e9) - (b.contract?.days_left ?? 1e9)
const byCost = (a: Server, b: Server) => Number(a.contract?.monthly_cost ?? -1) - Number(b.contract?.monthly_cost ?? -1)
const open = (s: Server) => router.push(`/servers/${s.id}`)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1>{{ t('nav.servers') }}</h1>
      <el-button type="primary" @click="adding = true">{{ t('servers.add') }}</el-button>
    </div>
    <LoadGate :data="data" :failed="failed" @retry="reload">
      <div class="filters">
        <el-input v-model="q" :prefix-icon="Search" clearable :placeholder="t('servers.search')" :aria-label="t('servers.search')" />
        <el-select v-model="status" :aria-label="t('servers.status')">
          <el-option value="live" :label="t('servers.onlyLive')" /><el-option value="all" :label="t('servers.allStatus')" />
          <el-option v-for="s in STATUSES" :key="s" :value="s" :label="t(`status.${s}`)" />
        </el-select>
        <el-select v-model="provider" :empty-values="[null, undefined]" filterable default-first-option :aria-label="t('servers.provider')">
          <el-option value="" :label="t('servers.allProviders')" /><el-option v-for="p in providers" :key="p" :value="p" :label="p" />
        </el-select>
        <el-select v-model="tag" :empty-values="[null, undefined]" filterable default-first-option :aria-label="t('servers.tags')">
          <el-option value="" :label="t('servers.allTags')" /><el-option v-for="x in tags" :key="x" :value="x" :label="x" />
        </el-select>
      </div>
      <section class="panel">
        <header>
          <span class="muted">{{ t('servers.count', rows.length) }}</span>
          <el-button v-if="filtered" text size="small" @click="router.replace({ query: {} })">{{ t('servers.clear') }}</el-button>
        </header>
        <el-table :data="rows" row-key="id" row-class-name="clickable" :empty-text="t('servers.none')" :default-sort="{ prop: 'due', order: 'ascending' }" @row-click="open">
          <el-table-column :label="t('servers.alias')" min-width="145" fixed>
            <template #default="{ row }">
              <router-link :to="`/servers/${row.id}`" @click.stop><strong>{{ row.alias }}</strong></router-link>
              <div v-if="row.status !== 'active'" class="small"><StatusTag :status="row.status" /></div>
            </template>
          </el-table-column>
          <el-table-column prop="due" :label="t('servers.nextDue')" width="145" sortable :sort-method="byDue">
            <template #default="{ row }"><DueText :date="row.contract?.next_due_on ?? null" :days="row.contract?.days_left ?? null" :quiet="row.contract?.cancel_at_period_end" /></template>
          </el-table-column>
          <el-table-column prop="cost" :label="t('servers.monthly')" width="130" align="right" sortable :sort-method="byCost">
            <template #default="{ row }"><span class="num">{{ money(row.contract?.monthly_cost ?? null, data!.currency, locale) }}</span></template>
          </el-table-column>
          <el-table-column :label="t('servers.provider')" min-width="150">
            <template #default="{ row }">{{ row.provider?.name ?? '–' }}<div class="muted small">{{ place(row as Server) }}</div></template>
          </el-table-column>
          <el-table-column :label="t('servers.ip')" min-width="140"><template #default="{ row }"><span class="mono">{{ row.ips[0]?.ip ?? '–' }}</span></template></el-table-column>
          <el-table-column :label="t('use.now')" min-width="150">
            <template #default="{ row }">
              <template v-for="n in [node(row as Server)]" :key="row.id">
                <span v-if="n?.state === 'online' && n.load" class="num small">CPU {{ n.load.cpu ?? '–' }} %<br />{{ t('use.memory') }} {{ used(n.load.memory, n.load.memory_free) }}<br />{{ t('use.disk') }} {{ used(n.load.disk, n.load.disk_free) }}</span>
                <span v-else class="muted small">{{ n ? t(`node.states.${n.state}`) : '–' }}</span>
              </template>
            </template>
          </el-table-column>
          <el-table-column :label="t('servers.specs')" min-width="178"><template #default="{ row }"><span class="num">{{ specs(row as Server) || '–' }}</span></template></el-table-column>
          <el-table-column :label="t('servers.tags')" min-width="120">
            <template #default="{ row }"><span class="muted small">{{ [...row.role_tags, ...row.route_tags].join(', ') }}</span></template>
          </el-table-column>
        </el-table>
      </section>
    </LoadGate>
    <ServerForm v-model="adding" :server="null" @saved="(id) => router.push(`/servers/${id}`)" />
  </div>
</template>

<style scoped>
.filters { display: grid; grid-template-columns: minmax(220px, 2fr) repeat(3, minmax(130px, 1fr)); gap: 12px; }
:deep(.clickable) { cursor: pointer; }
@media (max-width: 760px) {
  .filters { grid-template-columns: 1fr 1fr; }
  .filters > :first-child { grid-column: 1 / -1; }
}
</style>
