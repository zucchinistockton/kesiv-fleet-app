<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { api } from '../api'
import OpenPage from '../components/OpenPage.vue'
import { locale } from '../i18n'
import { loadSession, SETUP_COMMAND } from '../session'
import { copy, errorText, useAction } from '../ui'

interface Begin { totp_secret: string; qr: string; is_reset: boolean; email: string | null }
interface Kept { recovery_codes: string[]; recovery_key: string }

const { t } = useI18n()
const router = useRouter()
const { busy, run } = useAction()
const token = location.hash.slice(1)
const begin = ref<Begin | null>(null)
const kept = ref<Kept | null>(null)
const problem = ref('')
const saved = ref(false)
const form = reactive({ email: '', password: '', code: '' })

onMounted(async () => {
  if (!token) return
  // The link works once; keep it out of the address bar and the history.
  history.replaceState(history.state, '', '/setup')
  try {
    begin.value = await api.post<Begin>('/setup/begin', { token })
    form.email = begin.value.email ?? ''
  } catch (e) {
    problem.value = errorText(e)
  }
})

const finish = () =>
  run(async () => {
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
    try {
      kept.value = await api.post<Kept>('/setup/finish', { ...form, token, timezone, language: locale.value })
      form.password = ''
    } finally {
      form.code = ''
    }
  })

function download() {
  if (!kept.value) return
  const lines = [
    'Kesiv Fleet', `${location.origin}  ${form.email}`, '',
    `${t('setup.recoveryKey')} (age)`, kept.value.recovery_key, '', t('setup.recoveryCodes'), ...kept.value.recovery_codes, '',
  ]
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/plain' }))
  link.download = 'kesiv-fleet-recovery.txt'
  link.click()
  URL.revokeObjectURL(link.href)
}

const open = () =>
  run(async () => {
    kept.value = null
    await loadSession()
    await router.replace('/')
  })
</script>

<template>
  <OpenPage :title="kept ? t('setup.keepTitle') : begin?.is_reset ? t('setup.resetTitle') : t('setup.title')" wide>
    <div v-if="kept" class="stack">
      <p>{{ t('setup.keepNote') }}</p>
      <section>
        <h2>{{ t('setup.recoveryKey') }}</h2>
        <p class="muted small">{{ t('setup.recoveryKeyNote') }}</p>
        <code class="block">{{ kept.recovery_key }}</code>
      </section>
      <section>
        <h2>{{ t('setup.recoveryCodes') }}</h2>
        <p class="muted small">{{ t('setup.recoveryCodesNote') }}</p>
        <code class="block codes"><span v-for="c in kept.recovery_codes" :key="c">{{ c }}</span></code>
      </section>
      <div class="row">
        <el-button @click="download">{{ t('setup.download') }}</el-button>
        <el-button @click="copy([kept.recovery_key, ...kept.recovery_codes].join('\n'))">{{ t('common.copy') }}</el-button>
      </div>
      <el-checkbox v-model="saved">{{ t('setup.confirmSaved') }}</el-checkbox>
      <el-button type="primary" size="large" :disabled="!saved" :loading="busy" @click="open">{{ t('setup.continue') }}</el-button>
    </div>

    <div v-else-if="!token || problem" class="stack">
      <p>{{ problem || t('setup.noToken') }}</p>
      <code class="block">{{ SETUP_COMMAND }}</code>
    </div>

    <el-form v-else-if="begin" label-position="top" size="large" class="stack" @submit.prevent="finish">
      <el-alert v-if="begin.is_reset" type="warning" :closable="false" :title="t('setup.resetNote')" />
      <div class="scan">
        <img :src="begin.qr" alt="" width="176" height="176" />
        <div>
          <h2>{{ t('setup.scan') }}</h2>
          <p class="muted small">{{ t('setup.manual') }}</p>
          <code class="block">{{ begin.totp_secret }}</code>
        </div>
      </div>
      <div>
        <el-form-item :label="t('setup.code')"><el-input v-model="form.code" class="mono" autocomplete="one-time-code" inputmode="numeric" maxlength="7" /></el-form-item>
        <el-form-item :label="t('login.email')"><el-input v-model="form.email" type="email" autocomplete="username" /></el-form-item>
        <el-form-item :label="t('setup.password')">
          <el-input v-model="form.password" type="password" autocomplete="new-password" show-password /><p class="hint">{{ t('setup.passwordHint') }}</p>
        </el-form-item>
        <el-button type="primary" native-type="submit" style="width: 100%" :loading="busy" :disabled="form.code.trim().length < 6 || form.password.length < 12 || !form.email.includes('@')">
          {{ begin.is_reset ? t('setup.resetSubmit') : t('setup.submit') }}
        </el-button>
      </div>
    </el-form>
  </OpenPage>
</template>

<style scoped>
.stack { display: grid; gap: 20px; }
section { display: grid; gap: 6px; }
.scan { display: flex; flex-wrap: wrap; gap: 20px; align-items: center; }
.scan > div { flex: 1 1 220px; display: grid; gap: 6px; }
img { background: #fff; border-radius: 8px; }
.codes { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 4px 16px; }
</style>
