#!/usr/bin/env python3
"""
Zero-Prompt E-Commerce Product Studio Engine.

Watches `input/listings/`, `input/banners/`, and `input/videos/` in a loop:
- `input/listings/` -> Creates `output/listings/<product_slug>_<timestamp>/`, copies raw input as
  `00_original.<ext>`, generates 5 standalone 1:1 WebP listing images (`01_nobg_cutout.webp` via
  studio isolation + `rembg`, `02_front_staged_room.webp`, `03_angle_45deg_depth.webp`,
  `04_macro_craft_detail.webp`, `05_lifestyle_scale.webp`, capped at 1200px, quality=82, method=6),
  writes Core Product Details to `product_details.md` & `product_details.json`, and prints
  `[PASS]`/`[FAIL]` verification with KB sizes.
- `input/banners/`  -> Batches all newly dropped images together into one 16:9 hero banner WebP
  (1600x900px, quality=82, method=6) saved to `output/banners/banner_<timestamp>.webp`.
- `input/videos/`   -> Ensures listing views exist for the product (generating them first if missing),
  then renders a 6-second 16:9 (1920x1080, 30fps) local MP4 showcase via MoviePy saved to
  `output/videos/<product_name>.mp4` (never uses paid cloud video models).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import io
import json
import math
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from google import genai
from google.genai import types
from moviepy import VideoClip, concatenate_videoclips, vfx
from PIL import Image, ImageOps

try:
    from rembg import remove as rembg_remove
except ImportError:
    rembg_remove = None

BASE_DIR = Path(__file__).resolve().parent.parent
INPUT_LISTINGS_DIR = BASE_DIR / "input" / "listings"
INPUT_BANNERS_DIR = BASE_DIR / "input" / "banners"
INPUT_VIDEOS_DIR = BASE_DIR / "input" / "videos"
OUTPUT_LISTINGS_DIR = BASE_DIR / "output" / "listings"
OUTPUT_BANNERS_DIR = BASE_DIR / "output" / "banners"
OUTPUT_VIDEOS_DIR = BASE_DIR / "output" / "videos"
STATE_FILE = BASE_DIR / "scripts" / ".studio_state.json"

IMAGE_MODEL = "gemini-2.5-flash-image"
VISION_CLASSIFIER_MODEL = "gemini-2.5-flash"

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
POLL_INTERVAL_SECONDS = 2.0
FILE_STABILITY_SECONDS = 1.0
BANNER_BATCH_SETTLE_SECONDS = 2.5

VIDEO_WIDTH = 1920
VIDEO_HEIGHT = 1080
VIDEO_FPS = 30
VIDEO_CLIP_DURATION = 1.8
VIDEO_CROSSFADE_DURATION = 0.4  # 4 * 1.8 - 3 * 0.4 = 6.0s exact

LISTING_MAX_EDGE = 1200
BANNER_TARGET_SIZE = (1600, 900)
WEBP_QUALITY = 82
WEBP_METHOD = 6

WEBSITE_CATEGORIES: tuple[str, ...] = (
    "Embroidery Hoops",
    "Resin Jewelry",
    "Resin Frames & Decor",
    "Keychains & Bookmarks",
    "Customized Apparel",
    "Accessories",
)

CATEGORY_GUIDANCE: dict[str, str] = {
    "Embroidery Hoops": (
        "Highlight hand-stitched thread relief, floral bullion stitches, pearl hoop rims, "
        "3D fabric drapes/tassels, and custom embroidered lettering. Stage front-facing shots on "
        "a warm cream wall with soft window sunlight shadows above a wooden console table with a ceramic vase."
    ),
    "Resin Jewelry": (
        "Highlight crystal-clear resin depth, suspended botanicals/pigments/glitter, "
        "cleanly polished edges, metallic bezels, clasps, and delicate specular reflections. "
        "Stage front-facing shots on sculptural travertine stone or warm linen."
    ),
    "Resin Frames & Decor": (
        "Highlight glossy glass-like resin clarity, preserved florals/gold flakes, beveled edges, "
        "and custom keepsake text. Stage front-facing shots on a sunlit wooden shelf or travertine plinth."
    ),
    "Keychains & Bookmarks": (
        "Highlight compact edges, metallic keyring/tassel hardware, glossy surface finish, and "
        "crisp embedded details. Stage front-facing shots on warm travertine stone or textured desk linen."
    ),
    "Customized Apparel": (
        "Highlight natural fabric drape, garment silhouette, neat seams, custom embroidery or print "
        "details, and authentic textile grain. Stage front-facing shots on a minimalist studio rack or model."
    ),
    "Accessories": (
        "Highlight craftsmanship details, fabric/bead grain, metal clasps or hair clips, stitching, "
        "and refined satin or polished finishes. Stage front-facing shots on warm travertine stone or vanity linen."
    ),
}

LISTING_SHOT_SPECS: list[tuple[str, str]] = [
    (
        "01_nobg_cutout.webp",
        "Pure isolated product cutout centered neatly in a 1:1 square frame on a solid flat "
        "#FFFFFF pure white background with NO props, NO shadow clutter, NO packaging cards, "
        "NO boxes, and crisp silhouette edges. Even shadowless commercial lighting so the item "
        "can be cleanly cut out with 100% preserved details. Single standalone 1:1 image ONLY "
        "(never a 2x2 grid or collage).",
    ),
    (
        "02_front_staged_room.webp",
        "Straight-on front-facing e-commerce hero photograph placing the exact product naturally "
        "in an aesthetic real-world styled setting matched to its category (e.g. embroidery hoop "
        "hanging on a warm cream wall with soft window sunlight shadows above a wooden console "
        "table with a ceramic vase; jewelry/accessories on travertine stone; apparel on a clean "
        "studio rack). Zero added text or watermarks, single standalone 1:1 image ONLY.",
    ),
    (
        "03_angle_45deg_depth.webp",
        "45-degree three-quarter side angle studio photograph against a complementary minimalist "
        "warm-neutral studio backdrop, clearly revealing 3D layers, fabric/resin thickness, "
        "beveled pearl rims, hanging tassels, or clasps/hardware. Soft directional studio lighting, "
        "zero text, single standalone 1:1 image ONLY.",
    ),
    (
        "04_macro_craft_detail.webp",
        "Extreme close-up macro craftsmanship photograph focusing tightly on hand-stitched "
        "embroidery threads, 3D fabric folds, beadwork, metallic lace, or resin gloss/inclusions "
        "in crisp studio lighting with shallow depth of field. Zero added text or watermarks, "
        "single standalone 1:1 image ONLY.",
    ),
    (
        "05_lifestyle_scale.webp",
        "Wide-angle natural morning daylight lifestyle view showing realistic proportions and how "
        "the exact product looks in everyday home decor or wear, with soft organic shadows and "
        "tasteful surroundings. Zero added text or watermarks, single standalone 1:1 image ONLY.",
    ),
]

VIDEO_ANGLE_CANDIDATES: list[str] = [
    "02_front_staged_room.webp",
    "03_angle_45deg_depth.webp",
    "04_macro_craft_detail.webp",
    "05_lifestyle_scale.webp",
]

VIDEO_ANGLE_PNG_CANDIDATES: list[str] = [
    "02_front_staged_room.png",
    "03_angle_45deg_depth.png",
    "04_macro_craft_detail.png",
    "05_lifestyle_scale.png",
]

LEGACY_VIDEO_ANGLES: list[str] = [
    "01_front_hero.png",
    "02_side_45deg.png",
    "03_macro_detail.png",
    "04_lifestyle_use.png",
]

GENERIC_STEM_RE = re.compile(
    r"^(img|pxl|dsc|dcim|photo|pic|image|media|screenshot|whatsapp|snap|untitled|file)[_\-\s0-9a-f]*$"
    r"|^[0-9_\-\s]+$",
    re.IGNORECASE,
)


def ensure_directories() -> None:
    """Create all expected workspace input and output directories if missing."""
    for folder in (
        INPUT_LISTINGS_DIR,
        INPUT_BANNERS_DIR,
        INPUT_VIDEOS_DIR,
        OUTPUT_LISTINGS_DIR,
        OUTPUT_BANNERS_DIR,
        OUTPUT_VIDEOS_DIR,
    ):
        folder.mkdir(parents=True, exist_ok=True)


def sanitize_slug(name: str) -> str:
    """Convert a string into a clean lowercase snake_case folder/file slug."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
    return slug or f"product_{int(time.time())}"


