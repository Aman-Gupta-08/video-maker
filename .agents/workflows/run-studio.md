---
description: Zero-prompt cloud-to-local ComfyUI product studio runner using conda studio-env (Apple Silicon MPS)
---
// turbo-all

# Run Local Product Studio Pipeline (`studio-env`)

Automatically run the local ComfyUI + `scripts/studio_engine.py` pipeline whenever Antigravity's built-in image generator hits a quota/cooldown limit or when batch-processing `input/` folders. Never pause for manual commands or follow-up questions.

## 1. Ensure Input Image Is Staged
Verify that the uploaded product photo is saved inside `input/listings/` (or `input/banners/` for hero banners, `input/videos/` for showcase videos).

```sh
ls -la input/listings input/banners input/videos
```

## 2. Ensure Local ComfyUI Server Is Running on Port 8188 (Apple Silicon MPS)
Check `http://127.0.0.1:8188/system_stats`. If it does not respond, launch ComfyUI in `studio-env` cleanly in the background and wait until port `8188` is ready.

```sh
if ! curl -sf http://127.0.0.1:8188/system_stats > /dev/null; then
  nohup conda run -n studio-env python3 ComfyUI/main.py --listen 127.0.0.1 --port 8188 --force-fp16 > /tmp/comfyui.log 2>&1 &
  for i in $(seq 1 60); do
    if curl -sf http://127.0.0.1:8188/system_stats > /dev/null; then
      break
    fi
    sleep 2
  done
fi
curl -sf http://127.0.0.1:8188/system_stats | head -c 300
```

## 3. Run Studio Engine (`--once`) in `studio-env`
Always invoke `scripts/studio_engine.py` with `conda run -n studio-env python3` so `pyyaml`, `moviepy`, `pillow`, and PyTorch MPS are used automatically. This generates:
- `output/listings/<product_slug>_<timestamp>/00_original.<ext>`
- `01_in_use_example.webp` (smart real-world usage/placement shot, `1200x1200`)
- `02_side_view_left.webp` (left 45-degree view, `1200x1200`)
- `03_side_view_right_back.webp` (right/opposite or rear profile view, `1200x1200`)
- `04_side_view_angled_macro.webp` (angled craft close-up view, `1200x1200`)
- `product_details.md` and `product_details.json`

```sh
conda run -n studio-env python3 scripts/studio_engine.py --once
```

## 4. Verify Bundle & Print Core Product Details
Locate the newest folder in `output/listings/`, inspect `product_details.json`, verify exact KB sizes (`[PASS]` / `[FAIL]`), and display **Product Title**, **Category**, **Short Craft Highlight**, and **Full Artisan Description** directly in chat ready to copy into the website form.

```sh
LATEST_DIR=$(ls -td output/listings/*/ | head -n 1)
echo "FOLDER=$LATEST_DIR"
ls -lh "$LATEST_DIR"
cat "${LATEST_DIR}product_details.json"
```
