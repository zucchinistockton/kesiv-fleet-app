import { LIVE, type Server } from './types'

export interface Filters {
  q: string
  status: string // a status, "live" or "all"
  provider: string
  tag: string
}

/** Every word must match somewhere, so "tokyo iij" narrows instead of widening. */
export function filterServers(servers: Server[], f: Filters): Server[] {
  const words = f.q.toLowerCase().split(/\s+/).filter(Boolean)
  return servers.filter((s) => {
    if (f.status === 'live' ? !LIVE.includes(s.status) : f.status !== 'all' && s.status !== f.status) return false
    if (f.provider && s.provider?.name !== f.provider) return false
    const tags = [...s.role_tags, ...s.route_tags]
    if (f.tag && !tags.includes(f.tag)) return false
    const text = [s.alias, s.hostname, s.provider?.name, s.account?.login, s.city, s.country, s.datacenter, s.os, s.notes, ...tags, ...s.ips.map((i) => i.ip)]
      .filter(Boolean)
      .join('\n')
      .toLowerCase()
    return words.every((w) => text.includes(w))
  })
}
