"""Relay admin page: manage multiple relays from the browser.

Admin-only page at /relay-admin. Each relay is one provider entry in
llms.json with its API key in llms.env. Saving reloads the providers
in the running process, so the model list updates immediately,
without a server restart.

UI reference: the relay settings UI of farion1231/cc-switch
(UniversalProviderCard + UniversalProviderFormModal): cards with a
protocol badge, status pill, base URL, model pills and hover actions;
an edit form with protocol pills, an API-key eye toggle, an enable
switch, and a read-only config preview.

Which providers are managed: entries in llms.json whose ``npm`` is
one of the protocols below, except the built-in provider whose id is
literally "openai-local" (the local Ollama/LMStudio entry).

Protocols (``npm``) -- the original project's options for pointing
at a relay endpoint:
- ``openai-local``: OpenAI-compatible, model list auto-discovered
  from the relay's GET /v1/models -- unless models are pinned in the
  form, in which case only the pinned ones are used (llms.py only
  auto-discovers when the provider has no models defined).
- ``@ai-sdk/openai-compatible``: OpenAI-compatible, no
  auto-discovery; the model list must be filled in by hand.
- ``@ai-sdk/anthropic``: Anthropic Messages API (POST {api}/messages,
  x-api-key auth). The relay must speak the Anthropic Messages
  protocol; models are filled in by hand. (The Google provider in
  llms.py hardcodes generativelanguage.googleapis.com for chat, so
  it cannot point at a relay and is not offered.)

Per-relay settings (all real llms.json provider fields; the remaining
OpenAI call parameters like top_p or max_tokens are per-chat settings
in the chat UI, not per-relay config):
- name: display name shown in the model picker (optional)
- npm: protocol, see above
- api: Base URL, generally ending in /v1
- api_key: via the env var named in the entry's ``env`` list
- models: model ids, one per line
- include_models / exclude_models: regex filters on model ids
- temperature: the provider's default temperature (optional)
- notes: a free-form note, kept in the entry (optional)
- enabled

Permission model: every request must come from a logged-in user whose
session carries the Admin role (checked with ctx.is_admin, the same
check the built-in /admin/* endpoints use). Logged-out users get 401,
logged-in non-admin users get 403. API keys are never rendered back to
the browser in full -- only whether one is set and its last 4 chars.

A UI extension (ui/index.mjs) also registers a "Relay settings" card
on the app's Settings page (admin only) that links to this page.

HTTP fix: the chat UI calls crypto.randomUUID(), which browsers only
provide in secure contexts (HTTPS/localhost). Served over plain HTTP
on an IP, sending a message throws "crypto.randomUUID is not a
function" and nothing sends. This extension injects a small polyfill
into the app's index.html so the chat works over plain HTTP too.
"""

import html
import importlib
import json
import os
import re
from urllib.parse import urlparse

from aiohttp import web

# NOTE: `import llms.main as _main` does NOT work: llms/__init__.py does
# `from .main import main`, so the package attribute `llms.main` is the
# main() function, not the module. importlib returns the real module.
_main = importlib.import_module("llms.main")

PROTOCOLS = {
    "openai-local": {
        "npm": "openai-local",
        "label": "OpenAI · 自动发现",
        "desc": "调中转站的 /v1/models 自动拉模型",
        "api_hint": "https://relay.example.com/v1",
        "models_required": False,
        "models_hint": "留空自动发现，填了只用填的",
    },
    "openai-compatible": {
        "npm": "@ai-sdk/openai-compatible",
        "label": "OpenAI · 手动填模型",
        "desc": "不自动发现，模型必须手动填",
        "api_hint": "https://relay.example.com/v1",
        "models_required": True,
        "models_hint": "必须填，一行一个",
    },
    "anthropic": {
        "npm": "@ai-sdk/anthropic",
        "label": "Anthropic Messages",
        "desc": "走 Anthropic Messages 协议（POST /v1/messages），模型手动填",
        "api_hint": "https://relay.example.com/v1",
        "models_required": True,
        "models_hint": "必须填，比如 claude-sonnet-4-20250514",
    },
}
PROTOCOL_NPM = {short: p["npm"] for short, p in PROTOCOLS.items()}
BUILTIN_LOCAL_ID = "openai-local"

