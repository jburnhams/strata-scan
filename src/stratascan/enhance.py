"""Period-faithful enhancement for scanned photographs (`mode="photos"`).

Middle-ground pipeline between `strata-stills` (learned look) and `strata-reels` (neutralise + LUT):
1. Classify the scan with `strata-models` `vision-language` (`system_preset="photo-context-v1"`, default model group `"small"`)
   to identify `side` (`front` / `back`), `era`, `medium`, `lighting`, `setting`, and `issues`. Photo backs are skipped untouched.
2. Optionally query `strata-models` `colour-estimate` for illuminant RGB gains, passed into `strata_python.tone.plan_photo_enhance`
   so aging cast fades without stripping warm indoor/tungsten ambience.
3. Apply black-pinned tonal enhancement (`strata_python.tone.apply_tone`): deeper true blacks, open shadow detail, recovered
   highlights, gentle clarity, skin-protected vibrance, and a subtle period-appropriate OKLab look.
4. Optionally run an image-generation model (`image-generate`, e.g. `flux3-klein` or `qwen-image-2.1-turbo`) and frequency-blend
   (`strata_python.tone.frequency_blend_detail`, which DIS-aligns automatically) so low-frequency colour/tone and ~90% of real
   film grain stay strictly from the scanned print while mid-frequency detail is nudged sharper.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any, cast

import cv2
import numpy as np
from strata_python import photo_meta, tone
from strata_python.clients import models as sm

APP = "strata-scan"
MODEL_GROUPS = frozenset({"small", "medium", "large"})
DETAIL_PROMPT = (
    "Subtle photographic detail restoration of this exact scanned photograph. "
    "Keep exact composition, faces, expressions, clothing, framing, period colour palette, and authentic film texture. "
    "Gently sharpen soft edges and fine detail without smoothing or adding artifacts."
)

ClassifyFn = Callable[[str, str], dict[str, Any]]
BackFn = Callable[[str, str], dict[str, Any]]
CornersFn = Callable[[str, str], Mapping[str, Sequence[float]]]
ColourFn = Callable[[str], tuple[float, float, float] | None]
DetailFn = Callable[[str, str, str], str]
UpscaleFn = Callable[[str, int, int, str], str]


def _parse_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("expected JSON object from photo-context-v1")
    return cast("dict[str, Any]", data)


DECIDE_QUESTIONS: dict[str, dict[str, Any]] = {
    "side": {
        "type": "choice",
        "instructions": "Front photograph or back of print?",
        "criteria": {
            "front": "The photographic image side",
            "back": "The paper back with handwriting, stamps, or blank paper",
        },
    },
    "medium": {
        "type": "choice",
        "instructions": "Photographic medium?",
        "criteria": {
            "colour_print": "Colour paper print",
            "bw_print": "Black and white print",
            "slide_reversal": "Slide or reversal film",
            "handwritten_back": "Back of photograph",
        },
    },
    "lighting": {
        "type": "choice",
        "instructions": "Primary lighting?",
        "criteria": {
            "daylight_sun": "Outdoor sunlight",
            "daylight_overcast": "Outdoor overcast or shade",
            "indoor_flash": "Indoor camera flash",
            "indoor_tungsten": "Warm indoor bulbs",
            "low_light": "Dim or night lighting",
        },
    },
    "yellow_cast": {"type": "noul", "instructions": "Noticeable yellow or amber aging cast?"},
    "magenta_cast": {"type": "noul", "instructions": "Noticeable magenta or pink colour shift?"},
    "crushed_shadows": {"type": "noul", "instructions": "Dark or crushed shadows needing local shadow lift?"},
    "blown_highlights": {"type": "noul", "instructions": "Bright or clipped highlights needing recovery?"},
}


def models_classify(path: str, model: str) -> dict[str, Any]:
    """Classify a scanned photo's side, medium, lighting, and issues via `strata-models` (`decide` or `vision-language`)."""
    if model == "decide":
        result = sm.run(
            "decide",
            {
                "state": "Classify this scanned photograph for period-faithful enhancement.",
                "images": [path],
                "questions": DECIDE_QUESTIONS,
            },
            app=APP,
        )
        ans = cast("dict[str, dict[str, Any]]", result.get("answers") or {})
        issues = [
            key
            for key in ("yellow_cast", "magenta_cast", "crushed_shadows", "blown_highlights")
            if float(ans.get(key, {}).get("noul", 0.0)) >= 0.55
        ]
        return {
            "side": str(ans.get("side", {}).get("choice") or "front"),
            "medium": str(ans.get("medium", {}).get("choice") or "colour_print"),
            "lighting": str(ans.get("lighting", {}).get("choice") or "daylight_sun"),
            "issues": issues,
        }
    params: dict[str, Any] = {
        "image": path,
        "preset": "photo-context-v1",
        "max_tokens": 2048,
    }
    if model not in MODEL_GROUPS and not model.endswith("-api"):
        params["temperature"] = 0.0
    result = sm.run("vision-language", params, model=model, app=APP)
    return _parse_json(str(result.get("text") or ""))


