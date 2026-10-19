"""grok-cursor provider: config, rollback, and redaction. No live settings clicks."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import gc_provider  # noqa: E402
import gc_risk  # noqa: E402
import gc_send  # noqa: E402

URL = "https://router.test.example/v1"
KEY = "sk-test-secret-value"

_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_LOOPBACK_PORT = re.compile(r"\b(?:127\.0\.0\.1|0\.0\.0\.0):\d+")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_HOME = re.compile(r"/Users/([A-Za-z][A-Za-z0-9._-]*)/")
_HOME_OK = {"you", "me", "someone"}
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL = re.compile(r"https?://([^/\s\"'<>)\]},]+)", re.I)
_HOST_OK = {"example.com", "cursor.com", "github.com", "127.0.0.1", "0.0.0.0", "localhost",
            "img.shields.io", "x.ai", "www.w3.org"}
_HOST_SUFFIXES = (".example", ".example.com", ".cursor.com", ".github.com")


def _installer_hosts():
    hosts = set()
    for item in gc_risk.SAFE_INSTALL_HOSTS:
        host = item.split("/")[0].lower()
        if host:
            hosts.add(host)
    return hosts


def _host_ok(raw):
    host = raw.split("@")[-1].lower().rstrip(".")
    host = re.sub(r":(?:\d+|%d)$", "", host)
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        return True
    if host in _HOST_OK or host in _installer_hosts():
        return True
    return host == "example" or any(host.endswith(suffix) for suffix in _HOST_SUFFIXES)


def _uuid_ok(value):
    """Placeholder fixture ids use few distinct digits. A random chat id fails."""
    if value.upper() == _WEBSOCKET_GUID:
        return True
    parts = value.lower().split("-")
    if parts[2][0] != "4" or parts[3][0] not in "89ab":
        return False
    return len(set(value.lower()) - set("-")) <= 6


def _private_patterns():
    path = os.environ.get("GC_PRIVATE_PATTERNS") or os.path.expanduser("~/.grok-cursor/private-patterns.txt")
    if not os.path.isfile(path):
        return []
    found = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                found.append(line)
    return found


def _leak_hits(rel, text):
    hits = []
    for match in _IPV4.finditer(text):
        if match.group(0) not in ("127.0.0.1", "0.0.0.0"):
            hits.append("%s has a non-placeholder IPv4" % rel)
    if _LOOPBACK_PORT.search(text):
        hits.append("%s has a loopback address with a port" % rel)
    for match in _UUID.finditer(text):
        if not _uuid_ok(match.group(0)):
            hits.append("%s has a non-placeholder UUID" % rel)
    for match in _HOME.finditer(text):
        if match.group(1) not in _HOME_OK:
            hits.append("%s has a home path" % rel)
    for match in _EMAIL.finditer(text):
        if match.group(0).lower() != "placeholder@example.com":
            hits.append("%s has an email other than placeholder@example.com" % rel)
    for match in _URL.finditer(text):
        if not _host_ok(match.group(1)):
            hits.append("%s has a URL outside the placeholder hosts" % rel)
    return hits


def _private_pattern_hits(rels):
    patterns = _private_patterns()
    if not patterns:
        return []
    hits = []
    for rel in rels:
        if not rel:
            continue
        path = os.path.join(ROOT, rel)
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
        except OSError:
            continue
        if any(pattern in text for pattern in patterns):
            hits.append("%s matches a private pattern" % rel)
    return hits


class FakeSettings(object):
    def __init__(self):
        self.use = False
        self.override = False
        self.url = "https://api.example/v1"
        self.key = ""
        self.model_on = {}
        self.opened = False
        self.closed = False
        self.calls = []
        self.fail = None
        self.missing = False
        self._snap = None

    def open(self):
        self.opened = True
        self.calls.append("open")
        return {"ok": True}

    def models(self):
        self.calls.append("models")
        return {"ok": True}

    def scroll(self):
        self.calls.append("scroll")
        return {"ok": True}

    def read(self):
        self.calls.append("read")
        return {
            "ok": True,
            "foundUse": not self.missing,
            "foundOverride": not self.missing,
            "foundBase": not self.missing,
            "use": self.use,
            "override": self.override,
            "baseSet": bool(self.url),
        }

    def apply(self, mode, url="", key="", models=None):
        self.calls.append(("apply", mode, bool(url), bool(key), list(models or [])))
        if mode == "restore":
            self.use, self.override, self.url, self.key, self.model_on = self._snap
            return {"ok": True, "verified": False, "rolledBack": True, "keyTouched": False,
                    "use": self.use, "override": self.override}
        if self.missing:
            return {"ok": False, "verified": False, "rolledBack": False, "reason": "missing",
                    "foundUse": False, "foundOverride": False, "foundBase": False}
        self._snap = (self.use, self.override, self.url, self.key, dict(self.model_on))
        if self.fail == "verify":
            return {"ok": True, "verified": False, "rolledBack": True, "reason": "verify",
                    "keyTouched": False, "use": self.use, "override": self.override}
        if mode == "use":
            self.use = True
            self.override = True
            self.url = url
            if key:
                self.key = key
            for name in models or []:
                self.model_on[name] = True
            return {"ok": True, "verified": True, "rolledBack": False, "keyTouched": bool(key),
                    "lenOk": True, "prefixOk": True, "use": True, "override": True, "baseSet": True}
        self.use = False
        self.override = False
        return {"ok": True, "verified": True, "rolledBack": False, "keyTouched": False,
                "use": False, "override": False}

    def close(self):
        self.closed = True
        self.calls.append("close")
        return {"ok": True}


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.fake = FakeSettings()
        self.switched = []
        self._switch = gc_provider._switch_model
        gc_provider._switch_model = self._record_switch

    def tearDown(self):
        gc_provider._switch_model = self._switch
        self.tmp.cleanup()

    def _record_switch(self, args, ctx, name):
        self.switched.append(name)
        return 0

    def ctx(self):
        return {"data_home": lambda: self.home}

    def write_config(self, body):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(body, fh)

    def connect(self, statuses):
        def _connect(args):
            return self.fake, statuses
        return _connect

    def args(self, action, name="", to=None, as_json=False):
        return type("A", (), {
            "provider_action": action, "name": name, "to": to, "json": as_json, "cdp": None,
        })()

    def run_cmd(self, action, statuses=None, **kw):
        from io import StringIO
        out, err = StringIO(), StringIO()
        old = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            code = gc_provider.cmd_provider(
                self.args(action, **kw), self.ctx(), connect=self.connect(statuses or [{"status": "completed"}]))
        finally:
            sys.stdout, sys.stderr = old
        return code, out.getvalue(), err.getvalue()

    def test_status_reports_toggles_and_hides_the_url(self):
        self.fake.use = True
        self.fake.override = False
        self.fake.url = URL
        self.write_config({"provider": {"router": {"base_url": URL}}})
        code, out, err = self.run_cmd("status")
        self.assertEqual(code, 0, err)
        self.assertIn("Use OpenAI API Key: on", out)
        self.assertIn("Override OpenAI Base URL: off", out)
        self.assertIn("base_url: [set]", out)
        self.assertIn("router (base_url: [set])", out)
        self.assertNotIn(URL, out + err)
        self.assertEqual([c for c in self.fake.calls if c == "read" or (isinstance(c, tuple))], ["read"])
        self.assertTrue(self.fake.closed)

    def test_use_types_the_url_and_leaves_the_key(self):
        self.write_config({"provider": {"router": {"base_url": URL, "models": ["your-router-model"]}}})
        code, out, err = self.run_cmd("use", name="router")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.fake.url, URL)
        self.assertEqual(self.fake.key, "")
        self.assertTrue(self.fake.use and self.fake.override)
        self.assertTrue(self.fake.model_on["your-router-model"])
        self.assertEqual(self.switched, [])
        self.assertIn("base_url: [set]", out)
        self.assertIn("api_key: [unchanged]", out)
        self.assertNotIn(URL, out + err)
        apply = [c for c in self.fake.calls if isinstance(c, tuple)][0]
        self.assertEqual(apply, ("apply", "use", True, False, ["your-router-model"]))

    def test_use_types_a_key_from_the_environment_without_printing_it(self):
        self.write_config({"provider": {"router": {"base_url": URL, "api_key_env": "MY_ROUTER_KEY"}}})
        os.environ["MY_ROUTER_KEY"] = KEY
        self.addCleanup(os.environ.pop, "MY_ROUTER_KEY", None)
        code, out, err = self.run_cmd("use", name="router")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.fake.key, KEY)
        self.assertIn("api_key: [set]", out)
        self.assertNotIn(KEY, out + err)
        self.assertNotIn(URL, out + err)

    def test_cursor_turns_both_off_and_keeps_the_url(self):
        self.fake.use = True
        self.fake.override = True
        before = self.fake.url
        code, out, err = self.run_cmd("cursor")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.fake.use)
        self.assertFalse(self.fake.override)
        self.assertEqual(self.fake.url, before)
        self.assertIn("base_url: [unchanged]", out)
        self.assertIn("api_key: [unchanged]", out)
        apply = [c for c in self.fake.calls if isinstance(c, tuple)][0]
        self.assertEqual(apply[1:], ("cursor", False, False, []))

    def test_mismatch_rolls_back_and_does_not_echo_the_url(self):
        self.fake.fail = "verify"
        self.write_config({"provider": {"router": {"base_url": URL}}})
        code, out, err = self.run_cmd("use", name="router")
        self.assertEqual(code, gc_send.EXIT["provider_unverified"])
        self.assertIn("rolled back", err)
        self.assertFalse(self.fake.use)
        self.assertNotIn(URL, out + err)

    def test_model_switch_failure_restores_the_previous_url(self):
        self.write_config({"provider": {"router": {"base_url": URL, "models": ["your-router-model"]}}})
        gc_provider._switch_model = lambda args, ctx, name: 36
        before = self.fake.url
        code, out, err = self.run_cmd("use", name="router", to="chat")
        self.assertEqual(code, gc_send.EXIT["provider_unverified"])
        self.assertEqual(self.fake.url, before)
        self.assertFalse(self.fake.use)
        self.assertIn("restore", [c[1] for c in self.fake.calls if isinstance(c, tuple)])
        self.assertNotIn(URL, out + err)

    def test_to_selects_the_first_configured_model(self):
        self.write_config({"provider": {"router": {"base_url": URL, "models": ["your-router-model", "your-other-model"]}}})
        code, out, err = self.run_cmd("use", name="router", to="chat")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.switched, ["your-router-model"])
        self.assertIn("model: your-router-model", out)
        self.assertNotIn(URL, out + err)

    def test_mid_turn_clicks_nothing(self):
        self.write_config({"provider": {"router": {"base_url": URL}}})
        code, out, err = self.run_cmd("use", name="router", statuses=[{"status": "generating"}])
        self.assertEqual(code, gc_send.EXIT["busy"])
        self.assertFalse(self.fake.opened)
        self.assertIn("nothing clicked", err)
        self.assertNotIn(URL, out + err)

    def test_missing_provider_clicks_nothing(self):
        called = []
        code, out, err = gc_out = None, None, None
        from io import StringIO
        buf, errbuf = StringIO(), StringIO()
        old = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = buf, errbuf
        try:
            code = gc_provider.cmd_provider(self.args("use", name="router"), self.ctx(),
                                            connect=lambda args: called.append(args) or (self.fake, []))
        finally:
            sys.stdout, sys.stderr = old
        self.assertEqual(code, gc_send.EXIT["provider_config"])
        self.assertEqual(called, [])
        self.assertNotIn(URL, buf.getvalue() + errbuf.getvalue())

    def test_a_raw_key_is_not_accepted_as_an_env_name(self):
        self.write_config({"provider": {"router": {"base_url": URL, "api_key_env": KEY}}})
        code, out, err = self.run_cmd("use", name="router")
        self.assertEqual(code, gc_send.EXIT["provider_config"])
        self.assertNotIn(KEY, out + err)
        self.assertFalse(self.fake.opened)

    def test_json_status_is_one_object_without_the_url(self):
        self.fake.url = URL
        self.write_config({"provider": {"router": {"base_url": URL}}})
        code, out, err = self.run_cmd("status", as_json=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["base_url"], "[set]")
        self.assertNotIn(URL, out)

    def test_help_lists_status_use_and_cursor(self):
        proc = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "grok-cursor"), "provider", "--help"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("status", proc.stdout)
        self.assertIn("use", proc.stdout)
        self.assertIn("cursor", proc.stdout)
        self.assertIn("never read", proc.stdout)
        self.assertIn("never printed", proc.stdout)

    def test_example_config_is_placeholders_only(self):
        with open(os.path.join(ROOT, "config.example.json"), encoding="utf-8") as fh:
            text = fh.read()
        data = json.loads(text)
        self.assertEqual(data["provider"]["router"]["base_url"], "https://your-router.example/v1")
        self.assertEqual(data["provider"]["router"]["api_key_env"], "MY_ROUTER_KEY")
        self.assertEqual(data["provider"]["router"]["models"], ["your-router-model"])

    def test_page_script_checks_length_and_prefix_without_returning_the_value(self):
        import inspect
        source = inspect.getsource(gc_provider.CdpSettings.scroll)
        self.assertIn(".cursor-settings-pane-outer-wrapper", source)
        self.assertIn("lenOk", gc_provider.PAGE)
        self.assertIn("prefixOk", gc_provider.PAGE)
        self.assertIn(gc_provider.USE_LABEL, gc_provider.PAGE)
        self.assertIn(gc_provider.OVERRIDE_LABEL, gc_provider.PAGE)
        self.assertNotIn("return {value", gc_provider.PAGE)

    def test_tracked_tree_has_no_personal_provider_values(self):
        """Generic scan. Fixture chat ids are repeating-digit placeholders.
        Home paths may only use you, me, or someone. Extra hosts are the
        public installer list, the README badge, the published bot link,
        and the SVG namespace. A private pattern file is optional."""
        proc = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hits = []
        for rel in proc.stdout.decode().split("\0"):
            if not rel:
                continue
            path = os.path.join(ROOT, rel)
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            hits.extend(_leak_hits(rel, text))
        hits.extend(_private_pattern_hits(proc.stdout.decode().split("\0")))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
