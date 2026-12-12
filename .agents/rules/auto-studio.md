---
trigger: always_on
---

# Workspace-Only E-Commerce Product Studio

## Core Principles
- **Zero-Prompt Execution:** Never explain prompts, never output prompt templates, and never ask follow-up questions when triggered below. Execute immediately.
- **Strict Product Fidelity:** Preserve exact product shape, proportions, colors, patterns, engravings/lettering (without inventing gibberish text), and material details across every output.
- **Standalone Outputs:** Every generated listing view must be a single, standalone `1:1` image file — **NEVER** generate a 2x2 grid, split-screen, or multi-panel collage.

---

## Mode 1: Zero-Prompt Separate Listing Images & Product Copy Bundle
- **Trigger:** User attaches an image in chat with NO text, or drops an image into `input/listings/`.
- **Action:** Execute all steps automatically without asking questions:
  1. **Dedicated Folder & Original Backup:**
     - Derive a clean lowercase `snake_case` `<product_slug>` (e.g., `rose_resin_earrings`). If `output/listings/<product_slug>/` already exists, append a timestamp suffix (`_<YYYYMMDD_HHMMSS>`) so nothing is overwritten.
     - Create `output/listings/<product_slug>/` and copy the original input image into it as `00_original.<ext>`.
  2. **4 Separate `1:1` Listing Images:**
     Classify the product (`Handmade Resin Jewelry`, `Embroidery Decor`, `Apparel`, `Watches/Accessories`, or `General`) and generate 4 standalone `1:1` PNG files directly inside `output/listings/<product_slug>/`:
     1. `01_front_hero.png` — Straight-on front hero view on a pure solid `#FFFFFF` white background with a soft studio shadow.
     2. `02_side_45deg.png` — 45-degree three-quarter side angle showing depth, edges, and hardware.
     3. `03_macro_detail.png` — Close-up macro shot highlighting craftsmanship, texture, embroidery stitches, or resin clarity.
     4. `04_lifestyle_use.png` — Natural daylight lifestyle/in-use shot showing realistic scale and proportions.
  3. **Website Product Caption & Description Files:**
     Analyze the product image and create both `output/listings/<product_slug>/product_details.md` and `output/listings/<product_slug>/product_details.json` containing:
     - **Product Title:** SEO-friendly e-commerce product title.
     - **Category & Tags:** Detected category + 5–8 search tags.
     - **Short Website Caption:** Punchy 1–2 line product card summary for the storefront.
     - **Full E-Commerce Description:** Engaging website product description highlighting handmade craftsmanship, aesthetic appeal, and gifting suitability.
     - **Key Highlights / Bullet Points:** 4–5 scannable bullet points (material, finish, craftsmanship, care instructions, ideal occasion).
     - **Social Media Caption:** Ready-to-post Instagram/product launch caption with relevant hashtags.
     - **Image Manifest:** Exact relative file paths to `00_original.<ext>`, `01_front_hero.png`, `02_side_45deg.png`, `03_macro_detail.png`, and `04_lifestyle_use.png`.
  4. **Chat Response Rule:**
     When triggered by an image attached in chat with no text, display the generated **Product Title**, **Website Description**, **Key Highlights**, and the **saved folder path** (`output/listings/<product_slug>/`) directly in chat.

---

## Mode 2: Website Hero Banner
- **Trigger:** User attaches 1 or more product images and says `"give me banner"` (or equivalent), or drops files into `input/banners/`.
- **Action:** Generate one `16:9` widescreen website hero banner saved to `output/banners/banner_<timestamp>.png` arranging all provided products on a minimalist studio podium with clean left-side negative space and no gibberish text.

---

## Mode 3: Local Product Showcase Video (Zero Paid API)
- **Trigger:** User attaches a product image (or references a listing folder) and says `"make video"`, or drops an image into `input/videos/`.
- **Action:** NEVER use paid Veo or `gemini-omni` cloud video models. Ensure all 4 separate listing views exist for that product (generating them first if missing), then run `python3 scripts/studio_engine.py` locally (via MoviePy/FFmpeg) to render a smooth 6-second `16:9` (`1920x1080`, `30fps`) showcase MP4 saved to `output/videos/<product_name>.mp4`.
