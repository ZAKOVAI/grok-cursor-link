"""grok-cursor provider: point Cursor's OpenAI-compatible endpoint at a configured router.

The API key field is never read. It is typed only when config names an
environment variable, and that value is never printed. The base URL is typed
from config and logged only as "base_url: [set]". A mismatch rolls the toggles
and the previous base URL back. Any mid-turn chat refuses the command before
a click.
"""
import argparse
import json
import os
import re
import sys
import time

import gc_gate
import gc_send
from gc_send import SendAbort

USE_LABEL = "Use OpenAI API Key"
OVERRIDE_LABEL = "Override OpenAI Base URL"
IDLE = {"", "idle", "completed", "cancelled", "canceled"}
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PREFIX = 24

# Runs in the page. Returns booleans and labels only. The previous base URL and
# any key stay on globalThis.__gcProviderSnap and are never part of the result.
PAGE = r"""
const USE_LABEL = "Use OpenAI API Key";
const OVERRIDE_LABEL = "Override OpenAI Base URL";
const PREFIX = 24;
const bad = /https?:|sk-|localhost|@|\d{1,3}(?:\.\d{1,3}){3}|[A-Za-z0-9+/_-]{24,}/i;
const clip = s => {
  s = String(s || "").replace(/\s+/g, " ").trim();
  if (!s || s.length > 70 || bad.test(s)) return "";
  return s;
};
const inner = () => document.querySelector(".cursor-settings-pane-content-inner")
  || document.querySelector(".cursor-settings-pane-outer-wrapper");
const leaf = label => {
  const root = inner();
  if (!root) return null;
  for (const el of root.querySelectorAll("*")) {
    if (!el.tagName || el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.children.length) continue;
    if ((el.textContent || "").replace(/\s+/g, " ").trim() === label) return el;
  }
  return null;
};
const checked = sw => {
  if (!sw) return null;
  const aria = sw.getAttribute("aria-checked");
  if (aria === "true" || aria === "false") return aria === "true";
  if (sw.tagName === "INPUT") return !!sw.checked;
  return null;
};
const controlOf = (label) => {
  let node = leaf(label);
  if (!node) return {sw: null, scope: null};
  for (let i = 0; i < 8 && node; i++) {
    const sw = node.querySelector("[role=switch], [role=checkbox], input[type=checkbox]");
    if (sw) return {sw, scope: node};
    node = node.parentElement;
  }
  return {sw: null, scope: null};
};
const textInput = scope => {
  const pick = root => root && [...root.querySelectorAll("input")].find(el => {
    const t = (el.getAttribute("type") || "text").toLowerCase();
    return t === "text" || t === "url" || t === "";
  });
  if (!scope) return null;
  return pick(scope) || pick(scope.nextElementSibling) || pick(scope.parentElement);
};
const passwordInput = scope => {
  const pick = root => root && [...root.querySelectorAll("input")].find(el =>
    (el.getAttribute("type") || "").toLowerCase() === "password");
  if (!scope) return null;
  return pick(scope) || pick(scope.nextElementSibling) || pick(scope.parentElement);
};
const writeInput = (input, text) => {
  const desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
  desc.set.call(input, text);
  input.dispatchEvent(new Event("input", {bubbles: true}));
  input.dispatchEvent(new Event("change", {bubbles: true}));
};
const setChecked = (sw, want) => {
  if (!sw || checked(sw) === null) return false;
  if (checked(sw) === want) return true;
  sw.click();
  return checked(sw) === want;
};
const modelSwitch = name => {
  const root = inner() || document;
  for (const el of root.querySelectorAll("[role=switch]")) {
    const aria = el.getAttribute("aria-label") || "";
    if (aria === name + " enabled" || aria.replace(/ enabled$/, "") === name) return el;
  }
  return null;
};
const matchField = (input, text) => {
  const value = input ? String(input.value || "") : "";
  const prefix = text.slice(0, Math.min(PREFIX, text.length));
  return {lenOk: value.length === text.length, prefixOk: !!prefix && value.indexOf(prefix) === 0, set: value.length > 0};
};
const readView = () => {
  const use = controlOf(USE_LABEL);
  const over = controlOf(OVERRIDE_LABEL);
  const field = textInput(over.scope);
  const matched = field ? matchField(field, field.value || " ") : {set: false};
  return {
    ok: true,
    foundUse: !!use.sw,
    foundOverride: !!over.sw,
    foundBase: !!field,
    use: checked(use.sw),
    override: checked(over.sw),
    baseSet: !!field && matched.set
  };
};
const snapshot = (readKey) => {
  const use = controlOf(USE_LABEL);
  const over = controlOf(OVERRIDE_LABEL);
  const field = textInput(over.scope);
  const keyField = readKey ? passwordInput(use.scope) : null;
  const models = {};
  for (const el of (inner() || document).querySelectorAll("[role=switch]")) {
    const aria = clip(el.getAttribute("aria-label") || "");
    if (aria) models[aria] = checked(el);
  }
  globalThis.__gcProviderSnap = {
    use: checked(use.sw),
    override: checked(over.sw),
    url: field ? String(field.value || "") : "",
    key: keyField ? String(keyField.value || "") : "",
    hadKey: !!keyField,
    models
  };
};
const restore = () => {
  const snap = globalThis.__gcProviderSnap;
  if (!snap) return {ok: false, verified: false, rolledBack: false, reason: "no snapshot"};
  const use = controlOf(USE_LABEL);
  const over = controlOf(OVERRIDE_LABEL);
  if (use.sw && snap.use !== null) setChecked(use.sw, snap.use);
  if (over.sw && snap.override !== null) setChecked(over.sw, snap.override);
  const field = textInput(over.scope);
  if (field) writeInput(field, snap.url);
  const keyField = passwordInput(use.scope);
  if (keyField && snap.hadKey) writeInput(keyField, snap.key);
  for (const el of (inner() || document).querySelectorAll("[role=switch]")) {
    const aria = clip(el.getAttribute("aria-label") || "");
    if (aria && Object.prototype.hasOwnProperty.call(snap.models, aria) && snap.models[aria] !== null)
      setChecked(el, snap.models[aria]);
  }
  const view = readView();
  return Object.assign({ok: true, verified: false, rolledBack: true, keyTouched: false, lenOk: false, prefixOk: false}, view);
};
"""