def _display_path(path: Path) -> str:
    """Format `path` relative to BASE_DIR when inside the workspace, else absolute."""
    try:
        return str(path.relative_to(BASE_DIR))
    except ValueError:
        return str(path)


def is_generic_filename(stem: str) -> bool:
    """Return True if a filename stem looks like a camera/chat auto-generated name."""
    return bool(GENERIC_STEM_RE.match(stem.strip()))


def resolve_listing_output_dir(
    base_slug: str,
    always_timestamp: bool = True,
) -> tuple[str, Path]:
    """Resolve `output/listings/<product_slug>_<timestamp>/` cleanly without overwrites."""
    clean_slug = sanitize_slug(base_slug)
    if not always_timestamp:
        candidate = OUTPUT_LISTINGS_DIR / clean_slug
        if candidate.exists():
            return clean_slug, candidate
        matches = sorted(
            OUTPUT_LISTINGS_DIR.glob(f"{clean_slug}_*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for match in matches:
            if match.is_dir():
                return match.name, match

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stamped_slug = f"{clean_slug}_{timestamp}"
    stamped_dir = OUTPUT_LISTINGS_DIR / stamped_slug
    counter = 1
    while stamped_dir.exists():
        stamped_slug = f"{clean_slug}_{timestamp}_{counter}"
        stamped_dir = OUTPUT_LISTINGS_DIR / stamped_slug
        counter += 1
    return stamped_slug, stamped_dir


def load_state() -> dict[str, str]:
    """Load processed file fingerprints keyed by workspace-relative path."""
    if not STATE_FILE.exists():
        return {}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict[str, str]) -> None:
    """Persist processed file fingerprints safely."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def file_fingerprint(path: Path) -> str:
    """Return a stable fingerprint string combining mtime_ns and byte size."""
    stat = path.stat()
    return f"{stat.mtime_ns}:{stat.st_size}"


def wait_until_stable(path: Path) -> bool:
    """Wait briefly to ensure a newly dropped file has finished writing."""
    try:
        first_size = path.stat().st_size
        time.sleep(FILE_STABILITY_SECONDS)
        second_size = path.stat().st_size
        return first_size > 0 and first_size == second_size
    except OSError:
        return False


def list_unprocessed_images(folder: Path, state: dict[str, str]) -> list[Path]:
    """Return sorted image files in `folder` that are new or modified since last run."""
    if not folder.exists():
        return []
    candidates: list[Path] = []
    for entry in sorted(folder.iterdir()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        rel_key = str(entry.relative_to(BASE_DIR))
        try:
            fp = file_fingerprint(entry)
        except OSError:
            continue
        if state.get(rel_key) != fp:
            candidates.append(entry)
    return candidates


def load_image_png_bytes(path: Path) -> bytes:
    """Open an input image, normalize EXIF orientation, and encode as PNG bytes."""
    with Image.open(path) as img:
        normalized = ImageOps.exif_transpose(img)
        if normalized.mode not in ("RGB", "RGBA"):
            normalized = normalized.convert("RGBA" if "A" in normalized.getbands() else "RGB")
        buf = io.BytesIO()
        normalized.save(buf, format="PNG")
        return buf.getvalue()


def extract_first_image(response: types.GenerateContentResponse) -> Image.Image:
    """Extract the first generated image from a Gemini response as a Pillow Image."""
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data and getattr(inline_data, "data", None):
                img = Image.open(io.BytesIO(inline_data.data))
                img.load()
                return img
    raise RuntimeError("No image bytes returned in Gemini response.")


def create_transparent_cutout(img: Image.Image) -> Image.Image:
    """Remove solid/backdrop pixels cleanly via `rembg` with white-threshold fallback."""
    normalized = ImageOps.exif_transpose(img).convert("RGBA")
    if rembg_remove is not None:
        try:
            cutout = rembg_remove(normalized)
            if isinstance(cutout, Image.Image):
                return cutout.convert("RGBA")
        except Exception as exc:
            print(f"  [warn] rembg cutout fallback to chroma alpha ({exc})")

    # Fallback: soften pure/near-white studio backdrop to transparent alpha.
    arr = np.asarray(normalized, dtype=np.uint8).copy()
    rgb = arr[:, :, :3].astype(np.int16)
    white_dist = np.max(255 - rgb, axis=2)
    alpha = np.where(white_dist <= 10, 0, np.where(white_dist <= 22, (white_dist - 10) * 21, 255))
    arr[:, :, 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def save_optimized_webp(
    img: Image.Image,
    dest_path: Path,
    *,
    max_edge: int | None = LISTING_MAX_EDGE,
    exact_size: tuple[int, int] | None = None,
    preserve_alpha: bool = False,
) -> Path:
    """Resize and save an image as stripped, web-optimized WebP (`quality=82`, `method=6`)."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    normalized = ImageOps.exif_transpose(img)

    if preserve_alpha:
        work = normalized.convert("RGBA")
    elif "A" in normalized.getbands():
        white_bg = Image.new("RGBA", normalized.size, (255, 255, 255, 255))
        work = Image.alpha_composite(white_bg, normalized.convert("RGBA")).convert("RGB")
    else:
        work = normalized.convert("RGB")

    if exact_size is not None:
        work = ImageOps.fit(work, exact_size, method=Image.Resampling.LANCZOS)
    elif max_edge is not None and max(work.size) > max_edge:
        w, h = work.size
        scale = max_edge / max(w, h)
        work = work.resize(
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            Image.Resampling.LANCZOS,
        )

    work.save(
        dest_path,
        format="WEBP",
        quality=WEBP_QUALITY,
        method=WEBP_METHOD,
        exif=b"",
    )
    return dest_path


def cutout_file_to_image(src_path: Path, dst_path: Path) -> Path:
    """Remove background via `rembg` and save transparent RGBA output (WebP or PNG)."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        cutout = create_transparent_cutout(img)
        if dst_path.suffix.lower() == ".webp":
            return save_optimized_webp(
                cutout,
                dst_path,
                max_edge=LISTING_MAX_EDGE,
                preserve_alpha=True,
            )
        cutout.save(dst_path, format="PNG")
    return dst_path


def optimize_listing_folder_to_webp(folder: Path) -> list[tuple[str, float]]:
    """Compress all listing PNG/JPG angle images in `folder` to `<=1200px` `.webp` (`q=82`)."""
    results: list[tuple[str, float]] = []
    for entry in sorted(folder.iterdir()):
        if not entry.is_file() or entry.name.startswith("00_original"):
            continue
        if entry.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            continue
        dst = entry.with_suffix(".webp")
        with Image.open(entry) as img:
            has_alpha = "A" in img.getbands()
            save_optimized_webp(
                img,
                dst,
                max_edge=LISTING_MAX_EDGE,
                preserve_alpha=has_alpha,
            )
        kb = dst.stat().st_size / 1024.0
        results.append((dst.name, kb))
        print(f"  [webp] {dst.name} ({kb:.1f} KB)")
    return results


def _normalize_category(raw_category: str) -> str:
    """Map model output strictly into one of the six website categories."""
    cleaned = (raw_category or "").strip().lower()
    for category in WEBSITE_CATEGORIES:
        if category.lower() == cleaned:
            return category
    if "hoop" in cleaned or "embroider" in cleaned:
        return "Embroidery Hoops"
    if "jewelry" in cleaned or "jewellery" in cleaned or "earring" in cleaned or "rakhi" in cleaned:
        return "Resin Jewelry"
    if "frame" in cleaned or "decor" in cleaned or "resin" in cleaned:
        return "Resin Frames & Decor"
    if "keychain" in cleaned or "bookmark" in cleaned:
        return "Keychains & Bookmarks"
    if "apparel" in cleaned or "cloth" in cleaned or "shirt" in cleaned or "dress" in cleaned:
        return "Customized Apparel"
    return "Accessories"


def _clamp_short_highlight(text: str, limit: int = 139) -> str:
    """Ensure `short_craft_highlight` stays single-line and strictly under 140 characters."""
    single_line = " ".join((text or "").split())
    if len(single_line) <= limit:
        return single_line
    trimmed = single_line[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{trimmed}…"


def _default_product_metadata(slug: str) -> dict[str, Any]:
    """Build safe fallback Core Product Details when vision JSON analysis is unavailable."""
    readable = slug.replace("_", " ").title()
    return {
        "product_slug": slug,
        "product_title": f"Handcrafted {readable} Keepsake",
        "category": "Accessories",
        "short_craft_highlight": _clamp_short_highlight(
            f"Handmade {readable.lower()} crafted with fine artisan detail and customizable gifting charm."
        ),
        "full_artisan_description": (
            f"Bring home timeless handmade artistry with this custom-crafted {readable.lower()}. "
            "Thoughtfully made by hand using carefully selected artisan materials and clean studio-grade "
            "finishing, every detail is designed to stand out in person and on display. Whether styled "
            "as an everyday accent or gifted for a milestone celebration, it offers lasting keepsake appeal."
        ),
        "social_caption": (
            f"Handcrafted {readable} — made with intricate artisan detail and bespoke gifting charm. "
            "#HandmadeCraft #ArtisanStudio #CustomGift #ShopHandmade #BoutiqueFinds"
        ),
    }


def analyze_product_details(
    client: genai.Client,
    image_bytes: bytes,
    fallback_stem: str,
) -> dict[str, Any]:
    """Analyze the product image once and return exact website Core Product Details."""
    fallback_slug = sanitize_slug(fallback_stem)
    prompt = (
        "Analyze the main handmade product in this photo for an artisan e-commerce admin panel "
        "(ignore any shipping box, packaging cards, or background leaves/props). Return strictly valid "
        "JSON with these exact keys:\n"
        "- product_slug: concise lowercase snake_case slug (2 to 5 words, e.g. 'rose_resin_earrings')\n"
        "- product_title: SEO-friendly artisan product title\n"
        "- category: EXACTLY ONE of 'Embroidery Hoops', 'Resin Jewelry', 'Resin Frames & Decor', "
        "'Keychains & Bookmarks', 'Customized Apparel', or 'Accessories'\n"
        "- short_craft_highlight: single-line punchy summary under 140 characters highlighting key "
        "handmade materials, customization options, and standout craft features\n"
        "- full_artisan_description: rich, warm 3 to 4 sentence storytelling product description "
        "highlighting bespoke customization, handmade detailing, materials, and gifting appeal\n"
        "- social_caption: ready-to-post Instagram caption with 5 to 8 relevant hashtags"
    )
    schema = {
        "type": "object",
        "properties": {
            "product_slug": {"type": "string"},
            "product_title": {"type": "string"},
            "category": {"type": "string"},
            "short_craft_highlight": {"type": "string"},
            "full_artisan_description": {"type": "string"},
            "social_caption": {"type": "string"},
        },
        "required": [
            "product_slug",
            "product_title",
            "category",
            "short_craft_highlight",
            "full_artisan_description",
            "social_caption",
        ],
    }

    try:
        response = client.models.generate_content(
            model=VISION_CLASSIFIER_MODEL,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                prompt,
            ],
            config=types.GenerateContentConfig(
                temperature=0.2,
                response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
        parsed = json.loads(response.text or "{}")
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object.")
    except Exception as exc:
        print(f"  [warn] Product analysis fallback ({exc})")
        return _default_product_metadata(fallback_slug)

    defaults = _default_product_metadata(fallback_slug)
    detected_slug = sanitize_slug(str(parsed.get("product_slug") or fallback_slug))
    return {
        "product_slug": detected_slug,
        "product_title": str(parsed.get("product_title") or defaults["product_title"]).strip(),
        "category": _normalize_category(str(parsed.get("category") or "")),
        "short_craft_highlight": _clamp_short_highlight(
            str(parsed.get("short_craft_highlight") or defaults["short_craft_highlight"])
        ),
        "full_artisan_description": str(
            parsed.get("full_artisan_description") or defaults["full_artisan_description"]
        ).strip(),
        "social_caption": str(parsed.get("social_caption") or defaults["social_caption"]).strip(),
    }


def write_product_details_files(
    out_dir: Path,
    details: dict[str, Any],
    original_filename: str,
) -> tuple[Path, Path]:
    """Write Core Product Details to `product_details.json` and `product_details.md`."""
    images_manifest = {
        "00_original": original_filename,
        "01_nobg_cutout": "01_nobg_cutout.webp",
        "02_front_staged_room": "02_front_staged_room.webp",
        "03_angle_45deg_depth": "03_angle_45deg_depth.webp",
        "04_macro_craft_detail": "04_macro_craft_detail.webp",
        "05_lifestyle_scale": "05_lifestyle_scale.webp",
    }

    payload = {
        "product_title": details["product_title"],
        "category": details["category"],
        "short_craft_highlight": details["short_craft_highlight"],
        "full_artisan_description": details["full_artisan_description"],
        "social_caption": details["social_caption"],
        "images": images_manifest,
    }

    json_path = out_dir / "product_details.json"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    md_content = (
        f"# {details['product_title']}\n\n"
        f"**Category:** {details['category']}  \n"
        f"**Short Craft Highlight:** {details['short_craft_highlight']}\n\n"
        f"## Full Artisan Description\n"
        f"{details['full_artisan_description']}\n\n"
        f"## Social Media Caption\n"
        f"{details['social_caption']}\n\n"
        f"## Images\n"
        f"- Original Backup: `{images_manifest['00_original']}`\n"
        f"- No-Background Cutout: `{images_manifest['01_nobg_cutout']}`\n"
        f"- Front-Facing Staged Background: `{images_manifest['02_front_staged_room']}`\n"
        f"- 45-Degree Side Depth Angle: `{images_manifest['03_angle_45deg_depth']}`\n"
        f"- Extreme Macro Craft Detail: `{images_manifest['04_macro_craft_detail']}`\n"
        f"- Lifestyle Scale & Context: `{images_manifest['05_lifestyle_scale']}`\n"
    )
    md_path = out_dir / "product_details.md"
    md_path.write_text(md_content, encoding="utf-8")
    return md_path, json_path


def verify_listing_bundle(out_dir: Path) -> bool:
    """Verify all 5 WebP images and `product_details.json` exist and print KB status."""
    required_images = [
        "01_nobg_cutout.webp",
        "02_front_staged_room.webp",
        "03_angle_45deg_depth.webp",
        "04_macro_craft_detail.webp",
        "05_lifestyle_scale.webp",
    ]
    all_ok = True
    print(f"[Work Completion Status] {_display_path(out_dir)}/")
    for fname in required_images:
        target = out_dir / fname
        exists = target.is_file() and target.stat().st_size > 0
        if exists:
            kb = int(round(target.stat().st_size / 1024.0))
            print(f"  {fname} ({kb} KB) — [PASS]")
        else:
            all_ok = False
            print(f"  {fname} (0 KB) — [FAIL]")

    json_target = out_dir / "product_details.json"
    json_ok = json_target.is_file() and json_target.stat().st_size > 0
    if not json_ok:
        all_ok = False
    print(f"  product_details.json — [{'PASS' if json_ok else 'FAIL'}]")
    return all_ok


def _find_existing_original(out_dir: Path) -> str | None:
    """Return existing `00_original.<ext>` filename inside `out_dir` if present."""
    for entry in sorted(out_dir.glob("00_original.*")):
        if entry.is_file():
            return entry.name
    return None


def _copy_original_image(image_path: Path, out_dir: Path) -> str:
    """Copy raw input image into `out_dir` as `00_original.<ext>` and return its filename."""
    existing = _find_existing_original(out_dir)
    if existing:
        return existing
    ext = image_path.suffix.lower() or ".jpg"
    dest = out_dir / f"00_original{ext}"
    shutil.copy2(image_path, dest)
    print(f"  [saved] {_display_path(dest)}")
    return dest.name


def ensure_listing_bundle(
    client_factory: Callable[[], genai.Client],
    image_path: Path,
    always_timestamp: bool = True,
) -> tuple[str, Path, dict[str, Any]]:
    """Ensure `00_original`, 5 standalone 1:1 PNGs, and `product_details.{md,json}` exist."""
    stem_slug = sanitize_slug(image_path.stem)

    # Fast path for Mode 3 when an existing listing folder already holds usable angle images.
    if not always_timestamp:
        _, existing_dir = resolve_listing_output_dir(stem_slug, always_timestamp=False)
        if existing_dir.exists():
            angle_names = VIDEO_ANGLE_CANDIDATES
            if not all((existing_dir / n).exists() for n in angle_names):
                angle_names = VIDEO_ANGLE_PNG_CANDIDATES
            if not all((existing_dir / n).exists() for n in angle_names):
                angle_names = LEGACY_VIDEO_ANGLES
            json_path = existing_dir / "product_details.json"
            if all((existing_dir / n).exists() for n in angle_names) and json_path.exists():
                print(f"[Mode 1: Listing] Reusing existing bundle in '{_display_path(existing_dir)}/'")
                details = json.loads(json_path.read_text(encoding="utf-8"))
                return existing_dir.name, existing_dir, details

    client = client_factory()
    image_bytes = load_image_png_bytes(image_path)
    details = analyze_product_details(client, image_bytes, image_path.stem)

    desired_slug = details["product_slug"] if is_generic_filename(image_path.stem) else stem_slug
    folder_slug, out_dir = resolve_listing_output_dir(desired_slug, always_timestamp=always_timestamp)
    out_dir.mkdir(parents=True, exist_ok=True)

    category = details["category"]
    category_note = CATEGORY_GUIDANCE.get(category, CATEGORY_GUIDANCE["Accessories"])
    print(f"[Mode 1: Listing] {image_path.name} -> category='{category}', output='{_display_path(out_dir)}'")

    original_filename = _copy_original_image(image_path, out_dir)
    expected_paths = [out_dir / filename for filename, _ in LISTING_SHOT_SPECS]
    missing_specs = [
        (filename, shot_instruction)
        for (filename, shot_instruction), path in zip(LISTING_SHOT_SPECS, expected_paths)
        if not path.exists()
    ]

    if missing_specs:
        image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/png")
        for filename, shot_instruction in missing_specs:
            prompt = (
                f"Product Category: {category}. {category_note}\n"
                "Strictly preserve the exact shape, proportions, colors, patterns, engravings/lettering, "
                "and material details of the product shown in the reference image.\n"
                f"Shot Requirement: {shot_instruction}"
            )
            response = client.models.generate_content(
                model=IMAGE_MODEL,
                contents=[image_part, prompt],
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="1:1"),
                ),
            )
            generated_img = extract_first_image(response)
            is_cutout = filename == "01_nobg_cutout.webp"
            if is_cutout:
                generated_img = create_transparent_cutout(generated_img)
            dest_path = out_dir / filename
            save_optimized_webp(
                generated_img,
                dest_path,
                max_edge=LISTING_MAX_EDGE,
                preserve_alpha=is_cutout,
            )
            kb = int(round(dest_path.stat().st_size / 1024.0))
            print(f"  [saved] {_display_path(dest_path)} ({kb} KB)")

    md_path, json_path = write_product_details_files(out_dir, details, original_filename)
    print(f"  [saved] {_display_path(md_path)}")
    print(f"  [saved] {_display_path(json_path)}")
    verify_listing_bundle(out_dir)

    return folder_slug, out_dir, details


def generate_listing_set(client: genai.Client, image_path: Path) -> Path:
    """Create a unique listing bundle (`00_original`, 5 PNG views, `product_details.{md,json}`)."""
    _, out_dir, _ = ensure_listing_bundle(lambda: client, image_path, always_timestamp=True)
    return out_dir


def generate_hero_banner(client: genai.Client, image_paths: Iterable[Path]) -> Path:
    """Batch 1 or more product images into one 1600x900 16:9 WebP hero banner."""
    paths = list(image_paths)
    OUTPUT_BANNERS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_path = OUTPUT_BANNERS_DIR / f"banner_{timestamp}.webp"

    print(f"[Mode 2: Banner] Batching {len(paths)} product(s) -> {dest_path.name}")
    parts: list[object] = []
    for path in paths:
        img_bytes = load_image_png_bytes(path)
        parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/png"))

    prompt = (
        f"Create a single 16:9 widescreen luxury minimalist e-commerce website hero banner "
        f"featuring ALL {len(paths)} provided product(s) arranged harmoniously together on a "
        "sculptural minimalist studio podium (warm travertine stone and matte plaster) "
        "positioned in the right and center-right area of the frame. Leave clean, calm, "
        "uncluttered negative space on the left third of the image for website headline text. "
        "Preserve the exact colors, silhouettes, textures, and proportions of every provided "
        "product. Soft directional studio lighting, subtle architectural shadows, ultra-clean "
        "commercial finish, ZERO text, ZERO watermarks, ZERO gibberish letters."
    )
    parts.append(prompt)

    response = client.models.generate_content(
        model=IMAGE_MODEL,
        contents=parts,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio="16:9"),
        ),
    )
    banner_img = extract_first_image(response)
    save_optimized_webp(
        banner_img,
        dest_path,
        max_edge=None,
        exact_size=BANNER_TARGET_SIZE,
        preserve_alpha=False,
    )
    kb = int(round(dest_path.stat().st_size / 1024.0))
    print(f"  [saved] {_display_path(dest_path)} ({kb} KB)")
    return dest_path


def _prepare_16x9_master(image_path: Path) -> Image.Image:
    """Prepare an oversized 16:9 (2304x1296) studio canvas from a 1:1 listing image."""
    master_w = int(VIDEO_WIDTH * 1.2)   # 2304
    master_h = int(VIDEO_HEIGHT * 1.2)  # 1296

    with Image.open(image_path) as raw:
        normalized = ImageOps.exif_transpose(raw)
        if "A" in normalized.getbands():
            white_bg = Image.new("RGBA", normalized.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white_bg, normalized.convert("RGBA")).convert("RGB")
        else:
            img = normalized.convert("RGB")

    arr = np.asarray(img, dtype=np.float32)
    h, w, _ = arr.shape
    top_bottom = np.concatenate([arr[:24, :, :], arr[-24:, :, :]], axis=0)
    bg_rgb = np.median(top_bottom.reshape(-1, 3), axis=0)
    bg_luma = float(np.mean(bg_rgb))
    bg_std = float(np.std(top_bottom))

    # Pure/near-white studio shots: place cleanly on matching studio canvas with feathered sides.
    if bg_luma >= 245.0 and bg_std <= 12.0:
        bg_tuple = tuple(int(round(c)) for c in bg_rgb)
        canvas = Image.new("RGB", (master_w, master_h), bg_tuple)
        target_side = int(master_h * 0.94)
        tile = img.resize((target_side, target_side), Image.Resampling.LANCZOS).convert("RGBA")

        feather_px = max(24, int(target_side * 0.08))
        alpha_row = np.ones(target_side, dtype=np.float32) * 255.0
        ramp = np.linspace(0.0, 255.0, feather_px, dtype=np.float32)
        alpha_row[:feather_px] = ramp
        alpha_row[-feather_px:] = ramp[::-1]
        alpha_mask = Image.fromarray(np.tile(alpha_row, (target_side, 1)).astype(np.uint8))
        tile.putalpha(alpha_mask)

        offset_x = (master_w - target_side) // 2
        offset_y = (master_h - target_side) // 2
        canvas.paste(tile, (offset_x, offset_y), mask=tile)
        return canvas

    # Staged room, macro, and lifestyle shots: full-bleed 16:9 cover-fill crop centered on frame.
    scale = max(master_w / w, master_h / h)
    resized = img.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)
    rw, rh = resized.size
    left = (rw - master_w) // 2
    top = (rh - master_h) // 2
    return resized.crop((left, top, left + master_w, top + master_h))


def _make_ken_burns_clip(
    image_path: Path,
    duration: float,
    zoom_start: float,
    zoom_end: float,
    pan_start: tuple[float, float],
    pan_end: tuple[float, float],
) -> VideoClip:
    """Create a smooth subpixel-interpolated Ken Burns clip at 1920x1080."""
    master = _prepare_16x9_master(image_path)
    mw, mh = master.size

    def make_frame(t: float) -> np.ndarray:
        progress = min(max(t / duration, 0.0), 1.0)
        eased = 0.5 - 0.5 * math.cos(math.pi * progress)

        zoom = zoom_start + (zoom_end - zoom_start) * eased
        pan_x = pan_start[0] + (pan_end[0] - pan_start[0]) * eased
        pan_y = pan_start[1] + (pan_end[1] - pan_start[1]) * eased

        crop_w = VIDEO_WIDTH / zoom
        crop_h = VIDEO_HEIGHT / zoom
        max_dx = max(0.0, (mw - crop_w) * 0.45)
        max_dy = max(0.0, (mh - crop_h) * 0.45)

        cx = (mw * 0.5) + pan_x * max_dx
        cy = (mh * 0.5) + pan_y * max_dy

        x0 = cx - crop_w * 0.5
        y0 = cy - crop_h * 0.5
        scale_x = crop_w / VIDEO_WIDTH
        scale_y = crop_h / VIDEO_HEIGHT

        frame = master.transform(
            (VIDEO_WIDTH, VIDEO_HEIGHT),
            Image.Transform.AFFINE,
            (scale_x, 0.0, x0, 0.0, scale_y, y0),
            resample=Image.Resampling.BICUBIC,
        )
        return np.asarray(frame)

    return VideoClip(make_frame, duration=duration)


def _resolve_video_angle_paths(listing_dir: Path) -> list[Path]:
    """Select the 4 showcase angles from WebP, PNG, or legacy listing directories."""
    for candidate_group in (VIDEO_ANGLE_CANDIDATES, VIDEO_ANGLE_PNG_CANDIDATES, LEGACY_VIDEO_ANGLES):
        paths = [listing_dir / name for name in candidate_group]
        if all(p.exists() for p in paths):
            return paths
    missing = [listing_dir / name for name in VIDEO_ANGLE_CANDIDATES if not (listing_dir / name).exists()]
    raise FileNotFoundError(
        f"Missing listing angle(s) in '{_display_path(listing_dir)}': "
        + ", ".join(p.name for p in missing)
    )


def render_showcase_video(product_name: str, listing_dir: Path | None = None) -> Path:
    """Render a 6-second 16:9 (1920x1080, 30fps) local MP4 across 4 product angles."""
    OUTPUT_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = OUTPUT_VIDEOS_DIR / f"{product_name}.mp4"

    if listing_dir is None:
        _, listing_dir = resolve_listing_output_dir(product_name, always_timestamp=False)
    angle_paths = _resolve_video_angle_paths(listing_dir)

    motion_presets = [
        (1.00, 1.09, (-0.18, 0.00), (0.08, 0.00)),
        (1.01, 1.10, (0.15, 0.10), (-0.10, -0.06)),
        (1.02, 1.14, (-0.12, 0.04), (0.16, -0.04)),
        (1.12, 1.02, (0.10, -0.08), (-0.06, 0.06)),
    ]

    print(
        f"[Mode 3: Local Video] Rendering 6s 16:9 (1920x1080 @ {VIDEO_FPS}fps) -> "
        f"{_display_path(dest_path)}"
    )
    clips = []
    for idx, (path, (z0, z1, p0, p1)) in enumerate(zip(angle_paths, motion_presets)):
        clip = _make_ken_burns_clip(
            path,
            duration=VIDEO_CLIP_DURATION,
            zoom_start=z0,
            zoom_end=z1,
            pan_start=p0,
            pan_end=p1,
        )
        if idx > 0:
            clip = clip.with_effects([vfx.CrossFadeIn(VIDEO_CROSSFADE_DURATION)])
        clips.append(clip)

    final_clip = concatenate_videoclips(
        clips,
        method="compose",
        padding=-VIDEO_CROSSFADE_DURATION,
    )
    try:
        final_clip.write_videofile(
            str(dest_path),
            fps=VIDEO_FPS,
            codec="libx264",
            audio=False,
            preset="medium",
            ffmpeg_params=["-pix_fmt", "yuv420p", "-movflags", "+faststart"],
            logger=None,
        )
    finally:
        final_clip.close()
        for c in clips:
            c.close()

    print(f"  [saved] {_display_path(dest_path)}")
    return dest_path


def generate_product_video(client_factory: Callable[[], genai.Client], image_path: Path) -> Path:
    """Ensure listing views exist for `image_path` and render the local 6s 16:9 MP4."""
    folder_slug, listing_dir, _ = ensure_listing_bundle(
        client_factory,
        image_path,
        always_timestamp=False,
    )
    return render_showcase_video(folder_slug, listing_dir=listing_dir)


def process_cycle(client_factory: Callable[[], genai.Client], state: dict[str, str]) -> bool:
    """Run one scan-and-process pass across listings, banners, and videos."""
    did_work = False

    # Mode 1: Listings (dedicated folder with 00_original, 5 shots, and product_details.{md,json})
    for image_path in list_unprocessed_images(INPUT_LISTINGS_DIR, state):
        if not wait_until_stable(image_path):
            continue
        rel_key = str(image_path.relative_to(BASE_DIR))
        try:
            generate_listing_set(client_factory(), image_path)
            state[rel_key] = file_fingerprint(image_path)
            save_state(state)
            did_work = True
        except Exception as exc:
            print(f"  [error] Listing failed for {image_path.name}: {exc}")

    # Mode 2: Banners (batch all newly dropped images together)
    banner_candidates = list_unprocessed_images(INPUT_BANNERS_DIR, state)
    if banner_candidates:
        time.sleep(BANNER_BATCH_SETTLE_SECONDS)
        banner_batch = [
            p for p in list_unprocessed_images(INPUT_BANNERS_DIR, state) if wait_until_stable(p)
        ]
        if banner_batch:
            try:
                generate_hero_banner(client_factory(), banner_batch)
                for p in banner_batch:
                    state[str(p.relative_to(BASE_DIR))] = file_fingerprint(p)
                save_state(state)
                did_work = True
            except Exception as exc:
                print(f"  [error] Banner batch failed: {exc}")

    # Mode 3: Videos (6s 16:9 local MoviePy MP4 across the listing angles)
    for image_path in list_unprocessed_images(INPUT_VIDEOS_DIR, state):
        if not wait_until_stable(image_path):
            continue
        rel_key = str(image_path.relative_to(BASE_DIR))
        try:
            generate_product_video(client_factory, image_path)
            state[rel_key] = file_fingerprint(image_path)
            save_state(state)
            did_work = True
        except Exception as exc:
            print(f"  [error] Video failed for {image_path.name}: {exc}")

    return did_work


def build_client() -> genai.Client:
    """Initialize the Google GenAI client using GEMINI_API_KEY or GOOGLE_API_KEY."""
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise EnvironmentError(
            "Missing API key. Set GEMINI_API_KEY (or GOOGLE_API_KEY) before generating new images."
        )
    return genai.Client()


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-Prompt E-Commerce Product Studio Engine")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process any currently pending input files once and exit.",
    )
    parser.add_argument(
        "--render-video",
        metavar="PRODUCT_NAME",
        help="Render a 6s 16:9 local showcase MP4 directly from existing output/listings/<PRODUCT_NAME>/ shots.",
    )
    parser.add_argument(
        "--cutout",
        nargs=2,
        metavar=("SRC", "DST"),
        help="Remove background cleanly using rembg and save transparent WebP/PNG to DST.",
    )
    parser.add_argument(
        "--optimize-folder",
        metavar="FOLDER",
        help="Compress existing listing PNG/JPG images inside FOLDER to <=1200px WebP (q=82).",
    )
    args = parser.parse_args()

    ensure_directories()

    if args.cutout:
        out = cutout_file_to_image(Path(args.cutout[0]), Path(args.cutout[1]))
        kb = int(round(out.stat().st_size / 1024.0))
        print(f"[saved] {_display_path(out)} ({kb} KB)")
        return 0

    if args.optimize_folder:
        optimize_listing_folder_to_webp(Path(args.optimize_folder))
        return 0

    if args.render_video:
        render_showcase_video(sanitize_slug(args.render_video))
        return 0

    client_cache: list[genai.Client] = []

    def get_client() -> genai.Client:
        if not client_cache:
            client_cache.append(build_client())
        return client_cache[0]

    state = load_state()
    print("E-Commerce Product Studio Engine started.")
    print(f"  Watching: {INPUT_LISTINGS_DIR.relative_to(BASE_DIR)}/")
    print(f"            {INPUT_BANNERS_DIR.relative_to(BASE_DIR)}/")
    print(f"            {INPUT_VIDEOS_DIR.relative_to(BASE_DIR)}/")

    if args.once:
        process_cycle(get_client, state)
        return 0

    try:
        while True:
            process_cycle(get_client, state)
            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("\nStudio Engine stopped.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
