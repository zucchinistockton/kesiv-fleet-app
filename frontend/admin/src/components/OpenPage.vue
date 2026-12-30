<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import LanguageSwitch from './LanguageSwitch.vue'

/** Frame of the pages outside the console: sign-in and setup. */
defineProps<{ title: string; wide?: boolean }>()
const { t } = useI18n()
</script>

<template>
  <div class="open">
    <header><span><img src="/favicon.svg" alt="" width="24" height="24" />{{ t('app.name') }}</span><LanguageSwitch /></header>
    <main class="panel" :class="{ wide }"><h1>{{ title }}</h1><slot /></main>
  </div>
</template>

<style scoped>
.open { min-height: 100vh; display: grid; grid-template-rows: auto 1fr; padding: 16px; }
header { display: flex; justify-content: space-between; align-items: center; max-width: 960px; width: 100%; margin: 0 auto; }
header span { display: flex; align-items: center; gap: 10px; font-weight: 650; font-size: 16px; }
main { width: min(400px, 100%); margin: 6vh auto auto; padding: 28px; }
main.wide { width: min(620px, 100%); }
h1 { margin-bottom: 20px; }
@media (max-width: 640px) { main { padding: 20px 16px; } }
</style>
