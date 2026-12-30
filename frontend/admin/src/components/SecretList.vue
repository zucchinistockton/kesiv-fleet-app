<script setup lang="ts">
import { onBeforeUnmount, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { day, randomPassword } from '../format'
import { locale } from '../i18n'
import { SECRET_KINDS, type SecretInfo } from '../types'
import { confirm, copy, toast, useAction } from '../ui'

/** Vault entries of one server or account. A value lives in this component for 30 s at most. */
const props = defineProps<{ secrets: SecretInfo[]; owner: 'servers' | 'accounts'; ownerId: string; elsewhere: string | null }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const { busy, run } = useAction()

const SHOW_SECONDS = 30
const shown = reactive({ id: '', value: '', left: 0 })
let timer: number | undefined
function hide() {
  clearInterval(timer)
  Object.assign(shown, { id: '', value: '', left: 0 })
}
onBeforeUnmount(hide)

const read = (id: string, purpose: 'show' | 'copy') =>
  api.post<{ value: string }>(`/secrets/${id}/reveal`, { purpose }).then((r) => r.value)

const show = (id: string) =>
  run(async () => {
    const value = await read(id, 'show')
    hide()
    Object.assign(shown, { id, value, left: SHOW_SECONDS })
    timer = window.setInterval(() => --shown.left <= 0 && hide(), 1000)
  })
const copyValue = (id: string) => run(async () => copy(await read(id, 'copy')))

async function remove(s: SecretInfo) {
  if (!(await confirm(t('common.confirmDelete', { name: s.label }), t('common.delete'), t('common.delete'), true))) return
  await run(async () => {
    await api.delete(`/secrets/${s.id}`)
    toast(t('common.deleted'))
    emit('changed')
  })
}

const dialog = ref(false)
const replacing = ref<SecretInfo | null>(null)
const form = reactive({ label: '', kind: 'password' as SecretInfo['kind'], value: '' })
function edit(target: SecretInfo | null) {
  replacing.value = target
  Object.assign(form, { label: target?.label ?? (props.owner === 'servers' ? 'root password' : 'password'), kind: target?.kind ?? 'password', value: '' })
  dialog.value = true
}
const save = () =>
  run(async () => {
    if (replacing.value) await api.post(`/secrets/${replacing.value.id}/rotate`, { value: form.value })
    else await api.post(`/${props.owner}/${props.ownerId}/secrets`, form)
    dialog.value = false
    hide()
    toast(t('common.saved'))
    emit('changed')
  })
</script>

<template>
  <div>
    <ul v-if="secrets.length" class="items">
      <li v-for="s in secrets" :key="s.id">
        <div class="line">
          <div>
            <strong>{{ s.label }}</strong>
            <div class="muted small">{{ t(`secrets.kinds.${s.kind}`) }} · {{ t('secrets.changed', { date: day(s.changed_at, locale) }) }}</div>
          </div>
          <div class="row">
            <el-button v-if="shown.id === s.id" size="small" @click="hide">{{ t('secrets.hide', { s: shown.left }) }}</el-button>
            <el-button v-else size="small" :disabled="busy" @click="show(s.id)">{{ t('secrets.show') }}</el-button>
            <el-button size="small" :disabled="busy" @click="copyValue(s.id)">{{ t('common.copy') }}</el-button>
            <el-button size="small" :disabled="busy" @click="edit(s)">{{ t('secrets.rotate') }}</el-button>
            <el-button size="small" text type="danger" :disabled="busy" @click="remove(s)">{{ t('common.delete') }}</el-button>
          </div>
        </div>
        <code v-if="shown.id === s.id" class="block pre value">{{ shown.value }}</code>
      </li>
    </ul>
    <p v-else class="empty">{{ t('secrets.empty') }}</p>
    <div class="foot">
      <el-button size="small" @click="edit(null)">{{ t('secrets.add') }}</el-button>
      <span v-if="elsewhere" class="muted small">{{ t('secrets.elsewhere', { ref: elsewhere }) }}</span>
    </div>

    <el-dialog v-model="dialog" :title="replacing ? t('secrets.rotateTitle', { name: replacing.label }) : t('secrets.add')" width="480" append-to-body destroy-on-close>
      <el-form label-position="top" autocomplete="off" @submit.prevent="save">
        <p class="muted" style="margin-bottom: 16px">{{ replacing ? t('secrets.rotateNote') : t('secrets.addNote') }}</p>
        <div v-if="!replacing" class="form-grid">
          <el-form-item :label="t('secrets.label')" required><el-input v-model="form.label" maxlength="64" /></el-form-item>
          <el-form-item :label="t('secrets.kind')">
            <el-select v-model="form.kind"><el-option v-for="k in SECRET_KINDS" :key="k" :value="k" :label="t(`secrets.kinds.${k}`)" /></el-select>
          </el-form-item>
        </div>
        <el-form-item :label="t('secrets.value')" required>
          <el-input
            v-model="form.value" class="mono" :type="form.kind === 'password' || form.kind === 'api_token' ? 'text' : 'textarea'" :rows="6"
            autocomplete="off" spellcheck="false" data-1p-ignore data-lpignore="true"
          >
            <template v-if="form.kind === 'password'" #append><el-button @click="form.value = randomPassword()">{{ t('secrets.generate') }}</el-button></template>
          </el-input>
        </el-form-item>
        <div class="row" style="justify-content: flex-end">
          <el-button @click="dialog = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!form.value || !form.label.trim()">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>
  </div>
</template>

<style scoped>
.line { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; }
.value { margin-top: 10px; max-height: 240px; overflow: auto; }
.foot { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 12px 16px; border-top: 1px solid var(--line); }
</style>
