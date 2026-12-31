"""Zero-dependency HTTP gateway + self-contained Jarvis Live Demo Web Console."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .alerts import AuxiliaryAlertSender, build_alert_sender_from_env
from .brains.base import BrainMode
from .brains.registry import create_brain, list_supported_brains
from .env_loader import load_dotenv_file
from .executors import DeviceExecutor, HomeAssistantExecutor, MockHomeExecutor
from .gadget_hub import GadgetHub, GadgetRealtimeBridge
from .gadget_hub.open_xiaoai_adapter import handle_open_xiaoai_connection
from .gadget_hub.ws_transport import WebSocketConnection, WebSocketProtocolError, compute_accept_key, parse_upgrade_headers
from .gadget_hub.xiaozhi_adapter import handle_xiaozhi_connection
from .jarvis import JarvisOrchestrator, TurnConflictError
from .openai_endpoint import build_chat_completion_response, build_models_response, extract_user_text, iter_sse_chunks
from .security import JarvisConfig, load_jarvis_config

_CONSOLE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HomeVoice Jarvis · Zero-Trust Multi-Brain Gateway</title>
<style>
  :root {
    --bg: #070b14; --panel: #101727; --line: #1f2b44; --text: #e6eefc;
    --muted: #8fa3c7; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --bad: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui,-apple-system,"Segoe UI",sans-serif; background: radial-gradient(circle at top,#11203a 0%,var(--bg) 52%); color: var(--text); min-height: 100vh; }
  .wrap { max-width: 960px; margin: 0 auto; padding: 24px 16px 48px; }
  header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; }
  h1 { margin: 0; font-size: 22px; letter-spacing: 0.4px; }
  .sub { color: var(--muted); font-size: 13px; margin-top: 4px; }
  .pill { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border-radius: 999px; background: var(--panel); border: 1px solid var(--line); font-size: 12px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); }
  .card { background: rgba(16,23,39,.92); border: 1px solid var(--line); border-radius: 14px; padding: 16px; margin-bottom: 14px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
  button { cursor: pointer; border-radius: 10px; border: 1px solid var(--line); background: #162238; color: var(--text); padding: 8px 12px; font-size: 13px; transition: border-color .15s,transform .1s; }
  button:hover { border-color: var(--accent); }
  button:active { transform: scale(.98); }
  button.primary { background: #0284c7; border-color: #38bdf8; font-weight: 600; }
  button.danger { border-color: rgba(239,68,68,.5); color: #fecaca; }
  button.warn { border-color: rgba(245,158,11,.5); color: #fde68a; }
  .row { display: flex; gap: 8px; }
  input[type=text] { flex: 1; background: #09101d; border: 1px solid var(--line); border-radius: 10px; color: var(--text); padding: 10px 12px; font-size: 14px; }
  .feed { display: flex; flex-direction: column; gap: 10px; max-height: 360px; overflow-y: auto; }
  .msg { padding: 12px; border-radius: 12px; border: 1px solid var(--line); background: #0b1220; font-size: 13px; line-height: 1.5; }
  .msg .meta { font-size: 11px; color: var(--muted); margin-bottom: 4px; display: flex; justify-content: space-between; gap: 8px; }
  .tag { padding: 1px 7px; border-radius: 999px; font-size: 11px; border: 1px solid var(--line); }
  .tag.local { color: #86efac; border-color: rgba(34,197,94,.4); }
  .tag.brain { color: #7dd3fc; border-color: rgba(56,189,248,.4); }
  .tag.block { color: #fca5a5; border-color: rgba(239,68,68,.4); }
  .tag.confirm { color: #fde68a; border-color: rgba(245,158,11,.4); }
  .audit { font-family: ui-monospace,Consolas,monospace; font-size: 11.5px; color: var(--muted); max-height: 220px; overflow-y: auto; white-space: pre-wrap; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  @media (max-width: 720px) { .grid { grid-template-columns: 1fr; } }
  .confirm-box { display: none; margin-top: 10px; padding: 10px; border-radius: 10px; border: 1px solid rgba(245,158,11,.45); background: rgba(245,158,11,.08); font-size: 13px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>HomeVoice Jarvis Console</h1>
      <div class="sub">快慢双脑路由 · 豆包 / DeepSeek / Qwen / Gemini / Ollama · 零信任物理安全阀</div>
    </div>
    <div class="pill"><span class="dot" id="dot"></span><span id="statusText">连接中...</span></div>
  </header>

  <section class="card">
    <div class="row" style="align-items:center;margin-bottom:10px">
      <input id="apiToken" type="password" placeholder="可选 Bearer Token（仅内存持有，不持久化）" style="flex:1;background:#09101d;border:1px solid var(--line);border-radius:10px;color:var(--text);padding:8px 10px;font-size:13px" autocomplete="off">
      <button onclick="refreshHealth()">刷新状态</button>
    </div>
    <div class="chips">
      <button onclick="sendText('打开客厅灯')">打开客厅灯 (本地快路径)</button>
      <button onclick="sendText('客厅灯亮度调到50%')">亮度调到 50% (大脑工具)</button>
      <button onclick="sendText('家里现在状态怎么样')">查全屋状态 (Tier 0)</button>
      <button class="warn" onclick="sendText('打开鱼缸加热棒')">打开鱼缸加热棒 (Tier 2 确认)</button>
      <button class="danger" onclick="sendText('打开大门门锁')">打开大门门锁 (Tier X 拦截)</button>
      <button class="danger" onclick="sendText('关掉NAS插座')">关掉 NAS 插座 (Tier X 保护)</button>
      <button onclick="sendText('别开灯')">别开灯 (否定拦截)</button>
    </div>
    <div class="row">
      <input id="prompt" type="text" placeholder="输入中文指令或问题，例如：主卧空调设到24度" onkeydown="if(event.key==='Enter')sendInput()">
      <button class="primary" onclick="sendInput()">发送</button>
    </div>
    <div id="confirmBox" class="confirm-box">
      <div id="confirmLabel"></div>
      <div class="row" style="margin-top:8px">
        <button class="primary" onclick="resolveConfirm(true)">批准执行 (approve: true)</button>
        <button class="danger" onclick="resolveConfirm(false)">拒绝执行</button>
      </div>
    </div>
  </section>

  <div class="grid">
    <section class="card">
      <div class="sub" style="margin-bottom:8px">对话与路由结果</div>
      <div id="feed" class="feed"></div>
    </section>
    <section class="card">
      <div class="sub" style="margin-bottom:8px;display:flex;justify-content:space-between">
        <span>SHA-256 审计链</span>
        <span id="chainBadge">-</span>
      </div>
      <div id="audit" class="audit"></div>
    </section>
  </div>

  <section class="card">
    <div class="sub" style="margin-bottom:8px;display:flex;justify-content:space-between;align-items:center">
      <span>在线 Gadget 与主动推送</span>
      <span id="gadgetCount">0 台在线</span>
    </div>
    <div id="gadgets" class="feed" style="margin-bottom:10px"></div>
    <div class="row" style="flex-wrap:wrap">
      <select id="pushMode" style="background:#09101d;border:1px solid var(--line);border-radius:10px;color:var(--text);padding:8px 10px;font-size:13px">
        <option value="last_active">自动 (last_active)</option>
        <option value="room">房间 (room)</option>
        <option value="device">设备 ID</option>
        <option value="broadcast">广播 (broadcast)</option>
      </select>
      <input id="pushTarget" type="text" placeholder="room 或 device_id（自动/广播留空）" style="max-width:220px">
      <input id="pushAgent" type="text" value="console" placeholder="source_agent" style="max-width:140px">
      <input id="pushText" type="text" placeholder="输入主动播报内容...">
      <button class="primary" onclick="sendPush()">发送推送</button>
    </div>
  </section>
</div>
<script>
let pendingConfirm = null;
function authHeaders(extra) {
  const h = Object.assign({}, extra || {});
  const tok = (document.getElementById('apiToken').value || '').trim();
  if (tok) h['Authorization'] = 'Bearer ' + tok;
  return h;
}
function clearNode(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
}
async function refreshHealth() {
  const r = await fetch('/health'); const d = await r.json();
  document.getElementById('statusText').textContent = `brain=${d.brain} · exec=${d.executor} · gadgets=${d.gadgets_online ?? 0} · audit=${d.audit_valid?'OK':'BROKEN'}(${d.audit_count})`;
  document.getElementById('dot').style.background = d.audit_valid ? '#22c55e' : '#ef4444';
  const a = await fetch('/v1/audit/recent?limit=12', { headers: authHeaders() });
  if (a.ok) {
    const ad = await a.json();
    document.getElementById('chainBadge').textContent = ad.chain_valid ? `CHAIN VALID (${ad.count})` : 'CHAIN INVALID';
    document.getElementById('audit').textContent = ad.entries.slice().reverse().map(e =>
      `[${e.tier}] ${e.outcome} · ${e.actor} · ${e.action} · ${e.reason}`
    ).join('\n') || '暂无审计记录';
  } else {
    document.getElementById('chainBadge').textContent = `AUTH ${a.status}`;
    document.getElementById('audit').textContent = '需要有效 Bearer Token 查看审计记录';
  }
  await refreshGadgets();
}
async function refreshGadgets() {
  const box = document.getElementById('gadgets');
  const countEl = document.getElementById('gadgetCount');
  const r = await fetch('/v1/gadgets', { headers: authHeaders() });
  clearNode(box);
  if (!r.ok) {
    countEl.textContent = `AUTH ${r.status}`;
    const empty = document.createElement('div');
    empty.className = 'sub';
    empty.textContent = '需要有效 Bearer Token 查看在线 Gadget';
    box.appendChild(empty);
    return;
  }
  const d = await r.json();
  const list = d.devices || [];
  countEl.textContent = `${list.length} 台在线`;
  if (!list.length) {
    const empty = document.createElement('div');
    empty.className = 'sub';
    empty.textContent = '暂无在线终端';
    box.appendChild(empty);
    return;
  }
  for (const g of list) {
    const item = document.createElement('div');
    item.className = 'msg';
    const meta = document.createElement('div');
    meta.className = 'meta';
    const left = document.createElement('span');
    left.textContent = `${g.device_id} · ${g.device_type} · room=${g.room}`;
    const right = document.createElement('span');
    right.className = 'tag ' + (g.dnd_active ? 'confirm' : 'local');
    right.textContent = g.dnd_active ? 'DND 开启' : 'DND 关闭';
    meta.appendChild(left);
    meta.appendChild(right);
    const info = document.createElement('div');
    info.style.display = 'flex';
    info.style.justifyContent = 'space-between';
    info.style.alignItems = 'center';
    info.style.gap = '8px';
    const stats = document.createElement('span');
    stats.textContent = `上行帧=${g.uplink_audio_frames ?? 0} · 打断=${g.barge_in_count ?? 0}`;
    const toggle = document.createElement('button');
    toggle.textContent = g.dnd_active ? '关闭免打扰' : '开启免打扰';
    toggle.onclick = async () => {
      const res = await fetch('/v1/devices/' + encodeURIComponent(g.device_id) + '/dnd', {
        method: 'POST',
        headers: authHeaders({'Content-Type': 'application/json'}),
        body: JSON.stringify({ dnd_active: !g.dnd_active })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        addMsg('DND 切换失败', `HTTP ${res.status}`, 'block', JSON.stringify(err));
      }
      await refreshGadgets();
    };
    info.appendChild(stats);
    info.appendChild(toggle);
    item.appendChild(meta);
    item.appendChild(info);
    box.appendChild(item);
  }
}
async function sendPush() {
  const mode = document.getElementById('pushMode').value;
  const target = (document.getElementById('pushTarget').value || '').trim();
  const agent = (document.getElementById('pushAgent').value || '').trim() || 'console';
  const text = (document.getElementById('pushText').value || '').trim();
  if (!text) return;
  const payload = { source_agent: agent, speak_text: text, respect_dnd: true };
  if (mode === 'broadcast') {
    payload.strategy = 'broadcast';
  } else if (mode === 'device') {
    if (!target) {
      addMsg('主动推送', '400', 'block', '请输入目标 device_id');
      return;
    }
    payload.device_id = target;
  } else if (mode === 'room') {
    if (!target) {
      addMsg('主动推送', '400', 'block', '请输入目标 room');
      return;
    }
    payload.room = target;
  }
  const r = await fetch('/v1/push', {
    method: 'POST',
    headers: authHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify(payload)
  });
  const d = await r.json().catch(() => ({}));
  addMsg('主动推送', `${r.status} · ${d.device_id || d.error || ''}`, r.ok ? 'local' : 'block', JSON.stringify(d));
  document.getElementById('pushText').value = '';
  refreshHealth();
}
function addMsg(title, badge, cls, body) {
  const el = document.createElement('div');
  el.className = 'msg';
  const meta = document.createElement('div');
  meta.className = 'meta';
  const t = document.createElement('span');
  t.textContent = title;
  const b = document.createElement('span');
  b.className = 'tag ' + cls;
  b.textContent = badge;
  meta.appendChild(t);
  meta.appendChild(b);
  const content = document.createElement('div');
  content.textContent = body;
  el.appendChild(meta);
  el.appendChild(content);
  document.getElementById('feed').prepend(el);
}
function showConfirm(res) {
  if (!res || !res.pending_confirm) return;
  pendingConfirm = { confirm_id: res.confirm_id, code: res.code };
  document.getElementById('confirmLabel').textContent = `高风险操作等待确认：单号 ${res.confirm_id}，验证码 ${res.code || '(见外部告警)'}`;
  document.getElementById('confirmBox').style.display = 'block';
}
async function resolveConfirm(approve) {
  if (!pendingConfirm) return;
  const r = await fetch('/v1/confirm/' + encodeURIComponent(pendingConfirm.confirm_id), {
    method: 'POST', headers: authHeaders({'Content-Type':'application/json'}),
    body: JSON.stringify({ approve, code: pendingConfirm.code || '' })
  });
  const d = await r.json();
  document.getElementById('confirmBox').style.display = 'none';
  pendingConfirm = null;
  addMsg('Tier 2 确认结果', approve ? 'APPROVED' : 'REJECTED', approve ? 'local' : 'block', JSON.stringify(d));
  refreshHealth();
}
async function sendInput() {
  const input = document.getElementById('prompt');
  const text = input.value.trim(); if (!text) return;
  input.value = ''; await sendText(text);
}
async function sendText(text) {
  const r = await fetch('/v1/chat', {
    method: 'POST', headers: authHeaders({'Content-Type':'application/json'}),
    body: JSON.stringify({ text })
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    addMsg(`你：${text}`, `HTTP ${r.status}`, 'block', d.error || d.reason || JSON.stringify(d));
    refreshHealth();
    return;
  }
  const isBlock = d.route === 'reject' || (d.tool_results || []).some(t => t.tier === 'TIER_X_FORBIDDEN') || (d.action_result && d.action_result.tier === 'TIER_X_FORBIDDEN');
  const confirmItem = (d.tool_results || []).find(t => t.pending_confirm) || (d.action_result && d.action_result.pending_confirm ? d.action_result : null);
  const cls = confirmItem ? 'confirm' : (isBlock ? 'block' : (d.path === 'local' ? 'local' : 'brain'));
  const badge = `${d.route} · ${d.latency_ms ?? 0}ms · brain=${d.brain_calls}`;
  addMsg(`你：${text}`, badge, cls, d.reply || JSON.stringify(d));
  if (confirmItem) showConfirm(confirmItem);
  refreshHealth();
}
refreshHealth();
</script>
</body>
</html>
"""


