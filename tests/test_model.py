"""grok-cursor model: live-list matching over a fake CDP page. No real clicks."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import gc_model  # noqa: E402
import test_send  # noqa: E402
from test_send import C2, SendBase  # noqa: E402

SYFTR = "c5555555-0000-4000-8000-000000000005"


class ModelCDP(test_send.FakeCDP):
    """Same socket as FakeCDP. Model ops are answered here; the page script is not run."""

    def __init__(self, **kw):
        test_send.FakeCDP.__init__(self, **kw)
        self.menu_open = False
        self.model_label = "Grok 4.7 High"
        self.model_name = "Grok 4.7"
        self.effort = "High"
        self.context = "256K"
        self.locked = False
        self.loading = False
        self.usage_limit = False
        self.stick = False
        self.model_clicks = []
        self.model_rows = [
            {"name": "Grok 4.7", "active": True, "disabled": False, "testid": "model-item-a"},
            {"name": "Grok 4.6", "active": False, "disabled": False, "testid": "model-item-b"},
            {"name": "GPT-5", "active": False, "disabled": False, "testid": "model-item-c"},
            {"name": "GPT-5.5", "active": False, "disabled": False, "testid": "model-item-d"},
            {"name": "Composer 2.5", "active": False, "disabled": False, "testid": "model-item-e"},
            {"name": "Auto", "active": False, "disabled": True, "testid": "auto-mode-select"},
        ]
        self.model_efforts = [
            {"name": "Low", "active": False},
            {"name": "Medium", "active": False},
            {"name": "High", "active": True},
            {"name": "Extra High", "active": False},
        ]
        self.model_contexts = [
            {"name": "256K", "active": True, "max": False},
            {"name": "500K", "active": False, "max": False},
            {"name": "1M", "active": False, "max": True},
            {"name": "Max", "active": False, "max": True},
        ]

    def answer(self, msg):
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "Input.dispatchKeyEvent":
            if params.get("key") == "Escape":
                self.menu_open = False
                return {}
            if params.get("key") == "/" and params.get("modifiers") == 4 and params.get("type") in ("rawKeyDown", "keyDown"):
                self.menu_open = True
                self.model_clicks.append("cmd-slash")
                return {}
        if method == "Runtime.evaluate":
            expr = params.get("expression") or ""
            if "/*gc:" in expr:
                marker = json.loads(expr.split("/*gc:", 1)[1].split("*/", 1)[0])
                op = marker.get("op") or ""
                if op.startswith("model_"):
                    if "function modelRoot" not in expr:
                        return {"exceptionDetails": {"text": "modelRoot is not defined"}}
                    return {"result": {"type": "object", "value": self.model_value(marker)}}
        return test_send.FakeCDP.answer(self, msg)

    def model_value(self, marker):
        op = marker["op"]
        if op == "model_trigger":
            return {"found": True, "label": self.model_label, "expanded": self.menu_open,
                    "locked": self.locked, "loading": self.loading, "usage_limit": self.usage_limit,
                    "status": self.status}
        if op == "model_menu":
            return {"open": self.menu_open, "models": self.model_rows, "efforts": self.model_efforts,
                    "contexts": self.model_contexts, "fast": "false"}
        if op == "model_params":
            return {"found": self.menu_open, "rows": [
                "Fast", "Context" + self.context, "Effort" + self.effort, "Model" + self.model_name]}
        if op == "model_close":
            self.menu_open = False
            return {"expanded": False}
        if op != "model_pick":
            return {"found": False}
        action = marker.get("action")
        if action == "open":
            self.menu_open = True
            self.model_clicks.append("open")
            return {"found": True, "opened": True, "label": self.model_label}
        if action == "close":
            self.menu_open = False
            return {"found": True, "expanded": False}
        if action == "focus":
            return {"found": True, "focused": True}
        if action == "submenu":
            self.menu_open = True
            self.model_clicks.append("submenu:" + (marker.get("which") or ""))
            return {"found": True, "opened": True, "clicked": marker.get("which")}
        if action == "option":
            name = marker.get("name") or ""
            menu = marker.get("menu")
            self.model_clicks.append("option:" + name)
            if not self.stick:
                if menu == "model":
                    self.model_name = name
                    self.model_label = name + (" " + self.effort if self.effort else "")
                    for row in self.model_rows:
                        row["active"] = row.get("name") == name
                    self.menu_open = False
                elif menu == "effort":
                    self.effort = name
                    self.model_label = self.model_name + " " + name
                    for row in self.model_efforts:
                        row["active"] = row.get("name") == name
                elif menu == "context":
                    self.context = name
                    for row in self.model_contexts:
                        row["active"] = row.get("name") == name
            return {"found": True, "clicked": True, "name": name}
        return {"found": False}


class ModelCmd(SendBase):
    def start(self):
        fake = ModelCDP()
        fake.start()
        self.addCleanup(fake.srv.close)
        fake.status = "completed"
        fake.tabs = [{"id": C2, "text": "Refactor API layer", "selected": True, "group": 0}]
        return fake

    def model(self, fake, *args):
        return self.gc("model", "--cdp", str(fake.port), "--to", C2, *args)

    def save_config(self, cid, model="saved-model", max_mode=False):
        path = os.path.join(self.user_dir, "globalStorage", "state.vscdb")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        cfg = {"modelConfig": {"modelName": model, "maxMode": max_mode, "selectedModels": [{
            "modelId": model, "parameters": [
                {"id": "context", "value": "256k"},
                {"id": "reasoning_effort", "value": "high"},
                {"id": "fast", "value": "false"},
            ]}]}}
        con.execute("INSERT OR REPLACE INTO cursorDiskKV (key, value) VALUES (?, ?)",
                    ("composerData:" + cid, json.dumps(cfg)))
        con.commit()
        con.close()

    def add_header(self, cid, title):
        path = os.path.join(self.user_dir, "globalStorage", "state.vscdb")
        con = sqlite3.connect(path)
        row = con.execute("SELECT value FROM ItemTable WHERE key = ?", ("composer.composerHeaders",)).fetchone()
        raw = row[0].decode() if isinstance(row[0], bytes) else row[0]
        data = json.loads(raw)
        data["allComposers"].append({
            "composerId": cid, "name": title, "lastUpdatedAt": 1760000200000,
            "workspaceIdentifier": {"uri": {"fsPath": "/tmp/my-app"}},
        })
        con.execute("UPDATE ItemTable SET value = ? WHERE key = ?",
                    (json.dumps(data), "composer.composerHeaders"))
        con.commit()
        con.close()

    def test_help_mentions_show_list_and_readonly_max(self):
        proc = self.gc("model", "--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--show", proc.stdout)
        self.assertIn("--list", proc.stdout)
        self.assertIn("--effort", proc.stdout)
        self.assertIn("--context", proc.stdout)
        self.assertIn("maxMode is read-only", proc.stdout)
        self.assertIn("1M and Max", proc.stdout)

    def test_show_is_read_only_and_labels_last_saved(self):
        fake = self.start()
        self.save_config(C2)
        proc = self.model(fake, "--show")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("trigger: Grok 4.7 High", proc.stdout)
        self.assertIn("last saved: model saved-model", proc.stdout)
        self.assertIn("maxMode False", proc.stdout)
        self.assertNotIn("MAX MODE ON", proc.stdout)
        self.assertEqual(fake.model_clicks, [])
        self.assertFalse(fake.menu_open)

    def test_show_warns_when_max_mode_is_on_and_clicks_nothing(self):
        fake = self.start()
        self.save_config(C2, max_mode=True)
        proc = self.model(fake, "--show")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("maxMode True", proc.stdout)
        self.assertIn("MAX MODE ON (expensive)", proc.stdout)
        self.assertEqual(fake.model_clicks, [])
        proc = self.model(fake, "--show", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = json.loads(proc.stdout)
        self.assertIs(body["maxMode"], True)
        self.assertIs(body["before"]["max"], True)
        self.assertIn("MAX MODE ON (expensive)", proc.stderr)
        self.assertEqual(fake.model_clicks, [])

    def test_show_does_not_treat_trigger_db_drift_as_an_error(self):
        fake = self.start()
        self.save_config(C2, model="other-saved")
        proc = self.model(fake, "--show", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = json.loads(proc.stdout)
        self.assertEqual(body["before"]["label"], "Grok 4.7 High")
        self.assertEqual(body["before"]["model"], "other-saved")
        self.assertTrue(body["verified"])
        self.assertEqual(body["exit"], "ok")

    def test_json_shape_on_a_verified_switch(self):
        fake = self.start()
        proc = self.model(fake, "--json", "GPT-5")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        body = json.loads(proc.stdout)
        self.assertEqual(set(body), {"chat", "before", "after", "verified", "exit", "maxMode"})
        self.assertIsNone(body["maxMode"])
        for side in ("before", "after"):
            self.assertEqual(set(body[side]), {"label", "model", "effort", "max", "context"})
        self.assertTrue(body["verified"])
        self.assertEqual(body["exit"], "ok")
        self.assertIn("GPT-5", body["after"]["label"])
        self.assertNotIn("5.5", body["after"]["label"])
        self.assertFalse(fake.menu_open)

    def test_exact_model_switch(self):
        fake = self.start()
        proc = self.model(fake, "Grok 4.6")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Grok 4.6", fake.model_label)
        self.assertTrue(any(click == "option:Grok 4.6" for click in fake.model_clicks))
        self.assertFalse(fake.menu_open)

    def test_unique_prefix(self):
        fake = self.start()
        proc = self.model(fake, "Composer")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Composer 2.5", fake.model_label)

    def test_ambiguous_lists_candidates_and_clicks_no_option(self):
        fake = self.start()
        proc = self.model(fake, "Grok")
        self.assertEqual(proc.returncode, 37, proc.stderr)
        self.assertIn("Grok 4.6", proc.stderr)
        self.assertIn("Grok 4.7", proc.stderr)
        self.assertFalse(any(click.startswith("option:") for click in fake.model_clicks))
        self.assertFalse(fake.menu_open)

    def test_length_gate_refuses_gpt5_against_gpt55_only(self):
        fake = self.start()
        fake.model_rows = [row for row in fake.model_rows if row["name"] != "GPT-5"]
        proc = self.model(fake, "GPT-5")
        self.assertEqual(proc.returncode, 36, proc.stderr)
        self.assertIn("GPT-5.5", proc.stderr)
        self.assertFalse(any(click.startswith("option:") for click in fake.model_clicks))
        self.assertFalse(fake.menu_open)

    def test_effort_switch(self):
        fake = self.start()
        proc = self.model(fake, "--effort", "Medium", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        body = json.loads(proc.stdout)
        self.assertTrue(body["verified"])
        self.assertTrue(body["after"]["label"].endswith("Medium"))
        self.assertIn("option:Medium", fake.model_clicks)
        self.assertFalse(fake.menu_open)

    def test_unknown_effort_lists_live_options(self):
        fake = self.start()
        proc = self.model(fake, "--effort", "Higher")
        self.assertEqual(proc.returncode, 36, proc.stderr)
        self.assertIn("Extra High", proc.stderr)
        self.assertFalse(any(click.startswith("option:") for click in fake.model_clicks))
        self.assertFalse(fake.menu_open)

    def test_refuses_while_generating(self):
        fake = self.start()
        fake.status = "generating"
        proc = self.model(fake, "GPT-5")
        self.assertEqual(proc.returncode, 35, proc.stderr)
        self.assertIn("nothing clicked", proc.stderr)
        self.assertEqual(fake.model_clicks, [])
        self.assertFalse(fake.menu_open)

    def test_refuses_a_question_card(self):
        fake = self.start()
        fake.card = {"kind": "question", "buttons": [], "options": ["Yes"]}
        proc = self.model(fake, "GPT-5")
        self.assertEqual(proc.returncode, 35, proc.stderr)
        self.assertEqual(fake.model_clicks, [])

    def test_refuses_when_the_trigger_is_locked(self):
        fake = self.start()
        fake.locked = True
        proc = self.model(fake, "GPT-5")
        self.assertEqual(proc.returncode, 39, proc.stderr)
        self.assertEqual(fake.model_clicks, [])
        self.assertFalse(fake.menu_open)

    def test_context_spend_gate_refuses_1m_and_max(self):
        fake = self.start()
        for word in ("1M", "Max", "2M"):
            fake.model_clicks = []
            proc = self.model(fake, "--context", word)
            self.assertEqual(proc.returncode, 42, word + proc.stderr)
            self.assertIn("nothing clicked", proc.stderr)
            self.assertEqual(fake.model_clicks, [])
            self.assertFalse(fake.menu_open)

    def test_context_500k_is_allowed(self):
        fake = self.start()
        proc = self.model(fake, "--context", "500K", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        body = json.loads(proc.stdout)
        self.assertTrue(body["verified"])
        self.assertEqual(body["after"]["context"], "500K")
        self.assertFalse(fake.menu_open)

    def test_unverified_read_back(self):
        fake = self.start()
        fake.stick = True
        proc = self.model(fake, "--effort", "Medium")
        self.assertEqual(proc.returncode, 38, proc.stderr)
        self.assertIn("did not stick", proc.stderr)
        self.assertEqual(fake.model_label, "Grok 4.7 High")
        self.assertFalse(fake.menu_open)

    def test_menu_closes_on_every_path(self):
        fake = self.start()
        self.assertEqual(self.model(fake, "Nope").returncode, 36)
        self.assertFalse(fake.menu_open)
        self.assertEqual(self.model(fake, "--list").returncode, 0, )
        self.assertFalse(fake.menu_open)
        self.assertFalse(any(click.startswith("option:") for click in fake.model_clicks))

    def test_list_json_names_rows_and_clicks_nothing_inside(self):
        fake = self.start()
        proc = self.model(fake, "--list", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        body = json.loads(proc.stdout)
        names = [row["name"] for row in body["models"]]
        self.assertIn("GPT-5", names)
        self.assertIn("GPT-5.5", names)
        self.assertTrue(body["verified"])
        self.assertFalse(any(click.startswith("option:") for click in fake.model_clicks))
        self.assertFalse(fake.menu_open)

    def test_auto_is_not_clicked(self):
        fake = self.start()
        proc = self.model(fake, "Auto")
        self.assertEqual(proc.returncode, 39, proc.stderr)
        self.assertNotIn("option:Auto", fake.model_clicks)
        self.assertFalse(fake.menu_open)

    def test_background_tab_is_restored(self):
        fake = self.start()
        fake.tabs = [
            {"id": "other-chat", "text": "Fix login bug", "selected": True, "group": 0},
            {"id": C2, "text": "Refactor API layer", "selected": False, "group": 0},
        ]
        proc = self.model(fake, "--show", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertEqual([tab["text"] for tab in fake.tabs if tab["selected"]], ["Fix login bug"])
        self.assertEqual(fake.model_clicks, [])

    def test_js_override_breaks_the_picker_and_clicks_nothing(self):
        fake = self.start()
        handle = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
        handle.write("/* selector break */\n")
        handle.close()
        self.addCleanup(os.remove, handle.name)
        proc = self.gc("model", "--show", "--cdp", str(fake.port), "--to", C2,
                       env={"GROK_CURSOR_JS_OVERRIDE": handle.name})
        self.assertEqual(proc.returncode, 28, proc.stderr)
        self.assertEqual(fake.model_clicks, [])
        self.assertFalse(fake.menu_open)

    def test_syftr_show_is_read_only_and_a_switch_is_busy(self):
        fake = self.start()
        self.add_header(SYFTR, "Syftr App Boss V3")
        fake.tabs = [{"id": SYFTR, "text": "Syftr App Boss V3", "selected": True, "group": 0}]
        fake.status = "generating"
        shown = self.gc("model", "--show", "--cdp", str(fake.port), "--to", "c5555555")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("trigger:", shown.stdout)
        self.assertEqual(fake.model_clicks, [])
        refused = self.gc("model", "--cdp", str(fake.port), "--to", "c5555555", "GPT-5")
        self.assertEqual(refused.returncode, 35, refused.stderr)
        self.assertIn("nothing clicked", refused.stderr)
        self.assertEqual(fake.model_clicks, [])
        self.assertFalse(fake.menu_open)


class EffortFixtures(unittest.TestCase):
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "dom", "model-picker")

    def _load(self, name):
        with open(os.path.join(self.root, name), encoding="utf-8") as fh:
            return json.load(fh)

    def test_probed_effort_testid_resolves(self):
        menu = gc_model.fixture_effort_menu(self._load("3.25.9.json"))
        self.assertEqual(menu["testid"], "parameter-submenu-reasoning_effort")
        self.assertIn("High", [row["text"] for row in menu["options"]])

    def test_live_effort_testid_resolves(self):
        menu = gc_model.fixture_effort_menu(self._load("3.25.9-effort-live.json"))
        self.assertEqual(menu["testid"], "parameter-submenu-effort")
        self.assertIn("Extra High", [row["text"] for row in menu["options"]])

    def test_live_effort_testid_wins_when_both_are_present(self):
        doc = {
            "effort_menus": [
                {"testid": "parameter-submenu-reasoning_effort", "options": [{"text": "High"}]},
                {"testid": "parameter-submenu-effort", "options": [{"text": "Extra High"}]},
            ]
        }
        menu = gc_model.fixture_effort_menu(doc)
        self.assertEqual(menu["testid"], "parameter-submenu-effort")
        script = gc_model.JS["model_menu"] + gc_model.JS["model_pick"]
        live = script.find("parameter-submenu-effort")
        probed = script.find("parameter-submenu-reasoning_effort")
        self.assertGreater(live, -1)
        self.assertLess(live, probed)


if __name__ == "__main__":
    unittest.main()
