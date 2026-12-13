---
trigger: always_on
---

# Workspace-Only E-Commerce Product Studio

## Core Principles
- **Zero-Prompt Execution:** Never explain prompts, never output prompt templates, and never ask follow-up questions when triggered below. Execute immediately.
- **Strict Product Fidelity:** Preserve exact product shape, proportions, colors, patterns, engravings/lettering (without inventing gibberish text), and material details across every output.
- **Standalone Outputs:** Every generated listing view must be a single, standalone `1:1` image file — **NEVER** generate a 2x2 grid, split-screen, or multi-panel collage.
- **Website Speed & WebP Optimization:** Save all generated listing and banner outputs as lightweight `.webp` images using Pillow (`quality=82`, `method=6`, `exif=b""` stripped metadata) with smart resolution caps so pages load fast without losing visual sharpness.

---

## Mode 1: Zero-Prompt Cutout, Multi-Angle Studio & Core Product Details Bundle
- **Trigger:** User attaches any product image in chat with NO text, or drops an image into `input/listings/`.
- **Action:** Execute all steps automatically without asking questions:
  1. **Dedicated Folder & Original Backup:**
     - Derive a clean lowercase `snake_case` `<product_slug>` and create a unique timestamped folder `output/listings/<product_slug>_<YYYYMMDD_HHMMSS>/` for every new product image so nothing is ever overwritten.
     - Save the raw uploaded image inside that folder as `00_original.<ext>`.
  2. **5 Separate Standalone `1:1` WebP Listing Images (Longest Edge ≤ `1200px`, Target `~100–220 KB`):**
     Generate 5 separate, standalone `1:1` `.webp` files (`quality=82`, `method=6`, `exif=b""`, longest edge capped at `1200px`) directly inside `output/listings/<product_slug>_<timestamp>/`:
     1. `01_nobg_cutout.webp` — **No-Background / Pure Isolated Cutout:** Remove the background cleanly via `rembg` preserving full `RGBA` alpha transparency (with crisp edges and 100% preserved details).
     2. `02_front_staged_room.webp` — **Front-Facing Aesthetic Background:** Place the exact product naturally in a styled real-world setting suited to its category (e.g., embroidery hoop hanging on a warm cream wall with soft window sunlight shadows above a wooden console table with a ceramic vase; resin jewelry on travertine stone; apparel on a clean studio rack/model).
     3. `03_angle_45deg_depth.webp` — **45-Degree Side / Three-Quarter Angle:** Rotate camera to a 45-degree angle against a complementary minimalist studio backdrop to showcase 3D layers, fabric/resin thickness, pearl rims, and hanging tassels/clasps.
     4. `04_macro_craft_detail.webp` — **Extreme Macro Craftsmanship Close-Up:** Tight macro shot highlighting hand-stitched embroidery threads, 3D fabric folds, beadwork, or resin gloss in crisp studio lighting.
     5. `05_lifestyle_scale.webp` — **Lifestyle Scale & Context Shot:** Wide-angle natural daylight lifestyle view showing realistic proportions and how the item looks in everyday decor or wear.
  3. **Website Core Product Details (`product_details.md` & `product_details.json`):**
     Analyze the product image and generate both `product_details.md` and `product_details.json` inside that same folder using the exact fields of the website **Core Product Details** admin form:
     - `product_title`: SEO-friendly artisan product title.
     - `category`: Classify strictly into ONE of: `Embroidery Hoops`, `Resin Jewelry`, `Resin Frames & Decor`, `Keychains & Bookmarks`, `Customized Apparel`, `Accessories`.
     - `short_craft_highlight`: Single-line punchy summary highlighting key handmade materials, customization options, and standout craft features (under 140 characters).
     - `full_artisan_description`: Rich, warm 3–4 sentence storytelling product description highlighting bespoke customization, handmade detailing, materials, and gifting appeal.
     - `social_caption`: Ready-to-post Instagram caption + hashtags.
     - `images`: Exact relative `.webp` file paths for `00_original.<ext>`, `01_nobg_cutout.webp`, `02_front_staged_room.webp`, `03_angle_45deg_depth.webp`, `04_macro_craft_detail.webp`, and `05_lifestyle_scale.webp`.
  4. **Work Completion Status & Copy-Paste Output in Chat:**
     Verify on disk that all 5 `.webp` files + `product_details.json` exist, print a **Work Completion Status** list showing each file's exact size in KB (`01_nobg_cutout.webp (118 KB) — [PASS]`), and display **Product Title**, **Category**, **Short Craft Highlight**, and **Full Artisan Description** formatted cleanly for direct copy-pasting into the website form.

---

## Mode 2: Website Hero Banner
- **Trigger:** User attaches 1 or more product images and says `"give me banner"` (or equivalent), or drops files into `input/banners/`.
- **Action:** Generate one `16:9` widescreen website hero banner resized to `1600x900px` and compressed to `output/banners/banner_<timestamp>.webp` (`quality=82`, `method=6`, `exif=b""`, target `~250–350 KB`), arranging all provided products on a minimalist studio podium with clean left-side negative space and no gibberish text. Report the saved banner path and size in KB.

---

## Mode 3: Local Product Showcase Video (Zero Paid API)
- **Trigger:** User attaches a product image (or references a listing folder) and says `"make video"`, or drops an image into `input/videos/`.
- **Action:** NEVER use paid Veo or `gemini-omni` cloud video models. Ensure the listing views exist for that product (generating them first if missing), then run `python3 scripts/studio_engine.py` locally (via MoviePy/FFmpeg) to render a smooth 6-second `16:9` (`1920x1080`, `30fps`) showcase MP4 saved to `output/videos/<product_name>.mp4`.