READ_JS = "(() => {\n" + PAGE + "\nreturn readView();\n})()"

APPLY_JS = r"""
((req) => {
""" + PAGE + r"""
  if (req.mode === "restore") return restore();
  const use = controlOf(USE_LABEL);
  const over = controlOf(OVERRIDE_LABEL);
  const field = textInput(over.scope);
  if (!use.sw || !over.sw || (req.mode === "use" && !field)) {
    return {ok: false, verified: false, rolledBack: false, foundUse: !!use.sw, foundOverride: !!over.sw,
            foundBase: !!field, reason: "missing"};
  }
  snapshot(!!req.key);
  const wantOn = req.mode === "use";
  if (!setChecked(use.sw, wantOn) || !setChecked(over.sw, wantOn)) {
    const back = restore();
    back.reason = "toggle";
    return back;
  }
  let keyTouched = false;
  if (req.mode === "use") {
    writeInput(field, req.url || "");
    if (req.key) {
      const keyField = passwordInput(use.scope);
      if (!keyField) {
        const back = restore();
        back.reason = "key field";
        return back;
      }
      writeInput(keyField, req.key);
      keyTouched = true;
    }
    for (const name of req.models || []) {
      const sw = modelSwitch(name);
      if (!sw || !setChecked(sw, true)) {
        const back = restore();
        back.reason = "model";
        return back;
      }
    }
    const matched = matchField(field, req.url || "");
    const view = readView();
    const modelsOk = (req.models || []).every(name => checked(modelSwitch(name)) === true);
    if (!matched.lenOk || !matched.prefixOk || view.use !== true || view.override !== true || !modelsOk) {
      const back = restore();
      back.reason = "verify";
      return back;
    }
    return Object.assign({ok: true, verified: true, rolledBack: false, keyTouched, lenOk: true, prefixOk: true}, view);
  }
  const view = readView();
  if (view.use !== false || view.override !== false) {
    const back = restore();
    back.reason = "verify";
    return back;
  }
  return Object.assign({ok: true, verified: true, rolledBack: false, keyTouched: false, lenOk: false, prefixOk: false}, view);
})(
"""


