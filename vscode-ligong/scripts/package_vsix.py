#!/usr/bin/env python3
"""Zero-dependency VSIX builder & anti-aliased icon generator for `vscode-ligong`."""

from __future__ import annotations

import json
import math
import struct
import sys
import zipfile
import zlib
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parent.parent


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _point_in_poly(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def _dist_seg(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _in_rrect(px: float, py: float, x: float, y: float, w: float, h: float, r: float) -> bool:
    if px < x or px > x + w or py < y or py > y + h:
        return False
    cx = max(x + r, min(x + w - r, px))
    cy = max(y + r, min(y + h - r, py))
    return (px - cx) ** 2 + (py - cy) ** 2 <= r * r


def generate_icon_png(dest: Path, size: int = 128) -> None:
    """Render a 2x2 supersampled anti-aliased 128x128 geometric Hexagon-Bolt icon."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    scale = 96.0 / float(size)
    hex_pts = [
        (48.0, 16.0),
        (75.7, 32.0),
        (75.7, 64.0),
        (48.0, 80.0),
        (20.3, 64.0),
        (20.3, 32.0),
    ]
    bolt_pts = [
        (52.2, 28.5),
        (35.5, 50.5),
        (48.6, 50.5),
        (43.8, 67.5),
        (60.5, 45.5),
        (47.4, 45.5),
    ]

    def sample(x: float, y: float) -> tuple[int, int, int, int]:
        if not _in_rrect(x, y, 4.0, 4.0, 88.0, 88.0, 22.0):
            return (0, 0, 0, 0)
        # Subtle dark slate border
        if not _in_rrect(x, y, 5.8, 5.8, 84.4, 84.4, 20.2):
            return (30, 41, 59, 255)

        t_bg = min(1.0, max(0.0, (x + y - 16.0) / 160.0))
        r = int(11 * (1 - t_bg) + 9 * t_bg)
        g = int(17 * (1 - t_bg) + 13 * t_bg)
        b = int(32 * (1 - t_bg) + 22 * t_bg)

        t_acc = min(1.0, max(0.0, ((x - 26.0) * 0.6 + (y - 18.0)) / 80.0))
        ar = int(52 * (1 - t_acc) + 56 * t_acc)
        ag = int(211 * (1 - t_acc) + 189 * t_acc)
        ab = int(153 * (1 - t_acc) + 248 * t_acc)

        if _point_in_poly(x, y, bolt_pts):
            return (ar, ag, ab, 255)

        d_hex = min(
            _dist_seg(x, y, hex_pts[i][0], hex_pts[i][1], hex_pts[(i + 1) % 6][0], hex_pts[(i + 1) % 6][1])
            for i in range(6)
        )
        if d_hex <= 1.85:
            return (int(ar * 0.88 + r * 0.12), int(ag * 0.88 + g * 0.12), int(ab * 0.88 + b * 0.12), 255)

        return (r, g, b, 255)

    rows = bytearray()
    offsets = (0.25, 0.75)
    for iy in range(size):
        rows.append(0)
        for ix in range(size):
            sr = sg = sb = sa = 0
            for oy in offsets:
                for ox in offsets:
                    cr, cg, cb, ca = sample((ix + ox) * scale, (iy + oy) * scale)
                    sr += cr
                    sg += cg
                    sb += cb
                    sa += ca
            rows.extend((sr >> 2, sg >> 2, sb >> 2, sa >> 2))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + _png_chunk(b"IEND", b"")
    )
    dest.write_bytes(png_bytes)


def build_vsix(out_path: Path | None = None) -> Path:
    pkg = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))
    publisher = pkg["publisher"]
    name = pkg["name"]
    version = pkg["version"]
    display_name = pkg["displayName"]
    description = pkg["description"]

    icon_path = EXT_DIR / "media" / "icon.png"
    generate_icon_png(icon_path)

    target = out_path or (EXT_DIR / f"{name}-{version}.vsix")
    target.parent.mkdir(parents=True, exist_ok=True)

    content_types = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension=".json" ContentType="application/json"/>'
        '<Default Extension=".js" ContentType="application/javascript"/>'
        '<Default Extension=".md" ContentType="text/markdown"/>'
        '<Default Extension=".png" ContentType="image/png"/>'
        '<Default Extension=".svg" ContentType="image/svg+xml"/>'
        '<Default Extension=".txt" ContentType="text/plain"/>'
        '<Default Extension=".vsixmanifest" ContentType="text/xml"/>'
        "</Types>"
    )

    vsix_manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}" />
    <DisplayName>{display_name}</DisplayName>
    <Description xml:space="preserve">{description}</Description>
    <Tags>ligong,qoder,codex,agent,statusbar</Tags>
    <Categories>AI,Other</Categories>
    <GalleryFlags>Public</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="&gt;=1.85.0" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value="" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value="" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="ui,workspace" />
    </Properties>
    <License>extension/LICENSE.txt</License>
    <Icon>extension/media/icon.png</Icon>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/media/icon.png" Addressable="true" />
  </Assets>
</PackageManifest>
"""

    repo_license = EXT_DIR.parent / "LICENSE"
    license_text = repo_license.read_text(encoding="utf-8") if repo_license.is_file() else "MIT License\n"

    include_files = [
        EXT_DIR / "package.json",
        EXT_DIR / "README.md",
        EXT_DIR / "media" / "icon.png",
        EXT_DIR / "media" / "sidebar.svg",
        EXT_DIR / "src" / "extension.js",
        EXT_DIR / "src" / "state.js",
        EXT_DIR / "src" / "studioHtml.js",
        EXT_DIR / "src" / "studioStyles.js",
    ]

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("extension.vsixmanifest", vsix_manifest)
        zf.writestr("extension/LICENSE.txt", license_text)
        for fp in include_files:
            rel = fp.relative_to(EXT_DIR).as_posix()
            zf.writestr(f"extension/{rel}", fp.read_bytes())

    return target


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    built = build_vsix(out)
    print(json.dumps({"ok": True, "vsix": str(built), "bytes": built.stat().st_size}))
