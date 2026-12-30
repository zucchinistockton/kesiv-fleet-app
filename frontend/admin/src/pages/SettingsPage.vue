<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import LoadGate from '../components/LoadGate.vue'
import { session, SETUP_COMMAND } from '../session'
import type { Prefs } from '../types'
import { toast, useAction, useLoad } from '../ui'

interface Settings { prefs: Prefs; telegram_connected: boolean; currencies: string[] }

const { t } = useI18n()
const { busy, run } = useAction()
const { data, failed, reload } = useLoad(() => api.get<Settings>('/settings'))
const zones = Intl.supportedValuesOf('timeZone').concat('UTC')
const token = ref('')
const chats = ref<{ id: string; name: string }[]>([])
const passwords = reactive({ current_password: '', new_password: '' })

const save = () =>
  run(async () => {
    await api.put('/settings', data.value!.prefs)
    toast(t('common.saved'))
    await reload()
  })
const setToken = (value: string | null) =>
  run(async () => {
    await api.put('/settings/telegram-token', { token: value })
    token.value = ''
    toast(t('common.saved'))
    await reload()
  })
const findChats = () =>
  run(async () => {
    chats.value = await api.post<typeof chats.value>('/settings/telegram-chats')
    if (!chats.value.length) ElMessage({ type: 'warning', message: t('settings.noChats') })
    else if (!data.value!.prefs.telegram_chat_id) {
      data.value!.prefs.telegram_chat_id = chats.value[0]!.id
      await api.put('/settings', data.value!.prefs)
      toast(t('common.saved'))
    }
  })
const test = () =>
  run(async () => {
    await api.put('/settings', data.value!.prefs) // test what is on screen
    await api.post('/settings/telegram-test')
    toast(t('settings.testSent'))
  })
const changePassword = () =>
  run(async () => {
    await api.post('/auth/password', passwords)
    Object.assign(passwords, { current_password: '', new_password: '' })
    toast(t('settings.changed'))
  })
const numbers = (values: (string | number)[]) => [...new Set(values.map(Number).filter((n) => Number.isInteger(n) && n >= 0 && n <= 365))].sort((a, b) => b - a)
</script>

<template>
  <div class="page narrow">
    <h1>{{ t('nav.settings') }}</h1>
    <LoadGate :data="data" :failed="failed" @retry="reload">
      <template v-if="data">
        <section class="panel">
          <header><h2>{{ t('settings.reminders') }}</h2></header>
          <el-form label-position="top" class="body" @submit.prevent="save">
            <div class="form-grid">
              <el-form-item :label="t('settings.days')">
                <el-select :model-value="data.prefs.reminder_days" multiple filterable allow-create default-first-option @update:model-value="data.prefs.reminder_days = numbers($event)">
                  <el-option v-for="n in [30, 14, 7, 3, 1, 0]" :key="n" :value="n" :label="String(n)" />
                </el-select>
                <p class="hint">{{ t('settings.daysHint') }}</p>
              </el-form-item>
              <el-form-item :label="t('settings.hour')">
                <el-select v-model="data.prefs.reminder_hour"><el-option v-for="h in 24" :key="h" :value="h - 1" :label="`${String(h - 1).padStart(2, '0')}:00`" /></el-select>
              </el-form-item>
              <el-form-item class="wide"><el-switch v-model="data.prefs.overdue_daily" :active-text="t('settings.overdue')" /></el-form-item>
              <el-form-item :label="t('settings.timezone')">
                <el-select v-model="data.prefs.timezone" filterable default-first-option><el-option v-for="z in zones" :key="z" :value="z" :label="z" /></el-select>
                <p class="hint">{{ t('settings.timezoneHint') }}</p>
              </el-form-item>
              <el-form-item :label="t('settings.currency')">
                <el-select v-model="data.prefs.report_currency" filterable default-first-option><el-option v-for="c in data.currencies" :key="c" :value="c" :label="c" /></el-select>
              </el-form-item>
            </div>
            <el-button type="primary" native-type="submit" :loading="busy" :disabled="!data.prefs.reminder_days.length">{{ t('common.save') }}</el-button>
          </el-form>
        </section>

        <section class="panel">
          <header><h2>{{ t('settings.telegram') }}</h2><span class="small" :class="data.telegram_connected ? 'on' : 'muted'">{{ data.telegram_connected ? t('settings.telegramOn') : '' }}</span></header>
          <div class="body stack">
            <template v-if="!data.telegram_connected">
              <p>{{ t('settings.telegramOff') }}</p>
              <i18n-t keypath="settings.telegramSteps" tag="p" class="muted" scope="global">
                <template #bot><a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">@BotFather</a></template>
              </i18n-t>
              <form class="inline" @submit.prevent="setToken(token)">
                <el-input v-model="token" class="mono" type="password" autocomplete="off" :placeholder="t('settings.token')" :aria-label="t('settings.token')" />
                <el-button type="primary" native-type="submit" :loading="busy" :disabled="!token.trim()">{{ t('settings.connect') }}</el-button>
              </form>
            </template>
            <el-form v-else label-position="top" @submit.prevent="test">
              <div class="form-grid">
                <el-form-item :label="t('settings.chat')">
                  <el-select v-model="data.prefs.telegram_chat_id" filterable allow-create default-first-option clearable :value-on-clear="null">
                    <el-option v-for="c in chats" :key="c.id" :value="c.id" :label="`${c.name} (${c.id})`" />
                  </el-select>
                </el-form-item>
                <el-form-item :label="t('settings.language')">
                  <el-select v-model="data.prefs.language"><el-option value="en" label="English" /><el-option value="zh-CN" :label="'\u4e2d\u6587'" /></el-select>
                </el-form-item>
              </div>
              <div class="row">
                <el-button type="primary" native-type="submit" :loading="busy" :disabled="!data.prefs.telegram_chat_id">{{ t('settings.test') }}</el-button>
                <el-button :disabled="busy" @click="findChats">{{ t('settings.findChats') }}</el-button>
                <el-button text type="danger" :disabled="busy" @click="setToken(null)">{{ t('settings.disconnect') }}</el-button>
              </div>
            </el-form>
          </div>
        </section>

        <section class="panel">
          <header><h2>{{ t('settings.security') }}</h2><span class="muted small">{{ t('settings.codesLeft', session.codesLeft) }}</span></header>
          <el-form label-position="top" class="body stack" @submit.prevent="changePassword">
            <input type="text" name="username" autocomplete="username" :value="session.email" hidden />
            <div class="form-grid">
              <el-form-item :label="t('settings.current')"><el-input v-model="passwords.current_password" type="password" autocomplete="current-password" show-password /></el-form-item>
              <el-form-item :label="t('settings.new')">
                <el-input v-model="passwords.new_password" type="password" autocomplete="new-password" show-password /><p class="hint">{{ t('setup.passwordHint') }}</p>
              </el-form-item>
            </div>
            <div><el-button native-type="submit" :loading="busy" :disabled="!passwords.current_password || passwords.new_password.length < 12">{{ t('settings.change') }}</el-button></div>
            <div><p class="muted small" style="margin-bottom: 8px">{{ t('settings.reset') }}</p><code class="block">{{ SETUP_COMMAND }} --reset</code></div>
          </el-form>
        </section>
      </template>
    </LoadGate>
  </div>
</template>

<style scoped>
.narrow { max-width: 760px; }
.stack { display: grid; gap: 14px; }
.form-grid { grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); }
.inline { display: flex; gap: 8px; }
.on { color: var(--good); font-weight: 650; }
</style>