def models_read_back(path: str, model: str) -> dict[str, Any]:
    """Read handwritten notes, date, location, and people from a photo back via `strata-models` (`photo-back-v1`)."""
    params: dict[str, Any] = {
        "image": path,
        "preset": "photo-back-v1",
        "max_tokens": 2048,
    }
    if model not in MODEL_GROUPS and not model.endswith("-api"):
        params["temperature"] = 0.0
    result = sm.run("vision-language", params, model=model, app=APP)
    parsed = _parse_json(str(result.get("text") or ""))
    return photo_meta.normalize_back_meta(parsed).to_dict()


def models_corners(path: str, model: str) -> dict[str, list[float]]:
    """Locate normalized `0..1000` print corners (`tl`, `tr`, `br`, `bl`) in a phone/camera photo via `strata-models`."""
    params: dict[str, Any] = {
        "image": path,
        "preset": "photo-corners-v1",
        "max_tokens": 2048,
    }
    if model not in MODEL_GROUPS and not model.endswith("-api"):
        params["temperature"] = 0.0
    result = sm.run("vision-language", params, model=model, app=APP)
    parsed = _parse_json(str(result.get("text") or ""))
    out: dict[str, list[float]] = {}
    for key in ("tl", "tr", "br", "bl"):
        raw = parsed.get(key)
        if not isinstance(raw, (list, tuple)) or len(cast("Sequence[Any]", raw)) != 2:
            raise ValueError(f"missing corner {key!r} from photo-corners-v1")
        pair = cast("Sequence[Any]", raw)
        out[key] = [float(pair[0]), float(pair[1])]
    return out


def models_colour(path: str) -> tuple[float, float, float] | None:
    """Estimate illuminant RGB gains via `strata-models` `colour-estimate`, or None if neutral/missing."""
    result = sm.run("colour-estimate", {"image": path}, app=APP)
    gains = result.get("gains") or result.get("rgb")
    if isinstance(gains, (list, tuple)):
        vals = cast("list[Any] | tuple[Any, ...]", gains)
        if len(vals) == 3:
            r, g, b = (float(vals[0]), float(vals[1]), float(vals[2]))
            if r > 0 and g > 0 and b > 0:
                return (r, g, b)
    return None


