#!/usr/bin/env python3
"""
Build full OpenWsa release packages in CI by combining:
  - VHDX/system images downloaded from an upstream release
  - host binaries compiled locally by build.ps1

For each upstream variant (Stock / GMS / Magisk / GMS-Magisk) we download the
1.27 GB zip, replace only the host programs/DLLs with our freshly compiled
ones, keep every other file (VHDX, kernel, certificates, scripts) untouched,
and write a new zip. Result is a fully installable package of the same size.

Usage:
  python scripts/build_full_release.py \
      --bin-dir <dir with compiled host binaries> \
      --out-dir <output directory> \
      --tag v2.3.0 \
      --suffix Win10 \
      --upstream-repo Chanyouhi/OpenWsa
"""
import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

VARIANTS = ("Stock", "GMS", "Magisk", "GMS-Magisk")
# Host program names compiled by build.ps1 (+ Proxy). All other files in the
# upstream zip (VHDX / kernel / certs / scripts) are preserved verbatim.
HOST_BINARIES = (
    "OpenWsaSettings.exe", "OpenWsaClient.exe", "OpenWsaService.exe",
    "OpenWsaDeviceHost.exe", "OpenWsaRecovery.exe", "OpenWsaMediaProxy.exe",
    "OpenWsaProxy.dll",
)
# The upstream v2.3.0 packages keep the original WSA names for three host
# components, while this repository builds them with an "OpenWsa" prefix.
BINARY_ALIASES = {
    "WsaClient.exe": "OpenWsaClient.exe",
    "WsaService.exe": "OpenWsaService.exe",
    "WsaProxy.dll": "OpenWsaProxy.dll",
}
# Every host component that must be replaced inside each upstream zip.
EXPECTED_ZIP_BINARIES = (
    "OpenWsaSettings.exe", "OpenWsaDeviceHost.exe", "OpenWsaMediaProxy.exe",
    "OpenWsaRecovery.exe", "WsaClient.exe", "WsaService.exe", "WsaProxy.dll",
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def download(url: str, dest: Path) -> None:
    print(f"[DOWNLOAD] {url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "OpenWsa-CI"})
    with urllib.request.urlopen(req, timeout=1800) as r, dest.open("wb") as f:
        shutil.copyfileobj(r, f, 4 * 1024 * 1024)
    print(f"  -> {dest.stat().st_size / 1024**3:.2f} GB", flush=True)


def collect_binaries(bin_dir: Path) -> dict:
    found = {}
    for root, _, files in os.walk(bin_dir):
        for fn in files:
            if fn in HOST_BINARIES and not fn.endswith(".pdb"):
                found[fn] = Path(root) / fn
    missing = set(HOST_BINARIES) - set(found)
    if missing:
        print(f"[WARN] missing host binaries: {', '.join(sorted(missing))}", flush=True)
    return found


def rebuild(zip_path: Path, out_path: Path, binaries: dict, suffix: str) -> None:
    print(f"[REBUILD] {zip_path.name} -> {out_path.name}", flush=True)
    replaced = set()
    with zipfile.ZipFile(zip_path, "r") as zin, \
         zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = Path(item.filename).name
            source_name = name if name in binaries else BINARY_ALIASES.get(name)
            if source_name and source_name in binaries:
                data = binaries[source_name].read_bytes()
                replaced.add(name)
            zout.writestr(item, data)
    missing = [n for n in EXPECTED_ZIP_BINARIES if n not in replaced]
    print(f"  replaced ({len(replaced)}): {', '.join(sorted(replaced))}", flush=True)
    if missing:
        raise RuntimeError(
            f"{zip_path.name}: host binaries not found in upstream zip: "
            + ", ".join(missing)
        )
    print(f"  -> {out_path.stat().st_size / 1024**3:.2f} GB", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--tag", default="v2.3.0")
    ap.add_argument("--suffix", default="Win10")
    ap.add_argument("--upstream-repo", default="Chanyouhi/OpenWsa")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    binaries = collect_binaries(args.bin_dir)
    tmp = Path(tempfile.mkdtemp(prefix="openwsa-full-"))
    base = f"https://github.com/{args.upstream_repo}/releases/download/{args.tag}"

    try:
        artifacts = []
        for variant in VARIANTS:
            upstream_name = f"OpenWSA-{args.tag}-{variant}-x64.zip"
            src = tmp / upstream_name
            download(f"{base}/{upstream_name}", src)
            out_name = f"OpenWSA-{args.suffix}-{args.tag}-{variant}-x64.zip"
            rebuild(src, args.out_dir / out_name, binaries, args.suffix)
            artifacts.append(args.out_dir / out_name)

        lines = [f"{sha256(p)}  {p.name}" for p in artifacts]
        (args.out_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"[OK] {len(artifacts)} full packages in {args.out_dir}", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
