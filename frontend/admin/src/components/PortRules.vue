<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { endpoint, parsePorts } from '../format'
import type { NewPort, PortRule } from '../types'

/** The ports that lead into a container. New rules one by one or many at once, as text. */
const props = defineProps<{ ports: PortRule[]; editable: boolean; busy: boolean }>()
const emit = defineEmits<{ change: [change: { add: NewPort[]; remove: { protocol: string; listen: string }[] }, done: () => void] }>()
const { t } = useI18n()
const rows = computed(() => props.ports.map((p) => ({ ...p, key: p.protocol + p.listen, outside: endpoint(p.listen), inside: endpoint(p.connect) })))
type Row = (typeof rows.value)[number]
const picked = ref<Row[]>([])

const open = ref(false)
const many = ref(false)
const text = ref('')
const blank = () => ({ protocol: 'tcp' as 'tcp' | 'udp' | 'both', external: '', internal: '', note: '' })
const form = ref([blank()])
function start() {
  form.value = [blank()]
  text.value = ''
  open.value = true
}
const typed = computed(() => form.value.filter((r) => r.external.trim()).map((r) => `${r.protocol} ${r.external.trim()} ${r.internal.trim() || r.external.trim()} ${r.note}`).join('\n'))
const parsed = computed(() => parsePorts(many.value ? text.value : typed.value))
/** From one way of typing to the other without losing anything. */
function turn(toMany: boolean | string | number) {
  if (toMany) text.value = typed.value
  else {
    const { rules } = parsePorts(text.value)
    form.value = rules.length ? rules.map((r) => ({ ...r })) : [blank()]
  }
}
const add = () => emit('change', { add: parsed.value.rules, remove: [] }, () => (open.value = false))
const remove = (list: Row[]) => emit('change', { add: [], remove: list.map((r) => ({ protocol: r.protocol, listen: r.listen })) }, () => (picked.value = []))
</script>

<template>
  <section class="panel">
    <header>
      <h2>{{ t('instance.ports') }}</h2>
      <div v-if="editable" class="row">
        <el-button v-if="picked.length" size="small" type="danger" plain :loading="busy" @click="remove(picked)">{{ t('ports.removeMany', { n: picked.length }) }}</el-button>
        <el-button size="small" type="primary" plain :disabled="busy" @click="start">{{ t('ports.add') }}</el-button>
      </div>
    </header>
    <p v-if="!rows.length" class="empty">{{ t('instance.noPorts') }}</p>
    <el-table v-else :data="rows" row-key="key" size="small" max-height="460" @selection-change="(list: Row[]) => (picked = list)">
      <el-table-column v-if="editable" type="selection" width="44" />
      <el-table-column :label="t('instance.protocol')" width="95"><template #default="{ row }">{{ row.protocol.toUpperCase() }}</template></el-table-column>
      <el-table-column :label="t('instance.external')" min-width="115"><template #default="{ row }"><span class="num">{{ row.outside.port }}</span></template></el-table-column>
      <el-table-column :label="t('instance.internal')" min-width="115"><template #default="{ row }"><span class="num">{{ row.inside.port }}</span></template></el-table-column>
      <el-table-column :label="t('ports.note')" min-width="120"><template #default="{ row }">{{ row.note }}</template></el-table-column>
      <el-table-column v-if="editable" width="95">
        <template #default="{ row }"><el-button link type="danger" size="small" :disabled="busy" @click="remove([row as Row])">{{ t('common.delete') }}</el-button></template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="open" :title="t('ports.add')" width="640" append-to-body>
      <el-radio-group v-model="many" class="ways" @change="turn">
        <el-radio-button :value="false">{{ t('ports.single') }}</el-radio-button><el-radio-button :value="true">{{ t('ports.many') }}</el-radio-button>
      </el-radio-group>
      <template v-if="many">
        <el-input v-model="text" class="mono" type="textarea" :rows="8" :placeholder="t('ports.example')" :aria-label="t('ports.many')" />
        <p class="hint">{{ t('ports.manyHint') }}</p>
      </template>
      <div v-else class="lines">
        <div v-for="(r, n) in form" :key="n" class="line">
          <el-select v-model="r.protocol" :aria-label="t('instance.protocol')"><el-option value="tcp" label="TCP" /><el-option value="udp" label="UDP" /><el-option value="both" label="TCP + UDP" /></el-select>
          <el-input v-model="r.external" :placeholder="t('instance.external')" :aria-label="t('instance.external')" />
          <el-input v-model="r.internal" :placeholder="t('instance.internal')" :aria-label="t('instance.internal')" />
          <el-input v-model="r.note" maxlength="100" :placeholder="t('ports.note')" :aria-label="t('ports.note')" />
        </div>
        <el-button link type="primary" @click="form.push(blank())">{{ t('ports.another') }}</el-button>
        <p class="hint">{{ t('ports.hint') }}</p>
      </div>
      <el-alert v-if="parsed.wrong.length" type="warning" :closable="false" :title="t('ports.wrong', { lines: parsed.wrong.slice(0, 3).join(' / ') })" />
      <template #footer>
        <el-button @click="open = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy" :disabled="!parsed.rules.length || parsed.wrong.length > 0" @click="add">{{ t('ports.addCount', parsed.rules.length) }}</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.ways { margin-bottom: 14px; }
.lines { display: grid; gap: 8px; justify-items: start; }
.line { display: grid; grid-template-columns: 118px 1fr 1fr 1.3fr; gap: 8px; width: 100%; }
@media (max-width: 640px) { .line { grid-template-columns: 1fr 1fr; } }
</style>
