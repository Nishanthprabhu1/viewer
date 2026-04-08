#!/usr/bin/env python3
"""
GLB → USDZ Converter with size optimization
macOS only (uses Apple's usdz_converter + Reality Composer tools)

Requirements:
    pip install pygltflib Pillow

Also needs Xcode Command Line Tools:
    xcode-select --install
"""

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# ── Check dependencies ─────────────────────────────────────────────────────
def check_deps():
    missing = []
    try:
        import pygltflib
    except ImportError:
        missing.append("pygltflib")
    try:
        from PIL import Image
    except ImportError:
        missing.append("Pillow")
    if missing:
        print(f"❌ Missing packages: {', '.join(missing)}")
        print(f"   Run: pip install {' '.join(missing)}")
        sys.exit(1)

    # Check usdz_converter (comes with Xcode)
    result = shutil.which("usdz_converter") or shutil.which("xcrun")
    if not result:
        print("❌ Xcode Command Line Tools not found.")
        print("   Run: xcode-select --install")
        sys.exit(1)

# ── Texture optimization ───────────────────────────────────────────────────
def optimize_texture(img_bytes: bytes, max_size: int, quality: int) -> bytes:
    from PIL import Image
    import io

    img = Image.open(io.BytesIO(img_bytes)).convert("RGBA")

    # Resize if larger than max_size
    w, h = img.size
    if w > max_size or h > max_size:
        ratio = min(max_size / w, max_size / h)
        new_w, new_h = int(w * ratio), int(h * ratio)
        img = img.resize((new_w, new_h), Image.LANCZOS)
        print(f"   ↘ Resized texture: {w}×{h} → {new_w}×{new_h}")

    # Save as compressed PNG
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True, compress_level=9)
    return out.getvalue()

# ── Extract GLB buffers ────────────────────────────────────────────────────
def extract_glb(glb_path: Path, out_dir: Path, max_tex: int, quality: int):
    import pygltflib

    print(f"\n📦 Loading: {glb_path.name}")
    gltf = pygltflib.GLTF2().load(str(glb_path))

    # Convert all buffers/images to files
    gltf.convert_buffers(pygltflib.BufferFormat.DATAURI)
    gltf.convert_images(pygltflib.ImageFormat.DATAURI)

    # Save textures as optimized PNGs
    tex_map = {}  # index → filename
    if gltf.images:
        print(f"🖼  Processing {len(gltf.images)} texture(s)…")
        for i, image in enumerate(gltf.images):
            if image.uri and image.uri.startswith("data:"):
                header, b64data = image.uri.split(",", 1)
                import base64
                raw = base64.b64decode(b64data)
                optimized = optimize_texture(raw, max_tex, quality)
                fname = f"texture_{i}.png"
                (out_dir / fname).write_bytes(optimized)
                image.uri = fname
                tex_map[i] = fname
                orig_kb = len(raw) / 1024
                new_kb  = len(optimized) / 1024
                print(f"   ✓ texture_{i}.png  {orig_kb:.0f}KB → {new_kb:.0f}KB")

    # Save GLTF JSON
    gltf_path = out_dir / "model.gltf"
    gltf.save(str(gltf_path))
    print(f"✓ Extracted GLTF to: {out_dir}")
    return gltf_path

# ── Run usdz_converter ─────────────────────────────────────────────────────
def run_usdz_converter(gltf_path: Path, out_usdz: Path):
    print(f"\n⚙️  Converting to USDZ…")

    # Try direct usdz_converter first, then xcrun
    cmd = None
    if shutil.which("usdz_converter"):
        cmd = ["usdz_converter", str(gltf_path), str(out_usdz)]
    else:
        cmd = ["xcrun", "usdz_converter", str(gltf_path), str(out_usdz)]

    result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(gltf_path.parent))

    if result.returncode != 0:
        print("⚠️  usdz_converter failed, trying Reality Converter fallback…")
        print(result.stderr)
        # Fallback: try python-usd if available
        try:
            from pxr import Usd, UsdUtils
            stage = Usd.Stage.Open(str(gltf_path))
            UsdUtils.CreateNewUsdzPackage(str(gltf_path), str(out_usdz))
            print("✓ Converted via pxr (USD Python)")
        except ImportError:
            print("\n❌ Conversion failed. Options:")
            print("   1. Install Xcode fully (not just CLT): https://developer.apple.com/xcode/")
            print("   2. Use Reality Converter app (free on Mac App Store)")
            print("   3. pip install usd-core  (then re-run)")
            sys.exit(1)
    else:
        print("✓ usdz_converter succeeded")

# ── Compress USDZ (it's a zip) ─────────────────────────────────────────────
def recompress_usdz(usdz_path: Path):
    """USDZ is a ZIP — re-compress with maximum deflate."""
    print("🗜  Re-compressing USDZ archive…")
    tmp = usdz_path.with_suffix(".tmp.usdz")

    with zipfile.ZipFile(usdz_path, 'r') as zin, \
         zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))

    before = usdz_path.stat().st_size
    tmp.replace(usdz_path)
    after = usdz_path.stat().st_size
    print(f"   {before/1024:.0f}KB → {after/1024:.0f}KB  (saved {(before-after)/1024:.0f}KB)")

# ── Main ───────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Convert GLB → USDZ with texture optimization (macOS)"
    )
    parser.add_argument("input",  help="Path to input .glb file")
    parser.add_argument("-o", "--output", help="Output .usdz path (default: same folder)")
    parser.add_argument(
        "--max-texture", type=int, default=1024,
        help="Max texture dimension in px (default: 1024). Use 512 for smaller files."
    )
    parser.add_argument(
        "--quality", type=int, default=85,
        help="JPEG quality 1–100 if JPEG textures used (default: 85)"
    )
    parser.add_argument(
        "--no-recompress", action="store_true",
        help="Skip USDZ re-compression step"
    )
    args = parser.parse_args()

    check_deps()

    glb_path = Path(args.input).expanduser().resolve()
    if not glb_path.exists():
        print(f"❌ File not found: {glb_path}")
        sys.exit(1)

    if args.output:
        out_usdz = Path(args.output).expanduser().resolve()
    else:
        out_usdz = glb_path.with_suffix(".usdz")

    print("=" * 50)
    print("  GLB → USDZ Converter")
    print("=" * 50)
    print(f"  Input : {glb_path}")
    print(f"  Output: {out_usdz}")
    print(f"  Max tex: {args.max_texture}px")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        gltf_path = extract_glb(glb_path, tmp, args.max_texture, args.quality)
        run_usdz_converter(gltf_path, out_usdz)

    if not args.no_recompress and out_usdz.exists():
        recompress_usdz(out_usdz)

    if out_usdz.exists():
        orig_kb = glb_path.stat().st_size / 1024
        final_kb = out_usdz.stat().st_size / 1024
        print(f"\n✅ Done!")
        print(f"   GLB  size: {orig_kb:.0f} KB")
        print(f"   USDZ size: {final_kb:.0f} KB")
        print(f"   Output: {out_usdz}")
    else:
        print("\n❌ Output file not created.")
        sys.exit(1)


if __name__ == "__main__":
    main()