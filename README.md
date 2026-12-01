# Datanest Skyport

**My homelab as a living, animated sky harbour.** A 1920×1080 wallpaper (Lively Wallpaper on Windows, or any browser) where every self-hosted service is a chibi pilot bot with a job that matches what it really does — driven by live data from Proxmox, Docker, Pi-hole and my LTE link monitor.

![Datanest Skyport](docs/screenshot.jpg)

> **Status:** running daily on my homelab (Proxmox, Docker, Pi-hole live data). The "real events" layer (LTE storm, blocked-domain log, Job Radar finds, disk cargo) is in this repo and tested against mocks, but not yet deployed on my own server.

> A container crashes → its bot falls asleep and the repair drone flies over. Pi-hole blocks a tracker → the gunner shoots down an ad-drone and the real domain appears in the port log. The LTE link degrades → a storm rolls in and airships stop arriving.

## What you're looking at

| In the scene | In the homelab |
|---|---|
| Reactor core (glows with load) | Proxmox VE host — ThinkCentre M910q, i3-7100 |
| Two engine mechs | VM 101 (Docker host, Ubuntu 24.04) and VM 102 (AWS practice lab) |
| Anti-air gunner | Pi-hole v6 (LXC 100) — every downed drone is a real blocked DNS query |
| Air-traffic controller in the tower | Nginx Proxy Manager — routes every airship to its berth |
| Storm-gate keeper | Cloudflare Tunnel — the only way in; zero open router ports |
| Private shuttle | Tailscale subnet router |
| Comms-mast recorder + the storm itself | LTE Black Box — ping, packet loss and link state of the 4G uplink |
| Crow's-nest scout | Job Radar — "Land ho!" when new job matches arrive |
| Berthed ships | Ghost blog, business site, portfolio site (fade out when their container is down) |
| Crane operator / directory kiosk | Portainer / Homarr |
| Parcel dispatcher / print clerk | n8n / Stirling-PDF |
| Classroom (bell ringer, teacher, records keeper) | Moodle LMS: cron, app, MariaDB |
| Control room (sensor reader, recorder, chart drawer) | node-exporter, Prometheus, Grafana |
| Vault keeper / cargo-hold archivist | Vaultwarden / MariaDB (crates = VM disk usage) |
| Shipping containers in the yard | One per Docker container (red = down) |

Click any bot, mech, ship or the reactor: the camera zooms in, the bot shows its poses and a panel shows live CPU, memory/limit, image, ports, compose project, uptime and restarts. Day/night follows the PC clock.

## Architecture

```mermaid
flowchart LR
  subgraph PC["Windows PC / iPhone"]
    L["Lively Wallpaper<br/>or browser"]
  end
  subgraph VM101["VM 101 · Docker host"]
    NPM["Nginx Proxy Manager<br/>skyport.datanest.my.id<br/>LAN + Tailscale only"]
    API["skyport_api<br/>FastAPI · read-only FS · 0.25 CPU / 128 MB"]
    SP["skyport_socket_proxy<br/>GET /containers only, POST denied"]
    LTE["lteblackbox /metrics"]
    PROM["Prometheus"]
    JR[("Job Radar SQLite<br/>mounted read-only")]
  end
  PVE["Proxmox VE API<br/>token · PVEAuditor (read-only)"]
  PH["Pi-hole v6 API"]
  L -- "HTTPS, polls /api/status every 10 s" --> NPM --> API
  API -- "internal network, no egress" --> SP -- "docker.sock" --> D[(Docker)]
  API --> PVE
  API --> PH
  API --> LTE
  API --> PROM
  API --> JR
```

- **One cached JSON** at `/api/status`; the poller runs in the background, so clients never wait on upstream APIs. A failing source keeps its last good data and reports its error and age.
- **The page is served by the API itself** (same origin), so the browser needs no CORS; the standalone file in Lively calls the absolute URL (CORS is open, GET only).
- If the API is unreachable for ~40 s the scene falls back to **demo mode** with simulated traffic and outages.

## Security choices (the part I'd want a reviewer to check)

- **Never the raw Docker socket.** The API talks to [tecnativa/docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy) with `CONTAINERS=1`, `POST=0`, on an `internal: true` network. A write attempt returns 403 (verified). Container `inspect` output contains environment variables; the API copies only state fields out of it and never forwards env or labels.
- **Least-privilege Proxmox token**: dedicated `skyport@pve` user, `PVEAuditor` role on `/`, read-only.
- **Pi-hole**: app password kept in `.env` (git-ignored, `chmod 600`); the API returns blocked *domains* only, never client IPs.
- **Job Radar**: database mounted read-only; the API runs a single `COUNT` query filtered to one profile and returns numbers only.
- **Not public**: DNS name exists only in Pi-hole (split-horizon), NPM access list allows `192.168.1.0/24` and `100.64.0.0/10` (Tailscale), no Cloudflare Tunnel route, no router ports.
- **Hardened container**: non-root user, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, CPU/RAM caps.

## Repository layout

```
backend/            FastAPI status API + docker-compose (api + socket proxy)
  app/main.py       pollers: Proxmox, Docker, Pi-hole, LTE Black Box, Prometheus disk, Job Radar
  .env.example      copy to .env and fill in (never commit .env)
web/index.html      the scene: one self-contained HTML5 canvas file, all sprites embedded
docs/               deploy guide, JSON reference
```

## Run it

Full click-by-click guide: [docs/deploy.md](docs/deploy.md). Short version:

```bash
git clone https://github.com/Varoek/datanest-skyport && cd datanest-skyport/backend
cp .env.example .env && chmod 600 .env && nano .env   # Proxmox token + Pi-hole app password
docker compose up -d --build
curl -s http://127.0.0.1:8000/api/health              # from inside: docker exec skyport_api ...
```

Then put it behind your reverse proxy and open `/` in a browser, or point Lively Wallpaper at the URL or at `web/index.html`. To test the scene with no backend at all, open `web/index.html#mock` — a scripted fake API cycles through a crash, a VM going down, a degraded LTE link and Pi-hole blocking being switched off.

The service → bot mapping lives in `web/index.html` (`CMAP`, `SMAP`, `CREW`); adapt it to your own container names.

## How it was built

- **Art**: characters, island and sky generated by me in Gemini, then cut out, background-removed and turned into sprite sheets; explosion, steam and cloud FX rendered in Blender (driven through the Blender MCP).
- **Code**: written with Claude (Anthropic) as a pair-programmer; I designed the concept, the service-to-character mapping and the homelab it runs on.
- **Stack**: Python 3.12, FastAPI, httpx, Docker Compose, HTML5 Canvas 2D (no framework, no build step).

## License

Code: MIT. The character art is my own generated artwork, included so the scene works out of the box; please don't reuse it as your own branding.