def _read_json(handler: BaseHTTPRequestHandler, max_bytes: int = 65536) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError:
        raise ValueError("invalid Content-Length") from None
    if length < 0 or length > max_bytes:
        raise ValueError("request body too large")
    raw = handler.rfile.read(length) if length else b"{}"
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("JSON body must be an object")
    return obj


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def validate_gateway_security(
    *,
    executor_name: str,
    host: str,
    api_token: str,
    allow_inline_demo_confirm: bool,
    allow_unauthenticated_mock_demo: bool = False,
) -> None:
    """Enforce production isolation and refuse unsafe unauthenticated binds."""
    normalized_exec = executor_name.strip().lower()
    if normalized_exec == "homeassistant" and allow_inline_demo_confirm:
        raise ValueError(
            "allow_inline_demo_confirm must be false when executor is homeassistant (fail-closed)"
        )
    if not _is_loopback_host(host) and not api_token.strip():
        if normalized_exec == "mock" and allow_unauthenticated_mock_demo:
            return
        raise ValueError(
            "HOMEVOICE_API_TOKEN is required when binding to a non-loopback host "
            f"({host}); pass --allow-unauthenticated-mock-demo only for mock demos"
        )


def build_tls_context(tls_cert: Path | None, tls_key: Path | None) -> ssl.SSLContext | None:
    """Build a TLS 1.2+ server SSLContext when both cert and key paths are provided."""
    if tls_cert is None and tls_key is None:
        return None
    if tls_cert is None or tls_key is None:
        raise ValueError("both --tls-cert and --tls-key must be provided together")
    if not tls_cert.is_file():
        raise ValueError(f"TLS certificate file not found: {tls_cert}")
    if not tls_key.is_file():
        raise ValueError(f"TLS private key file not found: {tls_key}")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(tls_cert), keyfile=str(tls_key))
    return ctx


