# SPDX-License-Identifier: MIT
from __future__ import annotations

import glob
import os
import tempfile
import time

from .display import begin_visual_render, restore_render_display, render_with_ui_feedback


def _expected_render_size(scene) -> tuple[int, int]:
    width = int(scene.render.resolution_x * scene.render.resolution_percentage / 100)
    height = int(scene.render.resolution_y * scene.render.resolution_percentage / 100)
    if width <= 0 or height <= 0:
        raise RuntimeError("Invalid render resolution")
    return width, height








def _clamp01(value: float) -> float:
    try:
        v = float(value)
    except Exception:
        return 0.0
    if v <= 0.0:
        return 0.0
    if v >= 1.0:
        return 1.0
    return v


def _linear_to_srgb01(value: float) -> float:
    """Approximate Standard/sRGB display transfer for render-buffer readback.

    The original 3ds Max BitmapIO plugin receives a high precision bitmap
    buffer, then quantizes it into VID.  This path avoids the intermediate
    8-bit PNG file and converts Blender's float Render Result/EXR buffer into
    the same 8-bit RGBA input expected by the VID writer.
    """
    v = _clamp01(value)
    if v <= 0.0031308:
        return 12.92 * v
    return 1.055 * (v ** (1.0 / 2.4)) - 0.055


def _byte_from_display01(value: float) -> int:
    return max(0, min(255, int(round(_clamp01(value) * 255.0))))


def _byte_from_linear_srgb(value: float) -> int:
    return max(0, min(255, int(round(_linear_to_srgb01(value) * 255.0))))


def _image_to_rgba_bytes(
    img,
    width: int | None = None,
    height: int | None = None,
    *,
    assume_linear: bool = True,
    unpremultiply: bool = True,
    force_unpremultiply: bool = False,
) -> tuple[int, int, bytearray]:
    """Convert a Blender image float buffer to top-to-bottom 8-bit RGBA bytes.

    Color capture uses this on floating-point EXR data rather than reading a temporary PNG.  RGB is treated as scene-linear and converted
    to Standard/sRGB bytes before VID palette/raw quantization.  Alpha remains
    linear/straight.  A conservative unpremultiply guard avoids black-fringe
    contamination on transparent sprite edges when a backend exposes premultiplied
    RGB in the render buffer.
    """
    if width is None or height is None:
        try:
            width = int(img.size[0])
            height = int(img.size[1])
        except Exception:
            width = int(width or 0)
            height = int(height or 0)
    if width <= 0 or height <= 0:
        raise RuntimeError("Rendered image has invalid size")

    pixels = list(img.pixels[:])
    expected = width * height * 4
    if len(pixels) < expected:
        raise RuntimeError(
            f"Rendered image pixel buffer is shorter than expected: got {len(pixels)}, expected {expected}"
        )

    out = bytearray(width * height * 4)
    for y in range(height):
        src_y = height - 1 - y
        for x in range(width):
            si = (src_y * width + x) * 4
            di = (y * width + x) * 4
            r = float(pixels[si + 0])
            g = float(pixels[si + 1])
            b = float(pixels[si + 2])
            a = _clamp01(float(pixels[si + 3]))
            if unpremultiply and 0.0001 < a < 0.9999:
                # EXR outputs written directly from a Blender compositor branch
                # are known to be premultiplied, so that path can request a
                # deterministic conversion. Other capture backends retain the
                # conservative heuristic for buffers that may already be straight.
                looks_premultiplied = (
                    r <= a + 1e-5 and g <= a + 1e-5 and b <= a + 1e-5
                )
                if force_unpremultiply or looks_premultiplied:
                    inv = 1.0 / a
                    r *= inv
                    g *= inv
                    b *= inv
            if assume_linear:
                out[di + 0] = _byte_from_linear_srgb(r)
                out[di + 1] = _byte_from_linear_srgb(g)
                out[di + 2] = _byte_from_linear_srgb(b)
            else:
                out[di + 0] = _byte_from_display01(r)
                out[di + 1] = _byte_from_display01(g)
                out[di + 2] = _byte_from_display01(b)
            out[di + 3] = _byte_from_display01(a)
    return width, height, out

def _render_result_rgba(
    context, *, unpremultiply: bool = True
) -> tuple[int, int, bytearray]:
    import bpy

    scene = context.scene
    width, height = _expected_render_size(scene)
    img = bpy.data.images.get("Render Result")
    if img is None:
        raise RuntimeError("Render Result is not available")

    # Blender exposes Render Result as float data.  Treat it as a high-precision
    # Max-like bitmap buffer, not as an already written PNG.
    return _image_to_rgba_bytes(
        img, width, height, assume_linear=True, unpremultiply=unpremultiply
    )


