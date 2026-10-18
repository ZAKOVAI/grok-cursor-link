"""grok-cursor model: read and switch the Cursor model picker over CDP.

3.25.9 has no Max toggle. maxMode is reported from the last saved composer
record and is never clicked. Auto, Add Models, Fast, and any 1M or Max
context option are never clicked. The database is read with mode=ro and is
not used to verify a switch: it lags the picker by more than 90s.
"""
import json
import os
import re
import sqlite3
import sys
import time
from urllib.parse import quote

import gc_send
from gc_send import SendAbort

# Display names the picker shows but this command must not activate.
_FORBIDDEN = ("auto", "add models", "fast", "show all models")
_SPEND_TOKEN = re.compile(r"^(?:max|\d+m)$")
# Live 3.25.9 UI first. The morning probe recorded the second id.
EFFORT_TESTIDS = ("parameter-submenu-effort", "parameter-submenu-reasoning_effort")


def _query_testids(testids):
    """JS expression: first matching data-testid wins."""
    return " || ".join("document.querySelector(\"[data-testid='%s']\")" % tid for tid in testids)


def fixture_effort_menu(doc):
    """Effort menu from a picker fixture. Live testid wins when both are present."""
    menus = []
    if isinstance(doc.get("effort_menu"), dict):
        menus.append(doc["effort_menu"])
    menus.extend(m for m in (doc.get("effort_menus") or []) if isinstance(m, dict))
    by_id = {m.get("testid"): m for m in menus}
    for tid in EFFORT_TESTIDS:
        if tid in by_id:
            return by_id[tid]
    return None


def fold_label(text):
    """Case and whitespace folded, hyphens treated as spaces. 'GPT-5' == 'gpt 5'."""
    text = (text or "").replace("\u00a0", " ").replace("-", " ")
    return re.sub(r"\s+", " ", text).strip().casefold()


def is_spend(text, marked=False):
    """True for a 1M-or-larger context label, or anything marked Max."""
    if marked:
        return True
    tokens = re.findall(r"[a-z0-9]+", fold_label(text))
    return any(_SPEND_TOKEN.match(tok) for tok in tokens)


def _bounded(hay, needle):
    """needle is a whole token inside hay. 'gpt 5' does not match 'gpt 5.5'."""
    h, n = fold_label(hay), fold_label(needle)
    if not n or not h:
        return False
    start = 0
    while True:
        i = h.find(n, start)
        if i < 0:
            return False
        before_ok = i == 0 or not (h[i - 1].isalnum() or h[i - 1] == ".")
        after = h[i + len(n):]
        after_ok = not after or not (after[0].isalnum() or after[0] == ".")
        if before_ok and after_ok:
            return True
        start = i + 1


def _forbidden_row(row):
    name = fold_label(row.get("name"))
    testid = row.get("testid") or ""
    return name in _FORBIDDEN or "auto-mode" in testid or testid == "auto-mode-select"


def match_option(query, rows):
    """(row or None, kind, listed names).

    kind is exact, unique, none, ambiguous, or forbidden. Exact folded name
    wins. Otherwise one bounded prefix or substring. Zero or several: no row.
    """
    rows = [r for r in rows or [] if isinstance(r, dict) and (r.get("name") or "")]
    names = [r.get("name") or "" for r in rows]
    q = fold_label(query)
    if not q:
        return None, "none", names
    if q in _FORBIDDEN:
        return None, "forbidden", names
    usable = [r for r in rows if not _forbidden_row(r)]
    exact = [r for r in usable if fold_label(r.get("name")) == q]
    if len(exact) == 1:
        return exact[0], "exact", names
    if len(exact) > 1:
        return None, "ambiguous", [r.get("name") or "" for r in exact]
    hits = [r for r in usable if _bounded(r.get("name"), q)]
    if len(hits) == 1:
        return hits[0], "unique", names
    if len(hits) > 1:
        return None, "ambiguous", [r.get("name") or "" for r in hits]
    return None, "none", [r.get("name") or "" for r in usable]