class _GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        gadget_hub: GadgetHub,
        *,
        tls_context: ssl.SSLContext | None = None,
    ) -> None:
        self.gadget_hub = gadget_hub
        self.tls_context = tls_context
        super().__init__(server_address, handler_cls)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        if self.tls_context is not None:
            prev_timeout = request.gettimeout()
            tls_sock: Any = None
            try:
                request.settimeout(5.0)
                tls_sock = self.tls_context.wrap_socket(request, server_side=True)
                tls_sock.settimeout(prev_timeout)
            except (ssl.SSLError, OSError):
                self.shutdown_request(tls_sock if tls_sock is not None else request)
                return
            super().process_request_thread(tls_sock, client_address)
            return
        super().process_request_thread(request, client_address)

    def server_close(self) -> None:
        self.gadget_hub.close_all()
        super().server_close()


def _urgent_agents_from_env() -> frozenset[str]:
    raw = os.getenv("HOMEVOICE_URGENT_PUSH_AGENTS", "")
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def create_server(
    orchestrator: JarvisOrchestrator,
    *,
    host: str = "127.0.0.1",
    port: int = 18780,
    api_token: str = "",
    executor_name: str = "mock",
    allow_unauthenticated_mock_demo: bool = False,
    gadget_hub: GadgetHub | None = None,
    tls_cert: Path | None = None,
    tls_key: Path | None = None,
    screen_alert_device: str = "",
) -> ThreadingHTTPServer:
    validate_gateway_security(
        executor_name=executor_name,
        host=host,
        api_token=api_token,
        allow_inline_demo_confirm=orchestrator.config.policy.allow_inline_demo_confirm,
        allow_unauthenticated_mock_demo=allow_unauthenticated_mock_demo,
    )
    tls_context = build_tls_context(tls_cert, tls_key)
    if gadget_hub is not None:
        hub = gadget_hub
    else:
        bridge = None
        if (
            getattr(orchestrator.brain, "mode", None) == BrainMode.REALTIME_DUPLEX
            and os.getenv("HOMEVOICE_GADGET_BRIDGE", "auto").strip().lower() != "off"
        ):
            bridge = GadgetRealtimeBridge(orchestrator)
        hub = GadgetHub(
            orchestrator,
            urgent_push_agents=_urgent_agents_from_env(),
            realtime_bridge=bridge,
        )
    target_screen_device = screen_alert_device.strip()
    if target_screen_device:
        screen_sender = hub.build_screen_alert_sender(target_screen_device)
        # Screen cards omit the 6-digit code for kiosk privacy, so they are auxiliary only:
        # fail-closed delivery strictly requires the primary code-bearing channel to succeed.
        orchestrator.alert_sender = AuxiliaryAlertSender(orchestrator.alert_sender, screen_sender)

    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15.0)

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _origin_allowed(self) -> bool:
            if api_token:
                return True
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed_origin = urlparse(origin.strip())
            if parsed_origin.scheme not in ("http", "https") or not parsed_origin.hostname:
                return False
            return _is_loopback_host(parsed_origin.hostname)

        def _authorized(self) -> bool:
            if not api_token:
                return True
            header = self.headers.get("Authorization", "")
            expected = f"Bearer {api_token}"
            return secrets.compare_digest(header, expected)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                body = _CONSOLE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
                )
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/health":
                valid, count = orchestrator.audit.verify_chain()
                _send_json(self, 200, {
                    "ok": True,
                    "brain": orchestrator.brain.name,
                    "executor": executor_name,
                    "audit_valid": valid,
                    "audit_count": count,
                    "brains_available": [b["provider"] for b in list_supported_brains()],
                    "gadgets_online": len(hub.list_devices()),
                    "realtime_bridge": hub.realtime_bridge is not None,
                })
                return
            if parsed.path == "/v1/gadget/ws":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                if not self._origin_allowed():
                    _send_json(self, 403, {"ok": False, "error": "cross_origin_forbidden"})
                    return
                try:
                    sec_key = parse_upgrade_headers(self.headers)
                except WebSocketProtocolError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                accept_key = compute_accept_key(sec_key)
                self.protocol_version = "HTTP/1.1"
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept_key)
                self.end_headers()
                self.wfile.flush()
                ws_conn = WebSocketConnection(
                    self.connection,
                    rfile=self.rfile,
                    require_masked=True,
                    mask_outgoing=False,
                )
                ws_conn.set_timeout(None)
                hub.handle_connection(ws_conn)
                self.close_connection = True
                return
            if parsed.path == "/v1/open-xiaoai/ws":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                if not self._origin_allowed():
                    _send_json(self, 403, {"ok": False, "error": "cross_origin_forbidden"})
                    return
                try:
                    sec_key = parse_upgrade_headers(self.headers)
                except WebSocketProtocolError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                accept_key = compute_accept_key(sec_key)
                self.protocol_version = "HTTP/1.1"
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept_key)
                self.end_headers()
                self.wfile.flush()
                ws_conn = WebSocketConnection(
                    self.connection,
                    rfile=self.rfile,
                    require_masked=True,
                    mask_outgoing=False,
                )
                ws_conn.set_timeout(None)
                handle_open_xiaoai_connection(hub, ws_conn, self.headers)
                self.close_connection = True
                return
            if parsed.path == "/v1/xiaozhi/ws":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                if not self._origin_allowed():
                    _send_json(self, 403, {"ok": False, "error": "cross_origin_forbidden"})
                    return
                try:
                    sec_key = parse_upgrade_headers(self.headers)
                except WebSocketProtocolError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                accept_key = compute_accept_key(sec_key)
                self.protocol_version = "HTTP/1.1"
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept_key)
                self.end_headers()
                self.wfile.flush()
                ws_conn = WebSocketConnection(
                    self.connection,
                    rfile=self.rfile,
                    require_masked=True,
                    mask_outgoing=False,
                )
                ws_conn.set_timeout(None)
                handle_xiaozhi_connection(hub, ws_conn, self.headers)
                self.close_connection = True
                return
            if parsed.path == "/v1/models":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                providers = [b["provider"] for b in list_supported_brains()]
                _send_json(self, 200, build_models_response(providers))
                return
            if parsed.path == "/v1/gadgets":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                devices = hub.list_devices()
                _send_json(self, 200, {"ok": True, "count": len(devices), "devices": devices})
                return
            if parsed.path == "/v1/audit/recent":
                if not self._authorized():
                    _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                    return
                valid, count = orchestrator.audit.verify_chain()
                limit = 20
                if "limit=" in parsed.query:
                    for part in parsed.query.split("&"):
                        if part.startswith("limit="):
                            try:
                                limit = int(part.split("=", 1)[1])
                            except ValueError:
                                limit = 20
                _send_json(self, 200, {
                    "chain_valid": valid,
                    "count": count,
                    "entries": orchestrator.audit.recent(limit),
                })
                return
            _send_json(self, 404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            is_device_route = parsed.path.startswith("/v1/devices/") and (
                parsed.path.endswith("/push") or parsed.path.endswith("/dnd") or parsed.path.endswith("/tool")
            )
            is_known_route = (
                parsed.path in ("/v1/chat", "/v1/chat/completions", "/v1/action", "/v1/push")
                or parsed.path.startswith("/v1/confirm/")
                or is_device_route
            )
            if not is_known_route:
                _send_json(self, 404, {"ok": False, "error": "not_found"})
                return
            if not self._authorized():
                _send_json(self, 401, {"ok": False, "error": "unauthorized"})
                return
            if not self._origin_allowed():
                _send_json(self, 403, {"ok": False, "error": "cross_origin_forbidden"})
                return
            try:
                body = _read_json(self)
            except (ValueError, UnicodeDecodeError) as exc:
                _send_json(self, 400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/v1/push":
                res = hub.push_routed(body)
                _send_json(self, int(res.get("status", 200)), res)
                return

            if is_device_route:
                rest = parsed.path[len("/v1/devices/") :]
                if rest.endswith("/push"):
                    device_id = unquote(rest[: -len("/push")])
                    if not device_id or "/" in device_id:
                        _send_json(self, 400, {"ok": False, "error": "invalid_device_id"})
                        return
                    res = hub.push_to_device(device_id, body)
                    _send_json(self, int(res.get("status", 200)), res)
                    return
                if rest.endswith("/dnd"):
                    device_id = unquote(rest[: -len("/dnd")])
                    if not device_id or "/" in device_id:
                        _send_json(self, 400, {"ok": False, "error": "invalid_device_id"})
                        return
                    res = hub.set_dnd(device_id, body.get("dnd_active"))
                    _send_json(self, int(res.get("status", 200)), res)
                    return
                if rest.endswith("/tool"):
                    device_id = unquote(rest[: -len("/tool")])
                    if not device_id or "/" in device_id:
                        _send_json(self, 400, {"ok": False, "error": "invalid_device_id"})
                        return
                    res = hub.invoke_device_tool(
                        device_id,
                        tool=body.get("tool"),
                        params=body.get("params"),
                        timeout_s=body.get("timeout_s", 5.0),
                        actor=str(body.get("actor", "api")),
                    )
                    _send_json(self, int(res.get("status", 200)), res)
                    return

            if parsed.path == "/v1/chat/completions":
                model = str(body.get("model") or "homevoice-jarvis")
                stream = body.get("stream", False)
                if type(stream) is not bool:
                    _send_json(self, 400, {"ok": False, "error": "stream must be boolean"})
                    return
                uncertain = body.get("uncertain", False)
                if type(uncertain) is not bool:
                    _send_json(self, 400, {"ok": False, "error": "uncertain must be boolean"})
                    return
                session_id = (
                    body["session_id"]
                    if "session_id" in body and body["session_id"] is not None
                    else self.headers.get("X-HomeVoice-Session-Id")
                )
                turn_id = (
                    body["turn_id"]
                    if "turn_id" in body and body["turn_id"] is not None
                    else self.headers.get("X-HomeVoice-Turn-Id")
                )
                if session_id is not None and not isinstance(session_id, str):
                    _send_json(self, 400, {"ok": False, "error": "session_id must be a string"})
                    return
                if turn_id is not None and not isinstance(turn_id, str):
                    _send_json(self, 400, {"ok": False, "error": "turn_id must be a string"})
                    return
                try:
                    user_text = extract_user_text(body.get("messages"))
                except ValueError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                try:
                    result = orchestrator.handle_text(
                        user_text,
                        actor="openai-compat",
                        uncertain=uncertain,
                        session_id=session_id,
                        turn_id=turn_id,
                    )
                except TurnConflictError as exc:
                    _send_json(self, 409, {"ok": False, "error": "turn_id_conflict", "reason": str(exc)})
                    return
                except ValueError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                completion_id = f"chatcmpl-{secrets.token_hex(6)}"
                reply = str(result.get("reply", ""))
                if stream:
                    chunks = iter_sse_chunks(model=model, reply=reply, completion_id=completion_id)
                    body_bytes = b"".join(chunks)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(body_bytes)))
                    self.end_headers()
                    self.wfile.write(body_bytes)
                    return
                meta = {
                    "route": result.get("route"),
                    "path": result.get("path"),
                    "brain_calls": result.get("brain_calls"),
                    "replayed": bool(result.get("replayed", False)),
                }
                _send_json(
                    self,
                    200,
                    build_chat_completion_response(model=model, reply=reply, completion_id=completion_id, meta=meta),
                )
                return

            if parsed.path == "/v1/chat":
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    _send_json(self, 400, {"ok": False, "error": "text must be a non-empty string"})
                    return
                actor = body.get("actor", "user")
                if not isinstance(actor, str):
                    _send_json(self, 400, {"ok": False, "error": "actor must be a string"})
                    return
                uncertain = body.get("uncertain", False)
                session_id = body.get("session_id")
                turn_id = body.get("turn_id")
                if type(uncertain) is not bool:
                    _send_json(self, 400, {"ok": False, "error": "uncertain must be boolean"})
                    return
                if session_id is not None and not isinstance(session_id, str):
                    _send_json(self, 400, {"ok": False, "error": "session_id must be a string"})
                    return
                if turn_id is not None and not isinstance(turn_id, str):
                    _send_json(self, 400, {"ok": False, "error": "turn_id must be a string"})
                    return
                try:
                    result = orchestrator.handle_text(
                        text,
                        actor=actor,
                        uncertain=uncertain,
                        session_id=session_id,
                        turn_id=turn_id,
                    )
                except TurnConflictError as exc:
                    _send_json(self, 409, {"ok": False, "error": "turn_id_conflict", "reason": str(exc)})
                    return
                except ValueError as exc:
                    _send_json(self, 400, {"ok": False, "error": str(exc)})
                    return
                _send_json(self, 200, result)
                return

            if parsed.path == "/v1/action":
                action = body.get("action", "")
                params = body.get("params", {})
                actor = str(body.get("actor", "api"))
                res = orchestrator.execute_action(actor=actor, action=str(action), params=params)
                _send_json(self, int(res.get("status", 200)), res)
                return

            if parsed.path.startswith("/v1/confirm/"):
                confirm_id = parsed.path.split("/v1/confirm/", 1)[1]
                approve = body.get("approve")
                code = str(body.get("code", ""))
                res = orchestrator.confirm_action(confirm_id, approve=approve, code=code)
                _send_json(self, int(res.get("status", 200)), res)
                return

            _send_json(self, 404, {"ok": False, "error": "not_found"})

    return _GatewayHTTPServer((host, port), Handler, hub, tls_context=tls_context)