def _find_color_exr(tmpdir: str, prefix: str = "color") -> str:
    """Find an OpenEXR written by Blender or the temporary compositor."""
    candidates = [
        path for path in glob.glob(os.path.join(tmpdir, prefix + "*.exr"))
        if os.path.isfile(path) and os.path.getsize(path) > 0
    ]
    if not candidates:
        raise RuntimeError(
            f"Render finished but did not write the temporary OpenEXR buffer ({prefix})"
        )
    candidates.sort(key=lambda path: (os.path.getmtime(path), os.path.getsize(path)), reverse=True)
    return candidates[0]


def _wait_for_color_exr(
    tmpdir: str, timeout: float = 10.0, prefix: str = "color"
) -> str:
    """Wait briefly for Blender or the compositor to flush a render file."""
    deadline = time.monotonic() + max(0.1, float(timeout))
    last_error = None
    while time.monotonic() < deadline:
        try:
            return _find_color_exr(tmpdir, prefix=prefix)
        except RuntimeError as exc:
            last_error = exc
            time.sleep(0.05)
    raise last_error or RuntimeError("Temporary color OpenEXR was not created")


def _render_to_buffer_rgba(
    context,
    *,
    unpremultiply: bool = True,
    external_exr_dir: str | None = None,
    external_exr_prefix: str | None = None,
    temp_dir: str | None = None,
    temp_prefix: str = "color",
) -> tuple[int, int, bytearray]:
    """Render to a temporary 32-bit OpenEXR and read its float RGBA buffer.

    Blender 5.x may expose an empty ``Render Result`` image datablock even after
    rendering has completed.  A temporary OpenEXR is a stable, high-precision
    readback source and preserves the same scene-linear RGB/alpha data expected
    by the VID palette and writer.  The file is always removed after capture.
    """
    import bpy

    scene = context.scene
    width, height = _expected_render_size(scene)
    render = scene.render
    image_settings = render.image_settings

    old_filepath = render.filepath
    old_file_format = image_settings.file_format
    old_color_mode = image_settings.color_mode
    old_color_depth = image_settings.color_depth
    old_exr_codec = getattr(image_settings, "exr_codec", None)
    old_use_file_extension = getattr(render, "use_file_extension", None)
    old_display_mode = None
    owns_tmpdir = not bool(temp_dir)
    tmpdir = tempfile.mkdtemp(prefix="locoland_vid_color_") if owns_tmpdir else os.path.abspath(temp_dir)
    os.makedirs(tmpdir, exist_ok=True)
    temp_prefix = os.path.basename(str(temp_prefix or "color")).replace("\\", "_").replace("/", "_")
    loaded_image = None

    try:
        # Save a floating-point EXR, not an 8-bit image.  This is the Max-like
        # buffer path; no color-readback PNG or lossy intermediate is involved.
        render.filepath = os.path.join(tmpdir, temp_prefix)
        image_settings.file_format = "OPEN_EXR"
        image_settings.color_mode = "RGBA"
        image_settings.color_depth = "32"
        if hasattr(render, "use_file_extension"):
            render.use_file_extension = True
        try:
            image_settings.exr_codec = "ZIP"
        except Exception:
            pass

        old_display_mode = begin_visual_render(context, "color buffer pass")
        render_with_ui_feedback(
            context,
            write_still=True,
            label="color buffer pass",
            expected_path=os.path.join(tmpdir, temp_prefix),
        )

        is_compositor_exr = bool(external_exr_dir and external_exr_prefix)
        if is_compositor_exr:
            # VID-Z capture creates a separate compositor File Output branch.
            # The EXR contains Blender's native premultiplied RGBA values;
            # convert them to straight RGB during readback (not in the compositor).
            exr_path = _wait_for_color_exr(
                external_exr_dir, prefix=external_exr_prefix
            )
            unpremultiply = True
        else:
            exr_path = _wait_for_color_exr(tmpdir, prefix=temp_prefix)
        loaded_image = bpy.data.images.load(exr_path, check_existing=False)
        image_width = int(loaded_image.size[0])
        image_height = int(loaded_image.size[1])
        if (image_width, image_height) != (width, height):
            raise RuntimeError(
                "Temporary color buffer size does not match the requested render: "
                f"got {image_width}x{image_height}, expected {width}x{height}"
            )

        return _image_to_rgba_bytes(
            loaded_image,
            width,
            height,
            assume_linear=True,
            unpremultiply=unpremultiply,
            force_unpremultiply=bool(external_exr_dir and external_exr_prefix),
        )
    finally:
        if loaded_image is not None:
            try:
                bpy.data.images.remove(loaded_image)
            except Exception:
                pass
        try:
            restore_render_display(context, old_display_mode)
        except Exception:
            pass
        render.filepath = old_filepath
        try:
            image_settings.file_format = old_file_format
            image_settings.color_mode = old_color_mode
            image_settings.color_depth = old_color_depth
            if old_exr_codec is not None:
                image_settings.exr_codec = old_exr_codec
            if old_use_file_extension is not None:
                render.use_file_extension = old_use_file_extension
        except Exception:
            pass
        if owns_tmpdir:
            try:
                for path in glob.glob(os.path.join(tmpdir, "*")):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                os.rmdir(tmpdir)
            except OSError:
                pass

