# Locoland VID Exporter

A Blender 5.3+ add-on for exporting sprite resources used by Locoland. The add-on writes a compact `RES ` resource of type `VID ` and supports the two documented sprite layouts below.

Based on **AS1 VID Exporter** made by **Romalu86**: https://www.moddb.com/games/alien-shooter-expansions/downloads/alien-shooter-zombie-shooter-vid-exporters

**Romalu86 permission:**

<p align="center">
<img src="permission.png" alt="Описание" width="75%">
</p>

**Blender UI:**

<p align="center">
<img src="usage.png" alt="Описание" width="75%">
</p>

## Installation

1. Download the latest plugin ZIP (first button button) release from [releases section]("https://github.com/paulevsGitch/Locoland-VID-Exporter/releases")
2. In Blender, open **Edit → Preferences → Add-ons**.
3. Choose **Install from Disk** and select downloaded ZIP file.
4. Enable **Locoland VID Exporter** if it will not activate automatically.
5. Open the 3D View sidebar with `N` and select the **Locoland VID** tab.

## Export workflow

Choose an output path (the `.vid` extension is added automatically when omitted) and one export preset, then use one of the five render commands at the top of the single-panel UI:

- **Current Frame** — exports the current camera view.
- **8 Directions**, **16 Directions**, or **32 Directions** — renders turntable views into one VID.
- **Animation** — exports every Blender timeline frame from `frame_start` through `frame_end` into one VID, using the current camera view without rotating directions or using animation slots.

Frame Speed (ms), progress, output path, export preset, image dimensions and camera controls are all displayed in the same panel. Use **Apply** beside Camera to create or update the camera rig from the displayed values. Camera defaults are height `76.0406`, distance `64.9448`, target Z `0.0`.

## Supported presets

| Preset | HEAD flags | Data layout |
| --- | ---: | --- |
| Object with Z | `0x001D` | Palette-indexed DATA with per-pixel 16-bit inline depth values. |
| Transparent Object | `0x001B` | Palette-indexed DATA with per-entry BGRA alpha and no inline depth. |

The `HEAD` record is exactly 10 bytes: `imageFlags`, `frameSpeed` in milliseconds, `frameCount`, `width`, and `height` (little-endian WORD values). The resource contains `HEAD`, `PAL `, and `DATA` only. `PAL ` stores 256 BGRA entries for these two profiles. Each `DATA` record uses row-oriented transparent-skip RLE; Object with Z stores 16-bit depth words before the palette indices in each visible run.

## Frame timing

`Frame Speed (ms)` is synchronized with Blender's effective frame duration (`fps_base / fps`). Changing the Blender frame rate updates the VID millisecond value. Changing the VID millisecond value updates Blender's frame-rate settings while preserving the requested frame duration through `fps_base`.

## Palette generation

One palette is built from every pixel of every exported frame, so animation frames use stable indices. Transparent pixels reserve palette index zero. Up to 255 distinct visible colors are copied exactly; larger color sets use a frequency-weighted median-cut seed followed by weighted k-means refinement. No image sampling is used.

## Scene setup

The exporter manages a dedicated camera and lighting rig in the `Locoland Export Rig` collection. Lighting uses one configurable Sun light with Position, Aiming At, Light Intensity, Angle and one Shadows checkbox. Press **Update Light** to apply the current values. The exporter does not change the selected render engine or replace source material datablocks. Legacy exporter-owned fill/sky/bounce lights are removed when the Sun is updated, while unrelated user lights are left untouched. A legacy `AS1 VID Export Rig` collection is renamed in place when the new rig is created.

## Temporary files

Color capture renders to a temporary 32-bit OpenEXR and reads its floating-point RGBA buffer, avoiding Blender 5.x cases where the Render Result image datablock exposes an empty pixel array. The Object with Z workflow may also create a temporary EXR for the renderer depth pass. Both are stored in system temporary directories and removed in `finally` cleanup paths. Final VID files are written atomically through a temporary directory beside the target, and the temporary directory is removed after the write. No PNG previews, validation reports, or text sidecars are emitted.

## Code layout

- `operators.py` — Blender operators, compact lighting actions and export orchestration.
- `properties.py` — add-on settings and bidirectional FPS synchronization.
- `scene_setup.py` — camera and lighting rig setup, render-object selection/isolation and model centering.
- `render/capture.py` — Max-like floating-point color-buffer capture.
- `render/depth_capture.py` and `render/depth_utils.py` — inline VID-Z capture.
- `vid/palette.py` — shared adaptive BGRA palette and color quantization.
- `vid/writer.py` and `vid/resource.py` — VID frame encoding and RES container I/O.

## Verification

The source is syntax-compiled and checked for dangling UI/operator/property references. A Blender 5.3+ runtime is required for final render-engine and scene integration tests.


## Single Sun lighting

The exporter uses one configurable Sun light named `Locoland Sun`. Its position
and aim are stored relative to `LocolandCameraPivot`. Set Light Intensity, Angle
(default `2.5°`), and the single Shadows checkbox, then press **Update Light**.
The checkbox controls `Sun.data.use_shadow` directly. Legacy exporter-owned fill,
sky, bounce, and older key-light objects are removed when the Sun is updated;
unrelated user lights are left untouched. Existing scenes with the untouched
v1.1.3 angle default (`0.018` radians) are migrated to `2.5°` on first update.


## Animation export and camera reference image

- Blender 5.3 TIMER events may not expose an `event.timer` handle. The modal animation operator now checks this attribute safely when available and uses a monotonic-time throttle as a compatibility fallback.
- The Camera section includes a folder button beside Background Image. It opens Blender's file browser, loads supported image formats into `bpy.data.images`, and assigns the datablock as the native viewport-only camera reference image.

- **Animation** exports every integer Blender scene frame from `frame_start` through `frame_end` into a single VID, using the current camera view. It does not rotate directions or use animation slots.
- The Animation operator runs modally, so Escape is passed to Blender's active render operator; the export stops after Blender reports the render as cancelled and temporary files are cleaned.
- On successful completion, the progress display briefly reaches 100% and then resets to 0.
- **Camera Background Image** uses Blender's native `CameraBackgroundImage` reference image. It is shown in Camera View behind scene objects, is fully opaque, and is not included in final renders. Its `scale` is driven by the source image height divided by `scene.render.resolution_y`.
- Blender 5.3's native `CameraBackgroundImage` API does not expose an interpolation/filter property, so nearest-neighbour cannot be forced for this viewport-only reference image through the supported Python API.
