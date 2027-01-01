<script setup lang="ts">
/** How full something is: a label, a bar and the numbers. Without a share only the numbers. */
defineProps<{ items: { label: string; share: number | null; text: string }[] }>()
const level = (share: number) => (share >= 95 ? 'critical' : share >= 85 ? 'warn' : 'normal')
</script>

<template>
  <dl class="bars">
    <div v-for="i in items" :key="i.label">
      <dt>{{ i.label }}</dt>
      <dd class="num">{{ i.text }}</dd>
      <div v-if="i.share !== null" class="track" role="meter" :aria-label="i.label" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="Math.min(100, Math.round(i.share))">
        <i :data-level="level(i.share)" :style="{ width: `${Math.min(100, Math.max(1, i.share))}%` }" />
      </div>
    </div>
  </dl>
</template>

<style scoped>
.bars { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 16px 24px; margin: 0; }
.bars > div { display: grid; grid-template-columns: 1fr auto; gap: 4px 8px; align-content: start; }
dt { color: var(--ink-2); }
dd { margin: 0; text-align: right; }
.track { grid-column: 1 / -1; height: 6px; border-radius: 3px; background: var(--line); overflow: hidden; }
.track i { display: block; height: 100%; border-radius: 3px; background: var(--series); }
.track [data-level='warn'] { background: var(--warn); }
.track [data-level='critical'] { background: var(--critical); }
</style>
