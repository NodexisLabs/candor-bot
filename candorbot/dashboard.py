"""Operator dashboard — see the bot's data and push changelogs, graphically.

A single-file stdlib web app (``http.server``, no dependencies). It reads the
bot's SQLite **read-only** and serves a
localhost page with cross-server moderation stats, recent actions (terms masked),
and a changelog publisher that posts as the bot and cross-posts to followers.

SECURITY: bound to 127.0.0.1 only. It carries the bot token (it can publish), so
it must never be exposed — reach it over an SSH tunnel on a VPS, never a public
port.

Run:  python -m candorbot.dashboard            # http://127.0.0.1:8344
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from candorbot import __version__, changelog
from candorbot.config import load_config
from candorbot.moderation import mask_term
from candorbot.rules import category_for, load_rulebook

_CTX: dict = {}   # db_path, rulebook, token, channel_id (set in main)


# --- data layer (read-only sqlite) ---------------------------------------

def _stats(db_path: str, rulebook) -> dict:
    s = {"total": 0, "d24": 0, "d7": 0, "servers": 0, "by_rule": {}, "by_guild": [],
         "recent": [], "version": __version__,
         "changelog_history": changelog.load_history(10),
         "changelog_ready": bool(_CTX.get("token") and _CTX.get("channel_id"))}
    if not os.path.exists(db_path):
        return s
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA busy_timeout=3000")
        now = time.time()
        one = lambda q, p=(): con.execute(q, p).fetchone()["c"]
        s["total"] = one("SELECT COUNT(*) c FROM mod_log")
        s["d24"] = one("SELECT COUNT(*) c FROM mod_log WHERE ts>?", (now - 86400,))
        s["d7"] = one("SELECT COUNT(*) c FROM mod_log WHERE ts>?", (now - 7 * 86400,))
        s["servers"] = one("SELECT COUNT(DISTINCT guild_id) c FROM mod_log")
        for r in con.execute("SELECT tier, COUNT(*) c FROM mod_log GROUP BY tier"):
            rule = rulebook.rule_for(category_for(r["tier"]))
            rid = rule.id if rule else "?"
            s["by_rule"][rid] = s["by_rule"].get(rid, 0) + r["c"]
        s["by_guild"] = [{"guild": str(r["guild_id"]), "count": r["c"]} for r in con.execute(
            "SELECT guild_id, COUNT(*) c FROM mod_log GROUP BY guild_id ORDER BY c DESC LIMIT 25")]
        for r in con.execute("SELECT guild_id, tier, action, trace_json, ts FROM mod_log "
                             "ORDER BY ts DESC LIMIT 25"):
            try:
                tr = json.loads(r["trace_json"])
                terms = ", ".join(mask_term(m.get("term", ""))
                                  for m in tr.get("matches", []) if m.get("term"))
            except Exception:
                terms = ""
            rule = rulebook.rule_for(category_for(r["tier"]))
            s["recent"].append({"guild": str(r["guild_id"]), "rule": rule.id if rule else "?",
                                 "terms": terms, "action": r["action"], "ts": r["ts"]})
    except sqlite3.Error:
        pass   # mid-write / locked — return what we have
    finally:
        con.close()
    return s


# --- the page (static; JS fills it from /api/stats) ----------------------

_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>Candor Bot — Operator</title>
<style>
 :root{--bg:#0e1116;--card:#171c26;--line:#232a36;--ink:#e6edf3;--dim:#8b97a8;
       --good:#2ea043;--bad:#cc4444;--accent:#5865f2}
 *{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--ink);
   font:14px/1.5 ui-sans-serif,system-ui,Segoe UI,Roboto,sans-serif}
 .wrap{max-width:980px;margin:0 auto;padding:28px 20px 60px}
 h1{font-size:20px;margin:0 0 2px} .sub{color:var(--dim);margin:0 0 22px}
 .grid{display:grid;gap:14px;grid-template-columns:repeat(4,1fr);margin-bottom:22px}
 .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
 .card .n{font-size:28px;font-weight:700} .card .l{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
 .panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:18px}
 .panel h2{font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--dim);margin:0 0 14px}
 .bar{height:22px;background:#0e1116;border-radius:6px;overflow:hidden;margin:6px 0}
 .bar>span{display:block;height:100%;background:linear-gradient(90deg,var(--accent),#7b86f5)}
 .row{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid var(--line)}
 .row:last-child{border:0} .mono{font-variant-numeric:tabular-nums;color:var(--dim)}
 table{width:100%;border-collapse:collapse} th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);font-size:13px}
 th{color:var(--dim);font-weight:600;font-size:11px;text-transform:uppercase}
 textarea{width:100%;min-height:90px;background:#0e1116;border:1px solid var(--line);border-radius:8px;
          color:var(--ink);padding:10px;font:inherit;resize:vertical}
 button{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:10px 16px;font-weight:600;cursor:pointer}
 button:disabled{opacity:.5;cursor:not-allowed}
 .note{color:var(--dim);font-size:12px;margin-top:8px} .ok{color:var(--good)} .err{color:var(--bad)}
 .pill{display:inline-block;background:#0e1116;border:1px solid var(--line);border-radius:20px;padding:2px 10px;color:var(--dim);font-size:12px}
</style></head><body><div class="wrap">
 <h1>🛡️ Candor Bot — Operator <span class="pill" id="ver"></span></h1>
 <p class="sub">Read-only view of moderation activity across every server, plus changelog publishing. Refreshes every 15s.</p>
 <div class="grid">
   <div class="card"><div class="n" id="total">–</div><div class="l">Actions (all time)</div></div>
   <div class="card"><div class="n" id="d24">–</div><div class="l">Last 24 hours</div></div>
   <div class="card"><div class="n" id="d7">–</div><div class="l">Last 7 days</div></div>
   <div class="card"><div class="n" id="servers">–</div><div class="l">Servers</div></div>
 </div>
 <div class="panel"><h2>Enforcement by rule</h2><div id="rules"></div></div>
 <div class="panel"><h2>Top servers</h2><div id="guilds"></div></div>
 <div class="panel"><h2>Recent actions <span class="pill">terms masked</span></h2>
   <table><thead><tr><th>When</th><th>Server</th><th>Rule</th><th>Matched</th><th>Action</th></tr></thead>
   <tbody id="recent"></tbody></table></div>
 <div class="panel"><h2>Recent changelogs</h2><div id="changelogs"></div></div>
 <div class="panel"><h2>Publish a changelog</h2>
   <textarea id="msg" placeholder="v0.1 — added /status, /help, /bug; mod-log masks caught words"></textarea>
   <div style="margin-top:10px"><button id="pub">Post &amp; Publish</button>
     <span class="note" id="pubnote"></span></div>
 </div>
</div>
<script>
const $=id=>document.getElementById(id);
function esc(s){return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
function ago(ts){const d=Date.now()/1000-ts;if(d<60)return Math.floor(d)+'s';if(d<3600)return Math.floor(d/60)+'m';
  if(d<86400)return Math.floor(d/3600)+'h';return Math.floor(d/86400)+'d';}
async function load(){
  const s=await (await fetch('/api/stats')).json();
  $('ver').textContent='v'+s.version; $('total').textContent=s.total; $('d24').textContent=s.d24;
  $('d7').textContent=s.d7; $('servers').textContent=s.servers;
  const max=Math.max(1,...Object.values(s.by_rule));
  $('rules').innerHTML=Object.keys(s.by_rule).length? Object.entries(s.by_rule).map(([k,v])=>
    `<div class="row"><span>${esc(k)}</span><span class="mono">${v}</span></div>
     <div class="bar"><span style="width:${Math.round(v/max*100)}%"></span></div>`).join(''):'<span class="note">No actions yet.</span>';
  const gmax=Math.max(1,...s.by_guild.map(g=>g.count));
  $('guilds').innerHTML=s.by_guild.length? s.by_guild.map(g=>
    `<div class="row"><span class="mono">${esc(g.guild)}</span><span class="mono">${g.count}</span></div>
     <div class="bar"><span style="width:${Math.round(g.count/gmax*100)}%"></span></div>`).join(''):'<span class="note">No servers yet.</span>';
  $('recent').innerHTML=s.recent.length? s.recent.map(r=>
    `<tr><td class="mono">${ago(r.ts)} ago</td><td class="mono">${esc(r.guild)}</td><td>${esc(r.rule)}</td>
     <td>${esc(r.terms)||'—'}</td><td>${esc(r.action)}</td></tr>`).join(''):'<tr><td colspan=5 class="note">No actions yet.</td></tr>';
  $('changelogs').innerHTML=(s.changelog_history||[]).length? s.changelog_history.map(c=>
    `<div class="row"><span>${esc((c.message||'').slice(0,90))}${(c.message||'').length>90?'…':''}</span>
     <span class="mono">${c.published?'<span class="ok">published</span>':'posted'} · ${ago(c.ts)} ago</span></div>`).join(''):'<span class="note">No changelogs yet.</span>';
  const pub=$('pub'); pub.disabled=!s.changelog_ready;
  $('pubnote').innerHTML=s.changelog_ready?'':'<span class="err">Set DISCORD_TOKEN + [support] announce_channel_id to enable.</span>';
}
$('pub').onclick=async()=>{
  const msg=$('msg').value.trim(); if(!msg)return;
  $('pub').disabled=true; $('pubnote').textContent='Publishing…';
  try{ const r=await (await fetch('/api/changelog',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({message:msg})})).json();
    $('pubnote').innerHTML=r.ok?`<span class="ok">${r.published?'Published to followers':'Posted (channel not an Announcement channel)'} ✓</span>`
                               :`<span class="err">${esc(r.error||'failed')}</span>`;
    if(r.ok&&r.published)$('msg').value=''; }
  catch(e){$('pubnote').innerHTML='<span class="err">Request failed</span>';}
  $('pub').disabled=false; load();
};
load(); setInterval(load,15000);
</script></body></html>"""


