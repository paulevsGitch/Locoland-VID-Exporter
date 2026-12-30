# Changelog

## 1.4.0

- Added the **Silhouette** shadow mode. It renders cast shadows, traces outer and inner contours, and resolves 3D VID points using ray casting toward a dedicated shadow light. Each boundary point uses the highest valid source-surface hit, with missed samples recovered only from neighbouring pixels within the same shadow mask.
- Added a dedicated Silhouette shadow light based on an independent copy of the configured `Locoland Sun`. The copy preserves the original light transform, parent, parent inverse, and rig orientation, while using independent light data with a 2-degree angular size and shadows enabled. The standard diffuse Sun remains unchanged.
- Added an isolated Silhouette shadow pass with a temporary frame width equal to twice its height. Original vertical camera framing is preserved, and pixel coordinates are remapped to the original VID frame. Temporary camera, render, world, visibility, and lighting changes are restored after the pass, and the temporary light is removed.
- Isolated Silhouette lighting from color rendering. Final diffuse/color passes continue to use the lighting configured in the plug-in panel. The dedicated light is created only for the shadow pass, and other scene lights are hidden only temporarily.
- Added mode-aware shadow previews for **Alpha-Based**, **Shadow Volume**, and **Silhouette**. Preview generation runs the selected mode's VID shadow-point pipeline and displays the resulting game-projected ground contour in the viewport. Previews are limited to the current frame and can be created, updated, or removed manually.
- Applied OpenLocoland's ground-projection transform `(x + 0.35z, y - 0.7z)` to Silhouette contour processing and previews. Original unprojected 3D outline points are retained in VID files for the game to project when constructing shadow volumes.
- Reworked Silhouette mask extraction to detect dark pixels on a white diffuse ground with a black, zero-strength World. Cycles diffuse and reflective bounce and denoising are disabled during the shadow-only pass to prevent ambient illumination and denoising from filling or smearing shadow regions. The configured 2-degree Sun angular size is retained to provide slightly softened shadows. Geometry Nodes shadow casters remain supported, and separate shadow components and inner contours are preserved without artificial mask dilation.
- Smoothed Silhouette contours using 2-pixel boundary sampling and 2.5-pixel contour simplification in the game-projection plane. Separate islands and holes are connected using deterministic, non-crossing bridges that respect existing contours and previously selected connections. The preview uses the same sampling and simplification settings.
- Changed the default VID shadow mode to **Alpha-Based** for new settings, the **Object with Z** preset, and legacy scenes without an explicitly saved mode. Existing explicit user selections are preserved.
- Made alpha visibility settings preset-specific and consistent across palette generation, pixel quantization, Position/Depth capture, and Alpha-Based shadow masks. **Object with Z** uses an alpha cutoff of 127 (pass threshold 0.5), while **Transparent Object** uses a cutoff of 0 (pass threshold 0.0). Inline height generation remains disabled for Transparent Object.
- Fixed model centering under rotated or scaled parents by applying the same world-space translation to each top-level transform root while preserving assembled part offsets.

## 1.3.0

- Added VID shadow point generation with X/Y/Z coordinate support and a limit of 255 points per frame.
- Added three shadow generation modes: None, Alpha-Based, and Shadow Volume.
- Implemented Alpha-Based shadow generation using Alpha, Depth, and Position passes, including negative height and invalid pixel handling.
- Implemented geometric silhouette extraction for Shadow Volume using evaluated geometry, with support for modifiers, Geometry Nodes, and instances.
- Added support for a separate Shadowcaster object in both shadow generation modes.
- Added performance warnings for overly complex Shadow Volume geometry.
- Fixed Shadowcaster visibility handling, including hidden collections and Geometry Nodes evaluation.
- Integrated shadow point generation into all export modes: single frame, directions, and animation.
- Updated preset defaults: Object with Z uses Shadow Volume; Transparent Object uses None.
- Fixed preset synchronization to preserve user-defined settings.
- Separated VID Shadow Points and Sun Shadows settings in the UI.
- Updated default camera settings: Height and Distance set to 176.0.
- Updated the default sun position to (-100.0, -100.0, 188.694).
- Restored and expanded the README Code layout section with descriptions of project modules.

