# Locoland VID Exporter

A Blender 5.3+ add-on for exporting sprite resources used by Locoland. The add-on writes a compact **RES** resource of type **VID** and supports the two documented sprite layouts below.

Based on **AS1 VID Exporter** made by **Romalu86**: https://www.moddb.com/games/alien-shooter-expansions/downloads/alien-shooter-zombie-shooter-vid-exporters

<p align="center">
<b>Romalu86 permission</b>
<br>
<img src="permission.png" alt="Описание" width="75%">
</p>

## Installation

1. In Blender, open **Edit → Preferences → Add-ons**.
2. Choose **Install from Disk** and select `locoland_vid_exporter_v1.4.0.zip`.
3. Enable **Locoland VID Exporter**.
4. Open the 3D View sidebar with `N` and select the **Locoland VID** tab.

<p align="center">
<b>Blender UI</b>
<br>
<img src="usage.png" alt="Описание" width="75%">
</p>

## Export workflow

Choose an output path (the `.vid` extension is added automatically when omitted) and one export preset, then use one of the five render commands at the top of the single-panel UI:

- **Current Frame** — exports the current camera view.
- **8 Directions**, **16 Directions**, or **32 Directions** — renders turntable views into one VID.
- **Animation** — exports every Blender timeline frame from `frame_start` through `frame_end` into one VID, using the current camera view without rotating directions or using animation slots.

Frame Speed (ms), progress, output path, export preset, image dimensions and camera controls are all displayed in the same panel. Press **Setup Scene** before exporting. It creates the standard camera and Sun rig and applies the Locoland Cycles, color-management, transparent-film, sampling and world settings. The remaining controls stay disabled until the `Locoland Export Rig` collection is linked to the active scene. Delete or unlink that collection to enable Setup Scene again. Use **Apply** beside Camera to update the camera from the displayed values; **Reset** restores the standard camera settings. Camera defaults are height `176.0`, distance `176.0` (a 45-degree camera pitch), target Z `0.0`.

## Supported presets

| Preset | HEAD flags | Data layout |
| --- | ---: | --- |
| Object with Z | `0x001D` | Palette-indexed DATA with per-pixel 16-bit inline depth values. |
| Transparent Object | `0x001B` | Palette-indexed DATA with per-entry BGRA alpha and no inline depth. |

The `HEAD` record is exactly 10 bytes: `imageFlags`, `frameSpeed` in milliseconds, `frameCount`, `width`, and `height` (little-endian WORD values). The resource contains `HEAD`, `PAL `, and `DATA` only. `PAL ` stores 256 BGRA entries for these two profiles. Each `DATA` record uses row-oriented transparent-skip RLE; Object with Z stores 16-bit depth words before the palette indices in each visible run.

## VID Shadow Points

VID Shadow Points use a **Mode** selector instead of an enable checkbox:

| Mode | Behaviour |
| --- | --- |
| **None** | Do not generate shadow points or run a shadow-only pass. The VID DATA frame still contains a zero point-count WORD, as required by the frame layout. |
| **Alpha-Based** | Generate points from validated rendered Alpha, Position and camera Depth buffers. Invalid or missing Position samples are excluded rather than assigned synthetic heights. A selected Shadowcaster is rendered separately with the same validated passes. |
| **Shadow Volume** | Extract silhouette edges from evaluated source geometry along the game's shadow direction. Modifiers, animation and dependency-graph object instances are evaluated before extraction. A selected Shadowcaster is used as the geometry source directly, without rendering it. This mode is intended for opaque, well-formed mesh geometry. |
| **Silhouette** | Render the source object's cast shadow onto a temporary white ground, vectorize the outer and inner boundaries with their respective winding, then cast rays from ground-boundary samples toward the Sun and resolve the highest source surface hit into 3D VID points. A selected Shadowcaster is supported. |

**Object with Z** defaults to **Alpha-Based**; **Transparent Object** defaults to **None**. The mode default is applied when the user changes the export preset, not when the export is started, so an explicit user choice is preserved. The optional **Shadowcaster Object** is available in all three active modes: Alpha-Based renders its object tree in an isolated Position/Depth pass, Shadow Volume extracts silhouette edges from its evaluated geometry, and Silhouette renders its cast shadow and resolves source points by ray casting. It is excluded from the regular color render for the duration of export, and its original visibility is restored during cleanup. For dense meshes or large Geometry Nodes instance sets, Shadow Volume reports a non-blocking complexity warning; a simplified Shadowcaster is recommended for quicker exports and a cleaner silhouette.

