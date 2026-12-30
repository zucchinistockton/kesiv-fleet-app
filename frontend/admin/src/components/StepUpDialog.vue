<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { closeStepUp, stepUpOpen } from '../stepup'
import { useAction } from '../ui'

const { t } = useI18n()
const { busy, run } = useAction()
const code = ref('')
watch(stepUpOpen, () => (code.value = ''))

const submit = () =>
  run(async () => {
    await api.post('/auth/step-up', { code: code.value })
    closeStepUp(true)
  })
</script>

<template>
  <el-dialog
    :model-value="stepUpOpen" :title="t('stepUp.title')" width="380" append-to-body destroy-on-close
    @close="stepUpOpen && closeStepUp(false)"
  >
    <form @submit.prevent="submit">
      <p id="step-up-note" class="muted">{{ t('stepUp.note') }}</p>
      <el-input
        v-model="code" autofocus size="large" class="mono" style="margin: 16px 0" autocomplete="one-time-code"
        maxlength="20" :aria-label="t('login.code')" aria-describedby="step-up-note"
      />
      <el-button native-type="submit" type="primary" size="large" style="width: 100%" :loading="busy" :disabled="code.trim().length < 6">
        {{ t('stepUp.submit') }}
      </el-button>
    </form>
  </el-dialog>
</template>
