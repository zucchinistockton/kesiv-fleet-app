# 04 · Data model (first cut)

All tables have `id uuid pk`, `created_at`, `updated_at` (UTC). The tenant column is **`owner_scope`**: `platform` for the owner's own fleet, or `seller:<uuid>` in P3. Money columns are `amount_minor bigint` + `currency char(3|8)` (fiat ISO code or token symbol such as `USDT`). Secrets are `secret_ref text` (a vault path), never values.

## Fleet (P0)
| Table | Key columns |
|---|---|
| `providers` | name, website, panel_url, affiliate_url, support_contact, rating (1–5), notes, tos_allows_resale (yes/no/unknown), tos_allows_proxy (yes/no/unknown) |
| `provider_accounts` | provider_id, login (email/username), secret_ref, twofa_method (none/totp/email/sms), payment_method, email_alias_used, notes |
| `servers` | owner_scope, alias (unique per scope), provider_id, account_id, hostname, status (active/cancelling/cancelled/expired/suspended/lost), virt_type (kvm/lxc/ovz/dedicated/nat), country, city, datacenter, vcpu, ram_mb, disk_gb, bandwidth_mbps, traffic_quota_gb, traffic_mode, os, role_tags text[], route_tags text[] (cn2gia, 9929, cmin2, iplc, softbank, iij, …), ssh_port, ssh_user, ssh_secret_ref, ssh_key_ref, notes |
| `server_ips` | server_id, ip inet, family, is_primary, is_nat, port_range (for NAT VPS bought from others), ptr |
| `contracts` | server_id, started_at, cycle (monthly/quarterly/semiannual/annual/biennial/triennial/one_time/free), price_minor, currency, renewal_price_minor, next_due_at, auto_renew bool, cancel_at_period_end bool, promo_code, order_ref, invoice_urls text[] |
| `contract_events` | contract_id, kind (renewed/price_changed/cancelled/expired/refunded), at, amount_minor, currency, note |
| `sources` | server_id or provider_id, kind (forum_post/review/benchmark/deal_page/ticket), url, title, posted_at, excerpt, file_ref (raw benchmark output) |
| `evaluations` | server_id, tool (yabs/ecs/ipquality/unlock/routetrace/custom), run_at, summary jsonb, file_ref, score |
| `dns_links` | server_id, zone, name, type, content, proxied, synced_at |
| `certificates` | server_id or container_id, names text[], not_after, issuer, source_path |
| `reminders` | target (contract/cert/domain/container), offset_days, channel, last_sent_at |
| `fx_rates` | date, base, quote, rate (to total costs in a single currency) |