def _eval(ws, expression):
    res = ws.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": False})
    if res.get("exceptionDetails"):
        raise SendAbort("cdp", "settings page script failed")
    value = (res.get("result") or {}).get("value")
    if not isinstance(value, (dict, list)):
        raise SendAbort("cdp", "settings page script failed")
    return value


class CdpSettings(object):
    """Open Cursor Settings in one workbench window. Caller closes the socket."""

    def __init__(self, ws):
        self.ws = ws
        self.closed = False

    def open(self):
        opened = _eval(self.ws, r"""
(() => {
  const el = document.querySelector('a.action-label.codicon-settings-gear[aria-label="Open Cursor Settings"]');
  if (!el) return {ok: false, reason: "gear"};
  el.click();
  return {ok: true};
})()
""")
        time.sleep(0.5)
        return opened

    def models(self):
        clicked = _eval(self.ws, r"""
(() => {
  const labels = [...document.querySelectorAll('.cursor-settings-sidebar-cell-label')];
  const el = labels.find(n => (n.textContent || '').replace(/\s+/g, ' ').trim() === 'Models');
  if (!el || !el.parentElement) return {ok: false, reason: "models"};
  el.parentElement.click();
  return {ok: true};
})()
""")
        time.sleep(0.4)
        return clicked

    def scroll(self):
        moved = _eval(self.ws, r"""
(() => {
  const el = document.querySelector('.cursor-settings-pane-outer-wrapper');
  if (!el) return {ok: false, reason: "pane"};
  el.scrollTop = el.scrollHeight;
  const heading = [...(document.querySelector('.cursor-settings-pane-content-inner') || el).querySelectorAll('*')]
    .find(n => !n.children.length && (n.textContent || '').replace(/\s+/g, ' ').trim() === 'API Keys');
  if (heading) heading.scrollIntoView();
  return {ok: true};
})()
""")
        time.sleep(0.6)
        return moved

    def read(self):
        return _eval(self.ws, READ_JS)

    def apply(self, mode, url="", key="", models=None):
        payload = json.dumps({"mode": mode, "url": url or "", "key": key or "", "models": list(models or [])})
        return _eval(self.ws, APPLY_JS + payload + ")")

    def close(self):
        self.closed = True
        return _eval(self.ws, r"""
(() => {
  const tabs = [...document.querySelectorAll('.tab, [role=tab]')];
  for (const tab of tabs) {
    if (!/cursor settings/i.test(tab.getAttribute('aria-label') || '')) continue;
    const close = tab.querySelector('.tab-close, .codicon-close, [aria-label="Close"]');
    if (close) { close.click(); return {ok: true}; }
  }
  return {ok: false};
})()
""")


def busy_statuses(rows):
    """Statuses that mean a chat is mid-turn. Idle, completed, and cancelled are not."""
    bad = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").strip().lower()
        if status not in IDLE:
            bad.append(status or "(empty)")
    return bad


def provider_index(home):
    """Configured provider names and whether each base_url is present. Never the URL."""
    raw = gc_gate.load_config(home).get("provider")
    if not isinstance(raw, dict):
        return []
    out = []
    for name, body in raw.items():
        if not isinstance(body, dict):
            continue
        url = body.get("base_url")
        out.append({"name": str(name), "base_url": "[set]" if isinstance(url, str) and url.strip() else "[empty]"})
    return out


