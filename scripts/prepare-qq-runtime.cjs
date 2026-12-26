// The installer writes config/qq_path.txt before starting the service. Keep the
// QQ installation read-only and prepare the same Node layout as a local build.
const fs = require('node:fs');
const path = require('node:path');
const versionPattern = /^\d+(?:\.\d+){2,3}(?:-\d+)?$/;

function readJson(file) {
    return JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
}

function checkVersion(version) {
    // The version is used as a directory name under both QQ and QCE.
    if (typeof version !== 'string' || !versionPattern.test(version)) {
        throw new Error('QQNT 版本号无效');
    }
    return version;
}

function installedApp(root) {
    const saved = path.join(root, 'config', 'qq_path.txt');
    const exe = process.env.NAPCAT_QQ_PATH ||
        (fs.existsSync(saved) && fs.readFileSync(saved, 'utf8').trim());
    if (!exe || !path.isAbsolute(exe) || !fs.existsSync(exe) || path.basename(exe).toLowerCase() !== 'qq.exe') {
        throw new Error('未找到 QQNT，请安装 Windows x64 版 QQ 或设置 NAPCAT_QQ_PATH 指向 QQ.exe');
    }
    const dir = path.dirname(exe);
    const versions = path.join(dir, 'versions');
    const config = path.join(versions, 'config.json');
    if (fs.existsSync(config)) {
        // A newer directory may only be a pending or failed update.
        const active = checkVersion(readJson(config).curVersion);
        return path.join(versions, active, 'resources', 'app');
    }
    const legacy = path.join(dir, 'resources', 'app');
    if (fs.existsSync(path.join(legacy, 'package.json'))) return legacy;
    const latest = fs.readdirSync(versions)
        .filter(name => versionPattern.test(name))
        .sort((a, b) => b.localeCompare(a, 'en', { numeric: true }))
        .find(name => fs.existsSync(path.join(versions, name, 'resources', 'app', 'package.json')));
    if (!latest) throw new Error('未找到 QQNT 运行库');
    return path.join(versions, latest, 'resources', 'app');
}

function copyIfChanged(source, dest, refresh) {
    const src = fs.statSync(source);
    const current = fs.statSync(dest, { throwIfNoEntry: false });
    if (!refresh && current && src.size === current.size && Math.abs(src.mtimeMs - current.mtimeMs) < 1) return;
    fs.copyFileSync(source, dest);
    fs.utimesSync(dest, src.atime, src.mtime);
}

function prepare(root) {
    const app = installedApp(root);
    const pkg = readJson(path.join(app, 'package.json'));
    const version = checkVersion(pkg.version);
    const config = path.join(root, 'config.json');
    // Always replace the full set on a version change, even if two builds have
    // the same file sizes and timestamps. Write the version last.
    let refresh = true;
    if (fs.existsSync(config)) {
        try {
            refresh = readJson(config).curVersion !== version;
        } catch {
            // A previous write may have been interrupted. Rebuild the config.
        }
    }
    if (pkg.eleArch && pkg.eleArch !== 'x64') throw new Error('需要 Windows x64 版 QQNT');
    for (const name of ['wrapper.node', 'major.node']) {
        if (!fs.existsSync(path.join(app, name))) throw new Error('QQNT 缺少 ' + name);
    }

    // Only refresh native dependencies shipped in the Node layout. Do not
    // overwrite the launcher, the user's QQ data or NapCat's WebUI config.
    for (const subdir of ['', 'win64']) {
        const target = path.join(root, subdir);
        if (!fs.existsSync(target)) continue;
        for (const name of fs.readdirSync(target)) {
            const source = path.join(app, subdir, name);
            if (/\.dll$/i.test(name) && fs.existsSync(source)) {
                copyIfChanged(source, path.join(target, name), refresh);
            }
        }
    }
    const nativeDir = path.join(root, 'versions', version);
    fs.mkdirSync(nativeDir, { recursive: true });
    copyIfChanged(path.join(app, 'major.node'), path.join(nativeDir, 'major.node'), refresh);
    copyIfChanged(path.join(app, 'wrapper.node'), path.join(root, 'wrapper.node'), refresh);
    copyIfChanged(path.join(app, 'package.json'), path.join(root, 'package.json'), refresh);
    fs.writeFileSync(config, JSON.stringify({
        baseVersion: version, curVersion: version, prevVersion: '', onErrorVersions: [],
        buildId: pkg.buildVersion || version.split('-').pop(), unzipRetryCount: 0,
    }));
    console.log('[QCE] QQNT ' + version + ' Node 运行库已就绪');
}

try {
    prepare(__dirname);
} catch (error) {
    console.error('[QCE] 准备 QQNT 运行库失败：' + error.message);
    process.exitCode = 1;
}
