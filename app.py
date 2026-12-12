import json, os, platform, shutil, subprocess, time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Para monitorar outro serviço, adicione: (nome, texto procurado nos processos)
SERVICES = [("SSH", "sshd"), ("Túnel Cloudflare", "cloudflared"), ("Servidor web", "app.py")]

PAGE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Servidor caseiro</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>📱</text></svg>">
<style>
:root{--bg:#f3f4f8;--card:#fff;--text:#161a2b;--muted:#6b7280;--line:#e5e7ee;--track:#e8eaf2;--ok:#16a34a;--warn:#d97706;--bad:#dc2626}
@media(prefers-color-scheme:dark){:root{--bg:#0b1020;--card:#141a2e;--text:#e8ecf4;--muted:#8b95b0;--line:#222a44;--track:#232b47;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:32px 20px 48px}
header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin-bottom:28px}
h1{margin:0;font-size:26px}
.tag{margin:4px 0 0;color:var(--muted);font-size:14px}
.pill{padding:6px 14px;border-radius:999px;font-size:13px;font-weight:600}
.pill.ok{color:var(--ok);background:rgba(34,197,94,.14)}
.pill.bad{color:var(--bad);background:rgba(239,68,68,.14)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin-bottom:16px}
.grid.two{grid-template-columns:repeat(auto-fit,minmax(300px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;box-shadow:0 4px 20px rgba(0,0,0,.05)}
h2{margin:0;font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.gauge{--c:var(--ok);position:relative;width:120px;height:120px;margin:16px auto 12px;border-radius:50%;display:grid;place-items:center;background:conic-gradient(var(--c) calc(var(--p)*1%),var(--track) 0)}
.gauge::before{content:"";position:absolute;inset:11px;border-radius:50%;background:var(--card)}
.gauge b{position:relative;font-size:22px}
.gauge.warn{--c:var(--warn)}.gauge.bad{--c:var(--bad)}
.sub{margin:0;text-align:center;color:var(--muted);font-size:13px}
ul{list-style:none;margin:12px 0 0;padding:0}
li{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid var(--line)}
li:first-child{border-top:0}
em{font-style:normal;font-size:13px;font-weight:600}
em.ok{color:var(--ok)}em.bad{color:var(--bad)}
dl{margin:12px 0 0;display:grid;grid-template-columns:auto 1fr;gap:10px 16px;font-size:14px}
dt{color:var(--muted)}dd{margin:0;text-align:right}
footer{margin-top:24px;text-align:center;color:var(--muted);font-size:13px}
#offline{display:none;margin-bottom:16px;padding:10px 14px;border-radius:12px;font-size:14px;color:var(--bad);background:rgba(239,68,68,.14)}
body.off #offline{display:block}
</style>
</head>
<body>
<div class="wrap">
<div id="offline">Sem conexão com o servidor. Tentando novamente…</div>
<div id="app">__APP__</div>
</div>
<script>
var app = document.getElementById("app");
setInterval(function () {
  fetch("/", { cache: "no-store" }).then(function (r) { return r.text(); }).then(function (t) {
    var d = new DOMParser().parseFromString(t, "text/html");
    app.innerHTML = d.getElementById("app").innerHTML;
    document.body.classList.remove("off");
  }).catch(function () { document.body.classList.add("off"); });
}, 5000);
</script>
</body>
</html>"""


BATTERY = {"CHARGING": "Carregando", "DISCHARGING": "Descarregando",
           "FULL": "Completa", "NOT_CHARGING": "Na tomada"}
HEALTH = {"GOOD": "Boa", "OVERHEAT": "Superaquecida", "DEAD": "Ruim", "COLD": "Fria",
          "OVER_VOLTAGE": "Sobretensão", "UNSPECIFIED_FAILURE": "Falha"}
BAT_CMD = os.path.join(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"),
                       "bin", "termux-battery-status")
_bat = {"t": 0, "data": None}
STARTED = time.time()


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return None


def gb(b):
    return "%.1f GB" % (b / 1073741824)


def dur(s):
    d, r = divmod(int(s), 86400)
    h, r = divmod(r, 3600)
    return ("%dd " % d if d else "") + "%dh %dmin" % (h, r // 60)


def level(p, inverse=False):
    if inverse:
        return "bad" if p < 20 else "warn" if p < 40 else "ok"
    return "ok" if p < 70 else "warn" if p < 90 else "bad"


def gauge(title, pct, label, sub, lvl):
    return ('<section class="card"><h2>%s</h2><div class="gauge %s" style="--p:%d"><b>%s</b></div>'
            '<p class="sub">%s</p></section>') % (title, lvl, pct, label, sub)


def processes():
    out = []
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            c = read("/proc/%s/cmdline" % pid)
            if c:
                out.append(c.replace("\0", " "))
    return out


def battery():
    # o comando é lento, então o resultado fica em cache por 15 segundos
    if time.time() - _bat["t"] > 15:
        try:
            out = subprocess.run([BAT_CMD], capture_output=True, text=True, timeout=8).stdout
            _bat["data"] = json.loads(out)
        except Exception:
            _bat["data"] = None
        _bat["t"] = time.time()
    return _bat["data"]


def cpu():
    cur, mx = [], []
    for i in range(os.cpu_count() or 0):
        base = "/sys/devices/system/cpu/cpu%d/cpufreq/" % i
        c, m = read(base + "scaling_cur_freq"), read(base + "cpuinfo_max_freq")
        if c and m:
            cur.append(int(c))
            mx.append(int(m))
    return cur, mx


def fragment():
    mem = {}
    for line in (read("/proc/meminfo") or "").splitlines():
        k, v = line.split(":", 1)
        mem[k] = int(v.split()[0]) * 1024
    total, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    used = total - avail
    mp = round(used * 100 / total) if total else 0

    disk = shutil.disk_usage(os.path.expanduser("~"))
    dp = round(disk.used * 100 / disk.total)

    cur, mx = cpu()
    if cur:
        cp = round(sum(cur) * 100 / sum(mx))
        avg = ("%.2f" % (sum(cur) / len(cur) / 1000000)).replace(".", ",")
        cpu_card = gauge("CPU · clock", cp, "%d%%" % cp,
                         "%s GHz médios · %d núcleos" % (avg, len(cur)), "ok" if cp < 90 else "warn")
    else:
        cpu_card = gauge("CPU · clock", 0, "—", "indisponível", "ok")

    bat = battery()
    if bat and "percentage" in bat:
        b = int(bat["percentage"])
        bat_card = gauge("Bateria", b, "%d%%" % b, BATTERY.get(bat.get("status", ""), ""), level(b, True))
    else:
        bat_card = gauge("Bateria", 0, "—", "indisponível", "ok")

    ps = processes()
    rows, down = "", 0
    for name, needle in SERVICES:
        ok = any(needle in p for p in ps)
        down += not ok
        rows += '<li><span>%s</span><em class="%s">%s</em></li>' % (
            escape(name), "ok" if ok else "bad", "Ativo" if ok else "Parado")
    pill = ('<span class="pill ok">Tudo certo</span>' if not down
            else '<span class="pill bad">%d serviço(s) parado(s)</span>' % down)

    up = read("/proc/uptime")
    uptime = dur(float(up.split()[0])) if up else "n/d"
    system = [("Tempo ligado", uptime), ("Kernel", platform.release()),
              ("Arquitetura", platform.machine()), ("Núcleos", str(os.cpu_count())),
              ("Python", platform.python_version())]
    if bat:
        if bat.get("temperature") is not None:
            system.append(("Temp. bateria", "%.0f °C" % bat["temperature"]))
        if bat.get("health"):
            system.append(("Saúde da bateria", HEALTH.get(bat["health"], bat["health"].title())))
    t = read("/sys/class/thermal/thermal_zone0/temp")
    if t and t.lstrip("-").isdigit():
        system.append(("Temp. interna", "%.0f °C" % (int(t) / 1000)))
    dl = "".join("<dt>%s</dt><dd>%s</dd>" % (k, escape(v)) for k, v in system)

    return (
        '<header><div><h1>📱 Servidor caseiro</h1><p class="tag">Xiaomi Mi 8 Lite · Android</p></div>%s</header>'
        '<div class="grid">%s%s%s%s</div>'
        '<div class="grid two"><section class="card"><h2>Serviços</h2><ul>%s</ul></section>'
        '<section class="card"><h2>Sistema</h2><dl>%s</dl></section></div>'
        '<footer>Atualizado às %s · a página atualiza a cada 5 segundos</footer>'
    ) % (
        pill,
        gauge("Memória", mp, "%d%%" % mp, "%s de %s" % (gb(used), gb(total)), level(mp)),
        gauge("Disco", dp, "%d%%" % dp, "%s de %s" % (gb(disk.used), gb(disk.total)), level(dp)),
        bat_card,
        cpu_card,
        rows, dl, time.strftime("%H:%M:%S"),
    )


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = PAGE.replace("__APP__", fragment()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/health":
            body = json.dumps({"status": "ok", "uptime": int(time.time() - STARTED)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
