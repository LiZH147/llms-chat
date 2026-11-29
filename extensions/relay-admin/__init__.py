"""Relay admin page: set the relay base URL and API key from the browser.

Admin-only page at /relay-admin (GET shows the form, POST saves).
It edits the ``myrelay`` provider entry in llms.json (base URL) and the
API key in llms.env, then reloads the providers in the running process
so the model list is re-fetched from the relay's /v1/models immediately,
without a server restart.

Permission model: every request must come from a logged-in user whose
session carries the Admin role (checked with ctx.is_admin, the same
check the built-in /admin/* endpoints use). Logged-out users get 401,
logged-in non-admin users get 403. The API key is never rendered back
to the browser in full -- only whether one is set and its last 4 chars.
"""

import html
import importlib
import json
import os
from urllib.parse import urlparse

from aiohttp import web

# NOTE: `import llms.main as _main` does NOT work: llms/__init__.py does
# `from .main import main`, so the package attribute `llms.main` is the
# main() function, not the module. importlib returns the real module.
_main = importlib.import_module("llms.main")

PROVIDER_ID = "myrelay"
KEY_NAME = "MYRELAY_API_KEY"


def _env_file_path():
    return os.environ.get("LLMS_ENV_FILE") or os.path.join(os.getcwd(), "llms.env")


def _provider_entry():
    config = _main.g_config or {}
    providers = config.get("providers") or {}
    entry = providers.get(PROVIDER_ID)
    if not isinstance(entry, dict):
        entry = {
            "enabled": False,
            "id": PROVIDER_ID,
            "npm": "openai-local",
            "api": "https://relay.example.com/v1",
            "env": [KEY_NAME],
        }
        providers[PROVIDER_ID] = entry
        config["providers"] = providers
    return entry


def _key_status():
    key = os.environ.get(KEY_NAME) or ""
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


def _set_key_in_env_file(value):
    lines = _read_env_file()
    out = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(KEY_NAME + "="):
            out.append(f"{KEY_NAME}={value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(f"{KEY_NAME}={value}")
    _write_env_file(out)


def _mask_note():
    has_key, last4 = _key_status()
    return f"已设置（…{html.escape(last4)}）" if has_key else "未设置"


def _page(message="", ok=True):
    entry = _provider_entry()
    api = entry.get("api", "")
    enabled = bool(entry.get("enabled"))
    has_key, _ = _key_status()
    handler = (_main.g_handlers or {}).get(PROVIDER_ID)
    models = sorted((handler.models or {}).keys()) if handler is not None else []
    model_list = "".join(f"<li>{html.escape(m)}</li>" for m in models) or "<li>（暂无模型）</li>"
    banner = (
        f'<p class="{"ok" if ok else "err"}">{html.escape(message)}</p>' if message else ""
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>中转站设置</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:560px;margin:40px auto;padding:0 16px;color:#222}}
label{{display:block;margin:16px 0 4px;font-weight:600}}
input[type=text],input[type=password]{{width:100%;padding:8px;box-sizing:border-box}}
button{{margin-top:20px;padding:10px 22px;cursor:pointer}}
.ok{{background:#e6f4ea;padding:10px}}.err{{background:#fce8e6;padding:10px}}
.muted{{color:#666;font-size:14px}}ul{{line-height:1.8}}
</style></head><body>
<h1>中转站设置</h1>
<p class="muted">仅管理员可见。改完点保存立即生效，不用重启服务器；Key 只存在服务器上的 llms.env 里，页面上永远不显示完整内容。</p>
{banner}
<form method="post" action="/relay-admin">
<label>Base URL</label>
<input type="text" name="base_url" value="{html.escape(api, quote=True)}" placeholder="https://relay.example.com/v1">
<p class="muted">中转站的 OpenAI 兼容地址，一般以 /v1 结尾。</p>
<label>API Key（{ _mask_note() }）</label>
<input type="password" name="api_key" value="" placeholder="留空表示不改">
<label><input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""}> 启用这个中转站</label>
<button type="submit">保存</button>
</form>
<h2>当前状态</h2>
<ul>
<li>Base URL：{html.escape(api) if api else "（未填）"}</li>
<li>Key：{ _mask_note() }</li>
<li>状态：{"已启用" if enabled else "未启用"}</li>
<li>已发现模型：</li>
</ul>
<ul>{model_list}</ul>
<p><a href="/">← 回到聊天</a></p>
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
        if origin:
            host = request.host
            if urlparse(origin).netloc != host:
                return web.Response(status=403, text="Origin 不匹配", content_type="text/html")
        try:
            form = await request.post()
        except Exception:
            return web.Response(text=_page("提交的数据读不出来，请重试。", ok=False), content_type="text/html")
        base_url = (form.get("base_url") or "").strip().rstrip("/")
        api_key = (form.get("api_key") or "").strip()
        enabled = form.get("enabled") == "1"

        if not base_url or not (base_url.startswith("http://") or base_url.startswith("https://")):
            return web.Response(
                text=_page("Base URL 不对，要以 http:// 或 https:// 开头。", ok=False),
                content_type="text/html",
            )

        entry = _provider_entry()
        entry["api"] = base_url
        entry["npm"] = "openai-local"
        entry["id"] = PROVIDER_ID
        entry["env"] = [KEY_NAME]
        if api_key:
            entry["enabled"] = enabled
            os.environ[KEY_NAME] = api_key
            try:
                _set_key_in_env_file(api_key)
            except OSError as exc:
                return web.Response(
                    text=_page(f"Key 写不进 llms.env：{exc}", ok=False),
                    content_type="text/html",
                )
        else:
            has_key, _ = _key_status()
            entry["enabled"] = enabled and has_key
        try:
            _main.save_config(_main.g_config)
        except OSError as exc:
            return web.Response(
                text=_page(f"配置写不进 llms.json：{exc}", ok=False),
                content_type="text/html",
            )
        try:
            await _main.reload_providers()
        except Exception as exc:  # noqa: BLE001 - report, don't crash the page
            return web.Response(
                text=_page(f"已保存，但重新加载厂商时出错：{exc}", ok=False),
                content_type="text/html",
            )
        handler = (_main.g_handlers or {}).get(PROVIDER_ID)
        if handler is None:
            note = "已保存，但中转站没有启用：请检查 Key 是否填了。"
        else:
            found = sorted((handler.models or {}).keys())
            if found:
                note = f"已保存并生效，发现 {len(found)} 个模型：{', '.join(found)}。"
            else:
                note = "已保存并生效，但没有发现模型：请检查 Base URL 和 Key 是否正确，或中转站是否实现了 /v1/models。"
        return web.Response(text=_page(note, ok=True), content_type="text/html")

    ctx.add_get("/relay-admin", page)
    ctx.add_post("/relay-admin", save)


__install__ = install
