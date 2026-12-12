#!/usr/bin/env python3
"""
Zero-Prompt E-Commerce Product Studio Engine.

Watches `input/listings/`, `input/banners/`, and `input/videos/` in a loop:
- `input/listings/` -> Creates a dedicated non-overwriting folder `output/listings/<product_slug>/`,
  copies raw input as `00_original.<ext>`, generates 4 standalone 1:1 PNG listing images via
  `gemini-2.5-flash-image`, and writes website-ready `product_details.md` & `product_details.json`.
- `input/banners/`  -> Batches all newly dropped images together into one 16:9 hero banner PNG
  saved to `output/banners/banner_<timestamp>.png`.
- `input/videos/`   -> Ensures all 4 listing views exist for the product (generating them first
  if missing), then renders a 6-second 16:9 (1920x1080, 30fps) local MP4 showcase via MoviePy
  saved to `output/videos/<product_name>.mp4` (never uses paid cloud video models).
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

CATEGORY_GUIDANCE: dict[str, str] = {
    "Handmade Resin Jewelry": (
        "Highlight crystal-clear resin depth, suspended botanicals/pigments/glitter, "
        "cleanly polished edges, metallic bezels, clasps, and delicate specular reflections."
    ),
    "Embroidery Decor": (
        "Highlight individual thread relief, stitching density, fabric weave, hoop or "
        "backing construction, and warm tactile surface quality."
    ),
    "Apparel": (
        "Highlight natural fabric drape, garment silhouette, neat seams, collar/cuff "
        "construction, and authentic textile grain."
    ),
    "Accessories": (
        "Highlight craftsmanship details, material grain, hardware clasps, stitching, "
        "and polished metallic or tactile finishes."
    ),
    "Watches/Accessories": (
        "Highlight sharp dial typography and hands, brushed and polished metal finishes, "
        "bezel reflections, strap grain, crown, and buckle hardware."
    ),
    "General": (
        "Highlight clean commercial studio lighting, accurate geometry, true colors, "
        "and authentic surface finish."
    ),
}

LISTING_SHOT_SPECS: list[tuple[str, str]] = [
    (
        "01_front_hero.png",
        "Straight-on eye-level front hero product photograph centered cleanly in a 1:1 square "
        "frame on a pure solid #FFFFFF white background, with a subtle, realistic soft studio "
        "contact shadow directly beneath the product. Even commercial softbox lighting, crisp "
        "edges, zero props, zero text, single standalone product shot (never a grid or collage).",
    ),
    (
        "02_side_45deg.png",
        "45-degree three-quarter angled studio photograph of the exact same product on a clean "
        "pure white studio surface, clearly revealing side depth, thickness, bevels, edges, "
        "backing, and fasteners or hardware. Single standalone 1:1 photograph, zero text, "
        "never a grid or collage.",
    ),
    (
        "03_macro_detail.png",
        "Extreme close-up macro studio photograph focusing tightly on the most intricate "
        "surface craftsmanship of the exact same product—showing fine texture, stitching, "
        "resin clarity, weave, engraving, or material finish—with shallow depth of field and "
        "crisp micro-contrast. Single standalone 1:1 photograph, zero text, never a collage.",
    ),
    (
        "04_lifestyle_use.png",
        "Natural daylight lifestyle and in-use e-commerce photograph featuring the exact same "
        "product in a tasteful, authentic real-world setting that clearly demonstrates realistic "
        "scale and proportions. Soft natural window light, editorial depth of field, zero text "
        "or watermarks, single standalone 1:1 photograph (never a grid or collage).",
    ),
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


def resolve_listing_output_dir(base_slug: str, create_unique: bool) -> tuple[str, Path]:
    """Resolve `output/listings/<product_slug>/`, avoiding overwrites when `create_unique` is True."""
    clean_slug = sanitize_slug(base_slug)
    candidate = OUTPUT_LISTINGS_DIR / clean_slug
    if not create_unique or not candidate.exists():
        return clean_slug, candidate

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


def _normalize_category(raw_category: str) -> str:
    """Map model output into one of the studio's canonical category labels."""
    cleaned = (raw_category or "").strip().lower()
    if "resin" in cleaned:
        return "Handmade Resin Jewelry"
    if "embroider" in cleaned or "decor" in cleaned:
        return "Embroidery Decor"
    if "watch" in cleaned:
        return "Watches/Accessories"
    if "accessor" in cleaned:
        return "Accessories"
    if "apparel" in cleaned or "cloth" in cleaned or "garment" in cleaned:
        return "Apparel"
    for category in CATEGORY_GUIDANCE:
        if category.lower() in cleaned:
            return category
    return "General"


