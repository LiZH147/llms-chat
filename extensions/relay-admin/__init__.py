"""Relay admin page: manage multiple relays from the browser.

Admin-only page at /relay-admin (GET shows the list + add form,
POST saves/adds/deletes). Each relay is one ``openai-local`` provider
entry in llms.json (base URL) with its API key in llms.env. Saving
reloads the providers in the running process, so the model list is
re-fetched from each relay's /v1/models immediately, without a server
restart.

Which providers are managed: every llms.json provider with
``npm == "openai-local"`` EXCEPT the built-in provider whose id is
literally "openai-local" (the local Ollama/LMStudio entry). The shipped
``myrelay`` entry and any relay added on this page show up here.

Permission model: every request must come from a logged-in user whose
session carries the Admin role (checked with ctx.is_admin, the same
check the built-in /admin/* endpoints use). Logged-out users get 401,
logged-in non-admin users get 403. API keys are never rendered back to
the browser in full -- only whether one is set and its last 4 chars.

A UI extension (ui/index.mjs) also registers a "Relay settings" card
on the app's Settings page (admin only) that links to this page.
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

RELAY_NPM = "openai-local"
BUILTIN_LOCAL_ID = "openai-local"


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
        and entry.get("npm") == RELAY_NPM
        and pid != BUILTIN_LOCAL_ID
    }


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
        model_html = "<li>（暂无模型：检查 Base URL 和 Key，或中转站是否实现了 /v1/models）</li>"
    key_note = f"已设置（…{html.escape(last4)}）" if has_key else "未设置"
    return f"""
<form method="post" action="/relay-admin" class="card">
<input type="hidden" name="action" value="save">
<input type="hidden" name="id" value="{html.escape(relay_id, quote=True)}">
<h2>{html.escape(relay_id)}</h2>
<label>Base URL</label>
<input type="text" name="base_url" value="{html.escape(api, quote=True)}" placeholder="https://relay.example.com/v1">
<label>API Key（{key_note}）</label>
<input type="password" name="api_key" value="" placeholder="留空表示不改">
<label><input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""}> 启用</label>
<p class="muted">已发现模型：</p>
<ul>{model_html}</ul>
<button type="submit">保存修改</button>
<button type="submit" name="action" value="delete" class="danger"
  onclick="return confirm('确定删除中转站 {html.escape(relay_id)} 吗？它的 Key 也会从 llms.env 里删掉。')">删除</button>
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
input[type=text],input[type=password]{{width:100%;padding:8px;box-sizing:border-box}}
button{{margin-top:12px;padding:8px 18px;cursor:pointer}}
button.danger{{background:#fce8e6;border:1px solid #e0a9a5}}
.ok{{background:#e6f4ea;padding:10px}}.err{{background:#fce8e6;padding:10px}}
.muted{{color:#666;font-size:14px}}ul{{line-height:1.8}}
h2{{margin:0 0 4px}}
</style></head><body>
<h1>中转站设置</h1>
<p class="muted">仅管理员可见。改完点保存立即生效，不用重启服务器；Key 只存在服务器上的 llms.env 里，页面上永远不显示完整内容。每个中转站的模型会单独从它的 /v1/models 拉下来，聊天框里按中转站分组显示。</p>
{banner}
{cards}
<h2>添加中转站</h2>
<form method="post" action="/relay-admin" class="card">
<input type="hidden" name="action" value="add">
<label>名称（比如 newapi，会变成 relay-newapi）</label>
<input type="text" name="name" value="" placeholder="newapi">
<label>Base URL</label>
<input type="text" name="base_url" value="" placeholder="https://relay.example.com/v1">
<p class="muted">中转站的 OpenAI 兼容地址，一般以 /v1 结尾。</p>
<label>API Key</label>
<input type="password" name="api_key" value="">
<label><input type="checkbox" name="enabled" value="1" checked> 启用</label>
<button type="submit">添加</button>
</form>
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


def _save_config():
    """Persist g_config to llms.json. Returns an error message or None."""
    try:
        _main.save_config(_main.g_config)
    except OSError as exc:
        return f"配置写不进 llms.json：{exc}"
    return None


def install(ctx):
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
            base_url = _valid_base_url(form.get("base_url"))
            if base_url is None:
                return web.Response(text=_page("Base URL 不对，要以 http:// 或 https:// 开头。", ok=False), content_type="text/html")
            api_key = (form.get("api_key") or "").strip()
            if not api_key:
                return web.Response(text=_page("添加中转站要填 API Key。", ok=False), content_type="text/html")
            enabled = form.get("enabled") == "1"
            key_name = "RELAY_" + re.sub(r"[^A-Z0-9]", "_", slug.upper()) + "_API_KEY"
            entry = {
                "enabled": enabled,
                "id": relay_id,
                "npm": RELAY_NPM,
                "api": base_url,
                "env": [key_name],
            }
            providers[relay_id] = entry
            os.environ[key_name] = api_key
            try:
                _set_key_in_env_file(key_name, api_key)
            except OSError as exc:
                return web.Response(text=_page(f"Key 写不进 llms.env：{exc}", ok=False), content_type="text/html")
            note = f"已添加 {relay_id}。"

        elif action == "save":
            relay_id = form.get("id") or ""
            entry = _relays().get(relay_id)
            if entry is None:
                return web.Response(text=_page("找不到这个中转站。", ok=False), content_type="text/html")
            base_url = _valid_base_url(form.get("base_url"))
            if base_url is None:
                return web.Response(text=_page("Base URL 不对，要以 http:// 或 https:// 开头。", ok=False), content_type="text/html")
            entry["api"] = base_url
            entry["npm"] = RELAY_NPM
            entry["id"] = relay_id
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
            note += "但没有发现模型：请检查 Base URL 和 Key 是否正确，或中转站是否实现了 /v1/models。"
        return web.Response(text=_page(note, ok=True), content_type="text/html")

    ctx.add_get("/relay-admin", page)
    ctx.add_post("/relay-admin", save)


__install__ = install