def load_provider(home, name):
    """One provider block. Refuses a raw key stuffed into api_key_env."""
    raw = gc_gate.load_config(home).get("provider")
    body = raw.get(name) if isinstance(raw, dict) else None
    if not isinstance(body, dict):
        raise SendAbort("provider_config", "no provider %r in config.json; nothing clicked" % name)
    url = body.get("base_url")
    if not isinstance(url, str) or not url.strip():
        raise SendAbort("provider_config", "provider %r has no base_url; nothing clicked" % name)
    env_name = body.get("api_key_env") or ""
    if env_name and (not isinstance(env_name, str) or not ENV_NAME.match(env_name)):
        raise SendAbort("provider_config", "api_key_env must be an environment variable name, not a key; nothing clicked")
    models = body.get("models") or []
    if not isinstance(models, list) or any(not isinstance(item, str) or not item.strip() for item in models):
        raise SendAbort("provider_config", "provider %r models must be a list of names; nothing clicked" % name)
    key = ""
    if env_name:
        key = os.environ.get(env_name) or ""
        if not key:
            raise SendAbort("provider_config", "environment variable %s is empty; nothing clicked" % env_name)
    return {"name": str(name), "base_url": url.strip(), "api_key_env": env_name, "key": key, "models": [m.strip() for m in models]}


def _statuses(port):
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=3) as handle:
            pages = json.loads(handle.read().decode())
    except Exception as exc:
        raise SendAbort("cdp", "no CDP on 127.0.0.1:%d (%s)" % (port, exc))
    work = [p for p in pages if isinstance(p, dict) and p.get("type") == "page" and "workbench" in (p.get("url") or "")]
    if not work:
        raise SendAbort("cdp", "no Cursor workbench window")
    rows = []
    sockets = []
    try:
        for page in work:
            ws = gc_send.WS(page["webSocketDebuggerUrl"], timeout=15)
            sockets.append(ws)
            found = _eval(ws, r"""
(() => [...document.querySelectorAll('.composer-bar[data-composer-id]')].map(bar =>
  ({status: bar.getAttribute('data-composer-status') || ''})))()
""")
            if isinstance(found, list):
                rows.extend(item for item in found if isinstance(item, dict))
    finally:
        for ws in sockets:
            ws.close()
    return work, rows


def cdp_connect(args):
    port = getattr(args, "cdp", None) or gc_send.auto_cdp_port()
    if not port:
        raise SendAbort("cdp", "provider needs Cursor's DevTools port (start Cursor with --remote-debugging-port=9222)")
    work, rows = _statuses(port)
    busy = busy_statuses(rows)
    if busy:
        raise SendAbort("busy", "a chat is mid-turn; nothing clicked")
    ws = gc_send.WS(work[0]["webSocketDebuggerUrl"], timeout=20)
    return CdpSettings(ws), rows


def _public(view, base_label):
    return {
        "useOpenAiApiKey": None if not view else view.get("use"),
        "overrideBaseUrl": None if not view else view.get("override"),
        "base_url": base_label,
        "verified": bool(view and view.get("verified")),
    }


def _print_status(view, providers):
    print("Use OpenAI API Key: %s" % ("on" if view.get("use") else "off" if view.get("use") is False else "not found"))
    print("Override OpenAI Base URL: %s" % ("on" if view.get("override") else "off" if view.get("override") is False else "not found"))
    print("base_url: %s" % ("[set]" if view.get("baseSet") else "[empty]"))
    if providers:
        print("providers: %s" % ", ".join("%s (base_url: %s)" % (item["name"], item["base_url"]) for item in providers))


def _print_change(mode, view, key_touched):
    print("Use OpenAI API Key: %s" % ("on" if view.get("use") else "off"))
    print("Override OpenAI Base URL: %s" % ("on" if view.get("override") else "off"))
    if mode == "use":
        print("base_url: [set]")
        print("api_key: %s" % ("[set]" if key_touched else "[unchanged]"))
    else:
        print("base_url: [unchanged]")
        print("api_key: [unchanged]")
    print("verified: yes")