def _render_once_rgba(
    context,
    do_render: bool,
    *,
    unpremultiply: bool = True,
    external_exr_dir: str | None = None,
    external_exr_prefix: str | None = None,
    temp_dir: str | None = None,
    temp_prefix: str = "color",
) -> tuple[int, int, bytearray]:
    """Render through the active Blender engine or read an existing Render Result."""
    if do_render:
        return _render_to_buffer_rgba(
            context,
            unpremultiply=unpremultiply,
            external_exr_dir=external_exr_dir,
            external_exr_prefix=external_exr_prefix,
            temp_dir=temp_dir,
            temp_prefix=temp_prefix,
        )
    return _render_result_rgba(context, unpremultiply=unpremultiply)


def render_current_rgba(
    context,
    do_render: bool = True,
    *,
    unpremultiply: bool = True,
    external_exr_dir: str | None = None,
    external_exr_prefix: str | None = None,
    temp_dir: str | None = None,
    temp_prefix: str = "color",
) -> tuple[int, int, bytearray]:
    """Return RGBA bytes, optionally reading a compositor premultiplied EXR."""
    return _render_once_rgba(
        context,
        do_render,
        unpremultiply=unpremultiply,
        external_exr_dir=external_exr_dir,
        external_exr_prefix=external_exr_prefix,
        temp_dir=temp_dir,
        temp_prefix=temp_prefix,
    )


# -----------------------------------------------------------------------------
# Non-blocking still-render capture used by the Animation modal operator.
# This lets Blender dispatch Escape events while the renderer is active.
# -----------------------------------------------------------------------------

def begin_render_capture_async(
    context,
    label: str = "animation frame",
    *,
    unpremultiply: bool = True,
    external_exr_dir: str | None = None,
    external_exr_prefix: str | None = None,
    temp_dir: str | None = None,
    temp_prefix: str = "color",
) -> dict:
    """Start one EXR-backed render without blocking Blender's event loop.

    The returned session owns temporary render settings, handlers, and its
    temporary directory. Call ``finish_render_capture_async`` after the render
    complete handler fires, or ``cancel_render_capture_async`` on Escape.
    """
    import bpy

    scene = context.scene
    render = scene.render
    image_settings = render.image_settings
    owns_tmpdir = not bool(temp_dir)
    tmpdir = tempfile.mkdtemp(prefix="locoland_vid_color_") if owns_tmpdir else os.path.abspath(temp_dir)
    os.makedirs(tmpdir, exist_ok=True)
    temp_prefix = os.path.basename(str(temp_prefix or "color")).replace("\\", "_").replace("/", "_")
    state = {"done": False, "cancelled": False, "started": False, "cancel_requested": False}
    session = {
        "scene": scene,
        "render": render,
        "image_settings": image_settings,
        "tmpdir": tmpdir,
        "owns_tmpdir": owns_tmpdir,
        "temp_prefix": temp_prefix,
        "state": state,
        "handlers": [],
        "loaded_image": None,
        "cleaned": False,
        "old_filepath": render.filepath,
        "old_file_format": image_settings.file_format,
        "old_color_mode": image_settings.color_mode,
        "old_color_depth": image_settings.color_depth,
        "old_exr_codec": getattr(image_settings, "exr_codec", None),
        "old_use_file_extension": getattr(render, "use_file_extension", None),
        "old_display_mode": None,
        "unpremultiply": bool(unpremultiply),
        "external_exr_dir": external_exr_dir,
        "external_exr_prefix": external_exr_prefix,
    }

    def _on_init(_scene, *args):
        state["started"] = True

    def _on_complete(_scene, *args):
        state["done"] = True

    def _on_cancel(_scene, *args):
        state["done"] = True
        state["cancelled"] = True

    try:
        render.filepath = os.path.join(tmpdir, temp_prefix)
        image_settings.file_format = "OPEN_EXR"
        image_settings.color_mode = "RGBA"
        image_settings.color_depth = "32"
        if hasattr(render, "use_file_extension"):
            render.use_file_extension = True
        try:
            image_settings.exr_codec = "ZIP"
        except Exception:
            pass

        try:
            session["old_display_mode"] = begin_visual_render(context, label)
        except Exception:
            session["old_display_mode"] = None

        for collection, callback in (
            (bpy.app.handlers.render_init, _on_init),
            (bpy.app.handlers.render_complete, _on_complete),
            (bpy.app.handlers.render_cancel, _on_cancel),
        ):
            collection.append(callback)
            session["handlers"].append((collection, callback))

        result = bpy.ops.render.render("INVOKE_DEFAULT", write_still=True)
        if "CANCELLED" in result:
            raise RuntimeError(f"Blender cancelled render: {label}")
        # Some Blender contexts may complete the invoked render synchronously.
        if "FINISHED" in result and not state["done"]:
            state["done"] = True
        return session
    except Exception:
        _cleanup_async_render_session(context, session)
        raise


