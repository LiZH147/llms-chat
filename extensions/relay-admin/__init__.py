"""Relay admin page: manage multiple relays from the browser.

Admin-only page at /relay-admin (GET shows the list + add form,
POST saves/adds/deletes). Each relay is one provider entry in
llms.json with its API key in llms.env. Saving reloads the providers
in the running process, so the model list updates immediately,
without a server restart.

Which providers are managed: entries in llms.json whose ``npm`` is
one of the two protocols below, except the built-in provider whose
id is literally "openai-local" (the local Ollama/LMStudio entry).

Protocols (``npm``), the two the original project provides for
pointing at any OpenAI-compatible endpoint:
- ``openai-local``: model list is auto-discovered from the relay's
  GET /v1/models -- unless models are pinned in the form, in which
  case only the pinned ones are used (llms.py only auto-discovers
  when the provider has no models defined).
- ``@ai-sdk/openai-compatible``: no auto-discovery; the model list
  must be filled in by hand (at least one model).

Per-relay settings exposed here (all real llms.json provider
fields; the remaining OpenAI call parameters like top_p or
max_tokens are per-chat settings in the chat UI, not per-relay
config):
- name: display name shown in the model picker (optional)
- npm: protocol, see above
- api: Base URL, generally ending in /v1
- api_key: via the env var named in the entry's ``env`` list
- models: model ids, one per line
- include_models / exclude_models: regex filters on model ids
- temperature: the provider's default temperature (optional)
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
    "openai-local": "openai-local（自动发现模型）",
    "openai-compatible": "@ai-sdk/openai-compatible（手动填模型）",
}
# The npm values above, keyed by the short id used in the form.
PROTOCOL_NPM = {
    "openai-local": "openai-local",
    "openai-compatible": "@ai-sdk/openai-compatible",
}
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


def _protocol_options(selected):
    out = []
    for short, label in PROTOCOLS.items():
        sel = " selected" if short == selected else ""
        out.append(f'<option value="{short}"{sel}>{html.escape(label)}</option>')
    return "".join(out)


def _relay_card(relay_id, entry):
    api = entry.get("api", "")
    enabled = bool(entry.get("enabled"))
    has_key, last4 = _key_status(entry, relay_id)
    models = _models_for(relay_id)
    if models is None:
        model_html = "<li>（未启用）</li>"
    elif models:
        model_html = "".join(f"<li>{html.escape(m)}</li>" for m in models)
    else:
        model_html = "<li>（暂无模型：检查协议、Base URL 和 Key，或中转站是否实现了 /v1/models）</li>"
    key_note = f"已设置（…{html.escape(last4)}）" if has_key else "未设置"
    protocol = _protocol_of(entry)
    name = entry.get("name", "")
    temperature = entry.get("temperature")
    temp_value = "" if temperature is None else str(temperature)
    return f"""
<form method="post" action="/relay-admin" class="card">
<input type="hidden" name="action" value="save">
<input type="hidden" name="id" value="{html.escape(relay_id, quote=True)}">
<h2>{html.escape(relay_id)}</h2>
<label>协议</label>
<select name="protocol">{_protocol_options(protocol)}</select>
<label>显示名称（可选，模型下拉里显示的名字）</label>
<input type="text" name="display_name" value="{html.escape(name, quote=True)}" placeholder="默认用 ID">
<label>Base URL</label>
<input type="text" name="base_url" value="{html.escape(api, quote=True)}" placeholder="https://relay.example.com/v1">
<label>API Key（{key_note}）</label>
<input type="password" name="api_key" value="" placeholder="留空表示不改">
<label>模型（一行一个）</label>
<textarea name="models" rows="3" placeholder="openai-local：留空自动发现，填了只用这些；&#10;openai-compatible：必须填">{html.escape(_models_text(entry))}</textarea>
<label>只要这些模型（正则，可选）</label>
<input type="text" name="include_models" value="{html.escape(entry.get('include_models') or '', quote=True)}" placeholder="比如 ^gpt-">
<label>排除这些模型（正则，可选）</label>
<input type="text" name="exclude_models" value="{html.escape(entry.get('exclude_models') or '', quote=True)}" placeholder="比如 -mini$">
<label>默认温度（可选，0–2）</label>
<input type="text" name="temperature" value="{html.escape(temp_value, quote=True)}" placeholder="留空用默认">
<label><input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""}> 启用</label>
<p class="muted">当前模型：</p>
<ul>{model_html}</ul>
<button type="submit">保存修改</button>
<button type="submit" name="action" value="delete" class="danger"
  onclick="return confirm('确定删除中转站 {html.escape(relay_id)} 吗？它的 Key 也会从 llms.env 里删掉。')">删除</button>
