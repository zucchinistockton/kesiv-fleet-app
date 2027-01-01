<script setup lang="ts">
import { computed } from 'vue'
import type { AuditEntry } from '../types'

/** "city: – → Los Angeles", one line per field that changed; empty fields of a new record are left out. */
const props = defineProps<{ entry: Pick<AuditEntry, 'before' | 'after'> }>()
const show = (v: unknown) => (v === null || v === undefined || v === '' ? '–' : typeof v === 'object' ? JSON.stringify(v) : String(v))
const lines = computed(() => {
  const { before, after } = props.entry
  return Object.keys({ ...before, ...after })
    .map((k) => ({ k, from: before ? show(before[k]) : null, to: after ? show(after[k]) : null }))
    .filter((l) => l.from !== l.to && (l.from ?? '–') + (l.to ?? '–') !== '––')
})
</script>

<template>
  <ul v-if="lines.length">
    <li v-for="l in lines" :key="l.k">
      <span class="muted">{{ l.k }}:</span> <template v-if="l.from !== null">{{ l.from }}</template><template v-if="l.from !== null && l.to !== null"> → </template><template v-if="l.to !== null">{{ l.to }}</template>
    </li>
  </ul>
</template>

<style scoped>
ul { list-style: none; margin: 0; padding: 0; font-size: 13px; overflow-wrap: anywhere; }
</style>
