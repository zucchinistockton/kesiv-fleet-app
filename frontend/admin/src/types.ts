/** Shapes of the API (backend/app/modules). Money is a decimal string, dates are YYYY-MM-DD. */
export const STATUSES = ['active', 'cancelling', 'suspended', 'cancelled', 'expired', 'lost'] as const
export type Status = (typeof STATUSES)[number]
export const LIVE: readonly Status[] = ['active', 'cancelling', 'suspended']
export const CYCLES = ['monthly', 'quarterly', 'semiannual', 'annual', 'biennial', 'triennial', 'one_time', 'free'] as const
export type Cycle = (typeof CYCLES)[number]
export const CONTAINER_CYCLES = ['none', 'monthly', 'quarterly', 'semiannual', 'annual'] as const
export const EXPIRES_SOURCES = ['order', 'purchase_record', 'container_created', 'owner_set'] as const
export const VIRTS = ['kvm', 'lxc', 'ovz', 'dedicated', 'nat'] as const
export const SECRET_KINDS = ['password', 'ssh_key', 'api_token', 'note'] as const
export const SOURCE_KINDS = ['forum_post', 'review', 'benchmark', 'deal_page', 'ticket'] as const
export type Gap = 'provider' | 'account' | 'ips' | 'credential' | 'contract' | 'next_due' | 'price' | 'fx_rate'

