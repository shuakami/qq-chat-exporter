"""Offline tests for the Windows installer payload and its first launch."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


BUILDER = Path(__file__).with_name("build-node-package.py").resolve()
ROOT = "NapCat-QCE-Windows-x64-Node"


class NodeInstallerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="QCE 测试 ")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.output = self.dir / "dist"
        self.exe = self.output / "QQChatExporter-Installer-v1.2.3.exe"
        self.inputs = self.dir / "input"
        self.inputs.mkdir()
        for name in ("installer.exe", "uninstaller.exe", "server.exe", "index.html"):
            (self.inputs / name).write_bytes(name.encode())
        self.env = dict(os.environ, QCE_VERSION="v1.2.3",
                        QCE_QQ_APP_DIR=str(self.dir / "missing"),
                        QCE_FRONTEND_OUT=str(self.inputs),
                        QCE_SERVER_WINDOWS_X64=str(self.inputs / "server.exe"))
        self.env.pop("NAPCAT_QQ_PATH", None)

    def build(self, *, missing=None):
        napcat = self.dir / "node.zip"
        with zipfile.ZipFile(napcat, "w") as archive:
            for name in ("node.exe", "index.js", "wrapper.node", "config.json", "package.json",
                         "napcat/napcat.mjs", "win64/helper.dll"):
                if name != missing:
                    archive.writestr(name, "old")
        return subprocess.run([
            sys.executable, "-B", str(BUILDER), "--napcat-zip", str(napcat),
            "--installer", str(self.inputs / "installer.exe"),
            "--uninstaller", str(self.inputs / "uninstaller.exe"),
            "--output-dir", str(self.output),
        ], env=self.env, capture_output=True)

    def test_installer_build_does_not_need_qq_or_pick_up_a_shell_zip(self):
        self.output.mkdir()
        (self.output / "NapCat-QCE-Windows-x64-v1.2.3.zip").write_bytes(b"shell")
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.exe.read_bytes().startswith(b"installer.exe"))
        with zipfile.ZipFile(self.exe) as archive:
            self.assertEqual({name.split("/")[0] for name in archive.namelist()}, {ROOT})
            self.assertIn(b"prepare-qq-runtime.cjs", archive.read(f"{ROOT}/start-qce.bat"))
            self.assertEqual(archive.read(f"{ROOT}/Uninstall QQ Chat Exporter.exe"), b"uninstaller.exe")
            self.assertEqual(archive.read(f"{ROOT}/napcat/qce-server.exe"), b"server.exe")
            self.assertNotIn(f"{ROOT}/launcher-user.bat", archive.namelist())
            self.assertNotIn(f"{ROOT}/wrapper.node", archive.namelist())

    def test_incomplete_payload_is_not_published(self):
        result = self.build(missing="napcat/napcat.mjs")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"napcat/napcat.mjs", result.stderr)
        self.assertFalse(self.exe.exists())

    def test_runtime_follows_active_qq_and_preserves_webui_config(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.exe) as archive:
            archive.extractall(self.dir)
        root = self.dir / ROOT
        qq = self.dir / "QQ"
        qq.mkdir()
        (qq / "QQ.exe").touch()
        (root / "config").mkdir()
        (root / "config/qq_path.txt").write_text(str(qq / "QQ.exe"), encoding="utf-8")
        webui = root / "napcat/config/webui.json"
        webui.write_bytes(b"preserve")
        versions = qq / "versions"
        active = versions / "config.json"
        builds = ["9.9.38-55723", "9.9.39-56000"]
        for version in builds:
            app = versions / version / "resources/app"
            (app / "win64").mkdir(parents=True)
            (app / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8-sig")
            for name in ("major.node", "wrapper.node", "win64/helper.dll"):
                (app / name).write_text(version)
                os.utime(app / name, (1600000000, 1600000000))

        def prepare():
            return subprocess.run(["node", str(root / "prepare-qq-runtime.cjs")],
                                  cwd=self.dir, env=self.env, capture_output=True)

        for version in builds:
            active.write_text(json.dumps({"curVersion": version}))
            result = prepare()
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in ("wrapper.node", f"versions/{version}/major.node", "win64/helper.dll"):
                self.assertEqual((root / name).read_text(), version)
            self.assertEqual(json.loads((root / "config.json").read_text())["curVersion"], version)
            self.assertEqual(webui.read_bytes(), b"preserve")

        self.assertEqual(prepare().returncode, 0)
        active.write_text(json.dumps({"curVersion": "../outside"}))
        self.assertNotEqual(prepare().returncode, 0)
        active.write_text(json.dumps({"curVersion": builds[0]}))
        (versions / builds[0] / "resources/app/major.node").unlink()
        result = prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"major.node", result.stderr)


if __name__ == "__main__":
    unittest.main()