Each frame stores a signed WORD point count (0–255), followed by signed `(x, y, z)` WORD triplets before the existing `top`, `height`, and image RLE fields. Every point generator uses the game convention `(x, row + z, z)`: it is the ground position below the visible point, while the third coordinate preserves its height. Shadow Volume uses the evaluated source mesh and game shadow direction to extract the silhouette boundary; Alpha-Based uses the validated rendered surface mask and depth samples. For open, transparent, alpha-cutout, highly fragmented or non-manifold geometry, use **Alpha-Based** mode. Silhouette mode is useful when a rasterized cast-shadow boundary gives a more stable outline than either raw mesh topology or the object's visible alpha contour.

## Frame timing

`Frame Speed (ms)` is synchronized with Blender's effective frame duration (`fps_base / fps`). Changing the Blender frame rate updates the VID millisecond value. Changing the VID millisecond value updates Blender's frame-rate settings while preserving the requested frame duration through `fps_base`.

## Palette generation

One palette is built from every pixel of every exported frame, so animation frames use stable indices. Transparent pixels reserve palette index zero. Up to 255 distinct visible colors are copied exactly; larger color sets use a frequency-weighted median-cut seed followed by weighted k-means refinement. No image sampling is used.

## Scene setup

The exporter manages a dedicated camera and lighting rig in the `Locoland Export Rig` collection. Lighting uses one configurable white Sun light with Position, Aiming At, Strength (default `5`), Angle (default `2.5°`) and one **Sun Shadows** checkbox. The Sun is parented to `LocolandCameraPivot`, so its world position and direction rotate with the camera during 8/16/32-direction exports and keep the same camera-relative lighting. The default Sun position is `(-100.0, -100.0, 188.694)` aiming at `(0, 0, 0)`. Press **Update Light** to apply the current values or **Reset** to restore the developer-specified defaults. Setup Scene configures Cycles GPU Compute, color management, transparent film, a `0.25 px` Cycles pixel filter width (`scene.cycles.filter_width`), render/viewport samples, denoising and the World surface color `(0.55, 0.60, 0.70)` at strength `0.25`; it creates the camera and Sun from the current settings. The render controls remain disabled until the rig collection is linked to the active scene. Removing or unlinking that collection enables Setup Scene again. Ordinary camera/light updates do not replace source material datablocks. Legacy exporter-owned fill/sky/bounce lights are removed when the Sun is updated, while unrelated user lights are left untouched. A legacy `AS1 VID Export Rig` collection is renamed in place when the new rig is created.

## Temporary files

Color capture renders to a temporary 32-bit OpenEXR and reads its floating-point RGBA buffer, avoiding Blender 5.x cases where the Render Result image datablock exposes an empty pixel array. The Object with Z workflow adds temporary compositor branches to the same Cycles render used for color. The Position branch reads world-space coordinates, extracts signed Z, writes the scalar to the blue channel of a temporary 32-bit OpenEXR, converts world height to projected screen pixels using the orthographic camera basis, and packs the result using the legacy VID-Z word scale. WORD zero is reserved for invalid shadow samples; real zero and negative heights remain representable. Alpha visibility is preset-specific and shared between palette quantization and data passes: **Object with Z** uses an alpha-byte cutoff of `127` (bytes `128–255` are retained; the Cycles data-pass threshold is `0.5`), while **Transparent Object** uses cutoff `0` (every non-zero alpha is retained; its pass threshold is `0.0`, and inline height data is not generated for that preset). This keeps cutout color and Position/Depth visibility aligned without discarding semi-transparent pixels from Transparent Object. A separate color branch converts premultiplied alpha to straight alpha and writes another temporary 32-bit OpenEXR, avoiding dark edge pixels without changing the normal compositor output. Because Position is not antialiased, isolated visible edge samples are filled from their nearest valid neighbours. No second depth render is performed. The original compositor is copied for the export and restored unchanged afterward. All intermediate files are stored in system temporary directories and removed in `finally` cleanup paths. Final VID files are written atomically through a temporary directory beside the target, and the temporary directory is removed after the write. No PNG previews, validation reports, or text sidecars are emitted.

## Code layout

### Add-on and export orchestration

