import type { NewPort, Server } from './types'

/** Placeholder of address fields. Not inline: vue-tsc 3.3 loses all types after a "//" in a template. */
export const URL_HINT = 'https://'

/** "$18.66", "¥980", "12.50 USDT": Intl only knows three-letter ISO codes. */
export function money(amount: string | number | null, currency: string, locale: string): string {
  if (amount === null) return '–'
  const value = Number(amount)
  if (!/^[A-Z]{3}$/.test(currency)) return `${amount} ${currency}`
  return new Intl.NumberFormat(locale, { style: 'currency', currency, currencyDisplay: 'narrowSymbol' }).format(value)
}

export function percent(part: number, total: number, locale: string): string {
  return new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 0 }).format(total ? part / total : 0)
}

export function dateTime(iso: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso))
}

export function day(iso: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(new Date(iso))
}

/** "2027-11-28T15:40:00+08:00" as "2027-11-28 15:40". The API already uses the owner's time zone. */
export function clock(iso: string | null): string | null {
  return iso && iso.slice(0, 16).replace('T', ' ')
}

/** Is this a host's /etc/vps-lxc/lifecycle.json? It does not say which server it comes from. */
export function isLifecycle(text: string): boolean {
  try {
    const data = JSON.parse(text)
    return !data.servers && typeof data.containers === 'object' && data.containers !== null && !Array.isArray(data.containers)
  } catch {
    return false
  }
}

const round = (n: number) => String(Math.round(n * 10) / 10)

/** "2C · 2 GB · 40 GB", breaking only between the parts. */
export function specs(s: Pick<Server, 'vcpu' | 'ram_mb' | 'disk_gb'>): string {
  const parts = []
  if (s.vcpu !== null) parts.push(`${s.vcpu}C`)
  if (s.ram_mb !== null) parts.push(s.ram_mb >= 1024 ? `${round(s.ram_mb / 1024)}\u00a0GB` : `${s.ram_mb}\u00a0MB`)
  if (s.disk_gb !== null) parts.push(`${s.disk_gb}\u00a0GB`)
  return parts.join(' · ')
}

export function place(s: Pick<Server, 'country' | 'city'>): string {
  return [s.city, s.country].filter(Boolean).join(', ')
}

export function sshCommand(s: Pick<Server, 'ips' | 'ssh_port' | 'ssh_user'>): string | null {
  const ip = s.ips[0]?.ip
  if (!ip) return null
  const port = s.ssh_port && s.ssh_port !== 22 ? `-p ${s.ssh_port} ` : ''
  return `ssh ${port}${s.ssh_user ?? 'root'}@${ip}`
}

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
/** "1.4 GB", with 1024 as in the limits of Incus. */
export function bytes(n: number): string {
  const power = Math.min(UNITS.length - 1, n > 0 ? Math.floor(Math.log2(n) / 10) : 0)
  const value = n / 1024 ** power
  return `${value >= 100 || power === 0 ? Math.round(value) : round(value)}\u00a0${UNITS[power]}`
}

/** "12 d 4 h": two units are enough. */
export function duration(seconds: number, locale: string): string {
  const parts: [number, string][] = [
    [Math.floor(seconds / 86400), 'day'],
    [Math.floor(seconds / 3600) % 24, 'hour'],
    [Math.floor(seconds / 60) % 60, 'minute'],
  ]
  const first = parts.findIndex(([n]) => n > 0)
  return parts
    .slice(first < 0 ? 2 : first, first < 0 ? 3 : first + 2)
    .map(([n, unit]) => new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'short' }).format(n))
    .join(' ')
}

/** "203.0.113.5:20123" and "[2001:db8::1]:22" in two parts; a range stays one port text. */
export function endpoint(text: string): { host: string; port: string } {
  const at = text.lastIndexOf(':')
  return { host: text.slice(0, at).replace(/^\[|\]$/g, ''), port: text.slice(at + 1) }
}

const PORT = /^[1-9]\d{0,4}(-[1-9]\d{0,4})?$/
/** Many port rules from a text, one per line: "tcp 20080 80 web page", "both 20090 20090", "20100-20109".
 *  Commas and tabs also separate, so a column from a table can be pasted. */
export function parsePorts(text: string): { rules: NewPort[]; wrong: string[] } {
  const rules: NewPort[] = []
  const wrong: string[] = []
  for (const line of text.split('\n').map((l) => l.trim()).filter(Boolean)) {
    const words = line.split(/[\s,;]+/)
    const given = /^(tcp|udp|both|tcp[+/]udp)$/i.test(words[0]!) ? words.shift()!.toLowerCase() : 'tcp'
    const external = words.shift() ?? ''
    const internal = PORT.test(words[0] ?? '') ? words.shift()! : external
    const tooHigh = [external, internal].some((p) => p.split('-').some((n) => Number(n) > 65535))
    if (!PORT.test(external) || tooHigh) wrong.push(line)
    else for (const protocol of given === 'tcp' || given === 'udp' ? [given] as const : (['tcp', 'udp'] as const)) rules.push({ protocol, external, internal, note: words.join(' ').slice(0, 100) })
  }
  return { rules, wrong }
}

/** How to log in to a container from outside: the rule that leads to its port 22. */
export function containerSsh(ports: { protocol: string; listen: string; connect: string }[], ips: string[]): string | null {
  const rule = ports.find((p) => p.protocol === 'tcp' && endpoint(p.connect).port === '22')
  if (!rule) return null
  const { host, port } = endpoint(rule.listen)
  const address = ['', '0.0.0.0', '::'].includes(host) ? ips[0] : host
  return address ? `ssh -p ${port} root@${address}` : null
}

/** Strong random password without look-alikes or characters that need shell quoting. */
export function randomPassword(length = 28): string {
  const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_'
  const limit = 256 - (256 % alphabet.length)
  let out = ''
  while (out.length < length) {
    for (const byte of crypto.getRandomValues(new Uint8Array(length))) {
      // Values past the last full block would make some characters more likely.
      if (byte < limit && out.length < length) out += alphabet[byte % alphabet.length]
    }
  }
  return out
}

/** Fold a long tail so the chart stays readable; the caller names the rest. */
export function topParts<T extends { monthly: string }>(parts: T[], keep: number): { shown: T[]; rest: T[] } {
  return parts.length <= keep + 1 ? { shown: parts, rest: [] } : { shown: parts.slice(0, keep), rest: parts.slice(keep) }
}
