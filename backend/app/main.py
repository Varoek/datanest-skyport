"""Skyport status API.

Polls Proxmox (read-only token), Docker (through a read-only socket proxy) and
Pi-hole v6 in the background and serves one cached JSON at /api/status.
"""
import asyncio
import logging
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("skyport")
logging.getLogger("httpx").setLevel(logging.WARNING)


def _bool(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


POLL_SECONDS = max(3.0, float(os.getenv("POLL_SECONDS", "10")))
STATS_CONCURRENCY = int(os.getenv("STATS_CONCURRENCY", "6"))

DOCKER_URL = os.getenv("DOCKER_URL", "http://socket-proxy:2375").rstrip("/")

PVE_URL = os.getenv("PVE_URL", "https://proxmox.datanest.my.id:8006").rstrip("/")
PVE_NODE = os.getenv("PVE_NODE", "pve")
PVE_TOKEN_ID = os.getenv("PVE_TOKEN_ID", "")          # e.g. skyport@pve!status
PVE_TOKEN_SECRET = os.getenv("PVE_TOKEN_SECRET", "")
PVE_VERIFY_TLS = _bool("PVE_VERIFY_TLS", True)

PIHOLE_URL = os.getenv("PIHOLE_URL", "http://192.168.1.106").rstrip("/")
PIHOLE_PASSWORD = os.getenv("PIHOLE_PASSWORD", "")
PIHOLE_VERIFY_TLS = _bool("PIHOLE_VERIFY_TLS", False)

PIHOLE_RECENT = int(os.getenv("PIHOLE_RECENT", "15"))      # recent blocked domains to return (domains only, no clients)

LTE_METRICS_URL = os.getenv("LTE_METRICS_URL", "http://lteblackbox:8000/metrics")
PROM_URL = os.getenv("PROM_URL", "http://prometheus:9090").rstrip("/")
DISK_MOUNTS = [m.strip() for m in os.getenv("DISK_MOUNTS", "/,/mnt/wd-ssd").split(",") if m.strip()]
JOBRADAR_DB = os.getenv("JOBRADAR_DB", "/jobradar/jobradar.db")
JOBRADAR_PROFILE = os.getenv("JOBRADAR_PROFILE", "varoek")  # only this profile is ever counted
SLOW_EVERY = max(1, int(float(os.getenv("SLOW_SECONDS", "60")) // POLL_SECONDS))  # disk + jobradar cadence
INSPECT_SECONDS = float(os.getenv("INSPECT_SECONDS", "60"))

CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pct(part, whole):
    return round(part / whole * 100, 1) if whole else 0.0


# --------------------------------------------------------------------------- state
CORE_SOURCES = ("proxmox", "docker", "pihole")
SOURCES = CORE_SOURCES + ("lte", "disk", "jobradar")
STATE = {name: {"ok": False, "error": "not polled yet", "updated_at": None, "ts": None, "data": None} for name in SOURCES}


# --------------------------------------------------------------------------- proxmox
async def collect_proxmox(client: httpx.AsyncClient):
    if not (PVE_TOKEN_ID and PVE_TOKEN_SECRET):
        raise RuntimeError("PVE_TOKEN_ID / PVE_TOKEN_SECRET not set")
    headers = {"Authorization": f"PVEAPIToken={PVE_TOKEN_ID}={PVE_TOKEN_SECRET}"}
    node_r, res_r = await asyncio.gather(
        client.get(f"{PVE_URL}/api2/json/nodes/{PVE_NODE}/status", headers=headers),
        client.get(f"{PVE_URL}/api2/json/cluster/resources", params={"type": "vm"}, headers=headers),
    )
    node_r.raise_for_status()
    res_r.raise_for_status()
    n = node_r.json().get("data") or {}
    mem = n.get("memory") or {}
    swap = n.get("swap") or {}
    rootfs = n.get("rootfs") or {}
    cpuinfo = n.get("cpuinfo") or {}
    cpu = float(n.get("cpu") or 0)
    host = {
        "name": PVE_NODE,
        "status": "online",
        "cpu_pct": round(cpu * 100, 1),
        "cores": cpuinfo.get("cpus"),
        "cpu_model": cpuinfo.get("model"),
        "mem_used": mem.get("used"),
        "mem_total": mem.get("total"),
        "mem_pct": pct(mem.get("used") or 0, mem.get("total") or 0),
        "swap_used": swap.get("used"),
        "swap_total": swap.get("total"),
        "rootfs_used": rootfs.get("used"),
        "rootfs_total": rootfs.get("total"),
        "rootfs_pct": pct(rootfs.get("used") or 0, rootfs.get("total") or 0),
        "uptime_s": n.get("uptime"),
        "load": [float(x) for x in (n.get("loadavg") or [])],
        "pve_version": n.get("pveversion"),
    }
    guests = []
    for g in res_r.json().get("data") or []:
        if g.get("type") not in ("qemu", "lxc"):
            continue
        if g.get("node") and g.get("node") != PVE_NODE:
            continue
        status = g.get("status") or "unknown"
        guests.append({
            "vmid": g.get("vmid"),
            "type": "vm" if g.get("type") == "qemu" else "lxc",
            "name": g.get("name"),
            "status": status,
            "running": status == "running",
            "cpu_pct": round(float(g.get("cpu") or 0) * 100, 1),   # % of the guest's own vCPUs
            "cores": g.get("maxcpu"),
            "mem_used": g.get("mem"),
            "mem_total": g.get("maxmem"),
            "mem_pct": pct(g.get("mem") or 0, g.get("maxmem") or 0),
            "disk_used": g.get("disk") or None,                  # 0 for VMs without guest-agent fs info
            "disk_total": g.get("maxdisk"),
            "uptime_s": g.get("uptime"),
            "net_in": g.get("netin"),
            "net_out": g.get("netout"),
        })
    guests.sort(key=lambda x: x["vmid"] or 0)
    return {"host": host, "guests": guests}


# --------------------------------------------------------------------------- docker
INSPECT_CACHE = {}
HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")


def _ports(raw):
    out = []
    for p in raw or []:
        priv, typ = p.get("PrivatePort"), p.get("Type", "tcp")
        if p.get("PublicPort"):
            ip = p.get("IP") or "0.0.0.0"
            ip = f"[{ip}]" if ":" in ip else ip
            s = f"{ip}:{p['PublicPort']}->{priv}/{typ}"
        else:
            s = f"{priv}/{typ}"
        if s not in out:
            out.append(s)
    return sorted(out)


def _parse_ts(s):
    if not s or s.startswith("0001-"):
        return None
    try:
        s = re.sub(r"(\.\d{6})\d+", r"\1", s).replace("Z", "+00:00")
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _calc_stats(s):
    cpu, pre = s.get("cpu_stats") or {}, s.get("precpu_stats") or {}
    cpu_delta = (cpu.get("cpu_usage", {}).get("total_usage") or 0) - (pre.get("cpu_usage", {}).get("total_usage") or 0)
    sys_delta = (cpu.get("system_cpu_usage") or 0) - (pre.get("system_cpu_usage") or 0)
    online = cpu.get("online_cpus") or len(cpu.get("cpu_usage", {}).get("percpu_usage") or []) or 1
    cpu_pct = round(cpu_delta / sys_delta * online * 100, 2) if cpu_delta > 0 and sys_delta > 0 else 0.0
    m = s.get("memory_stats") or {}
    ms = m.get("stats") or {}
    usage = m.get("usage") or 0
    cache = ms.get("inactive_file", ms.get("total_inactive_file", 0)) or 0
    used = max(usage - cache, 0)
    limit = m.get("limit") or 0
    rx = tx = 0
    for net in (s.get("networks") or {}).values():
        rx += net.get("rx_bytes") or 0
        tx += net.get("tx_bytes") or 0
    return {"cpu_pct": cpu_pct, "mem_used": used, "mem_limit": limit, "mem_pct": pct(used, limit), "net_rx": rx, "net_tx": tx}


async def collect_docker(client: httpx.AsyncClient):
    r = await client.get(f"{DOCKER_URL}/containers/json", params={"all": "true"})
    r.raise_for_status()
    sem = asyncio.Semaphore(STATS_CONCURRENCY)
    now = datetime.now(timezone.utc)

    async def one(c):
        cid = c["Id"]
        name = (c.get("Names") or ["/" + cid[:12]])[0].lstrip("/")
        labels = c.get("Labels") or {}
        state = c.get("State") or "unknown"
        m = HEALTH_RE.search(c.get("Status") or "")
        health = (m.group(1).replace("health: ", "") if m else "none")
        item = {
            "name": name,
            "id": cid[:12],
            "image": c.get("Image"),
            "state": state,
            "running": state == "running",
            "health": health,
            "status_text": c.get("Status"),
            "compose_project": labels.get("com.docker.compose.project"),
            "compose_service": labels.get("com.docker.compose.service"),
            "ports": _ports(c.get("Ports")),
            "started_at": None,
            "uptime_s": None,
            "restart_count": None,
            "exit_code": None,
            "cpu_pct": 0.0, "mem_used": 0, "mem_limit": 0, "mem_pct": 0.0, "net_rx": 0, "net_tx": 0,
        }
        async with sem:
            # inspect: we only copy State fields out of it (it also contains env vars - never forwarded).
            # Cached for INSPECT_SECONDS; refreshed early when the status text changes (start/stop/health).
            cached = INSPECT_CACHE.get(cid)
            if not cached or time.time() - cached["ts"] > INSPECT_SECONDS or cached["status"] != c.get("Status"):
                try:
                    ir = await client.get(f"{DOCKER_URL}/containers/{cid}/json")
                    ir.raise_for_status()
                    j = ir.json()
                    st = j.get("State") or {}
                    cached = {"ts": time.time(), "status": c.get("Status"), "started": _parse_ts(st.get("StartedAt")),
                              "restarts": j.get("RestartCount"), "exit": st.get("ExitCode"),
                              "health": (st.get("Health") or {}).get("Status")}
                    INSPECT_CACHE[cid] = cached
                except Exception as e:  # keep going with list data
                    log.debug("inspect %s failed: %s", name, e)
            if cached:
                started = cached["started"]
                item["started_at"] = started.isoformat(timespec="seconds") if started else None
                if started and state == "running":
                    item["uptime_s"] = int((now - started).total_seconds())
                item["restart_count"] = cached["restarts"]
                item["exit_code"] = cached["exit"] if state != "running" else None
                if health == "none" and cached["health"]:
                    item["health"] = cached["health"]
            if state == "running":
                try:
                    sr = await client.get(f"{DOCKER_URL}/containers/{cid}/stats", params={"stream": "false"})
                    sr.raise_for_status()
                    item.update(_calc_stats(sr.json()))
                except Exception as e:
                    log.debug("stats %s failed: %s", name, e)
        return item

    listed = r.json()
    for cid in set(INSPECT_CACHE) - {c["Id"] for c in listed}:
        INSPECT_CACHE.pop(cid, None)
    items = await asyncio.gather(*(one(c) for c in listed))
    items.sort(key=lambda x: x["name"])
    return {"containers": items}


# --------------------------------------------------------------------------- pi-hole v6
class Pihole:
    def __init__(self):
        self.sid = None

    async def _auth(self, client):
        r = await client.post(f"{PIHOLE_URL}/api/auth", json={"password": PIHOLE_PASSWORD})
        if r.status_code == 401:
            raise RuntimeError("Pi-hole rejected the password (401)")
        if r.status_code == 429:
            raise RuntimeError("Pi-hole: too many sessions/logins (429) - wait a few minutes")
        r.raise_for_status()
        sess = r.json().get("session") or {}
        if not sess.get("valid"):
            raise RuntimeError("Pi-hole session not valid")
        self.sid = sess.get("sid")  # None when Pi-hole has no password at all

    async def get(self, client, path):
        if self.sid is None:
            await self._auth(client)
        for attempt in (1, 2):
            headers = {"X-FTL-SID": self.sid} if self.sid else {}
            r = await client.get(f"{PIHOLE_URL}{path}", headers=headers)
            if r.status_code == 401 and attempt == 1:
                self.sid = None
                await self._auth(client)
                continue
            r.raise_for_status()
            return r.json()

    async def logout(self, client):
        if self.sid:
            try:
                await client.delete(f"{PIHOLE_URL}/api/auth", headers={"X-FTL-SID": self.sid})
            except Exception:
                pass
            self.sid = None


PIHOLE = Pihole()


async def collect_pihole(client: httpx.AsyncClient):
    if not PIHOLE_PASSWORD:
        raise RuntimeError("PIHOLE_PASSWORD not set")
    summary = await PIHOLE.get(client, "/api/stats/summary")
    blocking = await PIHOLE.get(client, "/api/dns/blocking")
    q = summary.get("queries") or {}
    cl = summary.get("clients") or {}
    gr = summary.get("gravity") or {}
    state = blocking.get("blocking")
    recent = []
    try:  # newest blocked queries: domain + time only, never the client
        ql = await PIHOLE.get(client, f"/api/queries?upstream=blocklist&length={PIHOLE_RECENT}")
        for qq in ql.get("queries") or []:
            if qq.get("domain"):
                recent.append({"time": qq.get("time"), "domain": qq["domain"]})
    except Exception as e:
        log.debug("pihole recent blocked failed: %s", e)
    return {
        "recent_blocked": recent,
        "blocking": state == "enabled",
        "blocking_state": state,
        "blocking_timer_s": blocking.get("timer"),
        "queries_total": q.get("total"),          # rolling last 24 h
        "queries_blocked": q.get("blocked"),      # rolling last 24 h
        "percent_blocked": round(float(q.get("percent_blocked") or 0), 2),
        "unique_domains": q.get("unique_domains"),
        "queries_forwarded": q.get("forwarded"),
        "queries_cached": q.get("cached"),
        "clients_active": cl.get("active"),
        "clients_total": cl.get("total"),
        "domains_on_blocklist": gr.get("domains_being_blocked"),
        "gravity_last_update": gr.get("last_update"),
    }


# --------------------------------------------------------------------------- lte black box (/metrics, prometheus text)
METRIC_RE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+(\S+)')
LABEL_RE = re.compile(r'(\w+)="([^"]*)"')


async def collect_lte(client: httpx.AsyncClient):
    r = await client.get(LTE_METRICS_URL)
    r.raise_for_status()
    ping, loss, dns = {}, {}, {}
    out = {"state": None, "state_code": None, "http_ms": None, "http_status": None, "ip_changes": None, "last_round_age_s": None}
    for line in r.text.splitlines():
        m = METRIC_RE.match(line)
        if not m or not m.group(1).startswith("lte_"):
            continue
        name, labels, raw = m.group(1), dict(LABEL_RE.findall(m.group(2) or "")), m.group(3)
        try:
            v = float(raw)
        except ValueError:
            continue
        if name == "lte_ping_ms":
            ping[labels.get("target", "?")] = round(v, 1)
        elif name == "lte_ping_loss_percent":
            loss[labels.get("target", "?")] = round(v, 1)
        elif name == "lte_dns_ms":
            dns[labels.get("resolver", "?")] = round(v, 1)
        elif name == "lte_http_ms":
            out["http_ms"] = round(v)
        elif name == "lte_http_status_code":
            out["http_status"] = int(v)
        elif name == "lte_state" and v == 1:
            out["state"] = labels.get("state")
        elif name == "lte_state_code":
            out["state_code"] = int(v)
        elif name == "lte_ip_changes_total":
            out["ip_changes"] = int(v)
        elif name == "lte_last_round_timestamp_seconds":
            out["last_round_age_s"] = round(time.time() - v)
    out.update(ping_ms=ping, loss_pct=loss, dns_ms=dns,
               ping_avg_ms=round(sum(ping.values()) / len(ping), 1) if ping else None,
               loss_max_pct=max(loss.values()) if loss else None)
    return out


# --------------------------------------------------------------------------- disk (node-exporter via prometheus)
async def collect_disk(client: httpx.AsyncClient):
    sel = "|".join(DISK_MOUNTS)  # plain paths; promql regex is fully anchored
    res = {}
    for metric, key in (("node_filesystem_size_bytes", "size"), ("node_filesystem_avail_bytes", "avail")):
        r = await client.get(f"{PROM_URL}/api/v1/query", params={"query": f'{metric}{{mountpoint=~"{sel}"}}'})
        r.raise_for_status()
        for item in (r.json().get("data") or {}).get("result") or []:
            mp = item["metric"].get("mountpoint")
            res.setdefault(mp, {})[key] = float(item["value"][1])
    out = {}
    for mp, v in res.items():
        size, avail = v.get("size") or 0, v.get("avail") or 0
        out[mp] = {"size": int(size), "used": int(size - avail), "pct": pct(size - avail, size)}
    if not out:
        raise RuntimeError("no node_filesystem series for " + ",".join(DISK_MOUNTS))
    return out


# --------------------------------------------------------------------------- job radar (read-only sqlite, one profile only)
JR_SQL = """
select count(distinct case when replace(substr(created_at,1,19),'T',' ') >= datetime('now','-1 day') then job_id end),
       count(distinct job_id),
       max(created_at)
from evaluations
where profile_key = ? and status = 'pass' and hidden = 0 and user_hidden = 0
"""


def _jobradar_query():
    if not os.path.isfile(JOBRADAR_DB):
        raise RuntimeError("JOBRADAR_DB not mounted")
    last = None
    for uri in (f"file:{JOBRADAR_DB}?mode=ro", f"file:{JOBRADAR_DB}?immutable=1"):  # immutable = fallback for WAL on a ro mount
        try:
            con = sqlite3.connect(uri, uri=True, timeout=3)
            try:
                new24, inbox, latest = con.execute(JR_SQL, (JOBRADAR_PROFILE,)).fetchone()
            finally:
                con.close()
            return {"new_24h": new24 or 0, "inbox": inbox or 0, "latest": latest}
        except sqlite3.Error as e:
            last = e
    raise RuntimeError(f"sqlite: {last}")


async def collect_jobradar(client):
    return await asyncio.to_thread(_jobradar_query)


# --------------------------------------------------------------------------- poller
async def run_source(name, fn, client):
    try:
        data = await fn(client)
        STATE[name].update(ok=True, error=None, updated_at=now_iso(), ts=time.time(), data=data)
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        if STATE[name]["error"] != msg:
            log.warning("%s poll failed: %s", name, msg)
        STATE[name].update(ok=False, error=msg)  # keep last good data, frontend sees age_s


async def poller(clients):
    tick = 0
    while True:
        t0 = time.monotonic()
        jobs = [
            run_source("proxmox", collect_proxmox, clients["proxmox"]),
            run_source("docker", collect_docker, clients["docker"]),
            run_source("pihole", collect_pihole, clients["pihole"]),
            run_source("lte", collect_lte, clients["local"]),
        ]
        if tick % SLOW_EVERY == 0:
            jobs += [run_source("disk", collect_disk, clients["local"]), run_source("jobradar", collect_jobradar, None)]
        await asyncio.gather(*jobs)
        tick += 1
        await asyncio.sleep(max(1.0, POLL_SECONDS - (time.monotonic() - t0)))


@asynccontextmanager
async def lifespan(app):
    timeout = httpx.Timeout(15.0, connect=5.0)
    clients = {
        "proxmox": httpx.AsyncClient(timeout=timeout, verify=PVE_VERIFY_TLS),
        "docker": httpx.AsyncClient(timeout=timeout),
        "pihole": httpx.AsyncClient(timeout=timeout, verify=PIHOLE_VERIFY_TLS),
        "local": httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)),
    }
    task = asyncio.create_task(poller(clients))
    log.info("skyport-api started, polling every %ss", POLL_SECONDS)
    try:
        yield
    finally:
        task.cancel()
        await PIHOLE.logout(clients["pihole"])
        for c in clients.values():
            await c.aclose()


app = FastAPI(title="Skyport status API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["GET"], allow_headers=[], allow_credentials=False)

NO_STORE = {"Cache-Control": "no-store"}


WEB_INDEX = os.getenv("WEB_INDEX", "/srv/web/index.html")


@app.get("/")
async def index():
    # the Skyport scene (downloaded index.html), served same-origin so /api/status needs no CORS
    if os.path.isfile(WEB_INDEX):
        return FileResponse(WEB_INDEX, media_type="text/html", headers=NO_STORE)
    return JSONResponse({"service": "skyport-api", "hint": "copy the Skyport index.html into ./web/"}, status_code=404)


@app.get("/api/health")
async def health():
    return JSONResponse({"ok": True, "sources": {k: v["ok"] for k, v in STATE.items()}}, headers=NO_STORE)


@app.get("/api/status")
async def status():
    t = time.time()
    px = STATE["proxmox"]["data"] or {}
    dk = STATE["docker"]["data"] or {}
    ph = STATE["pihole"]["data"]
    containers = dk.get("containers") or []
    guests = px.get("guests") or []
    host = px.get("host")
    body = {
        "ok": all(STATE[s]["ok"] for s in CORE_SOURCES),
        "generated_at": now_iso(),
        "poll_seconds": POLL_SECONDS,
        "sources": {
            s: {
                "ok": STATE[s]["ok"],
                "error": STATE[s]["error"],
                "updated_at": STATE[s]["updated_at"],
                "age_s": round(t - STATE[s]["ts"], 1) if STATE[s]["ts"] else None,
            }
            for s in SOURCES
        },
        "summary": {
            "host_cpu_pct": host["cpu_pct"] if host else None,
            "host_mem_pct": host["mem_pct"] if host else None,
            "guests_running": sum(g["running"] for g in guests),
            "guests_total": len(guests),
            "containers_running": sum(c["running"] for c in containers),
            "containers_total": len(containers),
            "containers_unhealthy": sum(c["health"] == "unhealthy" for c in containers),
            "containers_cpu_pct": round(sum(c["cpu_pct"] for c in containers), 2),
            "pihole_blocking": ph["blocking"] if ph else None,
            "pihole_blocked_24h": ph["queries_blocked"] if ph else None,
        },
        "host": host,
        "guests": guests,
        "containers": containers,
        "pihole": ph,
        "lte": STATE["lte"]["data"],
        "disk": STATE["disk"]["data"],
        "jobradar": STATE["jobradar"]["data"],
    }
    return JSONResponse(body, headers=NO_STORE)
