<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api, ApiError } from '../api'
import type { Contract } from '../types'
import { confirm, toast, toastError, useAction } from '../ui'

/** Renew, let expire, or change one's mind: the same three actions on every page. */
const props = defineProps<{ id: string; alias: string; contract: Contract; size?: 'small' }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const { busy, run } = useAction()
const open = ref(false)
const form = reactive({ next: '', amount: '', note: '' })

function start() {
  Object.assign(form, { next: props.contract.following_due_on ?? '', amount: props.contract.due_price ?? '', note: '' })
  open.value = true
}

/** Someone (or a second click) changed the contract first: say so and show the current state. */
async function guarded(work: () => Promise<unknown>) {
  try {
    await work()
  } catch (e) {
    if (!(e instanceof ApiError && e.code === 'already_changed')) throw e
    toastError(e)
    open.value = false
  }
  emit('changed')
}

const renew = () =>
  run(() =>
    guarded(async () => {
      await api.post(`/servers/${props.id}/contract/renew`, {
        expected_due_on: props.contract.next_due_on,
        next_due_on: form.next || null,
        amount: form.amount || null,
        note: form.note || null,
      })
      open.value = false
      toast(t('renew.done', { name: props.alias, date: form.next }))
    }),
  )

/** The provider renews by itself: one click says that the charge was seen. */
const confirmCharge = () =>
  run(() =>
    guarded(async () => {
      await api.post(`/servers/${props.id}/contract/renew`, { expected_due_on: props.contract.next_due_on })
      toast(t('renew.done', { name: props.alias, date: props.contract.following_due_on ?? '' }))
    }),
  )

async function letExpire() {
  const text = t('renew.letExpireConfirm', { name: props.alias, date: props.contract.next_due_on ?? '' })
  if (!(await confirm(text, t('renew.letExpire'), t('renew.letExpire')))) return
  await run(() =>
    guarded(async () => {
      await api.post(`/servers/${props.id}/contract/let-expire`)
      toast(t('renew.letExpireDone', { name: props.alias }))
    }),
  )
}

const keep = () =>
  run(() =>
    guarded(async () => {
      await api.post(`/servers/${props.id}/contract/keep`)
      toast(t('renew.keepDone', { name: props.alias }))
    }),
  )
</script>

<template>
  <div class="row actions">
    <el-button v-if="contract.cancel_at_period_end" :size="size" :loading="busy" @click="keep">{{ t('renew.keep') }}</el-button>
    <template v-else>
      <el-tooltip v-if="contract.renewal_expected" :content="t('renew.chargedHint', { date: contract.following_due_on ?? '' })">
        <el-button :size="size" type="primary" :loading="busy" @click="confirmCharge">{{ t('renew.charged') }}</el-button>
      </el-tooltip>
      <el-button v-else :size="size" type="primary" plain :disabled="busy" @click="start">{{ t('renew.action') }}</el-button>
      <el-button v-if="contract.next_due_on" :size="size" :disabled="busy" @click="letExpire">{{ t('renew.letExpire') }}</el-button>
    </template>
    <el-dialog v-model="open" :title="t('renew.title', { name: alias })" width="440" append-to-body>
      <el-form label-position="top" @submit.prevent="renew">
        <p class="muted" style="margin-bottom: 16px">{{ t('renew.note') }}</p>
        <div class="form-grid">
          <el-form-item :label="t('renew.nextDue')" required>
            <el-date-picker v-model="form.next" type="date" value-format="YYYY-MM-DD" />
          </el-form-item>
          <el-form-item :label="t('renew.amount')">
            <el-input v-model="form.amount" inputmode="decimal"><template #append>{{ contract.currency }}</template></el-input>
          </el-form-item>
          <el-form-item :label="t('renew.comment')" class="wide"><el-input v-model="form.note" maxlength="200" /></el-form-item>
        </div>
        <div class="row" style="justify-content: flex-end">
          <el-button @click="open = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy" :disabled="!form.next">{{ t('renew.action') }}</el-button>
        </div>
      </el-form>
    </el-dialog>
  </div>
</template>

<style scoped>
.actions { flex-wrap: nowrap; }
@media (max-width: 640px) { .actions { flex-wrap: wrap; } }
</style>
