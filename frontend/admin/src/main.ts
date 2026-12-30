import { createApp } from 'vue'
import 'element-plus/theme-chalk/base.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles.css'
import App from './App.vue'
import { connect } from './api'
import { i18n } from './i18n'
import { router } from './router'
import { session } from './session'
import { askStepUp } from './stepup'

const dark = matchMedia('(prefers-color-scheme: dark)')
const applyTheme = () => document.documentElement.classList.toggle('dark', dark.matches)
dark.addEventListener('change', applyTheme)
applyTheme()

connect({
  stepUp: askStepUp,
  signedOut() {
    session.signedIn = false
    const next = router.currentRoute.value
    if (!next.meta.open) router.push({ name: 'login', query: { next: next.fullPath } })
  },
})
createApp(App).use(i18n).use(router).mount('#app')