RANDOMUUID_POLYFILL = """<script>
/* Plain-HTTP fix: crypto.randomUUID() only exists in secure contexts
   (HTTPS/localhost). The chat UI needs it to send messages, so define
   a UUID v4 fallback from crypto.getRandomValues (available everywhere). */
(function () {
    if (window.crypto && typeof window.crypto.randomUUID !== 'function') {
        window.crypto.randomUUID = function () {
            var b = new Uint8Array(16);
            window.crypto.getRandomValues(b);
            b[6] = (b[6] & 15) | 64;
            b[8] = (b[8] & 63) | 128;
            var h = Array.prototype.map.call(b, function (x) {
                return ('0' + x.toString(16)).slice(-2);
            }).join('');
            return h.slice(0, 8) + '-' + h.slice(8, 12) + '-' + h.slice(12, 16) + '-' + h.slice(16, 20) + '-' + h.slice(20);
        };
    }
})();
</script>"""

PAGE_JS = """<script>
function toggleEdit(id) {
    var f = document.getElementById('edit-' + id);
    if (f) f.classList.toggle('hidden');
}
function toggleAdd() {
    var f = document.getElementById('add-form');
    if (f) f.classList.toggle('hidden');
}
function toggleKey(btn) {
    var input = btn.parentElement.querySelector('input');
    if (!input) return;
    if (input.type === 'password') { input.type = 'text'; btn.textContent = '隐藏'; }
    else { input.type = 'password'; btn.textContent = '显示'; }
}
function pickProtocol(form, short) {
    form.querySelector('input[name="protocol"]').value = short;
    form.querySelectorAll('.pill').forEach(function (b) {
        b.classList.toggle('selected', b.dataset.protocol === short);
    });
    var hint = form.querySelector('.models-hint');
    var pills = __PILLS_JSON__;
    if (hint && pills[short]) hint.textContent = pills[short];
    var models = form.querySelector('textarea[name="models"]');
    if (models && pills[short]) models.placeholder = pills[short];
}
function duplicateRelay(id) {
    var card = document.getElementById('card-' + id);
    var add = document.getElementById('add-form');
    if (!card || !add) return;
    var get = function (name) {
        var el = card.querySelector('[data-field="' + name + '"]');
        return el ? el.textContent : '';
    };
    add.querySelector('input[name="name"]').value = (get('slug') || id) + '-copy';
    add.querySelector('input[name="display_name"]').value = get('display_name');
    add.querySelector('input[name="base_url"]').value = get('api');
    add.querySelector('textarea[name="models"]').value = get('models');
    add.querySelector('input[name="include_models"]').value = get('include_models');
    add.querySelector('input[name="exclude_models"]').value = get('exclude_models');
    add.querySelector('input[name="temperature"]').value = get('temperature');
    add.querySelector('input[name="notes"]').value = get('notes');
    pickProtocol(add, get('protocol') || 'openai-local');
    add.classList.remove('hidden');
    add.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
</script>"""


def _env_file_path():
    return os.environ.get("LLMS_ENV_FILE") or os.path.join(os.getcwd(), "llms.env")


def _relays():
    """Managed relay entries: {id: entry}, in config order."""
    config = _main.g_config or {}
    providers = config.get("providers") or {}
    return {
        pid: entry
        for pid, entry in providers.items()
        if isinstance(entry, dict)
        and entry.get("npm") in PROTOCOL_NPM.values()
        and pid != BUILTIN_LOCAL_ID
    }


def _protocol_of(entry):
    npm = entry.get("npm")
    for short, full in PROTOCOL_NPM.items():
        if npm == full:
            return short
    return "openai-local"


def _key_name_for(entry, relay_id):
    env = entry.get("env") or []
    if env:
        return env[0]
    return "RELAY_" + re.sub(r"[^A-Z0-9]", "_", relay_id.upper()) + "_API_KEY"


def _key_status(entry, relay_id):
    key = os.environ.get(_key_name_for(entry, relay_id)) or ""
    if not key:
        return False, ""
    return True, key[-4:]


def _read_env_file():
    path = _env_file_path()
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return f.read().splitlines()