export interface Contract {
  started_on: string | null
  cycle: Cycle
  currency: string
  price: string | null
  renewal_price: string | null
  due_price: string | null
  next_due_on: string | null
  days_left: number | null
  following_due_on: string | null
  auto_renew: boolean
  cancel_at_period_end: boolean
  /** Past its due date and set to renew by itself, but nobody has confirmed the charge. */
  renewal_expected: boolean
  promo_code: string | null
  order_ref: string | null
  invoice_urls: string[]
  monthly_cost: string | null
}
export interface ServerIP {
  ip: string
  is_nat: boolean
  port_range: string | null
}
export interface Server {
  id: string
  alias: string
  hostname: string | null
  status: Status
  virt_type: (typeof VIRTS)[number] | null
  country: string | null
  city: string | null
  datacenter: string | null
  vcpu: number | null
  ram_mb: number | null
  disk_gb: number | null
  bandwidth_mbps: number | null
  traffic_quota_gb: number | null
  os: string | null
  role_tags: string[]
  route_tags: string[]
  ssh_port: number | null
  ssh_user: string | null
  secret_ref: string | null
  notes: string | null
  provider: { id: string; name: string; panel_url: string | null } | null
  account: { id: string; login: string } | null
  ips: ServerIP[]
  contract: Contract | null
  secrets_count: number
  containers_count: number
  missing: Gap[]
}
export interface SecretInfo {
  id: string
  label: string
  kind: (typeof SECRET_KINDS)[number]
  version: number
  changed_at: string
}
export interface ContractEvent {
  id: string
  kind: 'renewed' | 'price_changed' | 'cancelled' | 'kept' | 'expired' | 'refunded'
  at: string
  due_before: string | null
  due_after: string | null
  amount: string | null
  currency: string | null
  note: string | null
  automatic: boolean
}
export interface Source {
  id: string
  kind: (typeof SOURCE_KINDS)[number]
  url: string | null
  title: string | null
  note: string | null
}
export interface Evaluation {
  id: string
  tool: string
  run_on: string | null
  summary: string | null
  score: number | null
  raw_output: string | null
}
export interface Container {
  id: string
  server_id: string
  name: string
  role: string | null
  customer: string | null
  /** With the offset of the owner's time zone: 2027-11-28T15:40:00+08:00 */
  expires_at: string | null
  expires_source: (typeof EXPIRES_SOURCES)[number] | null
  cycle: (typeof CONTAINER_CYCLES)[number]
  auto_renew: boolean
  frozen_from: string | null
  deleted_from: string | null
  days_left: number | null
  grace_days: number
  freeze_days: number
  auto_destroy: boolean
  notes: string | null
  state: 'active' | 'grace' | 'frozen' | 'ended'
}
export interface AuditEntry {
  id: number
  at: string
  actor: string
  action: string
  target_type: string | null
  target_id: string | null
  target_label: string | null
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  ip: string | null
  user_agent: string | null
}
export interface ServerDetail extends Server {
  currency: string
  history: ContractEvent[]
  secrets: SecretInfo[]
  sources: Source[]
  evaluations: Evaluation[]
  containers: Container[]
  audit: AuditEntry[]
}
export interface Account {
  id: string
  provider_id: string
  login: string
  secret_ref: string | null
  twofa_method: 'none' | 'totp' | 'email' | 'sms'
  payment_method: string | null
  email_alias_used: string | null
  notes: string | null
  servers: number
  secrets: SecretInfo[]
}
export type Tristate = 'unknown' | 'yes' | 'no'
export interface Provider {
  id: string
  name: string
  website: string | null
  panel_url: string | null
  affiliate_url: string | null
  support_contact: string | null
  rating: number | null
  tos_allows_resale: Tristate
  tos_allows_proxy: Tristate
  notes: string | null
  servers: number
  accounts: Account[]
}
export interface Spend {
  name: string
  monthly: string
}
export interface Dashboard {
  today: string
  problems: { code: 'reminders_off' | 'jobs_stale' | 'backup_stale' | 'offsite_off' | 'offsite_stale'; since: string | null }[]
  currency: string
  fx_date: string | null
  servers_total: number
  servers_live: number
  monthly: string
  yearly: string
  unpriced: number
  by_provider: Spend[]
  by_role: Spend[]
  by_currency: Spend[]
  renewals: (Server & { contract: Contract })[]
  containers: (Container & { server: string })[]
  /** Cases nobody has looked at yet. */
  abuse_open: Partial<Record<CaseLevel, number>>
  /** Servers whose agent sees something else than what is on record. */
  differs: { id: string; alias: string; containers: string[] }[]
  at_risk: {
    id: string
    alias: string
    reason: 'gone' | 'unconfirmed' | 'expiring' | 'unpaid'
    paid_until: string | null
    containers: { id: string; name: string; expires_at: string | null }[]
  }[]
  missing: { id: string; alias: string; gaps: Gap[] }[]
}
export interface Prefs {
  timezone: string
  report_currency: string
  language: 'en' | 'zh-CN'
  reminder_days: number[]
  overdue_daily: boolean
  reminder_hour: number
  telegram_chat_id: string | null
}
export interface ImportLine {
  kind: 'provider' | 'account' | 'server' | 'container' | 'source' | 'evaluation'
  name: string
  result: 'create' | 'update' | 'exists' | 'error'
  /** Fields that were empty and are taken from the file. */
  filled: string[]
  error: string
  password: boolean
  unused: string[]
  /** What the file says otherwise about an existing container; the record stays as it is. */
  differs: ('expires_at' | 'grace_days' | 'freeze_days' | 'auto_destroy')[]
  container: Pick<Container, 'expires_at' | 'grace_days' | 'freeze_days' | 'auto_destroy' | 'state'> | null
  form: '' | 'expiry_grace' | 'no_grace' | 'freeze_grace'
}
export type CaseState = 'open' | 'watching' | 'confirmed' | 'appealed' | 'dismissed' | 'closed'
export type AbuseRule =
  | 'scan_hosts' | 'scan_ports' | 'smtp' | 'smtp_submission' | 'flood' | 'connections' | 'traffic' | 'cpu' | 'memory' | 'disk' | 'report'
export type CaseLevel = 'low' | 'medium' | 'high' | 'critical'
export interface AbuseCase {
  id: string
  server_id: string
  container_id: string | null
  server: string
  name: string | null
  rule: AbuseRule
  level: CaseLevel
  state: CaseState
  port: number | null
  /** The numbers of the rule at their worst, and at most five addresses. */
  evidence: { examples?: string[]; address?: string; [fact: string]: unknown }
  signals: number
  opened_at: string
  last_seen_at: string
}
export interface AbuseCaseDetail extends AbuseCase {
  moves: CaseState[]
  events: { id: number; at: string; kind: 'signal' | 'state' | 'note' | 'appeal' | 'answer'; before: string | null; after: string | null; text: string | null; actor: string }[]
}
export interface AbuseException {
  id: string
  container_id: string
  server: string
  name: string
  rule: AbuseRule
  port: number | null
  reason: string
  until: string
  over: boolean
}
export type AbuseLimits = Record<
  | 'scan_hosts' | 'login_hosts' | 'scan_ports' | 'smtp' | 'submission' | 'flood_packets' | 'flood_connections'
  | 'connections' | 'traffic_factor' | 'traffic_gb' | 'cpu' | 'memory' | 'disk',
  number
