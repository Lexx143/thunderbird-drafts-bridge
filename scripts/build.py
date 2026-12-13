#!/usr/bin/env python3
"""Собрать dist/agent-drafts-bridge-<версия>.xpi из extension/ (фиксированные даты файлов)."""

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    src = ROOT / "extension"
    version = json.loads((src / "manifest.json").read_text())["version"]
    out = ROOT / "dist" / f"agent-drafts-bridge-{version}.xpi"
    out.parent.mkdir(exist_ok=True)
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.name.startswith("."))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            info = zipfile.ZipInfo(str(f.relative_to(src)), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f.read_bytes())
    with zipfile.ZipFile(out) as z:
        assert z.testzip() is None and "manifest.json" in z.namelist()
    print(f"{out.relative_to(ROOT)}: {len(files)} files")
    return out


if __name__ == "__main__":
    main()