def _default_product_metadata(slug: str) -> dict[str, Any]:
    """Build safe fallback metadata when structured vision analysis is unavailable."""
    readable = slug.replace("_", " ").title()
    return {
        "product_slug": slug,
        "product_title": f"Handcrafted {readable}",
        "category": "General",
        "tags": ["handmade", "artisan craft", "boutique gift", "handcrafted", "studio edition"],
        "short_caption": f"Artisan-crafted {readable.lower()} designed with fine detail for everyday elegance and gifting.",
        "full_description": (
            f"Elevate your collection with this thoughtfully handcrafted {readable.lower()}. "
            "Finished with care and clean attention to material detail, it brings timeless charm "
            "for personal styling or memorable gifting."
        ),
        "key_highlights": [
            "Material: Hand-finished artisan materials selected for lasting quality.",
            "Finish: Clean studio-verified surface with refined visual depth.",
            "Craftsmanship: Individually assembled with careful attention to detail.",
            "Care: Store dry away from direct heat, moisture, and harsh chemicals.",
            "Occasion: Ideal for festive celebrations, everyday wear, and thoughtful gifting.",
        ],
        "social_caption": (
            f"Meet our handcrafted {readable} — made with fine detail and timeless studio charm. "
            "Available now in our storefront! #Handmade #ArtisanCraft #GiftIdeas #BoutiqueFinds #SmallBusiness"
        ),
    }