def _detail_dimensions(
    path: str, *, max_side: int = 1408, max_pixels: int = 1_300_000, step: int = 16
) -> tuple[int, int] | None:
    """Compute aspect-ratio-matched `(width, height)` (multiples of `step`, bounded by pixel budget) for `image-generate`."""
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None or img.shape[0] <= 0 or img.shape[1] <= 0:
        return None
    h, w = int(img.shape[0]), int(img.shape[1])
    scale = min(1.0, max_side / float(max(w, h)), (max_pixels / float(w * h)) ** 0.5)
    tw = max(step, (int((w * scale) // step)) * step)
    th = max(step, (int((h * scale) // step)) * step)
    return (tw, th)


def models_detail(path: str, model: str, out_path: str) -> str:
    """Run `strata-models` `image-generate` conditioned on `path` and return the generated image path."""
    params: dict[str, Any] = {"prompt": DETAIL_PROMPT, "ref_images": [path]}
    dims = _detail_dimensions(path)
    if dims is not None:
        params["width"], params["height"] = dims
    result = sm.run(
        "image-generate",
        params,
        model=model,
        app=APP,
    )
    gen_path = str(result.get("path") or result.get("image") or "")
    if not gen_path or not os.path.isfile(gen_path):
        raise RuntimeError(f"image-generate returned no file for {model}")
    if os.path.abspath(gen_path) != os.path.abspath(out_path):
        img = cv2.imread(gen_path, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError(f"cannot read generated image {gen_path}")
        if not cv2.imwrite(out_path, img):
            raise RuntimeError(f"cannot write generated image {out_path}")
    return out_path


def models_upscale(path: str, width: int, height: int, out_path: str, *, model: str = "realplksr-nomos") -> str:
    """AI-upscale a `flux3-klein` detail output via `strata-models` `upscale` role (`realplksr-nomos`) to `(width, height)`."""
    result = sm.run(
        "upscale",
        {"image": path, "out": out_path, "width": int(width), "height": int(height)},
        model=model,
        app=APP,
    )
    up_path = str(result.get("path") or out_path)
    if not up_path or not os.path.isfile(up_path):
        raise RuntimeError(f"upscale returned no file for {model}")
    if os.path.abspath(up_path) != os.path.abspath(out_path):
        img = cv2.imread(up_path, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError(f"cannot read upscaled image {up_path}")
        if not cv2.imwrite(out_path, img):
            raise RuntimeError(f"cannot write upscaled image {out_path}")
    return out_path


def enhance_photo(
    src_path: str,
    out_path: str,
    *,
    context_model: str | None = "small",
    back_model: str | None = None,
    use_colour_estimate: bool = True,
    detail_model: str | None = None,
    mid_alpha: float = 0.30,
    grain_keep: float = 0.80,
    target_long_side: int | None = 3840,
    upscale_min_ratio: float = 1.6,
    grain_target_sigma: float = 1.4,
    classify: ClassifyFn = models_classify,
    read_back: BackFn = models_read_back,
    colour: ColourFn = models_colour,
    detail: DetailFn = models_detail,
    upscale_detail: UpscaleFn | None = models_upscale,
) -> dict[str, Any]:
    """Enhance one merged scanned photograph from `src_path` to `out_path`, reading handwriting on photo backs."""
    bgr = cast("np.ndarray[Any, np.dtype[np.uint8]] | None", cv2.imread(src_path, cv2.IMREAD_COLOR))
    if bgr is None:
        raise RuntimeError(f"cannot read photo {src_path}")

    context: Mapping[str, Any] = classify(src_path, context_model) if context_model is not None else {}
    initial_plan = tone.plan_photo_enhance(context)
    if initial_plan.skip:
        info: dict[str, Any] = {"skipped": True, "reason": initial_plan.reason, "context": dict(context)}
        if back_model is not None:
            info["back"] = read_back(src_path, back_model)
        return info

    wb_gains = colour(src_path) if use_colour_estimate else None
    plan = tone.plan_photo_enhance(context, wb_gain_rgb=wb_gains or (1.0, 1.0, 1.0))

    upscale_ratio = 1.0
    if target_long_side is not None and target_long_side > 0:
        bgr, upscale_ratio = tone.upscale_base_if_small(
            bgr, target_long_side=target_long_side, min_ratio=upscale_min_ratio
        )

    enhanced = tone.apply_tone(bgr, plan.tone)
    used_detail = False
    used_detail_upscale = False
    if detail_model is not None:
        with tempfile.TemporaryDirectory(prefix="stratascan-enhance-") as td:
            in_tmp = os.path.join(td, "tone.png")
            ai_tmp = os.path.join(td, "ai.png")
            if not cv2.imwrite(in_tmp, enhanced):
                raise RuntimeError(f"cannot write temporary enhanced image {in_tmp}")
            ai_path = detail(in_tmp, detail_model, ai_tmp)
            ai_bgr = cast("np.ndarray[Any, np.dtype[np.uint8]] | None", cv2.imread(ai_path, cv2.IMREAD_COLOR))
            if ai_bgr is not None:
                eh, ew = int(enhanced.shape[0]), int(enhanced.shape[1])
                if upscale_detail is not None and max(eh, ew) > max(int(ai_bgr.shape[0]), int(ai_bgr.shape[1])):
                    up_tmp = os.path.join(td, "ai_up.png")
                    try:
                        up_path = upscale_detail(ai_path, ew, eh, up_tmp)
                        up_bgr = cast(
                            "np.ndarray[Any, np.dtype[np.uint8]] | None", cv2.imread(up_path, cv2.IMREAD_COLOR)
                        )
                        if up_bgr is not None:
                            ai_bgr = up_bgr
                            used_detail_upscale = True
                    except (RuntimeError, OSError, sm.Unavailable, sm.JobFailed):
                        pass
                enhanced = tone.frequency_blend_detail(enhanced, ai_bgr, mid_alpha=mid_alpha, grain_keep=grain_keep)
                used_detail = True

    if upscale_ratio > 1.1:
        enhanced = tone.restore_upscale_grain(enhanced, upscale_ratio, max_target_sigma=grain_target_sigma)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if not cv2.imwrite(out_path, enhanced):
        raise RuntimeError(f"cannot write enhanced photo {out_path}")
    return {
        "skipped": False,
        "reason": plan.reason,
        "context": dict(context),
        "tone": asdict(plan.tone),
        "wb_gains": list(wb_gains) if wb_gains is not None else None,
        "detail_model": detail_model if used_detail else None,
        "detail_upscaled": used_detail_upscale,
        "upscale_ratio": round(upscale_ratio, 3),
    }
