import { describe, expect, it } from 'vitest'
import { createI18n } from 'vue-i18n'
import { filterServers } from '../src/filter'
import { bytes, clock, containerSsh, duration, endpoint, isLifecycle, money, parsePorts, randomPassword, specs, sshCommand, topParts } from '../src/format'
import en from '../src/i18n/en'
import zh from '../src/i18n/zh-CN'
import type { Server } from '../src/types'

type Tree = { [key: string]: string | Tree }
const flat = (tree: Tree, prefix = ''): [string, string][] =>
  Object.entries(tree).flatMap(([k, v]) => (typeof v === 'string' ? [[prefix + k, v] as [string, string]] : flat(v, `${prefix}${k}.`)))

describe('translations', () => {
  const source = flat(en)
  const chinese = new Map(flat(zh))
  it('cover the same keys', () => expect([...chinese.keys()]).toEqual(source.map(([k]) => k)))
  it('use the same placeholders', () => {
    const names = (s: string) => [...new Set(s.match(/\{\w+\}/g))].sort()
    for (const [key, text] of source) expect(names(chinese.get(key)!), key).toEqual(names(text))
  })
  it('all render', () => {
    // A stray { @ or | is a syntax error that only shows once the page opens.
    const { t } = createI18n({ legacy: false, messages: { en, 'zh-CN': zh } }).global
    for (const locale of ['en', 'zh-CN'] as const)
      for (const [key, text] of source) {
        const values = Object.fromEntries((text.match(/\{\w+\}/g) ?? []).map((p) => [p.slice(1, -1), 'x']))
        const shown = t(key, { ...values, n: 2 }, { locale, plural: 2 })
        expect(shown, key).not.toMatch(/[{}|]/)
        expect(shown, key).not.toBe(key)
      }
  })
  it('are really Chinese, except for names and examples', () => {
    const same = source.filter(([k, v]) => chinese.get(k) === v).map(([k]) => k)
    expect(same.filter((k) => !/^(app\.name|virt\.|form\.vcpu|server\.nat|settings\.telegram$)/.test(k))).toEqual([])
  })
})

const server = (fields: Partial<Server>): Server =>
  ({ alias: 'x', status: 'active', role_tags: [], route_tags: [], ips: [], provider: null, account: null, ...fields }) as Server

describe('server list', () => {
  const list = [
    server({ alias: 'tokyo-1', route_tags: ['iij'], ips: [{ ip: '203.0.113.7', is_nat: false, port_range: null }] }),
    server({ alias: 'tokyo-2', route_tags: ['softbank'], provider: { id: '1', name: 'Akile', panel_url: null } }),
    server({ alias: 'old', status: 'expired' }),
  ]
  const names = (f: object) => filterServers(list, { q: '', status: 'live', provider: '', tag: '', ...f }).map((s) => s.alias)
  it('hides archived servers by default', () => expect(names({})).toEqual(['tokyo-1', 'tokyo-2']))
  it('needs every word to match', () => expect(names({ q: 'TOKYO iij' })).toEqual(['tokyo-1']))
  it('finds an address', () => expect(names({ q: '113.7' })).toEqual(['tokyo-1']))
  it('combines filters', () => expect(names({ status: 'all', provider: 'Akile', tag: 'softbank' })).toEqual(['tokyo-2']))
})

describe('formatting', () => {
  it('shows bytes and time in short', () => {
    expect([0, 1023, 1536, 210 * 1024 ** 2, 20 * 1024 ** 3].map(bytes)).toEqual(['0\u00a0B', '1023\u00a0B', '1.5\u00a0KB', '210\u00a0MB', '20\u00a0GB'])
    expect(duration(3 * 86400 + 4 * 3600 + 59, 'en')).toBe('3 days 4 hr')
    expect(duration(20, 'en')).toBe('0 min')
  })
  it('reads many port rules at once', () => {
    const { rules, wrong } = parsePorts('tcp 20080 80 web page\nboth,20090\n\n30000-30009\nUDP\t5000\t53\nhello\ntcp 70000 1')
    expect(rules.map((r) => `${r.protocol} ${r.external} ${r.internal} ${r.note}`.trim())).toEqual([
      'tcp 20080 80 web page', 'tcp 20090 20090', 'udp 20090 20090', 'tcp 30000-30009 30000-30009', 'udp 5000 53',
    ])
    expect(wrong).toEqual(['hello', 'tcp 70000 1'])
  })
  it('finds the way into a container', () => {
    const ports = [
      { protocol: 'udp', listen: '203.0.113.5:20001', connect: '10.0.0.5:22' },
      { protocol: 'tcp', listen: '0.0.0.0:20123', connect: '10.0.0.5:22' },
    ]
    expect(containerSsh(ports, ['203.0.113.5'])).toBe('ssh -p 20123 root@203.0.113.5')
    expect(containerSsh([{ ...ports[1]!, listen: '[2001:db8::1]:2200' }], [])).toBe('ssh -p 2200 root@2001:db8::1')
    expect(containerSsh(ports.slice(0, 1), ['203.0.113.5'])).toBeNull()
    expect(endpoint('0.0.0.0:30000-30019').port).toBe('30000-30019')
  })
  it('shows money in its currency', () => {
    expect(money('18.66', 'USD', 'en')).toBe('$18.66')
    expect(money('980', 'JPY', 'en')).toBe('¥980')
    expect(money('12.50', 'USDT', 'en')).toBe('12.50 USDT')
    expect(money(null, 'USD', 'en')).toBe('–')
  })
  it('shows an end time as the owner wrote it, whatever zone the browser is in', () => {
    expect(clock('2027-11-28T15:40:00+08:00')).toBe('2027-11-28 15:40')
    expect(clock(null)).toBeNull()
  })
  it('knows the lifecycle file of a host from a fleet file', () => {
    expect(isLifecycle('{"containers": {"c1": {"expires_at": "2027-01-01"}}}')).toBe(true)
    for (const other of ['servers: []', '{"servers": [], "containers": {}}', '[]', 'null', '{"containers": []}', '']) expect(isLifecycle(other), other).toBe(false)
  })
  it('builds the SSH command', () => {
    const ips = [{ ip: '198.51.100.10', is_nat: false, port_range: null }]
    expect(sshCommand({ ips, ssh_port: 22022, ssh_user: null })).toBe('ssh -p 22022 root@198.51.100.10')
    expect(sshCommand({ ips, ssh_port: 22, ssh_user: 'debian' })).toBe('ssh debian@198.51.100.10')
    expect(sshCommand({ ips: [], ssh_port: null, ssh_user: null })).toBeNull()
  })
  it('shortens specs', () => expect(specs({ vcpu: 2, ram_mb: 2560, disk_gb: 40 })).toBe('2C · 2.5\u00a0GB · 40\u00a0GB'))
  it('folds only a tail worth folding', () => {
    const parts = Array.from({ length: 9 }, (_, i) => ({ monthly: String(i) }))
    expect(topParts(parts.slice(0, 8), 7).rest).toHaveLength(0)
    expect(topParts(parts, 7)).toMatchObject({ shown: { length: 7 }, rest: { length: 2 } })
  })
  it('makes strong passwords', () => {
    const made = new Set(Array.from({ length: 200 }, () => randomPassword()))
    expect(made.size).toBe(200)
    for (const p of made) expect(p).toMatch(/^[A-HJ-NP-Za-km-z2-9_-]{28}$/)
  })
})
