<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { Status } from '../types'

defineProps<{ status: Status }>()
const { t } = useI18n()
</script>

<template>
  <span class="status" :data-status="status"><i aria-hidden="true" />{{ t(`status.${status}`) }}</span>
</template>

<style scoped>
.status { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
/* The word carries the meaning; the shape tells live from gone without relying on colour. */
i { width: 8px; height: 8px; border-radius: 50%; background: var(--good); }
[data-status='cancelling'] i { background: var(--warn); }
[data-status='suspended'] i { background: var(--critical); }
[data-status='cancelled'] i, [data-status='expired'] i, [data-status='lost'] i { background: none; border: 2px solid var(--ink-2); }
</style>