def _write_env_file(lines):
    path = _env_file_path()
    text = "\n".join(lines) + "\n"
    new_file = not os.path.exists(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if new_file:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _set_key_in_env_file(key_name, value):
    lines = _read_env_file()
    out = []
    replaced = False
    for line in lines:
        if line.strip().startswith(key_name + "="):
            out.append(f"{key_name}={value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(f"{key_name}={value}")
    _write_env_file(out)


def _remove_key_from_env_file(key_name):
    lines = _read_env_file()
    out = [line for line in lines if not line.strip().startswith(key_name + "=")]
    if len(out) != len(lines):
        _write_env_file(out)


def _models_for(relay_id):
    handler = (_main.g_handlers or {}).get(relay_id)
    if handler is None:
        return None
    return sorted((handler.models or {}).keys())


def _parse_models(text):
    ids = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line and line not in ids:
            ids.append(line)
    return ids


def _models_text(entry):
    models = entry.get("models") or {}
    if isinstance(models, dict):
        return "\n".join(sorted(models.keys()))
    return ""


def _esc(value):
    return html.escape(value or "", quote=True)


def _protocol_pills(form_id, selected):
    out = []
    for short, p in PROTOCOLS.items():
        sel = " selected" if short == selected else ""
        out.append(
            f'<button type="button" class="pill{sel}" data-protocol="{short}" '
            f'onclick="pickProtocol(document.getElementById(\'{form_id}\'), \'{short}\')" '
            f'title="{_esc(p["desc"])}">{_esc(p["label"])}</button>'
        )
    return "".join(out)


def _model_pills(models, limit=8):
    if models is None:
        return '<span class="muted">未启用</span>'
    if not models:
        return '<span class="muted">暂无模型</span>'
    shown = models[:limit]
    pills = "".join(f'<span class="model-pill">{html.escape(m)}</span>' for m in shown)
    if len(models) > limit:
        pills += f'<span class="model-pill more">+{len(models) - limit} 更多</span>'
    return pills


def _config_preview(entry):
    shown = {k: v for k, v in entry.items() if k != "models" or v}
    return html.escape(json.dumps(shown, indent=2, ensure_ascii=False))


def _svg_globe():
    return ('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="10"/>'
            '<path d="M2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>'
            "</svg>")


def _relay_card(relay_id, entry):
    api = entry.get("api", "")
    enabled = bool(entry.get("enabled"))
    has_key, last4 = _key_status(entry, relay_id)
    models = _models_for(relay_id)
    protocol = _protocol_of(entry)
    pinfo = PROTOCOLS[protocol]
    display = entry.get("name") or relay_id
    slug = relay_id[6:] if relay_id.startswith("relay-") else relay_id
    notes = entry.get("notes", "")
    temperature = entry.get("temperature")
    temp_value = "" if temperature is None else str(temperature)
    status = (
        '<span class="badge on">已启用</span>' if enabled
        else '<span class="badge off">未启用</span>'
    )
    key_note = f"已设置（…{html.escape(last4)}）" if has_key else "未设置"
    # Hidden data for the duplicate button (plain text, never the key).
    data = "".join([
        f'<span data-field="slug" class="hidden-data">{html.escape(slug)}</span>',
        f'<span data-field="display_name" class="hidden-data">{html.escape(entry.get("name") or "")}</span>',
        f'<span data-field="api" class="hidden-data">{html.escape(api)}</span>',
        f'<span data-field="models" class="hidden-data">{html.escape(_models_text(entry))}</span>',
        f'<span data-field="include_models" class="hidden-data">{html.escape(entry.get("include_models") or "")}</span>',
        f'<span data-field="exclude_models" class="hidden-data">{html.escape(entry.get("exclude_models") or "")}</span>',
        f'<span data-field="temperature" class="hidden-data">{html.escape(temp_value)}</span>',
        f'<span data-field="notes" class="hidden-data">{html.escape(notes)}</span>',
        f'<span data-field="protocol" class="hidden-data">{protocol}</span>',
    ])
    notes_html = f'<p class="notes">{html.escape(notes)}</p>' if notes else ""
    return f"""
<div class="card" id="card-{_esc(relay_id)}">
  {data}
  <div class="card-head">
    <div>
      <div class="card-title">{html.escape(display)} {status}</div>
      <div class="card-sub">{_esc(relay_id)} · {_esc(pinfo["label"])}</div>
    </div>
    <div class="card-actions">
      <button type="button" class="btn ghost" onclick="toggleEdit('{_esc(relay_id)}')">编辑</button>
      <button type="button" class="btn ghost" onclick="duplicateRelay('{_esc(relay_id)}')">复制</button>
      <button type="button" class="btn ghost danger-text" onclick="if (confirm('确定删除中转站 {_esc(relay_id)} 吗？它的 Key 也会从 llms.env 里删掉。')) document.getElementById('del-{_esc(relay_id)}').submit();">删除</button>
    </div>
  </div>
  <div class="card-body">
    <div class="url-line"><span class="url-icon">{_svg_globe()}</span><span class="truncate">{html.escape(api) if api else "（未填地址）"}</span></div>
    <div class="pills">{_model_pills(models)}</div>
    <div class="meta">Key：{key_note}</div>
    {notes_html}
  </div>
  <form id="del-{_esc(relay_id)}" method="post" action="/relay-admin" style="display:none">
    <input type="hidden" name="action" value="delete">
    <input type="hidden" name="id" value="{_esc(relay_id)}">
  </form>
  <form id="edit-{_esc(relay_id)}" method="post" action="/relay-admin" class="edit-form hidden">
    <input type="hidden" name="action" value="save">
    <input type="hidden" name="id" value="{_esc(relay_id)}">
    <input type="hidden" name="protocol" value="{protocol}">
    <div class="section">
      <label>协议</label>
      <div class="pill-row">{_protocol_pills(f"edit-{_esc(relay_id)}", protocol)}</div>
      <p class="hint">{_esc(pinfo["desc"])}</p>
    </div>
    <div class="grid-2">
      <div><label>显示名称（可选）</label>
      <input type="text" name="display_name" value="{_esc(entry.get("name") or "")}" placeholder="默认用 ID"></div>
      <div><label>默认温度（可选，0–2）</label>
      <input type="text" name="temperature" value="{_esc(temp_value)}" placeholder="留空用默认"></div>
    </div>
    <div><label>Base URL</label>
    <input type="text" name="base_url" value="{_esc(api)}" placeholder="{_esc(pinfo["api_hint"])}"></div>
    <div><label>API Key（{key_note}）</label>
    <div class="key-wrap"><input type="password" name="api_key" value="" placeholder="留空表示不改"><button type="button" class="btn ghost eye" onclick="toggleKey(this)">显示</button></div></div>
    <div><label>模型（一行一个）</label>
    <textarea name="models" rows="3" placeholder="{_esc(pinfo["models_hint"])}">{html.escape(_models_text(entry))}</textarea>
    <p class="hint models-hint">{_esc(pinfo["models_hint"])}</p></div>
    <div class="grid-2">
      <div><label>只要这些模型（正则，可选）</label>
      <input type="text" name="include_models" value="{_esc(entry.get("include_models") or "")}" placeholder="比如 ^gpt-"></div>
      <div><label>排除这些模型（正则，可选）</label>
      <input type="text" name="exclude_models" value="{_esc(entry.get("exclude_models") or "")}" placeholder="比如 -mini$"></div>
    </div>
    <div><label>备注（可选）</label>
    <input type="text" name="notes" value="{_esc(notes)}" placeholder="比如：主用，便宜，备用"></div>
    <div class="switch-row"><span>启用这个中转站</span>
    <label class="switch"><input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""}><span class="slider"></span></label></div>
    <details class="preview"><summary>保存的配置预览</summary><pre>{_config_preview(entry)}</pre></details>
    <div class="form-actions">
      <button type="submit" class="btn primary">保存修改</button>
      <button type="button" class="btn ghost" onclick="toggleEdit('{_esc(relay_id)}')">取消</button>
    </div>
  </form>
</div>"""


def _add_form(open_by_default=False):
    hidden = "" if open_by_default else " hidden"
    return f"""
<div class="add-wrap">
  <button type="button" class="btn primary big" onclick="toggleAdd()">＋ 添加中转站</button>
  <form id="add-form" method="post" action="/relay-admin" class="card edit-form{hidden}">
    <input type="hidden" name="action" value="add">
    <input type="hidden" name="protocol" value="openai-local">
    <h2>添加中转站</h2>
    <div class="section">
      <label>协议</label>
      <div class="pill-row">{_protocol_pills("add-form", "openai-local")}</div>
      <p class="hint">OpenAI 协议走 /v1/chat/completions；Anthropic 协议走 /v1/messages。</p>
    </div>
    <div class="grid-2">
      <div><label>名称（比如 newapi，会变成 relay-newapi）</label>
      <input type="text" name="name" value="" placeholder="newapi"></div>
      <div><label>显示名称（可选）</label>
      <input type="text" name="display_name" value="" placeholder="默认用 ID"></div>
    </div>
    <div><label>Base URL</label>
    <input type="text" name="base_url" value="" placeholder="https://relay.example.com/v1"></div>
    <div><label>API Key</label>
    <div class="key-wrap"><input type="password" name="api_key" value=""><button type="button" class="btn ghost eye" onclick="toggleKey(this)">显示</button></div></div>
    <div><label>模型（一行一个）</label>
    <textarea name="models" rows="3" placeholder="留空自动发现，填了只用填的"></textarea>
    <p class="hint models-hint">留空自动发现，填了只用填的</p></div>
    <div class="grid-2">
      <div><label>只要这些模型（正则，可选）</label>
      <input type="text" name="include_models" value="" placeholder="比如 ^gpt-"></div>
      <div><label>排除这些模型（正则，可选）</label>
      <input type="text" name="exclude_models" value="" placeholder="比如 -mini$"></div>
    </div>
    <div class="grid-2">
      <div><label>默认温度（可选，0–2）</label>
      <input type="text" name="temperature" value="" placeholder="留空用默认"></div>
      <div><label>备注（可选）</label>
      <input type="text" name="notes" value="" placeholder="比如：主用，便宜，备用"></div>
    </div>
    <div class="switch-row"><span>启用这个中转站</span>
    <label class="switch"><input type="checkbox" name="enabled" value="1" checked><span class="slider"></span></label></div>
    <div class="form-actions">
      <button type="submit" class="btn primary">添加</button>
      <button type="button" class="btn ghost" onclick="toggleAdd()">取消</button>
    </div>
  </form>
</div>"""


def _page(message="", ok=True):
    relays = _relays()
    cards = "".join(_relay_card(rid, entry) for rid, entry in relays.items())
    if not cards:
        cards = "<p class=\"muted\">还没有中转站，在下面添加一个。</p>"
    banner = (
        f'<p class="{"ok" if ok else "err"}">{html.escape(message)}</p>' if message else ""
    )
    # NOTE: this JSON goes inside a <script> block, so it must NOT be
    # html.escape()d -- entities like &quot; are not decoded in script
    # content and would break the whole script (every onclick handler
    # then reports "is not defined"). Only guard against </script>.
    pills_json = json.dumps(
        {s: p["models_hint"] for s, p in PROTOCOLS.items()}, ensure_ascii=False
    ).replace("</", "<\\/")
    js = PAGE_JS.replace("__PILLS_JSON__", pills_json)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>中转站设置</title>
<style>
:root{{--bg:#f7f7f8;--card:#fff;--text:#1f2937;--muted:#6b7280;--border:#e5e7eb;--accent:#2563eb;--accent-soft:#dbeafe;--green:#15803d;--green-soft:#dcfce7;--red:#b91c1c;--red-soft:#fee2e2;--input-bg:#fff}}
@media (prefers-color-scheme: dark){{:root{{--bg:#111827;--card:#1f2937;--text:#f3f4f6;--muted:#9ca3af;--border:#374151;--accent:#60a5fa;--accent-soft:#1e3a5f;--green:#4ade80;--green-soft:#14532d;--red:#f87171;--red-soft:#7f1d1d;--input-bg:#111827}}}}
*{{box-sizing:border-box}}
body{{font-family:system-ui,-apple-system,sans-serif;max-width:720px;margin:0 auto;padding:24px 16px 48px;background:var(--bg);color:var(--text)}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:17px;margin:0 0 8px}}
.muted{{color:var(--muted);font-size:14px;line-height:1.6}}
.hidden{{display:none!important}}.hidden-data{{display:none}}
.topbar{{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}}
.topbar a{{color:var(--accent);text-decoration:none;font-size:14px}}
.ok{{background:var(--green-soft);color:var(--green);padding:10px 12px;border-radius:8px}}
.err{{background:var(--red-soft);color:var(--red);padding:10px 12px;border-radius:8px}}
.card{{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px;margin:16px 0;box-shadow:0 1px 2px rgba(0,0,0,.05)}}
.card:hover{{border-color:var(--accent)}}
.card-head{{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}}
.card-title{{font-weight:700;font-size:16px}}
.card-sub{{color:var(--muted);font-size:13px;margin-top:2px}}
.card-actions{{display:flex;gap:6px;flex-shrink:0}}
.card-body{{margin-top:12px}}
.url-line{{display:flex;align-items:center;gap:6px;color:var(--muted);font-size:14px}}
.url-icon{{display:inline-flex;color:var(--muted)}}
.truncate{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.pills{{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}}
.model-pill{{background:var(--accent-soft);color:var(--accent);border-radius:999px;padding:2px 10px;font-size:12px;font-weight:500}}
.model-pill.more{{background:transparent;border:1px solid var(--border);color:var(--muted)}}
.meta{{color:var(--muted);font-size:13px}}
.notes{{color:var(--muted);font-size:13px;margin:6px 0 0}}
.badge{{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;font-weight:600;margin-left:6px;vertical-align:1px}}
.badge.on{{background:var(--green-soft);color:var(--green)}}
.badge.off{{background:var(--border);color:var(--muted)}}
.btn{{padding:7px 14px;border-radius:8px;border:1px solid var(--border);background:var(--card);color:var(--text);cursor:pointer;font-size:14px}}
.btn.primary{{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}}
.btn.big{{padding:10px 20px;font-size:15px}}
.btn.ghost{{background:transparent}}
.btn.danger-text{{color:var(--red)}}
.btn:disabled{{opacity:.5;cursor:default}}
label{{display:block;margin:14px 0 4px;font-weight:600;font-size:14px}}
input[type=text],input[type=password],select,textarea{{width:100%;padding:9px 10px;border:1px solid var(--border);border-radius:8px;background:var(--input-bg);color:var(--text);font-size:14px;font-family:inherit}}
textarea{{resize:vertical}}
.key-wrap{{display:flex;gap:6px}}
.key-wrap input{{flex:1}}
.eye{{flex-shrink:0}}
.hint{{color:var(--muted);font-size:13px;margin:4px 0 0}}
.pill-row{{display:flex;flex-wrap:wrap;gap:8px}}
.pill{{padding:8px 14px;border-radius:10px;border:1px solid var(--border);background:var(--card);color:var(--text);cursor:pointer;font-size:13px;font-weight:500}}
.pill.selected{{background:var(--accent);border-color:var(--accent);color:#fff}}
.grid-2{{display:grid;grid-template-columns:1fr 1fr;gap:0 12px}}
@media (max-width:560px){{.grid-2{{grid-template-columns:1fr}}}}
.section{{margin-top:4px}}
.edit-form{{margin-top:16px;border-top:1px solid var(--border);padding-top:4px}}
.switch-row{{display:flex;justify-content:space-between;align-items:center;margin:16px 0 4px;font-weight:600;font-size:14px}}
.switch{{position:relative;display:inline-block;width:44px;height:24px;flex-shrink:0}}
.switch input{{opacity:0;width:0;height:0}}
.slider{{position:absolute;inset:0;background:#cbd5e1;border-radius:999px;transition:.2s;cursor:pointer}}
.slider:before{{content:"";position:absolute;width:18px;height:18px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s}}
.switch input:checked + .slider{{background:var(--accent)}}
.switch input:checked + .slider:before{{transform:translateX(20px)}}
.preview{{margin-top:14px}}
.preview summary{{cursor:pointer;color:var(--muted);font-size:13px}}
.preview pre{{background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:10px;font-size:12px;overflow:auto;max-height:220px}}
.form-actions{{display:flex;gap:8px;margin-top:16px}}
.add-wrap{{margin-top:8px}}
</style></head><body>
<div class="topbar"><h1>中转站设置</h1><span><a href="/">← 回到聊天</a> · <a href="/settings">设置</a></span></div>
<p class="muted">仅管理员可见。改完点保存立即生效，不用重启服务器；Key 只存在服务器上的 llms.env 里，页面上永远不显示完整内容。OpenAI 协议走 /v1/chat/completions，Anthropic 协议走 /v1/messages。</p>
{banner}
{cards}
{_add_form(open_by_default=not relays)}
{js}
</body></html>"""


def _deny(ctx, request):
    authenticated, _ = ctx.check_auth(request)
    if not authenticated:
        return web.Response(
            status=401,
            text="<h1>需要登录</h1><p>请先以管理员账号登录，再打开这个页面。</p><p><a href='/'>去登录</a></p>",
            content_type="text/html",
        )
    if not ctx.is_admin(request):
        return web.Response(
            status=403,
            text="<h1>需要管理员权限</h1><p>这个页面只有 admin 能打开。</p>",
            content_type="text/html",
        )
    return None


def _valid_base_url(value):
    value = (value or "").strip().rstrip("/")
    if not value or not (value.startswith("http://") or value.startswith("https://")):
        return None
    return value


def _valid_regex(value, field_name):
    value = (value or "").strip()
    if not value:
        return "", None
    try:
        re.compile(value)
    except re.error as exc:
        return None, f"{field_name}的正则写错了：{exc}"
    return value, None


def _valid_temperature(value):
    value = (value or "").strip()
    if not value:
        return None, None
    try:
        number = float(value)
    except ValueError:
        return None, "默认温度要填数字。"
    if number < 0 or number > 2:
        return None, "默认温度要在 0–2 之间。"
    return number, None


def _save_config():
    """Persist g_config to llms.json. Returns an error message or None."""
    try:
        _main.save_config(_main.g_config)
    except OSError as exc:
        return f"配置写不进 llms.json：{exc}"
    return None


def _apply_common_fields(entry, relay_id, form):
    """Validate + apply the fields shared by add/save. Returns error or None."""
    protocol = form.get("protocol") or "openai-local"
    if protocol not in PROTOCOL_NPM:
        return "协议不对。"
    base_url = _valid_base_url(form.get("base_url"))
    if base_url is None:
        return "Base URL 不对，要以 http:// 或 https:// 开头。"
    display_name = (form.get("display_name") or "").strip()
    notes = (form.get("notes") or "").strip()
    model_ids = _parse_models(form.get("models"))
    if PROTOCOLS[protocol]["models_required"] and not model_ids:
        return "这个协议不会自动发现模型，模型至少要填一个。"
    include_models, err = _valid_regex(form.get("include_models"), "只要这些模型")
    if err:
        return err
    exclude_models, err = _valid_regex(form.get("exclude_models"), "排除这些模型")
    if err:
        return err
    temperature, err = _valid_temperature(form.get("temperature"))
    if err:
        return err

    entry["npm"] = PROTOCOL_NPM[protocol]
    entry["id"] = relay_id
    entry["api"] = base_url
    if display_name:
        entry["name"] = display_name
    else:
        entry.pop("name", None)
    if notes:
        entry["notes"] = notes
    else:
        entry.pop("notes", None)
    if model_ids:
        entry["models"] = {mid: {"id": mid, "name": mid} for mid in model_ids}
    else:
        entry.pop("models", None)
    if include_models:
        entry["include_models"] = include_models
    else:
        entry.pop("include_models", None)
    if exclude_models:
        entry["exclude_models"] = exclude_models
    else:
        entry.pop("exclude_models", None)
    if temperature is not None:
        entry["temperature"] = temperature
    else:
        entry.pop("temperature", None)
    return None


def install(ctx):
    # Plain-HTTP fix (see module docstring): polyfill crypto.randomUUID
    # so sending messages works when the site is served over HTTP.
    ctx.add_index_footer(RANDOMUUID_POLYFILL)

    async def page(request):
        denied = _deny(ctx, request)
        if denied is not None:
            return denied
        return web.Response(text=_page(), content_type="text/html")

    async def save(request):
        denied = _deny(ctx, request)
        if denied is not None:
            return denied
        origin = request.headers.get("Origin")
        if origin:
            # Behind a reverse proxy (e.g. Vercel rewrites in front of this
            # server) the Host header is the origin's own host:port, while
            # the browser's Origin is the public domain. Vercel forwards
            # the public host in X-Forwarded-Host, so accept the Origin
            # when it matches either. The Origin header itself is set by
            # the browser and cannot be forged by a cross-site page, so
            # this keeps the CSRF check sound.
            allowed_hosts = {request.host}
            forwarded_host = request.headers.get("X-Forwarded-Host")
            if forwarded_host:
                allowed_hosts.add(forwarded_host.strip())
            if urlparse(origin).netloc not in allowed_hosts:
                return web.Response(status=403, text="Origin 不匹配", content_type="text/html")
        try:
            form = await request.post()
        except Exception:
            return web.Response(text=_page("提交的数据读不出来，请重试。", ok=False), content_type="text/html")

        action = form.get("action") or "save"
        config = _main.g_config or {}
        providers = config.setdefault("providers", {})

        if action == "add":
            name = (form.get("name") or "").strip().lower()
            slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
            if not slug:
                return web.Response(text=_page("名称不对：请用字母、数字或 - 。", ok=False), content_type="text/html")
            relay_id = f"relay-{slug}"
            if relay_id in providers:
                return web.Response(text=_page(f"中转站 {relay_id} 已经存在，换个名称。", ok=False), content_type="text/html")
            api_key = (form.get("api_key") or "").strip()
            if not api_key:
                return web.Response(text=_page("添加中转站要填 API Key。", ok=False), content_type="text/html")
            key_name = "RELAY_" + re.sub(r"[^A-Z0-9]", "_", slug.upper()) + "_API_KEY"
            entry = {
                "enabled": form.get("enabled") == "1",
                "id": relay_id,
                "env": [key_name],
            }
            providers[relay_id] = entry
            err = _apply_common_fields(entry, relay_id, form)
            if err:
                providers.pop(relay_id, None)
                return web.Response(text=_page(err, ok=False), content_type="text/html")
            os.environ[key_name] = api_key
            try:
                _set_key_in_env_file(key_name, api_key)
            except OSError as exc:
                providers.pop(relay_id, None)
                return web.Response(text=_page(f"Key 写不进 llms.env：{exc}", ok=False), content_type="text/html")
            note = f"已添加 {relay_id}。"

        elif action == "save":
            relay_id = form.get("id") or ""
            entry = _relays().get(relay_id)
            if entry is None:
                return web.Response(text=_page("找不到这个中转站。", ok=False), content_type="text/html")
            err = _apply_common_fields(entry, relay_id, form)
            if err:
                return web.Response(text=_page(err, ok=False), content_type="text/html")
            api_key = (form.get("api_key") or "").strip()
            key_name = _key_name_for(entry, relay_id)
            entry["env"] = [key_name]
            if api_key:
                os.environ[key_name] = api_key
                try:
                    _set_key_in_env_file(key_name, api_key)
                except OSError as exc:
                    return web.Response(text=_page(f"Key 写不进 llms.env：{exc}", ok=False), content_type="text/html")
            has_key, _ = _key_status(entry, relay_id)
            entry["enabled"] = form.get("enabled") == "1" and has_key
            note = f"已保存 {relay_id}。"
            if form.get("enabled") == "1" and not has_key:
                note += "没填 Key，所以没有启用。"

        elif action == "delete":
            relay_id = form.get("id") or ""
            entry = _relays().get(relay_id)
            if entry is None:
                return web.Response(text=_page("找不到这个中转站。", ok=False), content_type="text/html")
            key_name = _key_name_for(entry, relay_id)
            providers.pop(relay_id, None)
            os.environ.pop(key_name, None)
            _remove_key_from_env_file(key_name)
            note = f"已删除 {relay_id}（Key 也从 llms.env 里删了）。"
        else:
            return web.Response(text=_page("未知的操作。", ok=False), content_type="text/html")

        err = _save_config()
        if err:
            return web.Response(text=_page(err, ok=False), content_type="text/html")
        try:
            await _main.reload_providers()
        except Exception as exc:  # noqa: BLE001 - report, don't crash the page
            return web.Response(text=_page(f"{note}但重新加载厂商时出错：{exc}", ok=False), content_type="text/html")
        if action == "delete":
            return web.Response(text=_page(note, ok=True), content_type="text/html")
        models = _models_for(relay_id)
        if models:
            note += f"发现 {len(models)} 个模型：{', '.join(models)}。"
        else:
            note += "但没有发现模型：请检查协议、Base URL 和 Key 是否正确，或中转站是否实现了 /v1/models。"
        return web.Response(text=_page(note, ok=True), content_type="text/html")

    ctx.add_get("/relay-admin", page)
    ctx.add_post("/relay-admin", save)


__install__ = install
