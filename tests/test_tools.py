"""tools.py 與 __main__ 內嵌模式設定的測試（只用本機假的 HTTP 伺服器，不連外網）。"""
import hashlib
import http.server
import io
import os
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from adf_desktop import tools


def make_zip(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def make_tar(entries: dict, extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        for name, data in entries.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        for ti in extra or []:
            tf.addfile(ti)
    return buf.getvalue()


class _Handler(http.server.BaseHTTPRequestHandler):
    files: dict = {}

    def do_GET(self):
        data = self.files.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class ServerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "tools"
        env = mock.patch.dict(os.environ, {"ADF_DESKTOP_TOOLS_DIR": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        _Handler.files = {}
        self.addCleanup(_Handler.files.clear)

    def serve(self, name, path, data, **override):
        """提供 data，並把 TOOLS[name] 換成本機網址與（預設正確的）雜湊。"""
        _Handler.files[path] = data
        spec = dict(tools.TOOLS[name])
        spec.update(url=f"http://127.0.0.1:{self.port}{path}",
                    sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        spec.update(override)
        p = mock.patch.dict(tools.TOOLS, {name: spec})
        p.start()
        self.addCleanup(p.stop)
        return spec

    def noprog(self, *a):
        pass

    def good_node(self, content=b"v1"):
        top = tools.TOOLS["node"]["bin"][0]
        return make_zip({f"{top}/node.exe": content, f"{top}/npm.cmd": b""})

    def good_git(self, content=b""):
        return make_tar({"cmd/git.exe": b"", "bin/bash.exe": content})

class ToolsTest(ServerBase):
    def test_install_zip_and_paths(self):
        self.serve("node", "/node.zip", self.good_node())
        tools.install("node", self.noprog)
        self.assertTrue((self.root / "node").is_dir())
        node_bin = str(self.root / "node" / tools.TOOLS["node"]["bin"][0])
        self.assertIn(node_bin, tools.own_paths())
        others = [str(self.root / "other-a"), str(self.root / "other-b")]  # 不寫死 C:\，POSIX 的 PATH 以 : 分隔
        env = {"PATH": os.pathsep.join(others)}
        tools.apply_env(env)
        self.assertEqual(env["PATH"].split(os.pathsep)[0], node_bin)
        tools.apply_env(env)
        self.assertEqual(env["PATH"].split(os.pathsep).count(node_bin), 1)
        self.assertEqual(env["PATH"].split(os.pathsep)[1:], others)

    def test_install_tar_bz2_git_env(self):
        self.serve("git", "/git.tar.bz2", self.good_git())
        tools.install("git", self.noprog)
        bash = str(self.root / "git" / "bin" / "bash.exe")
        env = {"PATH": "C:\\a"}
        tools.apply_env(env)
        self.assertEqual(env["CLAUDE_CODE_GIT_BASH_PATH"], bash)
        self.assertEqual(env["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.sslBackend")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "schannel")
        tools.apply_env(env)  # 重複呼叫不重複加
        self.assertEqual(env["GIT_CONFIG_COUNT"], "1")
        env2 = {"PATH": "C:\\a", "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"}
        tools.apply_env(env2)
        self.assertEqual(env2["GIT_CONFIG_COUNT"], "2")
        self.assertEqual(env2["GIT_CONFIG_KEY_0"], "core.autocrlf")
        self.assertEqual(env2["GIT_CONFIG_KEY_1"], "http.sslBackend")
        self.assertEqual(env2["GIT_CONFIG_VALUE_1"], "schannel")

    def test_install_cleans_interrupted_leftovers(self):
        self.root.mkdir(parents=True)
        dl = self.root / ".dl-node-abc123"
        dl.write_bytes(b"partial")
        old = self.root / ".old-node-deadbeef"
        (old / "sub").mkdir(parents=True)
        (old / "sub" / "f.txt").write_text("x")
        other = self.root / ".dl-git-keep"
        other.write_bytes(b"other tool")
        self.serve("node", "/node.zip", self.good_node())
        tools.install("node", self.noprog)
        self.assertFalse(dl.exists())
        self.assertFalse(old.exists())
        self.assertTrue(other.exists())

    def test_env_only_for_own_git(self):
        env = {"PATH": "C:\\a"}
        tools.apply_env(env)
        self.assertEqual(env, {"PATH": "C:\\a"})

    def test_sha_mismatch_leaves_nothing(self):
        self.serve("git", "/git.tar.bz2", self.good_git(), sha256="0" * 64)
        with self.assertRaises(tools.ToolError) as cm:
            tools.install("git", self.noprog)
        self.assertEqual(cm.exception.kind, "sha_mismatch")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_extract_rejects_traversal(self):
        self.serve("node", "/evil.zip", make_zip({"../evil.txt": b"x", "ok.txt": b"y"}))
        with self.assertRaises(tools.ToolError) as cm:
            tools.install("node", self.noprog)
        self.assertEqual(cm.exception.kind, "bad_archive")
        self.assertFalse((self.root.parent / "evil.txt").exists())
        self.assertEqual(list(self.root.iterdir()), [])

        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        for label, data in {
            "abs": make_tar({"/abs.txt": b"x"}),
            "dotdot": make_tar({"a/../../x.txt": b"x"}),
            "symlink": make_tar({"ok.txt": b"y"}, extra=[link]),
            "hl_dotdot": make_tar({"ok.txt": b"y"}, extra=[self.hard("h", "../x")]),
            "hl_abs": make_tar({"ok.txt": b"y"}, extra=[self.hard("h", "/etc/passwd")]),
            "hl_missing": make_tar({"ok.txt": b"y"}, extra=[self.hard("h", "nope.txt")]),
            "hl_dir": make_tar({"ok.txt": b"y"}, extra=[self.dir("d"), self.hard("h", "d")]),
            "hl_later": make_tar({}, extra=[self.hard("h", "ok.txt")]),
        }.items():
            with self.subTest(label):
                self.serve("git", f"/{label}.tar.bz2", data)
                with self.assertRaises(tools.ToolError) as cm:
                    tools.install("git", self.noprog)
                self.assertEqual(cm.exception.kind, "bad_archive")
                self.assertEqual(list(self.root.iterdir()), [])

    @staticmethod
    def hard(name, linkname):
        ti = tarfile.TarInfo(name)
        ti.type = tarfile.LNKTYPE
        ti.linkname = linkname
        return ti

    @staticmethod
    def dir(name):
        ti = tarfile.TarInfo(name)
        ti.type = tarfile.DIRTYPE
        return ti

    def test_hardlink_to_earlier_file_ok(self):
        self.serve("git", "/hl.tar.bz2",
                   make_tar({"bin/bash.exe": b"same", "cmd/git.exe": b""},
                            extra=[self.hard("libexec/git-core/git-add.exe", "bin/bash.exe")]))
        tools.install("git", self.noprog)
        self.assertEqual((self.root / "git" / "libexec" / "git-core" / "git-add.exe").read_bytes(), b"same")

    def test_msys_proc_symlinks_skipped(self):
        def sym(name, target):
            ti = tarfile.TarInfo(name)
            ti.type = tarfile.SYMTYPE
            ti.linkname = target
            return ti
        self.serve("git", "/msys.tar.bz2",
                   make_tar({"bin/bash.exe": b"b", "cmd/git.exe": b""},
                            extra=[self.dir("dev"), sym("dev/fd", "/proc/self/fd"),
                                   sym("dev/stdin", "/proc/self/fd/0"), sym("etc/mtab", "/proc/mounts")]))
        tools.install("git", self.noprog)
        self.assertTrue((self.root / "git" / "dev").is_dir())
        self.assertFalse((self.root / "git" / "dev" / "fd").exists())
        self.assertFalse((self.root / "git" / "etc" / "mtab").exists())
        # 名稱相同但目標不同的連結仍然拒絕
        self.serve("git", "/msys-bad.tar.bz2",
                   make_tar({"ok.txt": b"y"}, extra=[sym("dev/fd", "/etc/passwd")]))
        with self.assertRaises(tools.ToolError) as cm:
            tools.install("git", self.noprog)
        self.assertEqual(cm.exception.kind, "bad_archive")

    def test_rename_retries_while_locked(self):
        real = Path.rename
        calls = []

        def flaky(src, dst):
            calls.append(src.name)
            if len(calls) <= 2:
                raise PermissionError(5, "存取被拒")
            return real(src, dst)
        self.serve("node", "/n.zip", self.good_node())
        with mock.patch.object(Path, "rename", flaky), mock.patch.object(tools.time, "sleep"):
            tools.install("node", self.noprog)
        self.assertEqual(calls, [".tmp-node"] * 3)
        self.assertTrue((self.root / "node").is_dir())

    def test_rename_gives_up_and_leaves_nothing(self):
        def locked(src, dst):
            raise PermissionError(5, "存取被拒")
        self.serve("node", "/n.zip", self.good_node())
        clock = iter(range(0, 1000, 10))
        with mock.patch.object(Path, "rename", locked), mock.patch.object(tools.time, "sleep"), \
                mock.patch.object(tools.time, "monotonic", lambda: next(clock)):
            with self.assertRaises(tools.ToolError) as cm:
                tools.install("node", self.noprog)
        self.assertEqual(cm.exception.kind, "io")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_stale_tmp_cleared(self):
        (self.root / ".tmp-node").mkdir(parents=True)
        (self.root / ".tmp-node" / "junk").write_bytes(b"x")
        self.serve("node", "/n.zip", self.good_node())
        tools.install("node", self.noprog)
        self.assertEqual([p.name for p in self.root.iterdir()], ["node"])

    def test_extract_failure_leaves_nothing(self):
        self.serve("node", "/bad.zip", b"this is not a zip")
        with self.assertRaises(tools.ToolError) as cm:
            tools.install("node", self.noprog)
        self.assertEqual(cm.exception.kind, "bad_archive")
        self.assertEqual(list(self.root.iterdir()), [])
        self.serve("git", "/badtar.tar.bz2", b"BZh9garbage-not-bzip2-data")
        with self.assertRaises(tools.ToolError) as cm:
            tools.install("git", self.noprog)
        self.assertEqual(cm.exception.kind, "bad_archive")
        self.assertEqual(list(self.root.iterdir()), [])
        self.serve("node", "/good.zip", self.good_node())
        tools.install("node", self.noprog)
        self.assertTrue((self.root / "node").is_dir())
        self.assertEqual([p.name for p in self.root.iterdir()], ["node"])

    def test_reinstall_replaces(self):
        top = tools.TOOLS["node"]["bin"][0]
        self.serve("node", "/n1.zip", make_zip({f"{top}/node.exe": b"old", "stale.txt": b"s"}))
        tools.install("node", self.noprog)
        self.serve("node", "/n2.zip", self.good_node(b"new"))
        tools.install("node", self.noprog)
        self.assertEqual((self.root / "node" / top / "node.exe").read_bytes(), b"new")
        self.assertFalse((self.root / "node" / "stale.txt").exists())
        self.assertEqual([p.name for p in self.root.iterdir()], ["node"])

    def test_network_error(self):
        self.serve("git", "/exists.tar.bz2", b"x")
        with mock.patch.dict(tools.TOOLS["git"], {"url": f"http://127.0.0.1:{self.port}/nope"}):
            with self.assertRaises(tools.ToolError) as cm:
                tools.install("git", self.noprog)
        self.assertEqual(cm.exception.kind, "network")
        self.assertIn("無法下載", cm.exception.message)
        self.assertEqual(list(self.root.iterdir()), [])
        # 連不上（埠已關閉）
        s = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        dead = s.server_address[1]
        s.server_close()
        with mock.patch.dict(tools.TOOLS["git"], {"url": f"http://127.0.0.1:{dead}/x"}):
            with self.assertRaises(tools.ToolError) as cm:
                tools.install("git", self.noprog)
        self.assertEqual(cm.exception.kind, "network")
        self.assertIn("無法下載", cm.exception.message)

    def test_progress_called(self):
        big = make_zip({"node-x/a.bin": os.urandom(700_000), "node-x/b.txt": b"b"})
        self.serve("node", "/big.zip", big)
        calls = []
        tools.install("node", lambda stage, done, total: calls.append((stage, done, total)))
        dl = [c for c in calls if c[0] == "download"]
        self.assertTrue(dl)
        self.assertTrue(any(c[0] == "extract" for c in calls))
        sizes = [c[1] for c in dl]
        self.assertEqual(sizes, sorted(sizes))
        self.assertGreater(len(set(sizes)), 2)
        self.assertEqual(dl[-1][1], len(big))
        self.assertEqual(dl[-1][2], len(big))

    def test_missing(self):
        with mock.patch("shutil.which", side_effect=lambda n: None if n == "node" else "C:\\git.exe"):
            self.assertEqual(tools.missing(), ["node"])
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(tools.missing(), ["git", "node"])
        with mock.patch("shutil.which", return_value="x"):
            self.assertEqual(tools.missing(), [])

    def test_is_bundled(self):
        app = Path(self.tmp.name) / "app"
        py = app / "python"
        py.mkdir(parents=True)
        (py / "pythonw.exe").write_bytes(b"")
        with mock.patch.object(sys, "prefix", str(py)), mock.patch.object(sys, "platform", "win32"):
            self.assertFalse(tools.is_bundled())
            (app / tools.BUNDLED_MARKER).write_bytes(b"")
            self.assertTrue(tools.is_bundled())
        with mock.patch.object(sys, "prefix", str(py)), mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(tools.is_bundled())

    def test_bundled_logging(self):
        from adf_desktop import __main__ as m
        home = Path(self.tmp.name) / "home"
        saved = sys.stdout, sys.stderr
        try:
            sys.stdout = sys.stderr = None
            with mock.patch.object(m, "_set_app_user_model_id") as aumid:
                m.setup_bundled(home)
                aumid.assert_called_once()
            print("hello-out")
            print("hello-err", file=sys.stderr)
            log_file = sys.stdout
            log_file.flush()
            log_file.close()
            text = (home / "logs" / "app.log").read_text("utf-8")
            self.assertIn("啟動", text)
            self.assertIn("hello-out", text)
            self.assertIn("hello-err", text)
            # 超過 5,000,000 bytes 時先改名
            (home / "logs" / "app.log").write_bytes(b"x" * 5_000_001)
            sys.stdout = sys.stderr = None
            with mock.patch.object(m, "_set_app_user_model_id"):
                m.setup_bundled(home)
            sys.stdout.close()
            self.assertEqual((home / "logs" / "app.log.1").stat().st_size, 5_000_001)
            self.assertLess((home / "logs" / "app.log").stat().st_size, 1000)
        finally:
            sys.stdout, sys.stderr = saved


class ApiToolsTest(ServerBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {})  # install 會改 PATH，結束時還原
        env.start()
        self.addCleanup(env.stop)
        from adf_desktop.app import Api
        self.api = Api(None)

    def wait_end(self, timeout=20):
        import time
        end = time.time() + timeout
        while time.time() < end:
            for e in list(self.api._events):
                if e["type"] == "tools_end":
                    return e
            time.sleep(0.02)
        self.fail("沒有收到 tools_end")

    def test_status_non_windows_empty(self):
        with mock.patch("adf_desktop.app._is_windows", return_value=False), \
                mock.patch.object(tools, "missing", return_value=["git", "node"]):
            st = self.api.tools_status()
        self.assertEqual(st["missing"], [])
        self.assertFalse(st["windows"])

    def test_status_windows_items(self):
        with mock.patch("adf_desktop.app._is_windows", return_value=True), \
                mock.patch.object(tools, "missing", return_value=["git", "node"]):
            st = self.api.tools_status()
        self.assertEqual(st["missing"], ["git", "node"])
        self.assertEqual(st["location"], str(self.root))
        self.assertEqual([i["label"] for i in st["items"]], ["Git", "Node.js"])
        self.assertTrue(all(i["version"] and i["size_mb"] > 0 for i in st["items"]))

    def test_install_invalid_and_busy(self):
        for bad in ([], ["nope"], ["node", 3], "node", None):
            self.assertEqual(self.api.tools_install(bad)["kind"], "invalid")
        gate = threading.Event()
        with mock.patch.object(tools, "install", side_effect=lambda n, p: gate.wait(10)), \
                mock.patch.object(tools, "missing", return_value=[]):
            self.assertEqual(self.api.tools_install(["node"]), {"ok": True})
            self.assertEqual(self.api.tools_install(["git"])["kind"], "busy")
            gate.set()
            self.assertTrue(self.wait_end()["ok"])
        self.assertEqual(self.api.tools_install(["zzz"])["kind"], "invalid")

    def test_install_emits_progress_and_end(self):
        self.serve("node", "/node.zip", ServerBase.good_node(self))
        with mock.patch.object(tools, "missing", return_value=[]):
            self.assertEqual(self.api.tools_install(["node"]), {"ok": True})
            end = self.wait_end()
        self.assertTrue(end["ok"])
        self.assertEqual(end["missing"], [])
        kinds = [(e["phase"], e["name"]) for e in self.api._events if e["type"] == "tools_progress"]
        self.assertIn(("download", "node"), kinds)
        self.assertIn(("extract", "node"), kinds)
        self.assertTrue((self.root / "node").is_dir())

    def test_install_error_event(self):
        self.serve("node", "/node.zip", ServerBase.good_node(self), sha256="0" * 64)
        with mock.patch.object(tools, "missing", return_value=["node"]), mock.patch("adf_desktop.app._is_windows", return_value=True):
            self.api.tools_install(["node"])
            end = self.wait_end()
        self.assertFalse(end["ok"])
        self.assertEqual(end["kind"], "sha_mismatch")
        self.assertEqual(end["missing"], ["node"])
        self.assertFalse((self.root / "node").exists())
        self.assertFalse(self.api._tools_busy)


if __name__ == "__main__":
    unittest.main()
