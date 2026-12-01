# `/api/status` reference

Polled every `POLL_SECONDS` (10). Disk and Job Radar every `SLOW_SECONDS` (60). Docker `inspect` cached `INSPECT_SECONDS` (60), refreshed early when a container's status changes.

```jsonc
{
  "ok": true,                       // proxmox + docker + pihole all fresh
  "generated_at": "2026-12-01T01:25:28+00:00",
  "poll_seconds": 10,
  "sources": { "proxmox": {"ok": true, "error": null, "updated_at": "...", "age_s": 9.0}, "docker": {}, "pihole": {}, "lte": {}, "disk": {}, "jobradar": {} },
  "summary": { "host_cpu_pct": 3.2, "host_mem_pct": 72.8, "guests_running": 3, "guests_total": 3,
               "containers_running": 21, "containers_total": 21, "containers_unhealthy": 0,
               "containers_cpu_pct": 2.03, "pihole_blocking": true, "pihole_blocked_24h": 1927 },
  "host":   { "name": "pve", "cpu_pct": 3.2, "cores": 4, "cpu_model": "...", "mem_used": 0, "mem_total": 0, "mem_pct": 72.8,
              "swap_used": 0, "swap_total": 0, "rootfs_used": 0, "rootfs_total": 0, "rootfs_pct": 14.9,
              "uptime_s": 244214, "load": [0.08, 0.1, 0.13], "pve_version": "pve-manager/9.2.20/..." },
  "guests": [ { "vmid": 101, "type": "vm", "name": "docker-core", "status": "running", "running": true,
                "cpu_pct": 3.8, "cores": 4, "mem_used": 0, "mem_total": 0, "mem_pct": 78.4,
                "disk_used": null, "disk_total": 0, "uptime_s": 0, "net_in": 0, "net_out": 0 } ],
  "containers": [ { "name": "jobradar", "id": "62c64e3e0630", "image": "jobradar:2", "state": "running", "running": true,
                    "health": "healthy", "status_text": "Up 2 days (healthy)", "compose_project": "repo", "compose_service": "jobradar",
                    "ports": ["127.0.0.1:8090->8090/tcp"], "started_at": "...", "uptime_s": 244179, "restart_count": 0,
                    "exit_code": null, "cpu_pct": 0.16, "mem_used": 0, "mem_limit": 0, "mem_pct": 22.6, "net_rx": 0, "net_tx": 0 } ],
  "pihole": { "blocking": true, "queries_total": 49243, "queries_blocked": 1927, "percent_blocked": 3.91,
              "recent_blocked": [ {"time": 1796093788.2, "domain": "doubleclick.net"} ],
              "clients_active": 6, "domains_on_blocklist": 81684, "gravity_last_update": 1795925042 },
  "lte":    { "state": "ok", "state_code": 0, "ping_ms": {"1.1.1.1": 44.4}, "loss_pct": {"1.1.1.1": 0.0},
              "dns_ms": {"pihole": 2.4}, "http_ms": 409, "http_status": 200, "ip_changes": 48,
              "ping_avg_ms": 46.5, "loss_max_pct": 0.0, "last_round_age_s": 20 },
  "disk":   { "/": {"size": 0, "used": 0, "pct": 44.2}, "/mnt/wd-ssd": {"size": 0, "used": 0, "pct": 5.7} },
  "jobradar": { "new_24h": 3, "inbox": 57, "latest": "2026-12-01T00:56:22+00:00" }
}
```

Notes

- `queries_blocked` is Pi-hole's rolling 24 h counter and can go down; the scene only counts positive deltas.
- `recent_blocked` never includes the client that asked.
- A source that fails keeps its last good data; check `sources.<name>.age_s`.
- `GET /api/health` → `{"ok": true, "sources": {...}}` for the container healthcheck. `GET /` serves `web/index.html`.
