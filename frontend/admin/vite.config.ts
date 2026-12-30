import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import Components from 'unplugin-vue-components/vite'
import { defineConfig, type Plugin } from 'vite'

/** AGENTS.md: the console loads nothing from third parties. Checked on the finished bundle,
 *  because source lint never sees the CSS of dependencies. */
function noRemoteAssets(): Plugin {
  const remote = /url\(\s*["']?(?:https?:)?\/\//i
  return {
    name: 'no-remote-assets',
    generateBundle(_options, bundle) {
      for (const file of Object.values(bundle)) {
        if (file.type === 'asset' && file.fileName.endsWith('.css') && remote.test(String(file.source)))
          this.error(`${file.fileName} loads a remote url()`)
      }
    },
  }
}

const elementPlus = ElementPlusResolver({ importStyle: 'css' })

export default defineConfig({
  plugins: [
    vue(),
    AutoImport({ resolvers: [elementPlus], dts: 'src/auto-imports.d.ts' }),
    Components({ resolvers: [elementPlus], dts: 'src/components.d.ts', dirs: [] }),
    noRemoteAssets(),
  ],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  define: {
    __VUE_I18N_LEGACY_API__: false,
    __INTLIFY_PROD_DEVTOOLS__: false,
    __VUE_PROD_DEVTOOLS__: false,
  },
  server: { port: 5174, proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: { target: 'es2022', sourcemap: false, reportCompressedSize: false, chunkSizeWarningLimit: 700 },
})