def label_effort(label, efforts):
    """Longest known effort that is a suffix of the trigger label, or ''."""
    h = fold_label(label)
    best = ""
    for effort in efforts or []:
        fe = fold_label(effort)
        if fe and (h == fe or h.endswith(" " + fe)) and len(fe) > len(best):
            best = fe
    return best


def label_model(label, effort):
    h = fold_label(label)
    fe = fold_label(effort)
    if fe and (h == fe or h.endswith(" " + fe)):
        return h[:-(len(fe) + 1)].strip() if h != fe else ""
    return h


def _listed(names, limit=24):
    shown = [n for n in names if n][:limit]
    extra = len([n for n in names if n]) - len(shown)
    text = ", ".join(shown) or "(none)"
    if extra > 0:
        text += ", and %d more" % extra
    return text


# ------------------------------------------------------------------ page ops
# Selectors are the MODEL_* constants cdp_js injects. modelRoot lives in the
# page library, so GROK_CURSOR_JS_OVERRIDE (selector-break tests) removes it.

JS = {
    "model_trigger": "const bar = modelRoot(A.id || '');"
                     " if (!bar) return {found: false};"
                     " const t = bar.querySelector(MODEL_TRIGGER);"
                     " if (!t) return {found: false, label: ''};"
                     " const usage = [...document.querySelectorAll('[role=dialog], [role=alert]')].filter(vis)"
                     "   .some(e => /usage limit/i.test(e.innerText || ''));"
                     " return {found: true, label: clean(t.innerText),"
                     " expanded: t.getAttribute('aria-expanded') === 'true',"
                     " locked: t.getAttribute('aria-disabled') === 'true' || !!t.disabled,"
                     " loading: t.getAttribute('aria-busy') === 'true', usage_limit: usage,"
                     " status: bar.getAttribute('data-composer-status') || ''};",
    "model_menu": "const list = document.querySelector(MODEL_MENU);"
                  " const params = document.querySelector(MODEL_PARAMS);"
                  " const effort = " + _query_testids(EFFORT_TESTIDS) + ";"
                  " const context = document.querySelector(\"[data-testid='parameter-submenu-context']\");"
                  " const opt = (root, check) => !root ? [] : [...root.querySelectorAll(MODEL_PICK)].filter(vis).map(el => ({"
                  "   name: clean(el.innerText), testid: el.getAttribute('data-testid') || '',"
                  "   active: !!el.querySelector(check),"
                  "   disabled: el.getAttribute('aria-disabled') === 'true',"
                  "   max: /\\b(?:max|\\d+\\s*m)\\b/i.test(el.innerText || '')"
                  " }));"
                  " const trigger = document.querySelector(MODEL_TRIGGER);"
                  " return {open: !!(trigger && trigger.getAttribute('aria-expanded') === 'true') || !!(list || params || effort || context),"
                  " models: opt(list, '.ui-model-picker__item-check'),"
                  " efforts: opt(effort, '.ui-model-picker__param-check'),"
                  " contexts: opt(context, '.ui-model-picker__param-check'),"
                  " fast: params ? ((params.querySelector('[role=menuitemcheckbox]') || {}).getAttribute &&"
                  "   params.querySelector('[role=menuitemcheckbox]').getAttribute('aria-checked')) : null};",
    "model_params": "const params = document.querySelector(MODEL_PARAMS);"
                    " if (!params) return {found: false};"
                    " const rows = [...params.querySelectorAll(MODEL_PICK)].filter(vis).map(el => clean(el.innerText));"
                    " return {found: true, rows: rows};",
    "model_pick": "const bar = modelRoot(A.id || '');"
                  " if (!bar) return {found: false};"
                  " const trigger = bar.querySelector(MODEL_TRIGGER);"
                  " const fold = s => clean(s).toLowerCase();"
                  " const banned = s => /^(auto|add models|fast|show all models\\.?\\.?\\.?)$/i.test(clean(s));"
                  " if (A.action === 'focus') {"
                  "   const input = bar.querySelector('.aislash-editor-input');"
                  "   if (input) input.focus();"
                  "   return {found: true, focused: !!(input && input.contains(document.activeElement))};"
                  " }"
                  " if (A.action === 'open') {"
                  "   if (!trigger) return {found: false, opened: false};"
                  "   if (trigger.getAttribute('aria-expanded') !== 'true') trigger.click();"
                  "   return {found: true, opened: trigger.getAttribute('aria-expanded') === 'true', label: clean(trigger.innerText)};"
                  " }"
                  " if (A.action === 'close') {"
                  "   const t = trigger || document.querySelector(MODEL_CLOSE);"
                  "   if (t && t.getAttribute('aria-expanded') === 'true') t.click();"
                  "   return {found: true, expanded: !!(t && t.getAttribute('aria-expanded') === 'true')};"
                  " }"
                  " if (A.action === 'submenu') {"
                  "   const params = document.querySelector(MODEL_PARAMS);"
                  "   if (!params) return {found: false, opened: false};"
                  "   const which = String(A.which || '').toLowerCase();"
                  "   const rows = [...params.querySelectorAll(MODEL_PICK)].filter(vis);"
                  "   const hit = rows.filter(el => fold(el.innerText).indexOf(which) === 0 && !banned(el.innerText) && fold(el.innerText).indexOf('fast') !== 0);"
                  "   if (hit.length !== 1) return {found: true, opened: false, n: hit.length};"
                  "   hit[0].click();"
                  "   return {found: true, opened: true, clicked: clean(hit[0].innerText)};"
                  " }"
                  " if (A.action === 'option') {"
                  "   const name = String(A.name || '');"
                  "   if (banned(name) || /\\b(?:max|\\d+\\s*m)\\b/i.test(name)) return {found: true, refused: true, clicked: false};"
                  "   const root = A.menu === 'model' ? document.querySelector(MODEL_MENU)"
                  "     : A.menu === 'effort' ? (" + _query_testids(EFFORT_TESTIDS) + ")"
                  "     : A.menu === 'context' ? document.querySelector(\"[data-testid='parameter-submenu-context']\")"
                  "     : null;"
                  "   if (!root) return {found: false, clicked: false};"
                  "   let rows = [...root.querySelectorAll(MODEL_PICK)].filter(vis);"
                  "   rows = rows.filter(el => el.getAttribute('data-testid') !== 'auto-mode-select');"
                  "   const want = fold(name);"
                  "   let hit = A.testid ? rows.filter(el => el.getAttribute('data-testid') === A.testid) : [];"
                  "   if (hit.length !== 1) hit = rows.filter(el => fold(el.innerText) === want);"
                  "   if (hit.length !== 1) return {found: true, clicked: false, n: hit.length};"
                  "   if (banned(hit[0].innerText) || hit[0].getAttribute('aria-disabled') === 'true')"
                  "     return {found: true, refused: true, clicked: false};"
                  "   hit[0].click();"
                  "   return {found: true, clicked: true, name: clean(hit[0].innerText)};"
                  " }"
                  " return {found: false};",
    "model_close": "const t = document.querySelector(MODEL_CLOSE) || document.querySelector(MODEL_TRIGGER);"
                   " if (t && t.getAttribute('aria-expanded') === 'true') t.click();"
                   " return {expanded: !!(t && t.getAttribute('aria-expanded') === 'true')};",
}