>
export type NodeDifference = 'not_recorded' | 'not_there' | 'runs_after_end' | 'stopped' | 'other_end' | 'other_days' | 'plain_password'
export interface Use {
  started_at: string | null
  cpu: number | null
  cores: number
  memory: number
  memory_limit: number
  disk: number
  disk_limit: number
  processes: number
  rx: number
  tx: number
  connections: number
}
export interface Traffic {
  rx: number
  tx: number
}
export interface PortRule {
  protocol: string
  listen: string
  connect: string
  nat: boolean
  note?: string
}
export interface NewPort {
  protocol: 'tcp' | 'udp'
  external: string
  internal: string
  note: string
}
export type OrderAction = 'start' | 'stop' | 'restart' | 'kill' | 'ports' | 'limits' | 'key' | 'delete'
export interface Order {
  id: string
  action: OrderAction
  state: 'waiting' | 'sent' | 'done' | 'failed' | 'expired' | 'unknown'
  error: string | null
  actor: string
  created_at: string
}
export interface Seen {
  runtime: 'incus' | 'lxd'
  state: 'running' | 'stopped' | 'frozen' | 'error'
  vm: boolean
  image: string
  created_at: string | null
  autostart: boolean
  addresses: string[]
  limits: { cpu: string; memory: string; disk: string; processes: string; ingress: string; egress: string }
  ports: PortRule[]
  secrets: string[]
  /** Root on the server lets the console change it. */
  managed?: boolean
}
/** One container with everything that is known about it. */
export interface Instance {
  name: string
  server: { id: string; alias: string; ips: string[] }
  node: { state: NodeState; last_seen_at: string | null } | null
  record: Container | null
  seen: Seen | null
  guard: { expires_at: string | null; grace_days: number; freeze_days: number } | null
  differences: NodeDifference[]
  agrees_since: string | null
  usage: Use | null
  traffic: { day: Traffic; week: Traffic } | null
  orders: Order[]
  delete_at: string | null
  cases: Pick<AbuseCase, 'id' | 'rule' | 'level' | 'state' | 'last_seen_at'>[]
  events: { id: string; kind: 'created' | 'renewed' | 'modified' | 'deleted'; at: string; before: Record<string, unknown> | null; after: Record<string, unknown> | null; actor: string }[]
}
export type NodeState = 'online' | 'waiting' | 'silent' | 'revoked'
/** One line per connected server, for the list. */
export interface NodeLine {
  server_id: string
  state: NodeState
  load: { cpu: number | null; memory: number; memory_free: number; disk: number; disk_free: number } | null
}
export interface NodeDetail {
  /** False until the owner has opened the port that agents dial. */
  port_open: boolean
  node: {
    id: string
    state: NodeState
    agent_version: string | null
    last_seen_at: string | null
    cert_until: string | null
    facts: {
      hostname: string
      os: string
      kernel: string
      uptime_s: number
      cpus: number
      cpu_model: string
      cpu: number | null
      load1: number
      runtimes: { kind: 'incus' | 'lxd'; version: string }[]
      memory: number
      memory_free: number
      swap: number
      swap_free: number
      disk: number
      disk_free: number
      addresses: string[]
      gaps: string[]
    } | null
    usage: Record<string, Use> | null
    traffic: { today: Traffic; month: Traffic; since: string | null }
    containers: {
      name: string
      recorded: string | null
      agrees_since: string | null
      seen: Seen | null
      guard: { expires_at: string | null; grace_days: number; freeze_days: number } | null
      differences: NodeDifference[]
    }[]
  } | null
}
