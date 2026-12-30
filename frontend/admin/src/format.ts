import type { Server } from './types'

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
