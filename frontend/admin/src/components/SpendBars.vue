<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { money, percent, topParts } from '../format'
import { locale } from '../i18n'
import type { Spend } from '../types'

/** Ranked bars in one hue. A real table underneath, so every value is readable without hovering. */
const props = defineProps<{ title: string; parts: Spend[]; total: string; currency: string; unnamed: string }>()
const { t } = useI18n()
const rows = computed(() => {
  const { shown, rest } = topParts(props.parts, 7)
  const list = shown.map((p) => ({ name: p.name || props.unnamed, value: Number(p.monthly) }))
  if (rest.length) list.push({ name: t('dashboard.other', { n: rest.length }), value: rest.reduce((sum, p) => sum + Number(p.monthly), 0) })
  const max = Math.max(...list.map((r) => r.value))
  return list.map((r) => ({
    ...r,
    width: `${(r.value / max) * 100}%`,
    amount: money(r.value, props.currency, locale.value),
    share: t('dashboard.share', { percent: percent(r.value, Number(props.total), locale.value) }),
  }))
})
</script>

<template>
  <section class="panel">
    <header><h2>{{ title }}</h2></header>
    <p v-if="!rows.length" class="empty">{{ t('dashboard.noCost') }}</p>
    <table v-else class="body">
      <tbody>
        <el-tooltip v-for="r in rows" :key="r.name" placement="top" :show-after="150">
          <template #content><strong>{{ r.amount }}</strong> {{ r.name }}, {{ r.share }}</template>
          <tr tabindex="0">
            <th scope="row" :title="r.name">{{ r.name }}</th>
            <td><div class="track"><i :style="{ width: r.width }" /><span class="num">{{ r.amount }}</span></div></td>
          </tr>
        </el-tooltip>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
table { width: 100%; border-collapse: collapse; table-layout: fixed; display: table; }
.panel > table.body { padding: 0; margin: 8px 0; }
th { width: 36%; padding: 5px 12px 5px 16px; text-align: left; font-weight: 400; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
td { padding: 5px 16px 5px 0; }
.track { display: flex; align-items: center; gap: 8px; padding-right: 76px; }
i { flex: none; min-width: 2px; height: 14px; border-radius: 0 4px 4px 0; background: var(--series); }
span { flex: none; font-size: 13px; }
tr:hover i, tr:focus-visible i { filter: brightness(1.12); }
</style>
