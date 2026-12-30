<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

/** "2027-01-07 · in 14 days", with weight and colour only when it needs attention. */
const props = defineProps<{ date: string | null; days: number | null; note?: string; quiet?: boolean; urgent?: boolean }>()
const { t } = useI18n()
const text = computed(() => {
  if (props.days === null) return ''
  return props.days < 0 ? t('due.overdue', -props.days) : t('due.in', props.days)
})
const level = computed(() => (props.urgent ? 'late' : props.days === null || props.note || props.quiet ? '' : props.days < 0 ? 'late' : props.days <= 3 ? 'near' : ''))
</script>

<template>
  <span v-if="date" class="due num">
    {{ date }}
    <small :class="level">{{ text }}<template v-if="note"> · {{ note }}</template></small>
  </span>
  <span v-else class="muted">{{ t('due.noDate') }}</span>
</template>

<style scoped>
.due { display: inline-flex; flex-direction: column; line-height: 1.4; white-space: nowrap; }
small { font-size: 12px; color: var(--ink-2); }
.late { color: var(--critical); font-weight: 650; }
.near { color: var(--serious); font-weight: 650; }
</style>
