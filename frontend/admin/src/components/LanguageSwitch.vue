<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { locale, setLocale, type Locale } from '../i18n'

const { t } = useI18n()
// Each language is named in itself, so it can be found without reading the other one.
const options = [
  { label: 'English', value: 'en' },
  { label: '\u4e2d\u6587', value: 'zh-CN' },
]
</script>

<template>
  <el-segmented :model-value="locale" :options="options" size="small" :aria-label="t('nav.language')" @change="setLocale($event as Locale)" />
</template>
