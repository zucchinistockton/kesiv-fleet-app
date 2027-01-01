<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Instance } from '../types'
import { confirm } from '../ui'

/** What the owner can do with a container. The page sends the order and shows how it ends. */
const props = defineProps<{ c: Instance; busy: boolean }>()
const emit = defineEmits<{ order: [body: Record<string, unknown>, done?: () => void]; remove: [name: string, done: () => void] }>()
const { t } = useI18n()
const runs = computed(() => props.c.seen?.state === 'running')
const dialog = ref<'' | 'limits' | 'key' | 'delete'>('')
const close = () => (dialog.value = '')
const form = reactive({ cpu: null as number | null, memory: null as number | null, key: '', name: '' })

function start(which: 'limits' | 'key' | 'delete') {
  const memory = /^(\d+)(MiB|MB|GiB|GB)$/.exec(props.c.seen?.limits.memory ?? '')
  Object.assign(form, {
    cpu: Number(/^\d+$/.exec(props.c.seen?.limits.cpu ?? '')?.[0]) || null,
    memory: memory ? Number(memory[1]) * (memory[2]!.startsWith('G') ? 1024 : 1) : null,
    key: '', name: '',
  })
  dialog.value = which
}
async function power(action: 'stop' | 'restart' | 'kill') {
  if (await confirm(t(`actions.${action}Text`, { name: props.c.name }), t(`actions.${action}`), t(`actions.${action}`), action === 'kill')) emit('order', { action })
}
function more(what: string) {
  if (what === 'kill') void power('kill')
  else start(what as 'limits' | 'key' | 'delete')
}
const save = () => emit('order', { action: 'limits', ...(form.cpu && { cpu: form.cpu }), ...(form.memory && { memory: form.memory }) }, close)
</script>

<template>
  <div class="row">
    <el-button v-if="!runs" type="primary" :loading="busy" :disabled="c.delete_at !== null" @click="emit('order', { action: 'start' })">{{ t('actions.start') }}</el-button>
    <template v-else>
      <el-button :loading="busy" @click="power('restart')">{{ t('actions.restart') }}</el-button>
      <el-button :disabled="busy" @click="power('stop')">{{ t('actions.stop') }}</el-button>
    </template>
    <el-button :disabled="busy" @click="start('limits')">{{ t('actions.limits') }}</el-button>
    <el-dropdown trigger="click" :disabled="busy" @command="more">
      <el-button :disabled="busy">{{ t('actions.more') }}</el-button>
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item command="key" :disabled="!runs">{{ t('actions.key') }}</el-dropdown-item>
          <el-dropdown-item command="kill" :disabled="!runs">{{ t('actions.kill') }}</el-dropdown-item>
          <el-dropdown-item command="delete" divided :disabled="c.delete_at !== null">{{ t('actions.delete') }}</el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>

    <el-dialog :model-value="dialog === 'limits'" :title="t('actions.limits')" width="420" append-to-body @close="close">
      <el-form label-position="top" @submit.prevent="save">
        <div class="form-grid">
          <el-form-item :label="t('actions.cores')"><el-input-number v-model="form.cpu" :min="1" :max="256" :value-on-clear="null" /></el-form-item>
          <el-form-item :label="t('actions.memory')"><el-input-number v-model="form.memory" :min="64" :step="128" :value-on-clear="null" /></el-form-item>
        </div>
        <p class="hint">{{ t('actions.limitsHint') }}</p>
      </el-form>
      <template #footer><el-button @click="close">{{ t('common.cancel') }}</el-button><el-button type="primary" :loading="busy" :disabled="!form.cpu && !form.memory" @click="save">{{ t('common.save') }}</el-button></template>
    </el-dialog>
    <el-dialog :model-value="dialog === 'key'" :title="t('actions.key')" width="520" append-to-body @close="close">
      <p class="muted text">{{ t('actions.keyText') }}</p>
      <el-input v-model="form.key" class="mono" type="textarea" :rows="4" placeholder="ssh-ed25519 AAAA…" :aria-label="t('actions.key')" />
      <template #footer><el-button @click="close">{{ t('common.cancel') }}</el-button><el-button type="primary" :loading="busy" :disabled="!form.key.trim()" @click="emit('order', { action: 'key', key: form.key.trim() }, close)">{{ t('common.save') }}</el-button></template>
    </el-dialog>
    <el-dialog :model-value="dialog === 'delete'" :title="t('actions.deleteTitle', { name: c.name })" width="460" append-to-body @close="close">
      <p class="text">{{ t('actions.deleteText') }}</p>
      <el-form-item :label="t('actions.typeName', { name: c.name })" label-position="top"><el-input v-model="form.name" autocomplete="off" /></el-form-item>
      <template #footer><el-button @click="close">{{ t('common.cancel') }}</el-button><el-button type="danger" :loading="busy" :disabled="form.name !== c.name" @click="emit('remove', form.name, close)">{{ t('actions.delete') }}</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.text { margin: 0 0 14px; }
</style>