## 1.2.0

- Camera background reference images now use Frame Method `Crop`.
- Camera and Sun settings synchronize automatically in both directions. Manual camera/light synchronization buttons were removed; Reset buttons remain.
- Added `Hide Render Window`, enabled by default.
- Consolidated color, Position and final VID staging output into one temporary directory beside the selected VID file per export. The directory is removed on success, failure and cancellation.
- Animation frames that Blender unexpectedly cancels are retried up to two additional times (three attempts total). Each attempt receives unique intermediate filenames and a short increasing delay; export stops after three failed attempts.
- Added detailed Blender console diagnostics for script-side errors, including the operation, Blender/Python versions and complete traceback.

## 1.1.0

- Added **Setup Scene** as the first action in the add-on. It creates the standard camera and lighting rig, switches the active 3D View to Camera View when possible, and applies the required Cycles, sampling, denoising, Film, color-management, filter-size, and World settings.
- Made scene setup state depend on the presence of the `Locoland Export Rig` collection: the rest of the interface stays disabled before setup, the setup action becomes disabled after setup, and removing the rig allows setup again.
- Replaced active `AS1` identifiers and output names with `Locoland` naming.
- Updated the default Sun to white with Strength `5` and direction `(-0.49, -0.35, 0.80)`, and renamed the intensity control to **Strength**.
- Added **Reset Sun** and **Reset Camera** actions to restore their default settings.
- Replaced the legacy Z-buffer capture path with a Cycles Position pass routed through the compositor. The world-space Z value is clamped with `max(z, 0)` and converted to the VID depth representation, avoiding a separate depth render and supporting transparent surfaces through the alpha-threshold pass setting.
- Added release automation: build and release scripts read the add-on version directly from `__init__.py`, and the VS Code **Release** task builds the ZIP before creating and publishing the matching Git tag and GitHub Release.

## 1.0.0

- Adapted the original AS1 VID exporter specifically for Locoland and Blender 5.3+, with English UI labels and Locoland-specific export presets and defaults.
- Consolidated the main render actions for the current frame, 8, 16, and 32 directions, and animation, with a shared progress indicator.
- Kept the two Locoland sprite layouts: **Object with Z** and **Transparent Object**. Removed unrelated legacy presets, VID validation UI, model import, debug/status panels, obsolete render-backend controls, Color Readback, Anti Aliasing, and Eevee sample overrides.
- Restricted VID output to the records used by Locoland (`HEAD`, `PAL `, and `DATA`) and the supported palette-indexed sprite layouts; removed unrelated legacy encoding branches and auxiliary format fields.
- Reworked palette generation to use pixels from all exported frames, preserve up to 255 visible colors exactly, reserve transparent index zero, and use weighted color quantization for larger palettes.
- Added the Locoland camera defaults, camera application controls, and bidirectional synchronization between VID Frame Speed (milliseconds) and Blender's frame rate. Output paths without an extension automatically receive `.vid`.
- Simplified the UI into one compact panel, removed obsolete lighting modes and multi-light presets, and retained a single configurable Sun light with Strength, Angle, Shadows, and an Update Light action.
- Removed Append/Merge and AutoScale functionality together with their implementation code.
- Fixed material restoration during Object with Z export and moved intermediate render/export files into temporary locations with cleanup, leaving only the final VID at the selected output path.
- Reworked color capture around a temporary 32-bit OpenEXR buffer to avoid empty Render Result pixel arrays in Blender 5.x.
- Changed Animation export to render Blender's timeline from `frame_start` through `frame_end` using the current camera view, without direction rotation or animation slots; added Escape cancellation and progress reset after completion.
- Added a native camera reference-image control with file loading, full opacity, and scale driven by image height relative to render height. The reference image remains viewport-only and is not included in the final render.
