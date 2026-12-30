<script setup lang="ts">
import { useI18n } from 'vue-i18n'

/** First load shows a skeleton, a failure says why; later reloads leave the page in place. */
defineProps<{ data: unknown; failed: string }>()
defineEmits<{ retry: [] }>()
const { t } = useI18n()
</script>

<template>
  <section v-if="failed" class="panel failed" role="alert">
    <h2>{{ t('common.loadFailed') }}</h2>
    <p class="muted">{{ failed }}</p>
    <el-button @click="$emit('retry')">{{ t('common.retry') }}</el-button>
  </section>
  <el-skeleton v-else-if="data === null" :rows="8" animated />
  <slot v-else />
</template>

<style scoped>
.failed { padding: 24px; display: grid; gap: 10px; justify-items: start; }
</style>