- `__init__.py` — add-on metadata, Blender registration and unregistration, and synchronization-handler lifecycle.
- `operators.py` — Blender operators for scene setup, current-frame export, 8/16/32-direction rendering and modal timeline animation; dispatches the selected None, Alpha-Based, Shadow Volume or Silhouette generator and coordinates capture, shadowcaster isolation, progress, cleanup and VID writing.
- `properties.py` — Blender settings, VID shadow-mode and export-preset defaults, camera/light/FPS update callbacks, saved-scene migration, and handlers that invalidate current-frame shadow previews.
- `ui.py` — the single N-panel interface for render commands, presets, camera and Sun settings, output selection, progress, VID Shadow Points modes, and manual Silhouette preview controls.
- `export_modes.py` — the canonical Object with Z and Transparent Object profiles and their pixel-format, mesh, writer and flag settings.
- `scene_setup.py` — creation and synchronization of the camera/Sun rig, render configuration, export-object selection and isolation, model centering, camera framing and direction rotation.
- `progress.py` — shared export progress state, elapsed-time tracking and completion/reset behavior.
- `diagnostics.py` — consistent console logging and full Python traceback reporting for Blender-side failures.
- `production_report.py` — output-path validation and production preflight checks before an export starts.

### Render capture

- `render/__init__.py` — marks the render-capture helpers as an importable package for the add-on.
- `render/capture.py` — floating-point OpenEXR color capture, alpha handling, and synchronous/asynchronous render sessions used by stills and animation.
- `render/depth_capture.py` — temporary compositor setup and cleanup for the Cycles Position pass; converts world-space height into the legacy VID-Z words and fills missing visible edge samples.
- `render/depth_utils.py` — camera-space depth-range and projection helpers used by render setup.
- `render/display.py` — render-window visibility management and Blender render feedback helpers.
- `render/temp.py` — creation and safe cleanup of per-export temporary directories.
- `render/shadow_capture.py` — isolated Alpha/Position/Depth render for an optional Shadowcaster Object in Alpha-Based mode, including restoration of scene render visibility.
- `render/silhouette_capture.py` — renders the source cast shadow onto a temporary white ground, extracts oriented raster contours, recovers missed boundary ray samples from their eight shadow-mask neighbours, and resolves the highest valid source-surface intersections toward the Sun. Geometry Nodes instance sources remain enabled as shadow casters; if absolute luminance thresholding fails, a shadow-disabled reference render is differenced against the cast-shadow render.
- `render/silhouette_preview.py` — converts final VID shadow-point coordinates through the game's ground projection and the calibrated camera onto world ground, then creates, updates and removes a bright one-pixel viewport-only curve tagged with its source mode and frame.

### VID and resource encoding

- `vid/__init__.py` — marks the VID encoding helpers as an importable package for the add-on.
- `vid/palette.py` — shared adaptive BGRA palette construction, exact-color preservation and color quantization across all frames.
- `vid/constants.py` — shared per-preset alpha cutoffs and conversion to Blender's inclusive data-pass threshold.
- `vid/shadow_points.py` — Alpha-Based silhouette reconstruction, small-hole filling, clockwise multi-contour tracing, every-third-outline-pixel sampling, 3D Ramer-Douglas-Peucker simplification, near-straight turn removal, `(x, row + z, z)` coordinate encoding, bidirectional zero-width bridges and the 255-point frame limit.
- `vid/shadow_volume.py` — evaluated-scene geometry collection (including dependency-graph object instances), game-light front/back face classification, silhouette-edge tracing, camera-pixel/VID-Z projection, non-crossing contour bridges, and the 255-point frame budget for Shadow Volume mode.
- `vid/silhouette.py` — clockwise outer / counter-clockwise hole tracing from a rendered ground-shadow mask, eight-neighbour recovery for missed surface samples, 3D contour simplification, bridged multi-loop output, and the 255-point budget for Silhouette mode.
- `vid/writer.py` — indexed frame encoding, optional inline VID-Z words, optional shadow-point triplets, row-oriented transparent-skip RLE and output staging.
- `vid/resource.py` — little-endian RES container records and chunk serialization for VID resources.

### Development tooling

- `.vscode/build.py` — builds the installable add-on archive using the version in `__init__.py`.
- `.vscode/release_extension.py` — release automation for building the archive and creating/publishing the matching Git tag and GitHub release.
- `.vscode/tasks.json` — VS Code task definitions for the build and release workflows.

## Verification

The source is syntax-compiled and checked for dangling UI/operator/property references. A Blender 5.3+ runtime is required for final render-engine and scene integration tests.


## Single Sun lighting

The exporter uses one configurable Sun light named `Locoland Sun`. Its position
and aim are stored relative to `LocolandCameraPivot`. Set Strength (default `5`),
Angle (default `2.5°`), and the **Sun Shadows** checkbox, then press **Update Light**.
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