## Nodes and compute (P1)
| Table | Key columns |
|---|---|
| `nodes` | server_id, owner_scope, agent_version, cert_serial, cert_not_after, last_seen_at, incus_version, os, arch, has_kvm, capacity jsonb (cpu, ram, disk, ports), reserve jsonb, status |
| `node_enrolments` | node_id, token_hash, expires_at, used_at |
| `jobs` | node_id, op, args jsonb, idem_key unique, state (queued/sent/running/done/failed), result jsonb, attempts, created_by |
| `templates` | slug (proxy-alpine, proxy-3xui, devbox, desktop, docker, bare), version, image (alias + fingerprint), steps jsonb, min_ram_mb, idle_ram_mb, smoke_test |
| `plans` | owner_scope, name_i18n jsonb, template_slugs text[], cpu_allowance, vcpu, ram_mb, swap_mb, disk_gb, port_block_size, cf_hostname bool, traffic_quota_gb, traffic_mode (sum/max/tx/rx), reset_day, over_quota_action, bandwidth_mbps, ipv6 bool, snapshots int, locations/route_tags, visible bool |
| `plan_prices` | plan_id, cycle, price_minor, currency, active_from |
| `containers` | node_id, owner_scope, customer_id null, plan_id, template_slug+version, incus_name, ipv4_internal, state (pending/active/grace/frozen/destroyed/suspended/refunded), expires_at, grace_days, freeze_days, auto_destroy, frozen_at, destroyed_at, expires_source (order/purchase_record/container_created/owner_set, LFC-06), root_secret_ref, ssh_pubkeys text[], note |
| `container_events` | server_id, container_id, name, kind (created/renewed/auto_renewed/frozen/unfrozen/modified/deleted), at, before jsonb, after jsonb, actor, automatic. Rows are only added and outlive the container |
| `container_reminders_sent` | container_id, expires_at, mark (7/3/1/grace/frozen/ended): each message goes out once per end time |
| `port_pools` | node_id, ip, kind (ssh/block/cf), range_start, range_end |
| `port_allocations` | node_id, ip, proto (tcp/udp/both), port_start, port_end, container_id, purpose (ssh/block/cf/https_origin), quarantined_until |
| `cf_hostnames` | container_id, zone, name, record_id, origin_rule_id, cert_ref |
| `traffic_samples` | container_id, period_start (5-min bucket), rx_bytes, tx_bytes, boot_id (partitioned by month) |
| `traffic_periods` | container_id, period (YYYY-MM by reset day), rx, tx, counted, quota, action_applied_at |
| `proxy_inbounds` | container_id, protocol (vless-reality/vless-ws/hy2/tuic/trojan/ss), port, params jsonb (no secrets), client_secret_ref, verified_at |
| `subscriptions` | container_id or customer_id, token_hash, formats text[], revoked_at |
| `migrations` | container_id, kind (move/reinstall_roundtrip/import_lxd), from_node_id, to_node_id, state (planned/notified/exporting/verifying/cutover/done/rolled_back/failed), customer_notified_at, export_at, cutover_at, counter_delta jsonb (MIG-05), report jsonb (MIG-06: config/file/traffic/port/probe/host checks), security_findings jsonb (MIG-09), rollback_node_id, rollback_until (MIG-07), created_by |
| `node_identities` | node_id, cert_serial, host_key_fingerprints text[], issued_at, revoked_at, reason (reinstall/compromise/rotation) (NOD-09) |

## Customers, billing, marketplace (P2/P3)
| Table | Key columns |
|---|---|
| `users` | email, password_hash (argon2id), totp_secret_ref, telegram_id, locale, timezone, roles (customer/seller/staff/owner), status, tos_version_accepted, tos_accepted_at |
| `sellers` | user_id, display_name, kyc_level, fee_bps_override, payout_address, payout_chain, payout_address_changed_at, hold_days, status |
| `orders` | user_id, plan_id, cycle, quote_minor, currency, state, container_id, coupon_id, expires_at (quote) |
| `payments` | order_id or topup_id, gateway (bepusdt), chain, tx_hash unique(chain, tx_hash), amount_minor, token, confirmations, state, raw jsonb |
| `ledger_entries` | txn_id, account, amount_minor (signed), currency, ref_type, ref_id. Constraint: sum per txn = 0 |
| `payouts` | seller_id, amount_minor, chain, address, state (requested/approved/approved2/sent/failed), tx_hash, approved_by[] |
| `refunds` | order_id, amount_minor, reason, method (balance/onchain), approved_by |
| `tickets`, `ticket_messages`, `attachments` | standard; attachments are re-encoded, under random keys |
| `abuse_cases` | container_id, rule, level, state, opened_at, last_seen_at, evidence jsonb, source (sensor/report), closed_reason. Replaces `abuse_reports` ([10-abuse-monitoring.md](10-abuse-monitoring.md)) |
| `abuse_case_events` | case_id, kind (signal/state/note/appeal/answer/measure), before, after, text, by, at (append-only) |
| `abuse_exceptions` | container_id, rule, port, reason, until, created_by |
| `usage_samples` | container_id + minute, tx, rx, data jsonb (CPU, memory, disk, connections, ports, destinations). Minutes are kept for 8 days; 30 days of history come with MON-01 |
| `reviews` | container_id, user_id, seller_id, stars, text, created_at (only after ≥ 7 days active) |
| `audit_log` | actor_type, actor_id, action, target, before jsonb, after jsonb, ip, user_agent, at (append-only; no UPDATE/DELETE grants) |

## Phase 0a YAML (`fleet/fleet.example.yaml`)
This is the same shape, flattened: `providers[]`, `accounts[]`, `servers[]` with inline `contract`, `ips`, `sources`, `containers` (with lifecycle). `tools/fleet_due.py` reads it. The P0 importer will load it into the tables above.
