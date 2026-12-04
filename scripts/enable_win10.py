#!/usr/bin/env python3
"""
OpenWsa Win10 Enabler — 一键补齐 Win10 支持（无需建分支）

像 build_release_matrix.py 一样工作：读取现有源码，自动完成所有 Win10 适配，
输出到独立目录，不修改、不切换你的原始仓库。

做什么：
  1. 复制源码树（可用 --exclude 排除大文件）
  2. 自动应用 Win10 补丁（清单最低版本 + HDV 可选导出 + DAX 降级日志）
  3. 校验每个补丁是否命中，命中数不足则报错退出
  4. 可选：生成可直接编译的源码目录，供 build.ps1 / MSBuild 使用

用法:
  # 生成补齐 Win10 后的源码树（默认输出到 ../OpenWsa-Win10）
  python scripts/enable_win10.py --src <repo> --out <target>

  # 只应用补丁到已复制好的目录，不复制
  python scripts/enable_win10.py --src <repo> --out <target> --no-copy

  # 检查补丁状态（不写文件）
  python scripts/enable_win10.py --src <repo> --dry-run
"""
import argparse
import filecmp
import shutil
import sys
from pathlib import Path

# GitHub Actions on Windows defaults stdout to cp1252; our status messages
# contain Chinese text and would raise UnicodeEncodeError. Force UTF-8.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 每个补丁: (相对路径, 期望的原片段, 替换后片段, 说明)
PATCHES = [
    (
        "packaging/AppxManifest.OpenWsa.xml",
        '<TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.22000.120" MaxVersionTested="10.0.26100.0" />',
        '<TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0" />',
        "发布清单最低版本降到 Win10 2004 (19041)",
    ),
    (
        "src/App/AppxManifest.xml",
        '<TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.22000.0" MaxVersionTested="10.0.26100.0" />',
        '<TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0" />',
        "App 清单最低版本降到 Win10 2004 (19041)",
    ),
    (
        "src/Service/HdvDeviceHost.h",
        "    bool IsLoaded() const noexcept { return module_ != nullptr; }\n"
        "    uint32_t ResolvedExportCount() const noexcept { return resolvedCount_; }",
        "    bool IsLoaded() const noexcept { return module_ != nullptr; }\n"
        "    uint32_t ResolvedExportCount() const noexcept { return resolvedCount_; }\n"
        "    // Win11-only section-backed MMIO (DAX). Absent on Win10 19045;\n"
        "    // callers must fall back to the IVmDeviceHostExt COM proxy.\n"
        "    bool SupportsDax() const noexcept {\n"
        "        return api_.CreateSectionBackedMmioRange != nullptr &&\n"
        "               api_.DestroySectionBackedMmioRange != nullptr;\n"
        "    }",
        "新增 SupportsDax() 显式查询方法",
    ),
    (
        "src/Service/HdvDeviceHost.cpp",
        "    const bool ok =\n"
        "        ResolveHdvProc(mod, \"HdvInitializeDeviceHost\", t.InitializeDeviceHost, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvInitializeDeviceHostEx\", t.InitializeDeviceHostEx, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvTeardownDeviceHost\", t.TeardownDeviceHost, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvCreateDeviceInstance\", t.CreateDeviceInstance, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvReadGuestMemory\", t.ReadGuestMemory, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvWriteGuestMemory\", t.WriteGuestMemory, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvCreateGuestMemoryAperture\", t.CreateGuestMemoryAperture, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvDestroyGuestMemoryAperture\", t.DestroyGuestMemoryAperture, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvDeliverGuestInterrupt\", t.DeliverGuestInterrupt, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvRegisterDoorbell\", t.RegisterDoorbell, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvUnregisterDoorbell\", t.UnregisterDoorbell, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvCreateSectionBackedMmioRange\", t.CreateSectionBackedMmioRange, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvDestroySectionBackedMmioRange\", t.DestroySectionBackedMmioRange, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvProxyDeviceHost\", t.ProxyDeviceHost, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvInitializeDeviceHostForProxy\", t.InitializeDeviceHostForProxy, count);\n"
        "\n"
        "    if (!ok) {\n"
        "        FreeLibrary(mod);\n"
        "        if (errorDetail) {\n"
        "            *errorDetail = L\"Missing required Hdv* exports in vmdevicehost.dll (resolved=\" +\n"
        "                std::to_wstring(count) + L\"/13)\";\n"
        "        }\n"
        "        return HRESULT_FROM_WIN32(ERROR_PROC_NOT_FOUND);\n"
        "    }",
        "    // Win10 19045 的 vmdevicehost.dll 只有 14 个导出；以下 3 个是 Win11 新增，\n"
        "    // 这里作为可选导出加载：缺失时 wrapper 返回 OLE_E_BLANK，核心虚拟化路径不受影响。\n"
        "    const bool ok =\n"
        "        ResolveHdvProc(mod, \"HdvInitializeDeviceHost\", t.InitializeDeviceHost, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvTeardownDeviceHost\", t.TeardownDeviceHost, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvCreateDeviceInstance\", t.CreateDeviceInstance, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvReadGuestMemory\", t.ReadGuestMemory, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvWriteGuestMemory\", t.WriteGuestMemory, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvCreateGuestMemoryAperture\", t.CreateGuestMemoryAperture, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvDestroyGuestMemoryAperture\", t.DestroyGuestMemoryAperture, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvDeliverGuestInterrupt\", t.DeliverGuestInterrupt, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvRegisterDoorbell\", t.RegisterDoorbell, count) &&\n"
        "        ResolveHdvProc(mod, \"HdvUnregisterDoorbell\", t.UnregisterDoorbell, count);\n"
        "\n"
        "    // Win11-only / 可选导出：缺失时 wrapper 返回 OLE_E_BLANK。\n"
        "    (void)ResolveHdvProc(mod, \"HdvInitializeDeviceHostEx\", t.InitializeDeviceHostEx, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvCreateSectionBackedMmioRange\", t.CreateSectionBackedMmioRange, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvDestroySectionBackedMmioRange\", t.DestroySectionBackedMmioRange, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvProxyDeviceHost\", t.ProxyDeviceHost, count);\n"
        "    (void)ResolveHdvProc(mod, \"HdvInitializeDeviceHostForProxy\", t.InitializeDeviceHostForProxy, count);\n"
        "\n"
        "    if (!ok) {\n"
        "        FreeLibrary(mod);\n"
        "        if (errorDetail) {\n"
        "            *errorDetail = L\"Missing required Hdv* exports in vmdevicehost.dll (resolved=\" +\n"
        "                std::to_wstring(count) + L\"/10)\";\n"
        "        }\n"
        "        return HRESULT_FROM_WIN32(ERROR_PROC_NOT_FOUND);\n"
        "    }",
        "HDV 三个 Win11 新增导出改为可选（核心修复）",
    ),
    (
        "src/Service/HcsVmHost.cpp",
        "    std::wstring hdvErr;\n"
        "    const HRESULT hrHdv = hdv_.Initialize(&hdvErr);\n"
        "    if (FAILED(hrHdv)) {\n"
        "        LogServiceMessage(\n"
        "            L\"[HcsVmHost] vmdevicehost.dll warning hr=0x%08lX (%ls)\",\n"
        "            static_cast<unsigned long>(hrHdv),\n"
        "            hdvErr.c_str());\n"
        "    }",
        "    std::wstring hdvErr;\n"
        "    const HRESULT hrHdv = hdv_.Initialize(&hdvErr);\n"
        "    if (FAILED(hrHdv)) {\n"
        "        LogServiceMessage(\n"
        "            L\"[HcsVmHost] vmdevicehost.dll warning hr=0x%08lX (%ls)\",\n"
        "            static_cast<unsigned long>(hrHdv),\n"
        "            hdvErr.c_str());\n"
        "    } else {\n"
        "        LogServiceMessage(\n"
        "            L\"[HcsVmHost] vmdevicehost.dll loaded (exports=%u, DAX=%s)\",\n"
        "            hdv_.ResolvedExportCount(),\n"
        "            hdv_.SupportsDax() ? L\"native\" : L\"COM-proxy fallback\");\n"
        "    }",
        "HDV 加载成功后输出 DAX 降级日志",
    ),
]

