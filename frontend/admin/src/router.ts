import { createRouter, createWebHistory } from 'vue-router'
import { loadSession, session } from './session'

export const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: (_to, _from, saved) => saved ?? { top: 0 },
  routes: [
    { path: '/login', name: 'login', component: () => import('./pages/LoginPage.vue'), meta: { open: true } },
    { path: '/setup', name: 'setup', component: () => import('./pages/SetupPage.vue'), meta: { open: true } },
    {
      path: '/',
      component: () => import('./components/AppShell.vue'),
      children: [
        { path: '', name: 'dashboard', component: () => import('./pages/DashboardPage.vue') },
        { path: 'servers', name: 'servers', component: () => import('./pages/ServersPage.vue') },
        { path: 'servers/:id', name: 'server', component: () => import('./pages/ServerPage.vue'), props: true },
        { path: 'servers/:id/containers/:name', name: 'instance', component: () => import('./pages/InstancePage.vue'), props: true },
        { path: 'providers', name: 'providers', component: () => import('./pages/ProvidersPage.vue') },
        { path: 'security', name: 'abuse', component: () => import('./pages/AbusePage.vue') },
        { path: 'import', name: 'import', component: () => import('./pages/ImportPage.vue') },
        { path: 'audit', name: 'audit', component: () => import('./pages/AuditPage.vue') },
        { path: 'settings', name: 'settings', component: () => import('./pages/SettingsPage.vue') },
      ],
    },
    { path: '/:rest(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  if (!session.known) await loadSession().catch(() => {})
  if (!to.meta.open && !session.signedIn) return { name: 'login', query: { next: to.fullPath } }
  if (to.name === 'login' && session.signedIn) return { name: 'dashboard' }
  return true
})