def read_model_config(chat_id):
    """Last saved modelConfig, or None. Read-only. Never a verification source."""
    if not chat_id:
        return None
    path = os.path.join(gc_send.cursor_user_dir(), "globalStorage", "state.vscdb")
    if not os.path.isfile(path):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        try:
            row = con.execute("SELECT value FROM cursorDiskKV WHERE key = ?",
                              ("composerData:" + chat_id,)).fetchone()
        except sqlite3.Error:
            return None
    finally:
        con.close()
    if not row:
        return None
    val = row[0]
    if isinstance(val, bytes):
        val = val.decode("utf-8", "replace")
    try:
        data = json.loads(val)
    except ValueError:
        return None
    cfg = data.get("modelConfig") if isinstance(data, dict) else None
    if not isinstance(cfg, dict):
        return None
    params = {}
    selected = cfg.get("selectedModels") or []
    if selected and isinstance(selected[0], dict):
        for item in selected[0].get("parameters") or []:
            if isinstance(item, dict) and item.get("id"):
                params[item["id"]] = item.get("value")
    fast = params.get("fast")
    if isinstance(fast, str):
        fast = fast.lower() == "true"
    return {"model": cfg.get("modelName") or "", "max": cfg.get("maxMode"),
            "effort": params.get("reasoning_effort") or "", "context": params.get("context") or "",
            "fast": fast}


