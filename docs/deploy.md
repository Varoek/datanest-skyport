# Deploy guide

Tested on Proxmox VE 9 + Ubuntu 24.04 Docker host + Pi-hole v6 + Nginx Proxy Manager. Replace my names (`datanest.my.id`, `192.168.1.x`, node `pve`) with yours.

## 1. Proxmox read-only token

1. **Datacenter → Permissions → Users → Add**: user `skyport`, realm *Proxmox VE authentication server*, any long random password (never used).
2. **Datacenter → Permissions → Add → User Permission**: path `/`, user `skyport@pve`, role `PVEAuditor`, *Propagate* ticked.
3. **Datacenter → Permissions → API Tokens → Add**: user `skyport@pve`, token ID `status`, **untick Privilege Separation**, expire never. Copy the secret (shown once).

## 2. Pi-hole v6 app password

**Settings → Web interface / API →** switch to *Expert* → **Configure app password** → copy → **Enable new app password**. (Pi-hole has no read-only API user: this password is full admin — keep it only in `.env`.)

## 3. Configure and start

```bash
git clone https://github.com/Varoek/datanest-skyport
cd datanest-skyport/backend
cp .env.example .env && chmod 600 .env
nano .env        # PVE_TOKEN_SECRET, PIHOLE_PASSWORD, URLs
```

`docker-compose.yml` expects three things that exist in my homelab. Remove what you don't have:

| Line | What it's for | If you don't have it |
|---|---|---|
| `proxy-net` (external network) | your reverse proxy reaches `skyport_api:8000` | use your proxy's network, or publish `127.0.0.1:8000:8000` |
| `lteblackbox_monitoring` (external network) | Prometheus for disk usage | delete it; the `disk` source just reports an error |
| `/mnt/wd-ssd/jobradar/data:/jobradar:ro` | Job Radar match count | delete it; the `jobradar` source reports "not mounted" |
| `extra_hosts: proxmox...:192.168.1.105` | verify the Proxmox Let's Encrypt cert without in-container DNS | point it at your host, or set `PVE_VERIFY_TLS=false` on a self-signed node |

Optional sources fail independently; the scene keeps working with Proxmox + Docker + Pi-hole only.

```bash
docker compose up -d --build
sleep 15 && docker compose ps            # skyport_api should become (healthy)
docker exec skyport_api python -c "import urllib.request,json;d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/api/status'));print({k:v['ok'] for k,v in d['sources'].items()})"
```

## 4. Prove the Docker proxy is read-only

```bash
docker run --rm --network skyport_skyport-internal curlimages/curl -s -o /dev/null -w "%{http_code}\n" -X POST http://socket-proxy:2375/containers/npm/restart   # must print 403
docker run --rm --network skyport_skyport-internal curlimages/curl -s -o /dev/null -w "%{http_code}\n" http://socket-proxy:2375/images/json                     # must print 403
```

## 5. Local-only DNS + reverse proxy

- Pi-hole (`/etc/dnsmasq.d/04-*.conf`): `address=/skyport.datanest.my.id/192.168.1.107`, then `systemctl restart pihole-FTL`.
- NPM: **Access List** "LAN + Tailscale" → allow `192.168.1.0/24` and `100.64.0.0/10`. **Proxy Host** `skyport.datanest.my.id` → `http://skyport_api:8000`, that access list, your wildcard certificate, Force SSL.
- Do **not** add it to a Cloudflare Tunnel; it is meant to stay private.

## 6. Use it

- Browser: `https://skyport.datanest.my.id/` (the API serves `web/index.html` at `/`).
- Lively Wallpaper: *Add wallpaper* → the URL above, or the file `web/index.html` (the file falls back to demo mode when the API is unreachable, the URL does not load at all off-network).
- No backend: `web/index.html#mock`.

If you serve the page under another hostname, change the `API` constant near the top of the live-data section in `web/index.html`.
