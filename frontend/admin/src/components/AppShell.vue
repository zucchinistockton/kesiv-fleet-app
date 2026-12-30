<script setup lang="ts">
import { markRaw, ref, watch } from 'vue'
import { DataLine, Document, Menu, Monitor, OfficeBuilding, Setting, Upload, Warning } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { session } from '../session'
import { useAction } from '../ui'
import LanguageSwitch from './LanguageSwitch.vue'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const { run } = useAction()
const open = ref(false)
watch(() => route.fullPath, () => (open.value = false))

const links = [
  { name: 'dashboard', to: '/', icon: markRaw(DataLine) },
  { name: 'servers', to: '/servers', icon: markRaw(Monitor) },
  { name: 'providers', to: '/providers', icon: markRaw(OfficeBuilding) },
  { name: 'abuse', to: '/security', icon: markRaw(Warning) },
  { name: 'import', to: '/import', icon: markRaw(Upload) },
  { name: 'audit', to: '/audit', icon: markRaw(Document) },
  { name: 'settings', to: '/settings', icon: markRaw(Setting) },
]
const isCurrent = (to: string) => (to === '/' ? route.path === '/' : route.path.startsWith(to))

const signOut = () =>
  run(async () => {
    await api.post('/auth/logout')
    session.signedIn = false
    await router.push({ name: 'login' })
  })
</script>

<template>
  <div class="shell">
    <aside :class="{ open }">
      <div class="brand">
        <img src="/favicon.svg" alt="" width="24" height="24" />{{ t('app.name') }}
      </div>
      <nav :aria-label="t('nav.menu')">
        <router-link v-for="l in links" :key="l.name" :to="l.to" :class="{ current: isCurrent(l.to) }" :aria-current="isCurrent(l.to) ? 'page' : undefined">
          <el-icon :size="17"><component :is="l.icon" /></el-icon>{{ t(`nav.${l.name}`) }}
        </router-link>
      </nav>
      <footer>
        <LanguageSwitch />
        <div class="who" :title="session.email">{{ session.email }}</div>
        <el-button size="small" @click="signOut">{{ t('nav.signOut') }}</el-button>
      </footer>
    </aside>
    <button v-if="open" class="scrim" :aria-label="t('common.close')" @click="open = false" />
    <div class="main">
      <div class="bar">
        <el-button text :icon="Menu" :aria-expanded="open" @click="open = !open">{{ t('nav.menu') }}</el-button>
      </div>
      <main><router-view /></main>
    </div>
  </div>
</template>

<style scoped>
.shell { display: grid; grid-template-columns: 216px minmax(0, 1fr); min-height: 100vh; }
aside {
  position: sticky; top: 0; height: 100vh; display: flex; flex-direction: column; gap: 12px; padding: 16px 12px;
  background: var(--surface); border-right: 1px solid var(--line);
}
.brand { display: flex; align-items: center; gap: 10px; padding: 0 8px 8px; font-weight: 650; font-size: 16px; }
nav { display: grid; gap: 2px; }
nav a { display: flex; align-items: center; gap: 10px; min-height: 38px; padding: 0 10px; border-radius: 6px; color: var(--ink); }
nav a:hover { background: var(--bg); text-decoration: none; }
nav a.current { background: var(--el-color-primary-light-9); color: var(--el-color-primary); font-weight: 600; }
footer { margin-top: auto; display: grid; gap: 10px; padding: 0 8px; justify-items: start; }
.who { max-width: 100%; color: var(--ink-2); font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bar { display: none; }
main { max-width: 1320px; margin: 0 auto; padding: 24px; }
@media (max-width: 860px) {
  .shell { grid-template-columns: minmax(0, 1fr); }
  aside { position: fixed; z-index: 30; width: 248px; transform: translateX(-100%); visibility: hidden; transition: transform 0.18s ease, visibility 0.18s; }
  aside.open { transform: none; visibility: visible; }
  nav a { min-height: 44px; }
  .scrim { position: fixed; inset: 0; z-index: 20; border: 0; background: rgb(0 0 0 / 0.4); }
  .bar { display: block; position: sticky; top: 0; z-index: 10; padding: 4px 8px; background: var(--surface); border-bottom: 1px solid var(--line); }
  main { padding: 16px 12px; }
}
</style>
