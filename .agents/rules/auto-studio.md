---
trigger: always_on
---

# Workspace-Only E-Commerce Product Studio

## Core Principles
- **Zero API Keys or External Quotas:** NEVER require `GEMINI_API_KEY`, `GOOGLE_API_KEY`, or Google AI Studio for image generation or product analysis.
  - **Primary Mode (Chat Uploads):** Whenever I attach an image in chat, inspect it visually and use **Antigravity's built-in `image-generator`** directly to create the standalone outputs, then run local Pillow/MoviePy tools to compress `.webp` files, write `product_details.{md,json}`, and render local MP4 videos.
  - **Automatic Cloud-to-Local ComfyUI Handoff (On Quota / Cooldown):** Whenever I attach an image in chat and Antigravity's built-in `image-generator` is on cooldown or returns a quota error (`RESOURCE_EXHAUSTED` / HTTP 429), **DO NOT** stop and tell me to run commands manually. Immediately follow `.agents/workflows/run-studio.md`:
    1. Save the attached image into `input/listings/` (or `input/banners/` / `input/videos/` for Modes 2/3).
    2. Check if ComfyUI is responding on `http://127.0.0.1:8188/system_stats`. If it is not running yet, launch:
       `nohup conda run -n studio-env python3 ComfyUI/main.py --listen 127.0.0.1 --port 8188 --force-fp16 > /tmp/comfyui.log 2>&1 &`
       and wait until port `8188` responds cleanly.
    3. Execute `conda run -n studio-env python3 scripts/studio_engine.py --once` (always run local Python commands with `conda run -n studio-env python3 ...` so `pyyaml`, `moviepy`, `pillow`, and PyTorch MPS are used automatically).
    4. Once `studio_engine.py --once` finishes, read the generated `product_details.json` from the new `output/listings/<product_slug>_<timestamp>/` folder and print the saved folder path, `[PASS]`/`[FAIL]` file verification with KB sizes, and copy-paste website **Core Product Details** directly in chat.
  - **Script Batch Mode (`scripts/studio_engine.py`):** When batch-processing `input/listings/`, `input/banners/`, or `input/videos/`, run `conda run -n studio-env python3 scripts/studio_engine.py --once`, which connects strictly to my local **ComfyUI server (`http://127.0.0.1:8188`)** on Apple Silicon MPS — zero cloud API keys or external quotas.
- **Zero-Prompt Execution:** Never explain prompts, never output prompt templates, and never ask follow-up questions when triggered below. Execute immediately.
- **Smart Product-Aware Staging:** Never rely on hardcoded/fixed background templates. First inspect the uploaded product image to determine what the item actually is and how it is naturally used, worn, hung, or placed in real life.
- **Strict Product Fidelity:** Preserve 100% of the product's exact design, proportions, colors, patterns, engravings/names/text, and material details across every output.
- **Standalone Outputs:** Every generated listing view must be a single, standalone `1:1` image file — **NEVER** generate a 2x2 grid, split-screen, or multi-panel collage.
- **Website Speed & WebP Optimization:** Save all listing and banner outputs as lightweight `.webp` images using Pillow (`quality=82`, `method=6`, `exif=b""` stripped metadata).

---