VCXPROJ_FILES = [
    "src/App/OpenWsaSettings.vcxproj",
    "src/Client/OpenWsaClient.vcxproj",
    "src/DeviceHost/OpenWsaDeviceHost.vcxproj",
    "src/MediaProxy/OpenWsaMediaProxy.vcxproj",
    "src/Recovery/OpenWsaRecovery.vcxproj",
    "src/Service/OpenWsaService.vcxproj",
]

DEFAULT_EXCLUDES = {".git", "bin", "obj", "__pycache__", ".vs", "LocalNuget", "backups"}

RELEASE_BUILDER = r'''#!/usr/bin/env python3
"""
OpenWsa Win10 Release Matrix Builder — 与上游 build_release_matrix.py 同构。
输入：Win10 编译后的宿主机二进制 + 现成的 Android 分区 VHDX
输出：4 个 Win10 发布包（Stock / GMS / Magisk / GMS-Magisk）+ SHA256SUMS.txt
"""
import argparse, hashlib, os, zipfile
from pathlib import Path

VERSION = "v2.3.0"
SKIP_SUFFIXES = {".pdb", ".tmp", ".bak"}
OVERRIDE_KEYS = {"boot.vhdx", "system.vhdx", "product.vhdx", "system_ext.vhdx", "vendor.vhdx", "appxmanifest.xml"}

INSTALL_PS1 = r''' + "'''" + r'''#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$cer = Join-Path $root "OpenWsa.cer"
if (Test-Path $cer) {
  Import-Certificate -FilePath $cer -CertStoreLocation "Cert:\LocalMachine\Root" | Out-Null
  Import-Certificate -FilePath $cer -CertStoreLocation "Cert:\LocalMachine\TrustedPeople" | Out-Null
}
$unlock = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock"
if (-not (Test-Path $unlock)) { New-Item -Path $unlock -Force | Out-Null }
Set-ItemProperty -Path $unlock -Name AllowAllTrustedApps -Value 1 -Type DWord
Set-ItemProperty -Path $unlock -Name AllowDevelopmentWithoutDevLicense -Value 1 -Type DWord
Add-AppxPackage -Register (Join-Path $root "AppxManifest.xml") -ForceApplicationShutdown
Start-Process explorer.exe "wsa-settings:"
''' + "'''" + r'''

RUN_INSTALL_CMD = ''' + "'''" + r'''@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
pause
''' + "'''" + r'''

def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()

def collect_base(bin_dir, manifest):
    entries = []
    for root, dirs, files in os.walk(bin_dir):
        dirs.sort(); files.sort()
        for fn in files:
            full = Path(root) / fn
            rel = full.relative_to(bin_dir).as_posix()
            if full.suffix.lower() in SKIP_SUFFIXES or rel.lower() in OVERRIDE_KEYS:
                continue
            entries.append((full, rel))
    entries.append((manifest, "AppxManifest.xml"))
    return entries

def build_zip(out_path, desc, images, base):
    print(f"[PACK] {out_path.name} ({desc})", flush=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        zf.writestr("OpenWSA/README.md", (f"# OpenWsa {VERSION} Win10 — {desc}\n").encode("utf-8"))
        zf.writestr("OpenWSA/Install.ps1", INSTALL_PS1.encode("utf-8-sig"))
        zf.writestr("OpenWSA/Run-Install.cmd", RUN_INSTALL_CMD.encode("ascii"))
        for src, rel in base:
            zf.write(src, arcname=f"OpenWSA/{rel}")
        for key, src in images.items():
            zf.write(src, arcname=f"OpenWSA/{key}")
    return out_path

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", required=True, type=Path)
    ap.add_argument("--images", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--manifest", type=Path)
    args = ap.parse_args()
    manifest = args.manifest or Path(__file__).resolve().parents[1] / "packaging" / "AppxManifest.OpenWsa.xml"
    if not manifest.exists(): raise FileNotFoundError(manifest)
    args.out.mkdir(parents=True, exist_ok=True)
    base = collect_base(args.bin_dir, manifest)
    print(f"Collected {len(base)} Win10 runtime files", flush=True)
    boot_stock = args.images / "boot.stock.vhdx"
    boot_magisk = args.images / "boot.magisk.vhdx"
    parts = ("system.vhdx", "product.vhdx", "system_ext.vhdx", "vendor.vhdx")
    gms = {k: args.images / f"gms.{k}" for k in parts}
    nogms = {k: args.images / f"nogms.{k}" for k in parts}
    combos = [
        ("Stock-x64", "No-GMS + Stock Boot", boot_stock, nogms),
        ("GMS-x64", "Minimal GMS + Stock Boot", boot_stock, gms),
        ("Magisk-x64", "No-GMS + Magisk v31.1", boot_magisk, nogms),
        ("GMS-Magisk-x64", "Minimal GMS + Magisk v31.1", boot_magisk, gms),
    ]
    artifacts = []
    for suffix, desc, boot, partitions in combos:
        images = {"boot.vhdx": boot, **partitions}
        for p in images.values():
            if not p.exists(): raise FileNotFoundError(p)
        artifacts.append(build_zip(args.out / f"OpenWSA-Win10-{VERSION}-{suffix}.zip", desc, images, base))
    lines = [f"{sha256(p)}  {p.name}" for p in artifacts]
    (args.out / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[OK] {len(artifacts)} Win10 packages written to {args.out}", flush=True)

if __name__ == "__main__":
    main()
'''