def _switch_model(args, ctx, name):
    import gc_model
    ns = argparse.Namespace(
        model=name, to=args.to, show=False, list=False,
        effort=None, context=None, json=False, cdp=getattr(args, "cdp", None))
    return gc_model.cmd_model(ns, ctx)


def cmd_provider(args, ctx, connect=None):
    """status is read-only. use types the configured base URL. cursor turns both toggles off."""
    action = getattr(args, "provider_action", None) or ""
    if action not in ("status", "use", "cursor"):
        sys.stderr.write("grok-cursor provider: use status, use <name>, or cursor\n")
        return 2
    home = ctx["data_home"]()
    connect = connect or cdp_connect
    page = None
    code = 0
    spec = None
    payload = {"action": action, "verified": False, "exit": "ok", "base_url": "[empty]", "providers": provider_index(home)}
    try:
        if action == "use":
            spec = load_provider(home, args.name)
        page, statuses = connect(args)
        if connect is not cdp_connect:
            bad = busy_statuses(statuses)
            if bad:
                raise SendAbort("busy", "a chat is mid-turn; nothing clicked")
        opened = page.open()
        if not opened.get("ok"):
            raise SendAbort("provider_unverified", "Cursor Settings gear was not found; nothing clicked")
        models = page.models()
        if not models.get("ok"):
            raise SendAbort("provider_unverified", "Models row was not found; nothing clicked")
        scrolled = page.scroll()
        if not scrolled.get("ok"):
            raise SendAbort("provider_unverified", "settings pane was not found; nothing clicked")
        if action == "status":
            view = page.read()
            if not view.get("foundUse") or not view.get("foundOverride"):
                raise SendAbort("provider_unverified", "OpenAI toggles were not found; nothing changed")
            payload["useOpenAiApiKey"] = view.get("use")
            payload["overrideBaseUrl"] = view.get("override")
            payload["base_url"] = "[set]" if view.get("baseSet") else "[empty]"
            payload["verified"] = True
            if not getattr(args, "json", False):
                _print_status(view, payload["providers"])
        else:
            mode = "use" if action == "use" else "cursor"
            url = spec["base_url"] if spec else ""
            key = spec["key"] if spec else ""
            names = spec["models"] if spec else []
            result = page.apply(mode, url, key, names)
            if not result.get("verified"):
                reason = result.get("reason") or "verify"
                if result.get("rolledBack"):
                    raise SendAbort("provider_unverified", "settings did not match (%s); rolled back" % reason)
                raise SendAbort("provider_unverified", "settings controls were not found; nothing changed")
            if names and getattr(args, "to", None):
                switched = _switch_model(args, ctx, names[0])
                if switched != 0:
                    page.open()
                    page.models()
                    page.scroll()
                    page.apply("restore")
                    raise SendAbort("provider_unverified", "model switch failed; provider settings rolled back")
            payload["useOpenAiApiKey"] = result.get("use")
            payload["overrideBaseUrl"] = result.get("override")
            payload["base_url"] = "[set]" if mode == "use" else "[unchanged]"
            payload["api_key"] = "[set]" if result.get("keyTouched") else "[unchanged]"
            payload["verified"] = True
            if names and getattr(args, "to", None):
                payload["model"] = names[0]
            if not getattr(args, "json", False):
                _print_change(mode, result, result.get("keyTouched"))
                if names and getattr(args, "to", None):
                    print("model: %s" % names[0])
    except SendAbort as exc:
        code = exc.code
        payload["exit"] = exc.key
        payload["verified"] = False
        sys.stderr.write("grok-cursor provider: ABORT [%s, exit %d]: %s\n" % (exc.key, exc.code, exc.msg))
    finally:
        if page is not None:
            try:
                page.close()
            except SendAbort:
                pass
            closer = getattr(page, "ws", None)
            if closer is not None:
                closer.close()
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(payload) + "\n")
    return code