def _blank():
    return {"label": "", "model": "", "effort": "", "max": None, "context": ""}


def _view(label, saved, efforts, context, model_name=""):
    saved = saved or {}
    # A stale saved "high" is a suffix of "extra high". Offer the longer tail
    # so the trigger text wins over the database.
    known = list(efforts or [])
    saved_effort = saved.get("effort") or ""
    if saved_effort:
        known.append(saved_effort)
        longer = "extra " + fold_label(saved_effort)
        if fold_label(label).endswith(longer):
            known.append(longer)
    effort = label_effort(label, known)
    model = model_name or label_model(label, effort) or ("" if effort else fold_label(label))
    if not model:
        model = saved.get("model") or ""
    if not effort:
        effort = fold_label(saved_effort)
    return {"label": label or "", "model": model, "effort": effort,
            "max": saved.get("max"), "context": context or saved.get("context") or ""}


def _names(rows):
    return [r.get("name") or "" for r in rows or [] if isinstance(r, dict)]


def _guard_click(ws, chat_id):
    """Busy, locked, loading, or a usage limit: raise before any picker click."""
    status = gc_send.cdp_eval(ws, "status", id=chat_id) or {}
    state = (status.get("status") or "").strip().lower()
    if state not in ("", "idle", "completed"):
        raise SendAbort("busy", "chat status is %r; nothing clicked" % (status.get("status") or ""))
    cards = (gc_send.cdp_eval(ws, "cards", id=chat_id) or {}).get("cards") or []
    for card in cards:
        if not isinstance(card, dict):
            continue
        if card.get("kind") == "question" or gc_send.actionable([card]):
            raise SendAbort("busy", "chat has a pending card; nothing clicked")
    trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
    if not trig.get("found"):
        raise SendAbort("model_locked", "no model trigger on this chat; nothing clicked")
    if trig.get("locked") or trig.get("loading") or trig.get("usage_limit"):
        raise SendAbort("model_locked", "model picker is locked or a usage limit is showing; nothing clicked")
    return trig


def _escape(ws):
    for kind in ("keyDown", "keyUp"):
        try:
            ws.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                               "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 53})
        except SendAbort:
            return


def _close(ws, chat_id):
    _escape(ws)
    gc_send.cdp_eval(ws, "model_close", id=chat_id)
    trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
    if trig.get("expanded"):
        gc_send.cdp_eval(ws, "model_pick", id=chat_id, action="close")
        trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
    if trig.get("expanded"):
        raise SendAbort("model_unverified", "model menu stayed open")


def _open_trigger(ws, chat_id):
    trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
    if not trig.get("expanded"):
        gc_send.cdp_eval(ws, "model_pick", id=chat_id, action="open")
        deadline = time.time() + 1.0
        while True:
            trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
            menu = gc_send.cdp_eval(ws, "model_menu", id=chat_id) or {}
            if trig.get("expanded") or menu.get("open"):
                return menu
            if time.time() >= deadline:
                raise SendAbort("model_locked", "model menu did not open; nothing selected")
            time.sleep(0.05)
    return gc_send.cdp_eval(ws, "model_menu", id=chat_id) or {}


