#!/usr/bin/env python3
"""Windows x64 Node 布局打包器。

使用独立 Node 进程只读加载本地客户端运行库，不修改原有安装目录中的任何文件。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlretrieve

from plugin_runtime import (
    NAPCAT_RELEASE_REPO,
    copy_windows_server_binary,
    get_napcat_latest_version,
    stage_plugin_runtime,
)

SOURCE_PLUGIN_DIR = Path("plugins/qq-chat-exporter")
RUNTIME_PLUGIN_ID = "napcat-plugin-qce"
NODE_ROOT = "NapCat-QCE-Windows-x64-Node"
# 这些是启动器或由本脚本重写的文件 不能拿 QQ 的覆盖
LAUNCHER_FILES = {"node.exe", "index.js", "config.json", "package.json", "napcat.bat"}


def get_qce_version() -> str:
    if os.environ.get("QCE_VERSION"):
        return os.environ["QCE_VERSION"].lstrip("v")
    with open(SOURCE_PLUGIN_DIR / "package.json", "r", encoding="utf-8") as f:
        return json.load(f).get("version", "unknown")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def is_app_dir(path: Path) -> bool:
    return (path / "wrapper.node").is_file() and (path / "package.json").is_file()


def version_sort_key(path: Path):
    return tuple(int(part) for part in re.findall(r"\d+", str(path)))


def qq_app_candidates(qq_root: Path) -> list[Path]:
    candidates = []
    if is_app_dir(qq_root):
        candidates.append(qq_root)
    legacy = qq_root / "resources" / "app"
    if is_app_dir(legacy):
        candidates.append(legacy)
    for app_dir in qq_root.glob("versions/*/resources/app"):
        if is_app_dir(app_dir):
            candidates.append(app_dir)
    return candidates


def find_qq_app_dir(explicit: str | None) -> Path:
    if explicit:
        raw = Path(explicit).expanduser().resolve()
        if raw.is_file():
            raw = raw.parent
        candidates = qq_app_candidates(raw)
        if not candidates:
            raise SystemExit(f"[FAIL] 这里找不到 QQ 的 wrapper.node 和 package.json: {explicit}")
        return max(candidates, key=version_sort_key)

    env_dir = os.environ.get("QCE_QQ_APP_DIR", "").strip()
    if env_dir:
        return find_qq_app_dir(env_dir)

    roots = []
    for base in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramW6432"),
        os.environ.get("LocalAppData", "") and os.path.join(os.environ["LocalAppData"], "Programs"),
        r"D:\Program Files",
    ):
        if base:
            roots.append(Path(base) / "Tencent" / "QQNT")
    found = []
    for root in roots:
        if root.is_dir():
            found.extend(qq_app_candidates(root))
    if not found:
        raise SystemExit("[FAIL] 没找到已安装的 QQNT 请用 --qq-app-dir 指定 QQ 的 resources\\app 目录")
    return max(found, key=version_sort_key)


def read_qq_metadata(app_dir: Path) -> dict:
    pkg = json.loads((app_dir / "package.json").read_text(encoding="utf-8-sig"))
    version = pkg.get("version", "")
    build_id = pkg.get("buildVersion") or version.rsplit("-", 1)[-1]
    if not version or not build_id:
        raise SystemExit("[FAIL] QQ 的 package.json 缺少 version 或 buildVersion")
    if not (app_dir / "major.node").is_file():
        raise SystemExit("[FAIL] QQ 安装目录缺少 major.node 这不是受支持的 QQNT 目录结构")
    return {"version": version, "buildId": build_id}


def copy_runtime(app_dir: Path, stage_dir: Path, version: str) -> list[str]:
    """用本机 QQ 的原生库替换 Node 布局里的旧库 返回被替换的文件名"""
    replaced = []
    for entry in stage_dir.iterdir():
        if not entry.is_file() or entry.name in LAUNCHER_FILES:
            continue
        source = app_dir / entry.name
        if source.is_file():
            shutil.copy2(source, entry)
            replaced.append(entry.name)

    source_win64 = app_dir / "win64"
    if source_win64.is_dir():
        dest_win64 = stage_dir / "win64"
        dest_win64.mkdir(exist_ok=True)
        for source in source_win64.iterdir():
            if source.is_file():
                shutil.copy2(source, dest_win64 / source.name)
                if source.name not in replaced:
                    replaced.append(f"win64/{source.name}")

    major_dir = stage_dir / "versions" / version
    major_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(app_dir / "major.node", major_dir / "major.node")
    replaced.append(f"versions/{version}/major.node")
    return replaced


def write_napcat_configs(napcat_dir: Path) -> None:
    config_dir = napcat_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    # 新版本没有内置偏移表 关掉依赖偏移表的协议功能 导出走原生接口不受影响
    napcat_config = {
        "fileLog": True,
        "consoleLog": True,
        "fileLogLevel": "debug",
        "consoleLogLevel": "info",
        "packetBackend": "disable",
        "packetServer": "",
        "o3HookMode": 0,
        "autoTimeSync": False,
    }
    write_json(config_dir / "napcat.json", napcat_config)
    write_json(
        config_dir / "plugins.json",
        {"napcat-plugin-builtin": True, RUNTIME_PLUGIN_ID: True},
    )
    write_json(
        config_dir / "onebot11.json",
        {
            "network": {
                "httpServers": [],
                "httpSseServers": [],
                "httpClients": [],
                "websocketServers": [],
                "websocketClients": [],
            },
            "musicSignUrl": "",
            "enableLocalFile2Url": True,
            "parseMultMsg": False,
            "debug": False,
            "heartInterval": 30000,
            "messagePostFormat": "array",
            "reportSelfMessage": False,
            "token": "",
        },
    )
    write_json(
        config_dir / "plugins" / "napcat-plugin-builtin" / "config.json",
        {"prefix": "#napcat", "enableReply": False, "description": "这是一个内置插件的配置示例"},
    )


def copy_frontend(napcat_dir: Path) -> None:
    frontend_out = os.environ.get("QCE_FRONTEND_OUT", "qce-v4-tool/out")
    if not (Path(frontend_out) / "index.html").is_file():
        if os.environ.get("QCE_FRONTEND_OUT"):
            raise SystemExit(f"[FAIL] QCE_FRONTEND_OUT 缺少 index.html: {frontend_out}")
        pnpm = "pnpm.cmd" if os.name == "nt" else "pnpm"
        try:
            subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd="qce-v4-tool", check=True)
            subprocess.run([pnpm, "run", "build"], cwd="qce-v4-tool", check=True)
        except (FileNotFoundError, subprocess.CalledProcessError) as error:
            raise SystemExit(
                f"[FAIL] 前端构建失败 {error} 可先构建 qce-v4-tool 或设置 QCE_FRONTEND_OUT"
            )
    dest = napcat_dir / "static" / "qce"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(frontend_out, dest)


def write_launcher(stage_dir: Path, *, installer: bool = False) -> None:
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        'cd /d "%~dp0" || exit /b 1',
        'if not exist "data\\qq" mkdir "data\\qq"',
        'set "NAPCAT_QQ_DATA_DIR=%cd%\\data\\qq"',
        'set "NAPCAT_WORKDIR=%cd%\\napcat"',
        'set "NAPCAT_DISABLE_TIME_SYNC=1"',
        'set "NAPCAT_DISABLE_BYPASS=1"',
    ]
    if installer:
        lines.append('"%~dp0node.exe" "%~dp0prepare-qq-runtime.cjs" || exit /b 1')
    lines += [
        '"%~dp0node.exe" "%~dp0index.js" %*',
        'set "QCE_EXIT=%errorlevel%"',
        "echo.",
        "echo QCE 已退出 退出码 %QCE_EXIT%",
        'if not defined NAPCAT_HIDE_CONSOLE pause',
        "exit /b %QCE_EXIT%",
        "",
    ]
    (stage_dir / "start-qce.bat").write_bytes("\r\n".join(lines).encode("utf-8"))


def extract_napcat_node(zip_path: Path, stage_dir: Path) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(stage_dir)
    if (stage_dir / "node.exe").is_file():
        return
    subdirs = [entry for entry in stage_dir.iterdir() if entry.is_dir()]
    if len(subdirs) != 1 or not (subdirs[0] / "node.exe").is_file():
        raise SystemExit("[FAIL] NapCat Node 压缩包结构与预期不符")
    inner = subdirs[0]
    for entry in inner.iterdir():
        shutil.move(str(entry), str(stage_dir / entry.name))
    inner.rmdir()


def make_zip(stage_dir: Path, output_zip: Path) -> None:
    if output_zip.exists():
        output_zip.unlink()
    with zipfile.ZipFile(output_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(stage_dir.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(stage_dir.parent))


def embed_installer(installer: Path, payload: Path, output: Path) -> None:
    """Verify the actual self-extracting exe, including the one root stripped by Tauri."""
    required = (
        "start-qce.bat", "node.exe", "index.js", "prepare-qq-runtime.cjs",
        "Uninstall QQ Chat Exporter.exe", "napcat/napcat.mjs", "napcat/qce-server.exe",
        "napcat/static/qce/index.html", f"napcat/plugins/{RUNTIME_PLUGIN_ID}/index.mjs",
    )
    if installer.resolve() == output.resolve():
        raise ValueError("安装器输入与输出路径不能相同")
    candidate = payload.with_suffix(".exe")
    with candidate.open("wb") as dest:
        for source in (installer, payload):
            with source.open("rb") as src:
                shutil.copyfileobj(src, dest)
    with zipfile.ZipFile(candidate) as archive:
        if any(not name.startswith(f"{NODE_ROOT}/") for name in archive.namelist()):
            raise ValueError("安装器内嵌包的根目录不正确")
        for name in required:
            if not archive.getinfo(f"{NODE_ROOT}/{name}").file_size:
                raise ValueError(f"安装器组件为空: {name}")
        if corrupt := archive.testzip():
            raise ValueError(f"安装器组件校验失败: {corrupt}")
    candidate.replace(output)


def main() -> int:
    parser = argparse.ArgumentParser(description="构建支持新版 QQNT 的 QCE Windows x64 Node 布局包")
    parser.add_argument("--qq-app-dir", help="QQ 的 versions\\<版本>\\resources\\app 目录 默认自动探测")
    parser.add_argument("--napcat-zip", help="本地 NapCat.Shell.Windows.Node.zip 路径（可选，默认从配置的源下载）")
    parser.add_argument("--output-dir", default=".", help="输出目录 默认当前目录")
    parser.add_argument("--installer", type=Path, help="Tauri 安装器 EXE，使用目标电脑上的 QQNT 运行库")
    parser.add_argument("--uninstaller", type=Path, help="待内嵌的卸载器 EXE")
    args = parser.parse_args()
    if bool(args.installer) != bool(args.uninstaller):
        parser.error("--installer 和 --uninstaller 必须一起使用")
    if args.installer and args.qq_app_dir:
        parser.error("安装器模式在启动时加载本机 QQNT，不接受 --qq-app-dir")

    repo_root = Path(__file__).resolve().parent.parent
    os.chdir(repo_root)

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.installer:
        # Keep the intermediate zip and extracted files out of the release artifacts.
        with tempfile.TemporaryDirectory(dir=output_dir) as temp:
            return build_package(args, Path(temp), output_dir)
    return build_package(args, output_dir, output_dir)


def build_package(args: argparse.Namespace, work_dir: Path, output_dir: Path) -> int:
    qce_version = get_qce_version()
    if not args.installer:
        qq_app_dir = find_qq_app_dir(args.qq_app_dir)
        qq_meta = read_qq_metadata(qq_app_dir)
        print(f"[*] QCE {qce_version} QQ {qq_meta['version']} QQ 目录 {qq_app_dir}")

    stage_dir = work_dir / NODE_ROOT
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir()

    zip_path = args.napcat_zip or os.environ.get("QCE_NAPCAT_NODE_ZIP")
    tmpdir = None
    if zip_path:
        zip_path = Path(zip_path).expanduser().resolve()
    else:
        tmpdir = tempfile.TemporaryDirectory(prefix="qce-napcat-node-")
        zip_path = Path(tmpdir.name) / "NapCat.Shell.Windows.Node.zip"
        version = os.environ.get("NAPCAT_NODE_VERSION") or get_napcat_latest_version()
        url = f"https://github.com/{NAPCAT_RELEASE_REPO}/releases/download/{version}/NapCat.Shell.Windows.Node.zip"
        print(f"[*] 下载 {url}")
        urlretrieve(url, zip_path)
    try:
        print("[*] 解压 NapCat Node 布局")
        extract_napcat_node(zip_path, stage_dir)
    finally:
        if tmpdir:
            tmpdir.cleanup()

    if args.installer:
        # CI has no QQ installation. Never ship NapCat's stale QQ version as a fallback.
        for name in ("wrapper.node", "package.json", "config.json", "napcat.bat"):
            (stage_dir / name).unlink(missing_ok=True)
        shutil.copy2("scripts/prepare-qq-runtime.cjs", stage_dir)
        shutil.copy2(args.uninstaller, stage_dir / "Uninstall QQ Chat Exporter.exe")
    else:
        replaced = copy_runtime(qq_app_dir, stage_dir, qq_meta["version"])
        print(f"    已替换 {len(replaced)} 个文件 包含 wrapper.node 与 major.node")
        shutil.copy2(qq_app_dir / "package.json", stage_dir / "package.json")
        write_json(
            stage_dir / "config.json",
            {
                "baseVersion": qq_meta["version"],
                "curVersion": qq_meta["version"],
                "prevVersion": "",
                "onErrorVersions": [],
                "buildId": qq_meta["buildId"],
                "unzipRetryCount": 0,
            },
        )

    napcat_dir = stage_dir / "napcat"
    print("[*] 集成 QCE 插件 服务端 前端")
    write_napcat_configs(napcat_dir)
    stage_plugin_runtime(
        SOURCE_PLUGIN_DIR,
        napcat_dir / "plugins" / RUNTIME_PLUGIN_ID,
        RUNTIME_PLUGIN_ID,
        qce_version,
    )
    copy_windows_server_binary(napcat_dir)
    copy_frontend(napcat_dir)
    write_launcher(stage_dir, installer=bool(args.installer))

    output_zip = work_dir / f"{NODE_ROOT}-v{qce_version}.zip"
    print("[*] 打包")
    make_zip(stage_dir, output_zip)
    if args.installer:
        output = output_dir / f"QQChatExporter-Installer-v{qce_version}.exe"
        embed_installer(args.installer, output_zip, output)
        print(f"[PASS] 已验证内嵌 Node 包 {output}")
        return 0
    print(f"[PASS] 生成 {output_zip}")
    return 0


if __name__ == "__main__":
    # Windows runners default to cp1252 when stdout is captured by a pipe.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
