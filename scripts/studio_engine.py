#!/usr/bin/env python3
"""
Zero-Prompt E-Commerce Product Studio Engine (Local ComfyUI / Apple Silicon MPS).

Connects strictly to your local ComfyUI server (default `http://127.0.0.1:8188`)
with ZERO external API keys, ZERO `GEMINI_API_KEY`, and ZERO cloud quotas.

Modes:
- `input/listings/` -> Analyzes the product locally (no cloud vision calls), creates
  `output/listings/<product_slug>_<timestamp>/`, backs up `00_original.<ext>`, generates
  4 standalone 1:1 WebP images (`1200x1200px`, `quality=82`, `method=6`, `exif=b""`):
  `01_in_use_example.webp`, `02_side_view_left.webp`, `03_side_view_right_back.webp`, and
  `04_side_view_angled_macro.webp`, writes `product_details.{md,json}`, and prints `[PASS]`/`[FAIL]`.
- `input/banners/`  -> Batches all newly dropped images together into one 16:9 hero banner WebP
  (`1600x900px`, `quality=82`, `method=6`) saved to `output/banners/banner_<timestamp>.webp`.
- `input/videos/`   -> Ensures the 4 listing views exist for the product (generating them first if
  missing via local ComfyUI), then renders a 6-second 16:9 (1920x1080, 30fps) local MP4 showcase
  via MoviePy saved to `output/videos/<product_name>.mp4`.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import time
from typing import Any, Iterable
import urllib.error
import urllib.parse
import urllib.request
import uuid

from moviepy import VideoClip, concatenate_videoclips, vfx
import numpy as np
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

DEFAULT_COMFYUI_URL = "http://127.0.0.1:8188"
COMFYUI_LISTING_GEN_SIZE = (1024, 1024)
COMFYUI_BANNER_GEN_SIZE = (1344, 768)
DEFAULT_COMFYUI_STEPS = 24
DEFAULT_COMFYUI_CFG = 6.5
DEFAULT_COMFYUI_DENOISE = 0.58
COMFYUI_TIMEOUT_SECONDS = 300.0
COMFYUI_NEGATIVE_PROMPT = (
    "2x2 grid, collage, split screen, multiple panels, contact sheet, storyboard, "
    "text overlay, watermark, signature, gibberish letters, blurry, deformed, low quality"
)

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
POLL_INTERVAL_SECONDS = 2.0
FILE_STABILITY_SECONDS = 1.0
BANNER_BATCH_SETTLE_SECONDS = 2.5

VIDEO_WIDTH = 1920
VIDEO_HEIGHT = 1080
VIDEO_FPS = 30
VIDEO_CLIP_DURATION = 1.8
VIDEO_CROSSFADE_DURATION = 0.4  # 4 * 1.8 - 3 * 0.4 = 6.0s exact

LISTING_TARGET_SIZE = (1200, 1200)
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

VIDEO_ANGLE_CANDIDATES: list[str] = [
    "01_in_use_example.webp",
    "02_side_view_left.webp",
    "03_side_view_right_back.webp",
    "04_side_view_angled_macro.webp",
]

LEGACY_ANGLE_GROUPS: tuple[list[str], ...] = (
    [
        "02_front_staged_room.webp",
        "03_angle_45deg_depth.webp",
        "04_macro_craft_detail.webp",
        "05_lifestyle_scale.webp",
    ],
    [
        "02_front_staged_room.png",
        "03_angle_45deg_depth.png",
        "04_macro_craft_detail.png",
        "05_lifestyle_scale.png",
    ],
    [
        "01_front_hero.png",
        "02_side_45deg.png",
        "03_macro_detail.png",
        "04_lifestyle_use.png",
    ],
)

GENERIC_STEM_RE = re.compile(
    r"^(img|pxl|dsc|dcim|photo|pic|image|media|screenshot|whatsapp|snap|untitled|file)[_\-\s0-9a-f]*$"
    r"|^[0-9_\-\s]+$",
    re.IGNORECASE,
)

# Deterministic smart-staging profiles keyed by product domain keywords for offline batch mode.
PRODUCT_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "keywords": ("hoop", "embroid", "wall", "hanging", "tapestry", "dreamcatcher"),
        "category": "Embroidery Hoops",
        "usage_context": (
            "Identified as handcrafted wall decor best staged hanging naturally on a warm plastered home wall."
        ),
        "in_use": (
            "Hang the exact handmade embroidery hoop naturally on a warm neutral plaster home wall "
            "above a subtle wooden console edge with soft natural window daylight and realistic wall shadow."
        ),
        "left_cue": "Highlight left-side 3D bead rim thickness, raised fabric texture, and hanging tassels.",
        "right_cue": "Highlight right/opposite edge profile, hoop clasp hardware at the top, and clean rim finish.",
        "macro_cue": "Highlight tight hand-stitched threads, woven floral texture, and pearl edge beadwork.",
    },
    {
        "keywords": ("bow", "clip", "hairpin", "pin", "scrunchie", "headband", "hair"),
        "category": "Accessories",
        "usage_context": (
            "Identified as a handmade hair accessory best staged worn naturally in styled hair from a soft rear/side angle."
        ),
        "in_use": (
            "Show the exact handmade hair bow or clip worn naturally in dark/glossy hair from a clean "
            "back-quarter lifestyle angle in soft natural daylight so the full embroidered design is clearly visible."
        ),
        "left_cue": "Highlight left 45-degree satin pleat layers, 3D bow volume, and crisp embroidered edge.",
        "right_cue": "Highlight opposite side silhouette and clean alligator/snap hair clip hardware.",
        "macro_cue": "Highlight satin fabric sheen, fine daisy/name stitch embroidery, and clean seam folds.",
    },
    {
        "keywords": ("rakhi", "earring", "pendant", "necklace", "bracelet", "bangle", "ring", "jewelry", "jewellery"),
        "category": "Resin Jewelry",
        "usage_context": (
            "Identified as handmade artisan jewelry best staged worn naturally on a wrist, ear, or neck in soft daylight."
        ),
        "in_use": (
            "Show the exact handmade resin jewelry or rakhi worn naturally on a hand/wrist, ear, or neck "
            "in soft diffused morning daylight with authentic scale and clean background."
        ),
        "left_cue": "Highlight left 45-degree resin dome curvature, gold flakes, and beaded thread attachment.",
        "right_cue": "Highlight opposite side bevel, bail/clasp hardware, and clean glossy rear resin coat.",
        "macro_cue": "Highlight crystal-clear resin depth, embedded lettering/floral motifs, and metallic bead sheen.",
    },
    {
        "keywords": ("frame", "stand", "tabletop", "showpiece", "clock", "tray", "coaster", "decor", "resin"),
        "category": "Resin Frames & Decor",
        "usage_context": (
            "Identified as tabletop resin decor best staged standing upright on a warm wooden console table or desk."
        ),
        "in_use": (
            "Place the exact handmade resin frame or tabletop decor standing upright on a styled "
            "wooden hall console table or desk beside subtle botanical accents in soft daylight."
        ),
        "left_cue": "Highlight left 45-degree thick resin slab depth, gold/pearl borders, and upright stand.",
        "right_cue": "Highlight opposite side bevel profile and clean acrylic/wood backing easel support.",
        "macro_cue": "Highlight glass-like resin gloss, preserved dried flowers/foils, and crisp embedded calligraphy.",
    },
    {
        "keywords": ("bookmark", "keychain", "tag", "charm", "keyring"),
        "category": "Keychains & Bookmarks",
        "usage_context": (
            "Identified as a handmade utility keepsake staged tucked into an open book or clipped onto an everyday bag/keys."
        ),
        "in_use": (
            "Stage the exact bookmark tucked neatly inside an open hardcover book (or keychain clipped "
            "to a woven tote/brass key ring) on a sunny desk with natural daylight shadows."
        ),
        "left_cue": "Highlight left 45-degree slim resin/craft thickness, tassel drape, and smooth chamfered edges.",
        "right_cue": "Highlight opposite edge, metallic jump-ring/clasp hardware, and clean glossy finish.",
        "macro_cue": "Highlight embedded shimmer, crisp lettering, and silky tassel/hardware details.",
    },
    {
        "keywords": ("shirt", "tshirt", "tee", "hoodie", "kurti", "dress", "apparel", "tote", "bag"),
        "category": "Customized Apparel",
        "usage_context": (
            "Identified as customized handmade apparel best staged worn naturally or draped cleanly in soft daylight."
        ),
        "in_use": (
            "Show the exact customized garment worn naturally in soft daylight against a warm neutral "
            "lifestyle backdrop, preserving exact embroidery/print placement and fabric drape."
        ),
        "left_cue": "Highlight left 45-degree fabric drape, sleeve/collar contour, and raised stitch dimension.",
        "right_cue": "Highlight opposite side profile, seam tailoring, and clean fabric back/shoulder fall.",
        "macro_cue": "Highlight cotton fabric weave, neat satin/chain embroidery stitches, and trim texture.",
    },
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


def _encode_multipart_formdata(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> tuple[bytes, str]:
    """Encode HTTP multipart/form-data payload using stdlib only."""
    boundary = f"----StudioEngineBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.extend([
            f"--{boundary}\r\n".encode("utf-8"),
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"),
            f"{value}\r\n".encode("utf-8"),
        ])
    for field_name, (filename, content, content_type) in files.items():
        chunks.extend([
            f"--{boundary}\r\n".encode("utf-8"),
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{filename}"\r\n'
            ).encode("utf-8"),
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
            content,
            b"\r\n",
        ])
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def build_comfyui_img2img_workflow(
    *,
    checkpoint_name: str,
    uploaded_image_name: str,
    positive_prompt: str,
    negative_prompt: str = COMFYUI_NEGATIVE_PROMPT,
    width: int = COMFYUI_LISTING_GEN_SIZE[0],
    height: int = COMFYUI_LISTING_GEN_SIZE[1],
    steps: int = DEFAULT_COMFYUI_STEPS,
    cfg: float = DEFAULT_COMFYUI_CFG,
    denoise: float = DEFAULT_COMFYUI_DENOISE,
    seed: int | None = None,
    filename_prefix: str = "studio_engine",
) -> dict[str, Any]:
    """Build a built-in ComfyUI API graph (zero custom nodes) for img2img rendering."""
    resolved_seed = seed if seed is not None else random.randint(1, 2**31 - 1)
    return {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": checkpoint_name},
        },
        "2": {
            "class_type": "LoadImage",
            "inputs": {"image": uploaded_image_name},
        },
        "3": {
            "class_type": "ImageScale",
            "inputs": {
                "image": ["2", 0],
                "upscale_method": "lanczos",
                "width": width,
                "height": height,
                "crop": "center",
            },
        },
        "4": {
            "class_type": "VAEEncode",
            "inputs": {
                "pixels": ["3", 0],
                "vae": ["1", 2],
            },
        },
        "5": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": positive_prompt,
                "clip": ["1", 1],
            },
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": negative_prompt,
                "clip": ["1", 1],
            },
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["5", 0],
                "negative": ["6", 0],
                "latent_image": ["4", 0],
                "seed": resolved_seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "dpmpp_2m",
                "scheduler": "karras",
                "denoise": denoise,
            },
        },
        "8": {
            "class_type": "VAEDecode",
            "inputs": {
                "samples": ["7", 0],
                "vae": ["1", 2],
            },
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {
                "images": ["8", 0],
                "filename_prefix": filename_prefix,
            },
        },
    }


class ComfyUIClient:
    """Local HTTP client for ComfyUI running on Apple Silicon MPS (`http://127.0.0.1:8188`)."""

    def __init__(
        self,
        base_url: str = DEFAULT_COMFYUI_URL,
        *,
        checkpoint: str | None = None,
        steps: int = DEFAULT_COMFYUI_STEPS,
        cfg: float = DEFAULT_COMFYUI_CFG,
        denoise: float = DEFAULT_COMFYUI_DENOISE,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.requested_checkpoint = checkpoint or os.environ.get("COMFYUI_CHECKPOINT")
        self.steps = steps
        self.cfg = cfg
        self.denoise = denoise
        self.client_id = uuid.uuid4().hex
        self._resolved_checkpoint: str | None = None

    def _request_json(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise ConnectionError(
                f"Cannot reach local ComfyUI server at {self.base_url}. "
                "Start it on Apple Silicon MPS with:\n"
                "  python3 ComfyUI/main.py --listen 127.0.0.1 --port 8188 --force-fp16"
            ) from exc

    def _request_bytes(self, path: str, timeout: float = 30.0) -> bytes:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def get_system_stats(self) -> dict[str, Any]:
        """Return `/system_stats` from the running ComfyUI server."""
        return self._request_json("/system_stats")

    def list_checkpoints(self) -> list[str]:
        """Query `CheckpointLoaderSimple` node metadata for installed local checkpoints."""
        info = self._request_json("/object_info/CheckpointLoaderSimple")
        node = info.get("CheckpointLoaderSimple", {})
        ckpt_field = node.get("input", {}).get("required", {}).get("ckpt_name", [])
        if isinstance(ckpt_field, list) and ckpt_field and isinstance(ckpt_field[0], list):
            return [str(name) for name in ckpt_field[0]]
        return []

    def resolve_checkpoint(self) -> str:
        """Select a valid checkpoint filename on the ComfyUI server."""
        if self._resolved_checkpoint:
            return self._resolved_checkpoint
        available = self.list_checkpoints()
        if not available:
            raise RuntimeError(
                f"No checkpoints found on ComfyUI ({self.base_url}). "
                "Place an SDXL/SD/Flux `.safetensors` checkpoint inside "
                f"'{BASE_DIR / 'ComfyUI' / 'models' / 'checkpoints'}' and refresh ComfyUI."
            )
        if self.requested_checkpoint:
            if self.requested_checkpoint not in available:
                raise RuntimeError(
                    f"Requested checkpoint '{self.requested_checkpoint}' not found. "
                    f"Available: {', '.join(available)}"
                )
            self._resolved_checkpoint = self.requested_checkpoint
            return self._resolved_checkpoint

        for preferred in available:
            if "xl" in preferred.lower() or "sdxl" in preferred.lower():
                self._resolved_checkpoint = preferred
                return preferred
        self._resolved_checkpoint = available[0]
        return self._resolved_checkpoint

    def upload_image(self, image_bytes: bytes, filename: str = "reference.png") -> str:
        """Upload a reference PNG to ComfyUI's input directory and return stored name."""
        body, content_type = _encode_multipart_formdata(
            {"overwrite": "true", "type": "input"},
            {"image": (filename, image_bytes, "image/png")},
        )
        result = self._request_json(
            "/upload/image",
            method="POST",
            body=body,
            headers={"Content-Type": content_type},
            timeout=30.0,
        )
        name = result.get("name")
        if not name:
            raise RuntimeError(f"ComfyUI /upload/image returned unexpected payload: {result}")
        subfolder = result.get("subfolder") or ""
        return f"{subfolder}/{name}" if subfolder else str(name)

    def render_img2img(
        self,
        image_bytes: bytes,
        prompt: str,
        *,
        size: tuple[int, int] = COMFYUI_LISTING_GEN_SIZE,
        filename_prefix: str = "studio_engine",
        denoise: float | None = None,
    ) -> Image.Image:
        """Upload `image_bytes`, execute ComfyUI img2img workflow, and download output image."""
        ckpt = self.resolve_checkpoint()
        uploaded_name = self.upload_image(image_bytes, filename=f"{filename_prefix}.png")
        workflow = build_comfyui_img2img_workflow(
            checkpoint_name=ckpt,
            uploaded_image_name=uploaded_name,
            positive_prompt=prompt,
            width=size[0],
            height=size[1],
            steps=self.steps,
            cfg=self.cfg,
            denoise=self.denoise if denoise is None else denoise,
            filename_prefix=filename_prefix,
        )
        queued = self._request_json(
            "/prompt",
            method="POST",
            body=json.dumps({"prompt": workflow, "client_id": self.client_id}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=30.0,
        )
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise RuntimeError(f"ComfyUI /prompt failed: {queued}")

        deadline = time.monotonic() + COMFYUI_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            history = self._request_json(f"/history/{urllib.parse.quote(str(prompt_id))}")
            entry = history.get(prompt_id)
            if isinstance(entry, dict):
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    raise RuntimeError(f"ComfyUI execution failed: {status}")
                outputs = entry.get("outputs", {})
                for node_out in outputs.values():
                    images = node_out.get("images") if isinstance(node_out, dict) else None
                    if images:
                        meta = images[0]
                        query = urllib.parse.urlencode({
                            "filename": meta["filename"],
                            "subfolder": meta.get("subfolder", ""),
                            "type": meta.get("type", "output"),
                        })
                        raw = self._request_bytes(f"/view?{query}")
                        out_img = Image.open(io.BytesIO(raw))
                        out_img.load()
                        return out_img
            time.sleep(0.8)

        raise TimeoutError(
            f"ComfyUI render timed out after {COMFYUI_TIMEOUT_SECONDS:.0f}s for prompt_id={prompt_id}"
        )


def check_comfyui_server(client: ComfyUIClient) -> None:
    """Print local ComfyUI reachability, Apple Silicon MPS device info, and checkpoints."""
    stats = client.get_system_stats()
    devices = stats.get("devices") or []
    device_labels = [
        f"{d.get('name', 'unknown')} ({d.get('type', 'unknown')})" for d in devices if isinstance(d, dict)
    ]
    checkpoints = client.list_checkpoints()
    print(f"[ComfyUI] Connected: {client.base_url}")
    print(f"[ComfyUI] Devices: {', '.join(device_labels) if device_labels else 'reported none'}")
    if checkpoints:
        print(f"[ComfyUI] Checkpoints ({len(checkpoints)}): {', '.join(checkpoints)}")
    else:
        print(
            "[ComfyUI] Checkpoints: NONE FOUND. Put an SDXL/SD `.safetensors` model in "
            f"{BASE_DIR / 'ComfyUI' / 'models' / 'checkpoints'}/"
        )


def save_optimized_webp(
    img: Image.Image,
    dest_path: Path,
    *,
    max_edge: int | None = None,
    exact_size: tuple[int, int] | None = LISTING_TARGET_SIZE,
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

    arr = np.asarray(normalized, dtype=np.uint8).copy()
    rgb = arr[:, :, :3].astype(np.int16)
    white_dist = np.max(255 - rgb, axis=2)
    alpha = np.where(white_dist <= 10, 0, np.where(white_dist <= 22, (white_dist - 10) * 21, 255))
    arr[:, :, 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def cutout_file_to_image(src_path: Path, dst_path: Path) -> Path:
    """Remove background via `rembg` and save transparent RGBA output (WebP or PNG)."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        cutout = create_transparent_cutout(img)
        if dst_path.suffix.lower() == ".webp":
            return save_optimized_webp(
                cutout,
                dst_path,
                max_edge=None,
                exact_size=LISTING_TARGET_SIZE,
                preserve_alpha=True,
            )
        cutout.save(dst_path, format="PNG")
    return dst_path


def optimize_listing_folder_to_webp(folder: Path) -> list[tuple[str, float]]:
    """Compress all listing PNG/JPG angle images in `folder` to `1200x1200` `.webp` (`q=82`)."""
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
                max_edge=None,
                exact_size=LISTING_TARGET_SIZE,
                preserve_alpha=has_alpha,
            )
        kb = dst.stat().st_size / 1024.0
        results.append((dst.name, kb))
        print(f"  [webp] {dst.name} ({kb:.1f} KB)")
    return results


def _normalize_category(raw_category: str) -> str:
    """Map raw category text strictly into one of the six website categories."""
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
    """Build baseline metadata & smart staging prompts from a cleaned product slug."""
    readable = slug.replace("_", " ").title()
    return {
        "product_slug": slug,
        "product_title": f"Handcrafted {readable}",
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
        "detected_usage_context": (
            f"Identified as a handcrafted {readable.lower()} best showcased in its authentic real-world display or wear setting."
        ),
        "in_use_scene_prompt": (
            "Place the exact product naturally in its most logical, authentic real-world usage or "
            "display setting suited to the item (worn naturally if wearable, hung on a wall if wall "
            "decor, or standing on a real table/shelf if tabletop decor) with soft natural daylight."
        ),
        "left_angle_cue": "Highlight left-side 3D depth, thickness, rim profile, and edge finish.",
        "right_back_cue": "Highlight right/opposite side contours, hardware, clasp/clip mechanism, or rear finish.",
        "macro_craft_cue": "Highlight surface stitchwork, beadwork, resin clarity, or handmade material texture.",
    }


def _match_profile(text_hint: str) -> dict[str, Any] | None:
    """Match filename/sidecar keywords against deterministic smart staging profiles."""
    lowered = text_hint.lower()
    for profile in PRODUCT_PROFILES:
        if any(kw in lowered for kw in profile["keywords"]):
            return profile
    return None


def analyze_product_locally(image_path: Path) -> dict[str, Any]:
    """Analyze product locally using optional sidecar JSON/TXT, filename cues, and Pillow stats."""
    raw_stem = image_path.stem
    slug = sanitize_slug(raw_stem)
    defaults = _default_product_metadata(slug)

    sidecar_json = image_path.with_suffix(".json")
    sidecar_txt = image_path.with_suffix(".txt")
    hint_text = "" if is_generic_filename(raw_stem) else raw_stem.replace("_", " ")

    sidecar_data: dict[str, Any] = {}
    if sidecar_json.is_file():
        try:
            loaded = json.loads(sidecar_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                sidecar_data = loaded
                hint_text = " ".join(
                    str(sidecar_data.get(k, ""))
                    for k in ("product_title", "category", "detected_usage_context")
                )
        except (OSError, json.JSONDecodeError):
            pass
    elif sidecar_txt.is_file():
        try:
            hint_text = sidecar_txt.read_text(encoding="utf-8").strip()
        except OSError:
            pass

    profile = _match_profile(hint_text)
    if profile is None:
        return defaults

    title_base = hint_text.strip().title() if hint_text.strip() else slug.replace("_", " ").title()
    product_title = str(sidecar_data.get("product_title") or f"Handcrafted {title_base}").strip()
    category = _normalize_category(str(sidecar_data.get("category") or profile["category"]))
    short_highlight = _clamp_short_highlight(
        str(
            sidecar_data.get("short_craft_highlight")
            or f"Handmade {title_base.lower()} with crisp artisan finish, customizable details, and lasting gift appeal."
        )
    )
    description = str(
        sidecar_data.get("full_artisan_description")
        or (
            f"Celebrate handmade craft with this custom {title_base.lower()}, created in small batches "
            f"for {category.lower()} lovers. Designed with balanced proportions, tactile handmade textures, "
            "and clean finishing touches, it looks effortless in everyday spaces or wear. Thoughtful for "
            "birthdays, milestones, and personalized gifting."
        )
    ).strip()

    return {
        "product_slug": sanitize_slug(str(sidecar_data.get("product_slug") or slug)),
        "product_title": product_title,
        "category": category,
        "short_craft_highlight": short_highlight,
        "full_artisan_description": description,
        "detected_usage_context": str(
            sidecar_data.get("detected_usage_context") or profile["usage_context"]
        ).strip(),
        "in_use_scene_prompt": str(
            sidecar_data.get("in_use_scene_prompt") or profile["in_use"]
        ).strip(),
        "left_angle_cue": str(sidecar_data.get("left_angle_cue") or profile["left_cue"]).strip(),
        "right_back_cue": str(sidecar_data.get("right_back_cue") or profile["right_cue"]).strip(),
        "macro_craft_cue": str(sidecar_data.get("macro_craft_cue") or profile["macro_cue"]).strip(),
    }


def build_dynamic_shot_specs(details: dict[str, Any]) -> list[tuple[str, str]]:
    """Build 4 product-aware standalone 1:1 shot instructions from smart product analysis."""
    return [
        (
            "01_in_use_example.webp",
            f"Smart Real-World Placement / In-Use Shot ({details['detected_usage_context']}): "
            f"{details['in_use_scene_prompt']} Keep 100% of the product's exact design, colors, "
            "proportions, names/text, and details unchanged, removing any shipping box or paper "
            "packaging cards. Natural realistic lighting and shadows, zero added text or watermarks, "
            "single standalone 1:1 image ONLY (never a 2x2 grid or collage).",
        ),
        (
            "02_side_view_left.webp",
            "Multiple Angle 1 — Left 45-Degree Three-Quarter Studio View: Isolate ONLY the product "
            "(no box or packaging cards) in a clean minimalist studio setting rotated 45 degrees to "
            f"the left side. {details['left_angle_cue']} Clearly reveal 3D depth, thickness, edges, "
            "and side silhouette with soft studio lighting. Zero added text, single standalone 1:1 "
            "image ONLY (never a 2x2 grid or collage).",
        ),
        (
            "03_side_view_right_back.webp",
            "Multiple Angle 2 — Right / Opposite or Rear Profile Studio View: Isolate ONLY the "
            "product in a clean minimalist studio setting rotated to the opposite right side or rear "
            f"profile. {details['right_back_cue']} Clearly reveal opposite-side contours, hardware, "
            "clip/clasp mechanism, or rear finish. Zero added text, single standalone 1:1 image ONLY.",
        ),
        (
            "04_side_view_angled_macro.webp",
            "Multiple Angle 3 — Angled Craftsmanship Macro Close-Up: Tight diagonal angled close-up "
            f"studio shot focusing sharply on {details['macro_craft_cue']} with shallow depth of "
            "field and crisp studio lighting. Zero added text or watermarks, single standalone 1:1 "
            "image ONLY (never a 2x2 grid or collage).",
        ),
    ]


def write_product_details_files(
    out_dir: Path,
    details: dict[str, Any],
    original_filename: str,
) -> tuple[Path, Path]:
    """Write Core Product Details to `product_details.json` and `product_details.md`."""
    images_manifest = {
        "00_original": original_filename,
        "01_in_use_example": "01_in_use_example.webp",
        "02_side_view_left": "02_side_view_left.webp",
        "03_side_view_right_back": "03_side_view_right_back.webp",
        "04_side_view_angled_macro": "04_side_view_angled_macro.webp",
    }

    payload = {
        "product_title": details["product_title"],
        "category": details["category"],
        "short_craft_highlight": details["short_craft_highlight"],
        "full_artisan_description": details["full_artisan_description"],
        "detected_usage_context": details["detected_usage_context"],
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
        f"## Detected Usage Context\n"
        f"{details['detected_usage_context']}\n\n"
        f"## Images\n"
        f"- Original Backup: `{images_manifest['00_original']}`\n"
        f"- Smart Real-World In-Use Shot: `{images_manifest['01_in_use_example']}`\n"
        f"- Left 45-Degree Studio Angle: `{images_manifest['02_side_view_left']}`\n"
        f"- Right / Rear Profile Angle: `{images_manifest['03_side_view_right_back']}`\n"
        f"- Angled Macro Craft Close-Up: `{images_manifest['04_side_view_angled_macro']}`\n"
    )
    md_path = out_dir / "product_details.md"
    md_path.write_text(md_content, encoding="utf-8")
    return md_path, json_path


def verify_listing_bundle(out_dir: Path) -> bool:
    """Verify all 4 WebP images and `product_details.json` exist and print KB status."""
    required_images = [
        "01_in_use_example.webp",
        "02_side_view_left.webp",
        "03_side_view_right_back.webp",
        "04_side_view_angled_macro.webp",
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
    client_factory: Callable[[], ComfyUIClient],
    image_path: Path,
    always_timestamp: bool = True,
) -> tuple[str, Path, dict[str, Any]]:
    """Ensure `00_original`, 4 ComfyUI-rendered 1:1 WebPs, and `product_details.{md,json}` exist."""
    stem_slug = sanitize_slug(image_path.stem)

    if not always_timestamp:
        _, existing_dir = resolve_listing_output_dir(stem_slug, always_timestamp=False)
        if existing_dir.exists():
            json_path = existing_dir / "product_details.json"
            for candidate_group in (VIDEO_ANGLE_CANDIDATES, *LEGACY_ANGLE_GROUPS):
                if all((existing_dir / n).exists() for n in candidate_group) and json_path.exists():
                    print(f"[Mode 1: Listing] Reusing existing bundle in '{_display_path(existing_dir)}/'")
                    details = json.loads(json_path.read_text(encoding="utf-8"))
                    return existing_dir.name, existing_dir, details

    details = analyze_product_locally(image_path)
    desired_slug = details["product_slug"] if is_generic_filename(image_path.stem) else stem_slug
    folder_slug, out_dir = resolve_listing_output_dir(desired_slug, always_timestamp=always_timestamp)
    out_dir.mkdir(parents=True, exist_ok=True)

    category = details["category"]
    print(
        f"[Mode 1: Listing | ComfyUI Local] {image_path.name} -> category='{category}', "
        f"context='{details['detected_usage_context']}', output='{_display_path(out_dir)}'"
    )

    original_filename = _copy_original_image(image_path, out_dir)
    shot_specs = build_dynamic_shot_specs(details)
    expected_paths = [out_dir / filename for filename, _ in shot_specs]
    missing_specs = [
        (filename, shot_instruction)
        for (filename, shot_instruction), path in zip(shot_specs, expected_paths)
        if not path.exists()
    ]

    if missing_specs:
        client = client_factory()
        image_bytes = load_image_png_bytes(image_path)
        for filename, shot_instruction in missing_specs:
            prompt = (
                f"Commercial product photograph of {details['product_title']} ({category}). "
                "Preserve exact shape, colors, proportions, patterns, lettering, and handmade details. "
                f"{shot_instruction}"
            )
            generated_img = client.render_img2img(
                image_bytes,
                prompt,
                size=COMFYUI_LISTING_GEN_SIZE,
                filename_prefix=f"{folder_slug}_{Path(filename).stem}",
            )
            dest_path = out_dir / filename
            save_optimized_webp(
                generated_img,
                dest_path,
                max_edge=None,
                exact_size=LISTING_TARGET_SIZE,
                preserve_alpha=False,
            )
            kb = int(round(dest_path.stat().st_size / 1024.0))
            print(f"  [saved] {_display_path(dest_path)} ({kb} KB)")

    md_path, json_path = write_product_details_files(out_dir, details, original_filename)
    print(f"  [saved] {_display_path(md_path)}")
    print(f"  [saved] {_display_path(json_path)}")
    verify_listing_bundle(out_dir)

    return folder_slug, out_dir, details


def generate_listing_set(client: ComfyUIClient, image_path: Path) -> Path:
    """Create a unique listing bundle (`00_original`, 4 WebP views, `product_details.{md,json}`)."""
    _, out_dir, _ = ensure_listing_bundle(lambda: client, image_path, always_timestamp=True)
    return out_dir


def _compose_banner_reference_sheet(paths: list[Path]) -> bytes:
    """Arrange 1 or more reference images onto the right two-thirds of a 1344x768 canvas."""
    w, h = COMFYUI_BANNER_GEN_SIZE
    canvas = Image.new("RGB", (w, h), (244, 241, 236))
    right_area_x = int(w * 0.34)
    avail_w = w - right_area_x - 32
    count = len(paths)
    slot_w = max(120, avail_w // max(1, count))
    slot_h = h - 96

    for idx, img_path in enumerate(paths):
        with Image.open(img_path) as raw:
            norm = ImageOps.exif_transpose(raw).convert("RGB")
            norm.thumbnail((slot_w - 16, slot_h), Image.Resampling.LANCZOS)
            px = right_area_x + idx * slot_w + (slot_w - norm.width) // 2
            py = (h - norm.height) // 2
            canvas.paste(norm, (px, py))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def generate_hero_banner(client: ComfyUIClient, image_paths: Iterable[Path]) -> Path:
    """Batch 1 or more product images into one 1600x900 16:9 WebP hero banner via ComfyUI."""
    paths = list(image_paths)
    OUTPUT_BANNERS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_path = OUTPUT_BANNERS_DIR / f"banner_{timestamp}.webp"

    print(f"[Mode 2: Banner | ComfyUI Local] Batching {len(paths)} product(s) -> {dest_path.name}")
    ref_bytes = load_image_png_bytes(paths[0]) if len(paths) == 1 else _compose_banner_reference_sheet(paths)

    prompt = (
        f"16:9 widescreen luxury minimalist e-commerce website hero banner featuring {len(paths)} "
        "handcrafted artisan product(s) arranged on a sculptural travertine stone studio podium "
        "in the center-right of the frame. Clean calm uncluttered off-white negative space on the "
        "left third for website headline placement. Soft directional studio lighting, crisp details, "
        "preserve exact colors and silhouettes, ZERO text, ZERO watermarks."
    )
    banner_img = client.render_img2img(
        ref_bytes,
        prompt,
        size=COMFYUI_BANNER_GEN_SIZE,
        filename_prefix=f"banner_{timestamp}",
        denoise=min(0.62, max(0.35, client.denoise)),
    )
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
    """Select the 4 showcase angles from smart 4-shot or legacy listing directories."""
    for candidate_group in (VIDEO_ANGLE_CANDIDATES, *LEGACY_ANGLE_GROUPS):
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


def generate_product_video(client_factory: Callable[[], ComfyUIClient], image_path: Path) -> Path:
    """Ensure listing views exist for `image_path` and render the local 6s 16:9 MP4."""
    folder_slug, listing_dir, _ = ensure_listing_bundle(
        client_factory,
        image_path,
        always_timestamp=False,
    )
    return render_showcase_video(folder_slug, listing_dir=listing_dir)


def process_cycle(client_factory: Callable[[], ComfyUIClient], state: dict[str, str]) -> bool:
    """Run one scan-and-process pass across listings, banners, and videos."""
    did_work = False

    # Mode 1: Listings (smart product-aware folder with 00_original, 4 WebPs, and product_details)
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Zero-Prompt E-Commerce Product Studio Engine (Local ComfyUI / Apple Silicon MPS)"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process any currently pending input files once and exit.",
    )
    parser.add_argument(
        "--check-comfyui",
        action="store_true",
        help="Verify local ComfyUI connectivity, MPS device info, and installed checkpoints.",
    )
    parser.add_argument(
        "--comfyui-url",
        default=os.environ.get("COMFYUI_URL", DEFAULT_COMFYUI_URL),
        help=f"Local ComfyUI HTTP base URL (default: {DEFAULT_COMFYUI_URL}).",
    )
    parser.add_argument(
        "--checkpoint",
        default=os.environ.get("COMFYUI_CHECKPOINT"),
        help="ComfyUI checkpoint filename in ComfyUI/models/checkpoints/.",
    )
    parser.add_argument(
        "--steps",
        type=int,
        default=DEFAULT_COMFYUI_STEPS,
        help=f"KSampler inference steps (default: {DEFAULT_COMFYUI_STEPS}).",
    )
    parser.add_argument(
        "--cfg",
        type=float,
        default=DEFAULT_COMFYUI_CFG,
        help=f"KSampler CFG guidance scale (default: {DEFAULT_COMFYUI_CFG}).",
    )
    parser.add_argument(
        "--denoise",
        type=float,
        default=DEFAULT_COMFYUI_DENOISE,
        help=f"KSampler img2img denoise strength 0.0-1.0 (default: {DEFAULT_COMFYUI_DENOISE}).",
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
        help="Compress existing listing PNG/JPG images inside FOLDER to 1200x1200 WebP (q=82).",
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

    client_cache: list[ComfyUIClient] = []

    def get_client() -> ComfyUIClient:
        if not client_cache:
            client_cache.append(
                ComfyUIClient(
                    args.comfyui_url,
                    checkpoint=args.checkpoint,
                    steps=args.steps,
                    cfg=args.cfg,
                    denoise=args.denoise,
                )
            )
        return client_cache[0]

    if args.check_comfyui:
        try:
            check_comfyui_server(get_client())
            return 0
        except Exception as exc:
            print(f"[error] {exc}")
            return 1

    state = load_state()
    print("E-Commerce Product Studio Engine started (Local ComfyUI / Zero API Keys).")
    print(f"  ComfyUI : {args.comfyui_url}")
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