</form>"""


def _add_form():
    return f"""
<h2>添加中转站</h2>
<form method="post" action="/relay-admin" class="card">
<input type="hidden" name="action" value="add">
<label>名称（比如 newapi，会变成 relay-newapi）</label>
<input type="text" name="name" value="" placeholder="newapi">
<label>协议</label>
<select name="protocol">{_protocol_options("openai-local")}</select>
<label>显示名称（可选）</label>
<input type="text" name="display_name" value="" placeholder="默认用 ID">
<label>Base URL</label>
<input type="text" name="base_url" value="" placeholder="https://relay.example.com/v1">
<p class="muted">中转站的 OpenAI 兼容地址，一般以 /v1 结尾。</p>
<label>API Key</label>
<input type="password" name="api_key" value="">
<label>模型（一行一个）</label>
<textarea name="models" rows="3" placeholder="openai-local：留空自动发现；&#10;openai-compatible：必须填"></textarea>
<label>只要这些模型（正则，可选）</label>
<input type="text" name="include_models" value="" placeholder="比如 ^gpt-">
<label>排除这些模型（正则，可选）</label>
<input type="text" name="exclude_models" value="" placeholder="比如 -mini$">
<label>默认温度（可选，0–2）</label>
<input type="text" name="temperature" value="" placeholder="留空用默认">
<label><input type="checkbox" name="enabled" value="1" checked> 启用</label>
<button type="submit">添加</button>
</form>"""


def _page(message="", ok=True):
    cards = "".join(_relay_card(rid, entry) for rid, entry in _relays().items())
    if not cards:
        cards = "<p>还没有中转站，在下面添加一个。</p>"
    banner = (
        f'<p class="{"ok" if ok else "err"}">{html.escape(message)}</p>' if message else ""
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>中转站设置</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;color:#222}}
.card{{border:1px solid #ddd;border-radius:8px;padding:16px;margin:16px 0}}
label{{display:block;margin:12px 0 4px;font-weight:600}}
input[type=text],input[type=password],select,textarea{{width:100%;padding:8px;box-sizing:border-box}}
textarea{{font-family:inherit}}
button{{margin-top:12px;padding:8px 18px;cursor:pointer}}
button.danger{{background:#fce8e6;border:1px solid #e0a9a5}}
.ok{{background:#e6f4ea;padding:10px}}.err{{background:#fce8e6;padding:10px}}
.muted{{color:#666;font-size:14px}}ul{{line-height:1.8}}
h2{{margin:0 0 4px}}
</style></head><body>
<h1>中转站设置</h1>
<p class="muted">仅管理员可见。改完点保存立即生效，不用重启服务器；Key 只存在服务器上的 llms.env 里，页面上永远不显示完整内容。两种协议：openai-local 会调中转站的 /v1/models 自动发现模型（模型框留空；填了就只用填的）；openai-compatible 不自动发现，模型必须手动填。</p>
{banner}
{cards}
{_add_form()}
<p><a href="/">← 回到聊天</a> · <a href="/settings">设置</a></p>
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
    model_ids = _parse_models(form.get("models"))
    if protocol == "openai-compatible" and not model_ids:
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
        if origin and urlparse(origin).netloc != request.host:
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