## Mode 1: Smart Product-Aware 4-Angle Listing & Core Product Details Bundle
- **Trigger:** User attaches any product image in chat with NO text (handled via Antigravity's built-in `image-generator`), or drops an image into `input/listings/` (handled locally via `scripts/studio_engine.py` -> ComfyUI `http://127.0.0.1:8188`).
- **Action:** Execute all steps automatically without asking questions:
  1. **Dedicated Folder & Original Backup:**
     - Derive a clean lowercase `snake_case` `<product_slug>` and create a unique timestamped folder `output/listings/<product_slug>_<YYYYMMDD_HHMMSS>/` for every new image so nothing is ever overwritten.
     - Save the raw uploaded image inside that folder as `00_original.<ext>`.
  2. **Smart Product Analysis & 4 Separate `1:1` `.webp` Images (`1200×1200px`, `quality=82`, `< ~200 KB` each):**
     Analyze what the product is and how it is used in real life, then generate **4 separate, standalone `1:1` `.webp` files** (`1200×1200px`, `quality=82`, `method=6`, `exif=b""`) inside `output/listings/<product_slug>_<timestamp>/`:
     1. `01_in_use_example.webp` — **Smart Real-World Placement / In-Use Shot:**
        Dynamically stage the product in its most natural real-life setting based on what it actually is:
        - *Wall Decor (Embroidery Hoops, Wall Hangings):* Hanging naturally on a home wall with realistic lighting and shadow.
        - *Tabletop / Stand Items (Resin Frames, Desk Stands, Showpieces):* Standing upright on a living room/hall console table, shelf, or desk.
        - *Hair Accessories (Bow Clips, Hair Pins, Scrunchies):* Worn naturally in hair (back/side view clearly showing the clip in place).
        - *Jewelry (Earrings, Pendants, Bracelets, Bangles, Rakhis):* Worn naturally on an ear, neck, or wrist in soft daylight.
        - *Utility Items (Bookmarks, Keychains, T-Shirts):* Bookmark placed inside an open book, keychain attached to a bag/keys, or t-shirt worn naturally.
        - *Any Other Product:* Shown in its most logical, authentic real-world usage or display setting.
     2. `02_side_view_left.webp` — **Multiple Angle 1 (Left / 45-Degree Three-Quarter View):**
        Clean studio view rotated 45 degrees to the left side to show 3D depth, thickness, edges, and side silhouette.
     3. `03_side_view_right_back.webp` — **Multiple Angle 2 (Right / Opposite or Rear Profile View):**
        Clean studio view rotated to the opposite side or back profile to show the other side's edges, hardware, clip/clasp mechanism, or rear finish.
     4. `04_side_view_angled_macro.webp` — **Multiple Angle 3 (Angled Close-Up Perspective):**
        Tight diagonal angled close-up highlighting surface craftsmanship, hand-stitched threads, beadwork, resin clarity, or material texture with shallow depth of field.
  3. **Website Core Product Details (`product_details.md` & `product_details.json`):**
     Save both `product_details.md` and `product_details.json` inside that same folder containing:
     - `product_title`: SEO-friendly artisan product title.
     - `category`: Strictly ONE of: `Embroidery Hoops`, `Resin Jewelry`, `Resin Frames & Decor`, `Keychains & Bookmarks`, `Customized Apparel`, `Accessories`.
     - `short_craft_highlight`: Single-line punchy craft summary under 140 characters.
     - `full_artisan_description`: Rich, warm 3–4 sentence storytelling product description.
     - `detected_usage_context`: Brief note explaining how the AI identified the product and staged `01_in_use_example.webp`.
     - `images`: Relative paths for `00_original.<ext>`, `01_in_use_example.webp`, `02_side_view_left.webp`, `03_side_view_right_back.webp`, and `04_side_view_angled_macro.webp`.
  4. **Auto-Execution & Completion Report in Chat:**
     Verify on disk that all 4 `.webp` files + `product_details.json` exist (`[PASS]` / `[FAIL]` with exact KB sizes), and print **Product Title**, **Category**, **Short Craft Highlight**, and **Full Artisan Description** formatted cleanly for copying directly into the website form.

---

## Mode 2: Website Hero Banner
- **Trigger:** User attaches 1 or more product images and says `"give me banner"` (handled via Antigravity's built-in `image-generator`), or drops files into `input/banners/` (handled locally via `scripts/studio_engine.py` -> ComfyUI `http://127.0.0.1:8188`).
- **Action:** Generate one `16:9` widescreen website hero banner resized to `1600x900px` and compressed to `output/banners/banner_<timestamp>.webp` (`quality=82`, `method=6`, `exif=b""`, target `~250–350 KB`), arranging all provided products on a minimalist studio podium with clean left-side negative space and no gibberish text. Report the saved banner path and size in KB.

---

## Mode 3: Local Product Showcase Video (Zero Paid API)
- **Trigger:** User attaches a product image (or references a listing folder) and says `"make video"`, or drops an image into `input/videos/`.
- **Action:** NEVER use paid Veo or `gemini-omni` cloud video models. Ensure the 4 listing views exist for that product (generating them first via Antigravity's built-in image generator in chat or local ComfyUI via `conda run -n studio-env python3 scripts/studio_engine.py --once` if missing), then run `conda run -n studio-env python3 scripts/studio_engine.py --once` locally (via MoviePy/FFmpeg) to render a smooth 6-second `16:9` (`1920x1080`, `30fps`) showcase MP4 saved to `output/videos/<product_name>.mp4`.