def _cmd_slash(ws, chat_id):
    """Open the picker with Cmd+/. Does not click a row."""
    gc_send.cdp_eval(ws, "model_pick", id=chat_id, action="focus")
    try:
        ws.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
    except SendAbort:
        pass
    try:
        for kind in ("rawKeyDown", "keyUp"):
            ws.call("Input.dispatchKeyEvent", {"type": kind, "key": "/", "code": "Slash", "modifiers": 4,
                                               "windowsVirtualKeyCode": 191, "nativeVirtualKeyCode": 44})
    finally:
        try:
            ws.call("Emulation.setFocusEmulationEnabled", {"enabled": False})
        except SendAbort:
            pass


def _submenu(ws, chat_id, which, key):
    _open_trigger(ws, chat_id)
    res = gc_send.cdp_eval(ws, "model_pick", id=chat_id, action="submenu", which=which) or {}
    if not res.get("opened"):
        raise SendAbort("model_not_found", "no %s submenu; nothing clicked" % which)
    deadline = time.time() + 1.0
    menu = {}
    while True:
        menu = gc_send.cdp_eval(ws, "model_menu", id=chat_id) or {}
        if menu.get(key):
            return menu
        if time.time() >= deadline:
            return menu
        time.sleep(0.05)


def _choose(ws, chat_id, menu, query, rows, missing_key, ambiguous_key):
    row, kind, listed = match_option(query, rows)
    if kind == "forbidden":
        raise SendAbort("model_locked", "refusing to click %r; nothing clicked" % query)
    if kind == "ambiguous":
        raise SendAbort(ambiguous_key, "%r matches %d options (%s); nothing clicked" % (query, len(listed), _listed(listed)))
    if row is None:
        raise SendAbort(missing_key, "%r is not in the live list (%s); nothing clicked" % (query, _listed(listed)))
    if row.get("disabled"):
        raise SendAbort("model_locked", "%r is disabled; nothing clicked" % (row.get("name") or query))
    if menu == "context" and is_spend(row.get("name"), row.get("max")):
        raise SendAbort("spend_gate", "refusing context %r (1M or Max); nothing clicked" % (row.get("name") or query))
    res = gc_send.cdp_eval(ws, "model_pick", id=chat_id, action="option", menu=menu,
                           name=row.get("name") or "", testid=row.get("testid") or "") or {}
    if res.get("refused") or not res.get("clicked"):
        raise SendAbort("model_locked", "refusing to click %r; nothing clicked" % (row.get("name") or query))
    return row


def _active_name(rows):
    for row in rows or []:
        if isinstance(row, dict) and row.get("active"):
            return row.get("name") or ""
    return ""


def _checked_context(menu):
    for row in menu.get("contexts") or []:
        if isinstance(row, dict) and row.get("active"):
            return row.get("name") or ""
    return ""


def _verify(ws, chat_id, want_model, want_effort, want_context):
    trig = gc_send.cdp_eval(ws, "model_trigger", id=chat_id) or {}
    label = trig.get("label") or ""
    efforts = []
    context = ""
    if want_effort or want_model:
        # Reopen the effort submenu so "High" cannot win over "Extra High".
        menu = _submenu(ws, chat_id, "Effort", "efforts")
        efforts = _names(menu.get("efforts"))
        if want_effort:
            got = label_effort(label, efforts or [want_effort])
            if fold_label(got) != fold_label(want_effort):
                raise SendAbort("model_unverified", "trigger is %r; effort %r did not stick" % (label, want_effort))
    if want_model:
        checked = ""
        try:
            checked = _active_name((_submenu(ws, chat_id, "Model", "models") or {}).get("models"))
        except SendAbort:
            checked = ""
        effort = label_effort(label, efforts)
        got_model = label_model(label, effort)
        label_ok = (_bounded(got_model, want_model) or fold_label(got_model) == fold_label(want_model)
                    or _bounded(label, want_model))
        check_ok = (not checked or _bounded(checked, want_model)
                    or fold_label(checked) == fold_label(want_model))
        if not label_ok or not check_ok:
            raise SendAbort("model_unverified", "trigger is %r; model %r did not stick" % (label, want_model))
    if want_context:
        menu = _submenu(ws, chat_id, "Context", "contexts")
        context = _checked_context(menu)
        if fold_label(context) != fold_label(want_context) and not _bounded(context, want_context):
            raise SendAbort("model_unverified", "context check is %r; %r did not stick" % (context or "(none)", want_context))
    return label, efforts, context


