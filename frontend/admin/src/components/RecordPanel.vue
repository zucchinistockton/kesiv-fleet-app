<script setup lang="ts" generic="T extends { id: string }">
import { ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api'
import { confirm, toast, useAction } from '../ui'

/** A list below a server (links, benchmarks, containers) with one add/edit dialog. */
const props = defineProps<{
  serverId: string
  path: 'sources' | 'evaluations' | 'containers'
  rows: T[]
  blank: Omit<T, 'id'>
  nameOf: (row: T) => string
  note?: string
  /** Turns a stored row into what the form edits. */
  toForm?: (row: Omit<T, 'id'>) => Omit<T, 'id'>
}>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const { busy, run } = useAction()
const dialog = ref(false)
const editing = ref('')
const form = ref({ ...props.blank }) as Ref<Omit<T, 'id'>>

function edit(row: T | null) {
  editing.value = row?.id ?? ''
  const keys = Object.keys(props.blank) as (keyof Omit<T, 'id'>)[]
  // Only the editable fields: the API refuses computed ones such as "state".
  const values = row ? (Object.fromEntries(keys.map((k) => [k, row[k as keyof T]])) as Omit<T, 'id'>) : { ...props.blank }
  form.value = props.toForm ? props.toForm(values) : values
  dialog.value = true
}
const save = () =>
  run(async () => {
    if (editing.value) await api.put(`/${props.path}/${editing.value}`, form.value)
    else await api.post(`/servers/${props.serverId}/${props.path}`, form.value)
    dialog.value = false
    toast(t('common.saved'))
    emit('changed')
  })
async function remove(row: T) {
  if (!(await confirm(t('common.confirmDelete', { name: props.nameOf(row) }), t('common.delete'), t('common.delete'), true))) return
  await run(async () => {
    await api.delete(`/${props.path}/${row.id}`)
    toast(t('common.deleted'))
    emit('changed')
  })
}
</script>

<template>
  <section class="panel">
    <header>
      <h2>{{ t(`${path}.title`) }}</h2>
      <el-button size="small" @click="edit(null)">{{ t(`${path}.add`) }}</el-button>
    </header>
    <p v-if="!rows.length" class="empty">{{ t(`${path}.empty`) }}</p>
    <ul v-else class="items">
      <li v-for="row in rows" :key="row.id">
        <div class="content"><slot name="row" :row="row" /></div>
        <div class="row">
          <el-button size="small" text @click="edit(row)">{{ t('common.edit') }}</el-button>
          <el-button size="small" text type="danger" @click="remove(row)">{{ t('common.delete') }}</el-button>
        </div>
      </li>
    </ul>
    <p v-if="note && rows.length" class="muted small note">{{ note }}</p>
    <el-dialog v-model="dialog" :title="editing ? t(`${path}.edit`) : t(`${path}.add`)" width="520" append-to-body destroy-on-close>
      <el-form label-position="top" @submit.prevent="save">
        <div class="form-grid"><slot name="form" :form="form" /></div>
        <div class="row" style="justify-content: flex-end">
          <el-button @click="dialog = false">{{ t('common.cancel') }}</el-button>
          <el-button type="primary" native-type="submit" :loading="busy">{{ t('common.save') }}</el-button>
        </div>
      </el-form>
    </el-dialog>
  </section>
</template>

<style scoped>
.items > li { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 4px 16px; }
.content { flex: 1 1 260px; min-width: 0; overflow-wrap: anywhere; }
.note { padding: 0 16px 12px; }
</style>