# --- http handler ---------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index"):
            self._send(200, _PAGE, "text/html; charset=utf-8")
        elif self.path == "/api/stats":
            self._send(200, json.dumps(_stats(_CTX["db_path"], _CTX["rulebook"])))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/api/changelog":
            self._send(404, json.dumps({"error": "not found"}))
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
            msg = (json.loads(self.rfile.read(n) or b"{}").get("message") or "").strip()
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "bad request"}))
            return
        if not msg:
            self._send(400, json.dumps({"ok": False, "error": "empty message"}))
            return
        if not (_CTX.get("token") and _CTX.get("channel_id")):
            self._send(400, json.dumps({"ok": False, "error": "changelog not configured"}))
            return
        try:
            content = msg[:changelog.MAX_LEN]
            mid, published = asyncio.run(changelog.post_and_publish(
                _CTX["token"], _CTX["channel_id"], content))
            changelog.record_post(content, mid, published, ts=time.time())
            self._send(200, json.dumps({"ok": True, "message_id": mid, "published": published}))
        except Exception as exc:
            self._send(200, json.dumps({"ok": False, "error": str(exc)[:300]}))


def main() -> None:
    ap = argparse.ArgumentParser(prog="candorbot.dashboard")
    ap.add_argument("--port", type=int, default=8344)
    ap.add_argument("--config", default=os.environ.get("CANDORBOT_CONFIG", "config.toml"))
    args = ap.parse_args()

    cfg = load_config(args.config)
    _CTX.update(
        db_path=cfg.storage.db_path,
        rulebook=load_rulebook(),
        token=os.environ.get("DISCORD_TOKEN", ""),
        channel_id=cfg.support.announce_channel_id,
    )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Candor Bot operator dashboard → http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    if not _CTX["token"]:
        print("  note: DISCORD_TOKEN not set — changelog publishing disabled.")
    if not _CTX["channel_id"]:
        print("  note: [support] announce_channel_id not set — changelog publishing disabled.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