def _emit(args, payload, code):
    payload["exit"] = payload.get("exit") or ("ok" if code == 0 else "failed")
    payload["verified"] = bool(payload.get("verified"))
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return code


def _print_show(chat, view, saved):
    saved = saved or {}
    print("chat: %s %r" % (chat["id"][:8], gc_send.safe_title(chat.get("title"))))
    print("trigger: %s" % (view.get("label") or "(none)"))
    print("last saved: model %s, effort %s, context %s, fast %s, maxMode %s" % (
        saved.get("model") or "(none)", saved.get("effort") or "(none)", saved.get("context") or "(none)",
        saved.get("fast") if saved.get("fast") is not None else "(none)",
        saved.get("max") if saved.get("max") is not None else "(none)"))
    if saved.get("max") is True:
        print("MAX MODE ON (expensive)")


def _surface_max(args, payload, saved):
    """Put maxMode on the JSON object. Warn when it is on. Never toggles it."""
    payload["maxMode"] = None if not saved else saved.get("max")
    if payload["maxMode"] is True and getattr(args, "json", False):
        sys.stderr.write("MAX MODE ON (expensive)\n")


def cmd_model(args, ctx):
    """Read or switch the model picker. --show clicks nothing. Max is never toggled."""
    model = getattr(args, "model", None) or ""
    show = bool(getattr(args, "show", False))
    listing = bool(getattr(args, "list", False))
    effort = getattr(args, "effort", None) or ""
    context = getattr(args, "context", None) or ""
    if show and (listing or model or effort or context):
        sys.stderr.write("grok-cursor model: --show does not take a model, --list, --effort, or --context\n")
        return 2
    if listing and (model or effort or context):
        sys.stderr.write("grok-cursor model: --list only opens the menu; it does not change it\n")
        return 2
    if not show and not listing and not model and not effort and not context:
        sys.stderr.write("grok-cursor model: pass --show, --list, or a model / --effort / --context\n")
        return 2
    payload = {"chat": "", "before": _blank(), "after": _blank(), "verified": False, "exit": "ok"}
    ws = None
    prev = None
    chat = None
    code = 0
    try:
        chat, _page, ws, tab = gc_send._open_chat(args)
        payload["chat"] = chat["id"]
        if not tab.get("selected"):
            prev = gc_send.cdp_select_tab(ws, tab, chat["title"], chat["id"])
        saved = read_model_config(chat["id"])
        _surface_max(args, payload, saved)
        if show:
            trig = gc_send.cdp_eval(ws, "model_trigger", id=chat["id"]) or {}
            view = _view(trig.get("label") or "", saved, [], (saved or {}).get("context") or "",
                         (saved or {}).get("model") or "")
            if saved:
                view["model"] = saved.get("model") or view["model"]
                view["effort"] = saved.get("effort") or view["effort"]
                view["max"] = saved.get("max")
                view["context"] = saved.get("context") or ""
            payload["before"] = view
            payload["after"] = dict(view)
            payload["verified"] = True
            if not args.json:
                _print_show(chat, view, saved)
        else:
            if context and is_spend(context):
                raise SendAbort("spend_gate", "refusing context %r (1M or Max); nothing clicked" % context)
            trig = _guard_click(ws, chat["id"])
            if listing:
                _cmd_slash(ws, chat["id"])
                menu = gc_send.cdp_eval(ws, "model_menu", id=chat["id"]) or {}
                if not menu.get("models"):
                    menu = _open_trigger(ws, chat["id"])
                params = gc_send.cdp_eval(ws, "model_params", id=chat["id"]) or {}
                view = _view(trig.get("label") or "", saved, _names(menu.get("efforts")),
                             (saved or {}).get("context") or "")
                payload["before"] = view
                payload["after"] = dict(view)
                payload["verified"] = True
                payload["models"] = menu.get("models") or []
                payload["efforts"] = menu.get("efforts") or []
                payload["contexts"] = menu.get("contexts") or []
                payload["params"] = params.get("rows") or []
                if not args.json:
                    print("chat: %s %r" % (chat["id"][:8], gc_send.safe_title(chat.get("title"))))
                    print("trigger: %s" % (trig.get("label") or "(none)"))
                    for row in payload["models"]:
                        flags = []
                        if row.get("active"):
                            flags.append("active")
                        if row.get("disabled"):
                            flags.append("disabled")
                        print("  %s%s" % (row.get("name") or "", ("  [" + ", ".join(flags) + "]") if flags else ""))
                    if not payload["models"]:
                        print("  (model list was not open; parameter rows only)")
                    if payload["params"]:
                        print("parameters: %s" % ", ".join(payload["params"]))
            else:
                payload["before"] = _view(trig.get("label") or "", saved, [], (saved or {}).get("context") or "")
                if model:
                    menu = _open_trigger(ws, chat["id"])
                    if not menu.get("models"):
                        menu = _submenu(ws, chat["id"], "Model", "models")
                    _choose(ws, chat["id"], "model", model, menu.get("models") or [],
                            "model_not_found", "model_ambiguous")
                if effort:
                    menu = _submenu(ws, chat["id"], "Effort", "efforts")
                    _choose(ws, chat["id"], "effort", effort, menu.get("efforts") or [],
                            "model_not_found", "model_ambiguous")
                if context:
                    menu = _submenu(ws, chat["id"], "Context", "contexts")
                    _choose(ws, chat["id"], "context", context, menu.get("contexts") or [],
                            "model_not_found", "model_ambiguous")
                label, efforts, checked = _verify(ws, chat["id"], model, effort, context)
                payload["after"] = _view(label, saved, efforts, checked or (saved or {}).get("context") or "")
                payload["verified"] = True
                if not args.json:
                    print("chat: %s %r" % (chat["id"][:8], gc_send.safe_title(chat.get("title"))))
                    print("before: %s" % (payload["before"].get("label") or "(none)"))
                    print("after: %s" % (payload["after"].get("label") or "(none)"))
                    if context:
                        print("context: %s" % (payload["after"].get("context") or "(none)"))
                    print("verified: yes")
                    print("maxMode: %s (read-only)" % (saved.get("max") if saved and saved.get("max") is not None else "(not saved)"))
    except SendAbort as exc:
        code = exc.code
        payload["exit"] = exc.key
        payload["verified"] = False
        sys.stderr.write("grok-cursor model: ABORT [%s, exit %d]: %s\n" % (exc.key, exc.code, exc.msg))
    finally:
        if ws is not None:
            try:
                if chat is not None and not show:
                    try:
                        _close(ws, chat["id"])
                    except SendAbort as exc:
                        if code == 0:
                            code = exc.code
                            payload["exit"] = exc.key
                            payload["verified"] = False
                            sys.stderr.write("grok-cursor model: ABORT [%s, exit %d]: %s\n" % (exc.key, exc.code, exc.msg))
                if prev:
                    gc_send.cdp_select_tab(ws, prev, prev.get("text"), None)
            finally:
                ws.close()
    return _emit(args, payload, code)
