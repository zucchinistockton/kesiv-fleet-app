<script setup lang="ts">
import { reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import OpenPage from '../components/OpenPage.vue'
import { loadSession, session, SETUP_COMMAND } from '../session'
import { useAction } from '../ui'

const { t } = useI18n()
const { busy, run } = useAction()
const route = useRoute()
const router = useRouter()
const form = reactive({ email: '', password: '', code: '' })

const submit = () =>
  run(async () => {
    try {
      await api.post('/auth/login', form)
    } finally {
      form.code = ''
    }
    await loadSession()
    // Only paths inside the console: "//host" would leave it.
    const next = String(route.query.next ?? '/')
    await router.replace(/^\/(?!\/)/.test(next) ? next : '/')
  })
</script>

<template>
  <OpenPage :title="t('login.title')">
    <template v-if="session.needsSetup">
      <p style="margin-bottom: 12px">{{ t('login.needsSetup') }}</p>
      <code class="block">{{ SETUP_COMMAND }}</code>
    </template>
    <el-form v-else label-position="top" size="large" @submit.prevent="submit">
      <el-form-item :label="t('login.email')"><el-input v-model="form.email" name="email" type="email" autocomplete="username" autofocus /></el-form-item>
      <el-form-item :label="t('login.password')"><el-input v-model="form.password" name="password" type="password" autocomplete="current-password" show-password /></el-form-item>
      <el-form-item :label="t('login.code')">
        <el-input v-model="form.code" name="code" class="mono" autocomplete="one-time-code" maxlength="20" /><p class="hint">{{ t('login.codeHint') }}</p>
      </el-form-item>
      <el-button type="primary" native-type="submit" style="width: 100%" :loading="busy" :disabled="!form.email || !form.password || form.code.trim().length < 6">
        {{ t('login.submit') }}
      </el-button>
      <details>
        <summary class="muted small">{{ t('login.lost') }}</summary>
        <code class="block">{{ SETUP_COMMAND }} --reset</code>
      </details>
    </el-form>
  </OpenPage>
</template>

<style scoped>
details { margin-top: 20px; }
summary { cursor: pointer; margin-bottom: 8px; }
</style>