def apply_text_patch(path: Path, old: str, new: str, desc: str, dry_run: bool) -> str:
    text = path.read_text(encoding="utf-8")
    # Check "new" FIRST: for patches where new contains old (e.g. inserting a
    # method after an existing line), checking old first would re-apply forever.
    if new in text:
        return "ALREADY"
    if old in text:
        if not dry_run:
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
        return "APPLIED"
    return "MISS"


def patch_tree(root: Path, dry_run: bool = False) -> int:
    failed = 0
    print("[PATCH] Applying Win10 compatibility patches...", flush=True)
    for rel, old, new, desc in PATCHES:
        p = root / rel
        if not p.exists():
            print(f"  [MISS] {rel} (file not found) — {desc}", flush=True)
            failed += 1
            continue
        status = apply_text_patch(p, old, new, desc, dry_run)
        print(f"  [{status:7}] {rel} — {desc}", flush=True)
        if status == "MISS":
            failed += 1

    for rel in VCXPROJ_FILES:
        p = root / rel
        if not p.exists():
            print(f"  [MISS] {rel} (file not found)", flush=True)
            failed += 1
            continue
        text = p.read_text(encoding="utf-8")
        if "10.0.22000.0" in text:
            if not dry_run:
                p.write_text(text.replace("10.0.22000.0", "10.0.19041.0"), encoding="utf-8")
            status = "APPLIED"
        elif "10.0.19041.0" in text:
            status = "ALREADY"
        else:
            status = "MISS"
            failed += 1
        print(f"  [{status:7}] {rel} — vcxproj 目标版本降到 19041", flush=True)

    return failed