def build_orchestrator_from_env(
    config_path: Path,
    *,
    brain_override: str | None = None,
    executor_override: str | None = None,
) -> tuple[JarvisOrchestrator, str]:
    config: JarvisConfig = load_jarvis_config(config_path)
    exec_mode = (executor_override or os.getenv("HOMEVOICE_EXECUTOR", "mock")).strip().lower()
    if exec_mode == "homeassistant" and config.policy.allow_inline_demo_confirm:
        raise ValueError(
            "allow_inline_demo_confirm must be false when executor is homeassistant (fail-closed)"
        )
    executor: DeviceExecutor
    if exec_mode == "homeassistant":
        executor = HomeAssistantExecutor(
            base_url=os.getenv("HA_URL", ""),
            token=os.getenv("HA_TOKEN", ""),
            devices=config.devices,
        )
    elif exec_mode == "mock":
        executor = MockHomeExecutor(config.devices)
    else:
        raise ValueError(f"unsupported executor mode: {exec_mode}")

    brain_name = (brain_override or os.getenv("HOMEVOICE_BRAIN") or config.brain.provider).strip().lower()
    brain = create_brain(brain_name)
    audit_file = os.getenv("HOMEVOICE_AUDIT_PATH")
    alert_sender = build_alert_sender_from_env()
    orchestrator = JarvisOrchestrator(
        config,
        executor,
        brain,
        audit_path=Path(audit_file) if audit_file else None,
        alert_sender=alert_sender,
    )
    return orchestrator, exec_mode