def analyze_product_details(
    client: genai.Client,
    image_bytes: bytes,
    fallback_stem: str,
) -> dict[str, Any]:
    """Analyze the product image once and return structured e-commerce metadata."""
    fallback_slug = sanitize_slug(fallback_stem)
    prompt = (
        "Analyze the main product in this photo for an e-commerce storefront (ignore any paper "
        "packaging card or background props). Return strictly valid JSON with these exact keys:\n"
        "- product_slug: concise lowercase snake_case slug (2 to 5 words, e.g. 'rose_resin_earrings')\n"
        "- product_title: SEO-friendly e-commerce product title\n"
        "- category: EXACTLY ONE of 'Handmade Resin Jewelry', 'Embroidery Decor', 'Apparel', "
        "'Watches/Accessories', 'Accessories', or 'General'\n"
        "- tags: array of 5 to 8 relevant search keywords\n"
        "- short_caption: punchy 1 to 2 line storefront product card summary\n"
        "- full_description: engaging 1-paragraph website description highlighting handmade "
        "craftsmanship, aesthetic appeal, and gifting suitability\n"
        "- key_highlights: array of 4 to 5 concise bullet strings covering Material, Finish, "
        "Craftsmanship, Care Instructions, and Ideal Occasion\n"
        "- social_caption: ready-to-post Instagram/product launch caption including 5-8 hashtags"
    )
    schema = {
        "type": "object",
        "properties": {
            "product_slug": {"type": "string"},
            "product_title": {"type": "string"},
            "category": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "short_caption": {"type": "string"},
            "full_description": {"type": "string"},
            "key_highlights": {"type": "array", "items": {"type": "string"}},
            "social_caption": {"type": "string"},
        },
        "required": [
            "product_slug",
            "product_title",
            "category",
            "tags",
            "short_caption",
            "full_description",
            "key_highlights",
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
    tags = [str(t).strip() for t in (parsed.get("tags") or []) if str(t).strip()][:8]
    highlights = [str(h).strip() for h in (parsed.get("key_highlights") or []) if str(h).strip()][:5]

    return {
        "product_slug": detected_slug,
        "product_title": str(parsed.get("product_title") or defaults["product_title"]).strip(),
        "category": _normalize_category(str(parsed.get("category") or "")),
        "tags": tags if len(tags) >= 5 else defaults["tags"],
        "short_caption": str(parsed.get("short_caption") or defaults["short_caption"]).strip(),
        "full_description": str(parsed.get("full_description") or defaults["full_description"]).strip(),
        "key_highlights": highlights if len(highlights) >= 4 else defaults["key_highlights"],
        "social_caption": str(parsed.get("social_caption") or defaults["social_caption"]).strip(),
    }


def write_product_details_files(
    out_dir: Path,
    product_slug: str,
    details: dict[str, Any],
    original_filename: str,
) -> tuple[Path, Path]:
    """Write `product_details.json` and `product_details.md` inside `out_dir`."""
    image_manifest = {
        "original": original_filename,
        "front_hero": "01_front_hero.png",
        "side_45deg": "02_side_45deg.png",
        "macro_detail": "03_macro_detail.png",
        "lifestyle_use": "04_lifestyle_use.png",
    }

    payload = {
        "product_slug": product_slug,
        "product_title": details["product_title"],
        "category": details["category"],
        "tags": details["tags"],
        "short_caption": details["short_caption"],
        "full_description": details["full_description"],
        "key_highlights": details["key_highlights"],
        "social_caption": details["social_caption"],
        "image_manifest": image_manifest,
    }

    json_path = out_dir / "product_details.json"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    tags_line = ", ".join(f"`{tag}`" for tag in details["tags"])
    bullets_md = "\n".join(f"- {item}" for item in details["key_highlights"])
    md_content = (
        f"# {details['product_title']}\n\n"
        f"**Category:** {details['category']}  \n"
        f"**Tags:** {tags_line}\n\n"
        f"## Short Website Caption\n"
        f"{details['short_caption']}\n\n"
        f"## Full E-Commerce Description\n"
        f"{details['full_description']}\n\n"
        f"## Key Highlights\n"
        f"{bullets_md}\n\n"
        f"## Social Media Caption\n"
        f"{details['social_caption']}\n\n"
        f"## Image Manifest\n"
        f"- Original Photo: `{image_manifest['original']}`\n"
        f"- Front Hero (1:1 `#FFFFFF`): `{image_manifest['front_hero']}`\n"
        f"- 45-Degree Side Angle: `{image_manifest['side_45deg']}`\n"
        f"- Macro Craftsmanship Detail: `{image_manifest['macro_detail']}`\n"
        f"- Natural Daylight Lifestyle: `{image_manifest['lifestyle_use']}`\n"
    )
    md_path = out_dir / "product_details.md"
    md_path.write_text(md_content, encoding="utf-8")
    return md_path, json_path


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
    create_unique: bool = False,
) -> tuple[str, list[Path], dict[str, Any]]:
    """Ensure `00_original`, 4 standalone 1:1 PNGs, and `product_details.{md,json}` exist."""
    stem_slug = sanitize_slug(image_path.stem)
    existing_dir = OUTPUT_LISTINGS_DIR / stem_slug

    # Fast path for Mode 3 when a matching folder already exists with all 4 views + details.
    if not create_unique and existing_dir.exists():
        expected_paths = [existing_dir / filename for filename, _ in LISTING_SHOT_SPECS]
        md_path = existing_dir / "product_details.md"
        json_path = existing_dir / "product_details.json"
        if all(p.exists() for p in expected_paths) and md_path.exists() and json_path.exists():
            print(
                f"[Mode 1: Listing] Reusing existing studio bundle in "
                f"'{existing_dir.relative_to(BASE_DIR)}/'"
            )
            details = json.loads(json_path.read_text(encoding="utf-8"))
            return stem_slug, expected_paths, details

    client = client_factory()
    image_bytes = load_image_png_bytes(image_path)
    details = analyze_product_details(client, image_bytes, image_path.stem)

    desired_slug = details["product_slug"] if is_generic_filename(image_path.stem) else stem_slug
    product_slug, out_dir = resolve_listing_output_dir(desired_slug, create_unique=create_unique)
    out_dir.mkdir(parents=True, exist_ok=True)

    category = details["category"]
    category_note = CATEGORY_GUIDANCE.get(category, CATEGORY_GUIDANCE["General"])
    print(f"[Mode 1: Listing] {image_path.name} -> category='{category}', output='{out_dir}'")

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
                "Strictly preserve the exact shape, proportions, colors, patterns, engravings, "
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
            dest_path = out_dir / filename
            generated_img.save(dest_path, format="PNG")
            print(f"  [saved] {_display_path(dest_path)}")

    md_path, json_path = write_product_details_files(out_dir, product_slug, details, original_filename)
    print(f"  [saved] {_display_path(md_path)}")
    print(f"  [saved] {_display_path(json_path)}")

    return product_slug, expected_paths, details


def generate_listing_set(client: genai.Client, image_path: Path) -> Path:
    """Create a unique listing bundle (`00_original`, 4 PNG views, `product_details.{md,json}`)."""
    product_slug, _, _ = ensure_listing_bundle(lambda: client, image_path, create_unique=True)
    return OUTPUT_LISTINGS_DIR / product_slug


def generate_hero_banner(client: genai.Client, image_paths: Iterable[Path]) -> Path:
    """Batch 1 or more product images into one 16:9 luxury minimalist hero banner PNG."""
    paths = list(image_paths)
    OUTPUT_BANNERS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_path = OUTPUT_BANNERS_DIR / f"banner_{timestamp}.png"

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
    banner_img.save(dest_path, format="PNG")
    print(f"  [saved] {dest_path.relative_to(BASE_DIR)}")
    return dest_path


def _prepare_16x9_master(image_path: Path) -> Image.Image:
    """Prepare an oversized 16:9 (2304x1296) studio canvas from a 1:1 listing image."""
    master_w = int(VIDEO_WIDTH * 1.2)   # 2304
    master_h = int(VIDEO_HEIGHT * 1.2)  # 1296

    with Image.open(image_path) as raw:
        img = ImageOps.exif_transpose(raw).convert("RGB")

    arr = np.asarray(img, dtype=np.float32)
    h, w, _ = arr.shape
    top_bottom = np.concatenate([arr[:24, :, :], arr[-24:, :, :]], axis=0)
    bg_rgb = np.median(top_bottom.reshape(-1, 3), axis=0)
    bg_luma = float(np.mean(bg_rgb))
    bg_std = float(np.std(top_bottom))

    # Pure/near-white studio shots: place cleanly on matching studio canvas with feathered sides
    # so horizontal elements (like cords/straps) fade smoothly instead of clipping mid-frame.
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

    # Macro & lifestyle shots: full-bleed 16:9 cover-fill crop centered on the frame.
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
        # Cosine ease-in-out for silky camera acceleration and deceleration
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


def render_showcase_video(product_name: str, angle_paths: list[Path] | None = None) -> Path:
    """Render a 6-second 16:9 (1920x1080, 30fps) local MP4 across all 4 product angles."""
    OUTPUT_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = OUTPUT_VIDEOS_DIR / f"{product_name}.mp4"

    if angle_paths is None:
        listing_dir = OUTPUT_LISTINGS_DIR / product_name
        angle_paths = [listing_dir / filename for filename, _ in LISTING_SHOT_SPECS]

    missing = [p for p in angle_paths if not p.exists()]
    if missing:
        raise FileNotFoundError(
            f"Missing listing angle(s) for '{product_name}': {', '.join(str(p) for p in missing)}"
        )

    motion_presets = [
        (1.00, 1.09, (-0.18, 0.00), (0.08, 0.00)),   # 01_front_hero: push-in & gentle drift
        (1.01, 1.10, (0.15, 0.10), (-0.10, -0.06)),  # 02_side_45deg: angled glide
        (1.02, 1.14, (-0.12, 0.04), (0.16, -0.04)),  # 03_macro_detail: close-up detail sweep
        (1.12, 1.02, (0.10, -0.08), (-0.06, 0.06)),  # 04_lifestyle_use: editorial pull-back
    ]

    print(
        f"[Mode 3: Local Video] Rendering 6s 16:9 (1920x1080 @ {VIDEO_FPS}fps) -> "
        f"{dest_path.relative_to(BASE_DIR)}"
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

    print(f"  [saved] {dest_path.relative_to(BASE_DIR)}")
    return dest_path


def generate_product_video(client_factory: Callable[[], genai.Client], image_path: Path) -> Path:
    """Ensure 4 listing views exist for `image_path` and render the local 6s 16:9 MP4."""
    product_slug, angle_paths, _ = ensure_listing_bundle(
        client_factory,
        image_path,
        create_unique=False,
    )
    return render_showcase_video(product_slug, angle_paths)


def process_cycle(client_factory: Callable[[], genai.Client], state: dict[str, str]) -> bool:
    """Run one scan-and-process pass across listings, banners, and videos."""
    did_work = False

    # Mode 1: Listings (dedicated folder with 00_original, 4 shots, and product_details.{md,json})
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

    # Mode 3: Videos (6s 16:9 local MoviePy MP4 across the 4 listing angles)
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
    args = parser.parse_args()

    ensure_directories()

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