def async_render_capture_done(session: dict) -> bool:
    """Return True once Blender's render-complete/cancel handler has fired."""
    return bool((session or {}).get("state", {}).get("done", False))


def _cleanup_async_render_session(context, session: dict) -> None:
    """Restore all resources owned by an asynchronous EXR render session."""
    if not session or session.get("cleaned"):
        return
    session["cleaned"] = True
    import bpy

    image = session.get("loaded_image")
    if image is not None:
        try:
            bpy.data.images.remove(image)
        except Exception:
            pass

    for collection, callback in reversed(session.get("handlers", [])):
        try:
            collection.remove(callback)
        except Exception:
            pass
    session["handlers"] = []

    render = session.get("render")
    image_settings = session.get("image_settings")
    if render is not None:
        try:
            restore_render_display(context, session.get("old_display_mode"))
        except Exception:
            pass
        try:
            render.filepath = session.get("old_filepath", render.filepath)
        except Exception:
            pass
        try:
            if image_settings is not None:
                image_settings.file_format = session.get("old_file_format", image_settings.file_format)
                image_settings.color_mode = session.get("old_color_mode", image_settings.color_mode)
                image_settings.color_depth = session.get("old_color_depth", image_settings.color_depth)
                old_codec = session.get("old_exr_codec")
                if old_codec is not None:
                    image_settings.exr_codec = old_codec
                old_extension = session.get("old_use_file_extension")
                if old_extension is not None:
                    render.use_file_extension = old_extension
        except Exception:
            pass

    tmpdir = session.get("tmpdir")
    if tmpdir and session.get("owns_tmpdir", True):
        try:
            for path in glob.glob(os.path.join(tmpdir, "*")):
                try:
                    os.remove(path)
                except OSError:
                    pass
            os.rmdir(tmpdir)
        except OSError:
            pass


def finish_render_capture_async(context, session: dict) -> tuple[int, int, bytearray]:
    """Read the completed EXR and release its temporary render session."""
    import bpy

    state = session.get("state", {})
    if not state.get("done"):
        raise RuntimeError("Cannot read animation frame before Blender render finishes")
    if state.get("cancelled"):
        _cleanup_async_render_session(context, session)
        raise RuntimeError("Animation render cancelled")

    width, height = _expected_render_size(context.scene)
    try:
        external_dir = session.get("external_exr_dir")
        external_prefix = session.get("external_exr_prefix")
        is_compositor_exr = bool(external_dir and external_prefix)
        if is_compositor_exr:
            exr_path = _wait_for_color_exr(
                external_dir, timeout=10.0, prefix=external_prefix
            )
        else:
            exr_path = _wait_for_color_exr(
                session["tmpdir"], timeout=10.0,
                prefix=session.get("temp_prefix", "color"),
            )
        image = bpy.data.images.load(exr_path, check_existing=False)
        session["loaded_image"] = image
        image_width = int(image.size[0])
        image_height = int(image.size[1])
        if (image_width, image_height) != (width, height):
            raise RuntimeError(
                "Temporary animation color buffer size does not match the requested render: "
                f"got {image_width}x{image_height}, expected {width}x{height}"
            )
        return _image_to_rgba_bytes(
            image,
            width,
            height,
            assume_linear=True,
            unpremultiply=(
                True if is_compositor_exr
                else bool(session.get("unpremultiply", True))
            ),
            force_unpremultiply=is_compositor_exr,
        )
    finally:
        _cleanup_async_render_session(context, session)


def cancel_render_capture_async(context, session: dict) -> None:
    """Mark a render session for cancellation and clean it once Blender is done.

    Blender 5.3 exposes ``render.view_cancel`` for closing the render display,
    not for aborting the render job. The active modal render operator receives
    Escape directly; its render_cancel handler marks the session complete.
    """
    if not session or session.get("cleaned"):
        return
    state = session.setdefault("state", {})
    state["cancel_requested"] = True
    if state.get("done"):
        _cleanup_async_render_session(context, session)