def main() -> None:
    load_dotenv_file()
    parser = argparse.ArgumentParser(description="HomeVoice Jarvis Zero-Trust Gateway & Demo Console")
    parser.add_argument("--config", type=Path, default=Path(os.getenv("HOMEVOICE_CONFIG", "examples/jarvis.example.json")))
    parser.add_argument("--host", default=os.getenv("HOMEVOICE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("HOMEVOICE_PORT", "18780")))
    parser.add_argument("--brain", default=None, help="Override brain provider (mock, doubao, deepseek, qwen, openai, ollama)")
    parser.add_argument("--executor", default=None, help="Override executor (mock, homeassistant)")
    parser.add_argument(
        "--allow-unauthenticated-mock-demo",
        action="store_true",
        default=_env_flag("HOMEVOICE_ALLOW_UNAUTHENTICATED_MOCK_DEMO"),
        help="Allow non-loopback bind without HOMEVOICE_API_TOKEN (mock executor only)",
    )
    parser.add_argument("--tls-cert", default=os.getenv("HOMEVOICE_TLS_CERT", ""), help="PEM certificate path for HTTPS/WSS")
    parser.add_argument("--tls-key", default=os.getenv("HOMEVOICE_TLS_KEY", ""), help="PEM private key path for HTTPS/WSS")
    parser.add_argument(
        "--screen-alert-device",
        default=os.getenv("HOMEVOICE_SCREEN_ALERT_DEVICE", ""),
        help="Online screen-equipped gadget device_id for Tier-2 confirmation cards",
    )
    args = parser.parse_args()

    tls_cert = Path(args.tls_cert) if str(args.tls_cert).strip() else None
    tls_key = Path(args.tls_key) if str(args.tls_key).strip() else None

    orchestrator, exec_mode = build_orchestrator_from_env(
        args.config,
        brain_override=args.brain,
        executor_override=args.executor,
    )
    api_token = os.getenv("HOMEVOICE_API_TOKEN", "")
    server = create_server(
        orchestrator,
        host=args.host,
        port=args.port,
        api_token=api_token,
        executor_name=exec_mode,
        allow_unauthenticated_mock_demo=args.allow_unauthenticated_mock_demo,
        tls_cert=tls_cert,
        tls_key=tls_key,
        screen_alert_device=args.screen_alert_device,
    )
    scheme = "https" if tls_cert and tls_key else "http"
    print(
        f"HomeVoice Jarvis Gateway listening on {scheme}://{args.host}:{args.port} "
        f"(brain={orchestrator.brain.name}, executor={exec_mode})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