def main():
    ap = argparse.ArgumentParser(description="One-shot Win10 support enabler for OpenWsa")
    ap.add_argument("--src", required=True, type=Path, help="Source OpenWsa repo root")
    ap.add_argument("--out", type=Path, help="Output tree root (default: ../OpenWsa-Win10)")
    ap.add_argument("--no-copy", action="store_true", help="Patch --out in place, do not copy from --src")
    ap.add_argument("--dry-run", action="store_true", help="Only check patch applicability, write nothing")
    ap.add_argument("--exclude", action="append", default=[], help="Extra directory name to exclude when copying")
    args = ap.parse_args()

    src = args.src.resolve()
    if not src.is_dir():
        print(f"ERROR: --src not a directory: {src}", file=sys.stderr)
        return 2

    if args.dry_run:
        failed = patch_tree(src, dry_run=True)
        print(f"\n[DRY-RUN] {failed} patch(es) would not apply. Exit={1 if failed else 0}")
        return 1 if failed else 0

    if not args.no_copy:
        out = (args.out or src.parent / "OpenWsa-Win10").resolve()
        if out == src:
            print("ERROR: --out must differ from --src", file=sys.stderr)
            return 2
        if out.exists():
            print(f"ERROR: output already exists: {out}", file=sys.stderr)
            return 2
        excludes = DEFAULT_EXCLUDES | set(args.exclude)
        print(f"[COPY] {src} -> {out} (excluding: {', '.join(sorted(excludes))})", flush=True)
        shutil.copytree(src, out, ignore=shutil.ignore_patterns(*excludes))
    else:
        if args.out is None:
            print("ERROR: --no-copy requires --out", file=sys.stderr)
            return 2
        out = args.out.resolve()
        if not out.is_dir():
            print(f"ERROR: --no-copy target not a directory: {out}", file=sys.stderr)
            return 2

    failed = patch_tree(out, dry_run=False)
    if failed:
        print(f"\nERROR: {failed} patch(es) failed to apply. Output tree is incomplete: {out}", file=sys.stderr)
        return 1

    builder = out / "scripts" / "build_release_matrix_win10.py"
    builder.parent.mkdir(parents=True, exist_ok=True)
    builder.write_text(RELEASE_BUILDER, encoding="utf-8")
    print(f"  [WRITE] {builder.relative_to(out)} — Win10 release matrix builder", flush=True)

    print(f"\n=== Win10 support enabled. Patched tree: {out} ===", flush=True)
    print("Next: build with VS2022 (msbuild build.ps1 / see CONTRIBUTING.md),", flush=True)
    print("      then package with scripts/build_release_matrix_win10.py.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
