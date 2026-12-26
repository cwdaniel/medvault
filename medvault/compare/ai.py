"""Two-image MedGemma comparison of one aligned slice."""
from .. import analysis, ollama_client
from . import render, store

_MAX_SIZE = 896


def _differ(a, b):
    return (a or "").strip().lower() != (b or "").strip().lower()


def build_prompt(kind, info, context):
    older, newer = info.get("mov_scanner") or "unknown scanner", info.get("ref_scanner") or "unknown scanner"
    seq_new = info.get("seq_label") or "unknown sequence"
    seq_old = info.get("mov_label") or seq_new  # each image is named by its own series
    matched = "aligned" if kind == "adc" else "aligned and brightness-matched"
    lines = [
        "You are comparing two MRI/X-ray images of the same patient taken on different dates, "
        f"already {matched}.",
        f"Image 1: {info.get('mov_date') or 'unknown date'}, {seq_old}, {older}.   "
        f"Image 2: {info.get('ref_date') or 'unknown date'}, {seq_new}, {newer}.",
    ]
    if _differ(older, newer):
        lines.append("These scanners differ, so overall brightness or contrast differences are "
                     "expected and are NOT a change in the patient.")
    if kind == "adc":
        lines.append("These are quantitative ADC maps; brightness reflects water diffusion and is "
                     "comparable between dates.")
    if kind == "related":
        lines.append("The two images are related techniques, not identical sequences; compare "
                     "structures, not exact brightness.")
    if kind == "manual":
        lines.append("These two series were paired by the patient and may not be the same sequence; "
                     "say so if they look like different kinds of scan.")
    if context:
        lines.append(context)
    lines.append("In plain language: 1) what looks different between the dates and where, "
                 "2) what looks the same, 3) anything you can't judge from these images. "
                 "Keep it under 150 words. Don't diagnose.")
    return "\n".join(lines)


def compare_slice(set_id, earlier_uid, plane, index):
    """Returns (text, finding_id). Raises ValueError (render errors), OllamaError, VisionUnsupported.
    Nothing is stored unless the model call succeeds (finding_id is None if the comparison was
    deleted meanwhile)."""
    s = store.get_set(set_id)
    if not s:
        raise ValueError("comparison set not found")
    member = next((m for m in s["members"] if m["series_uid"] == earlier_uid), None)
    if not member:
        raise ValueError("series is not part of this comparison")
    wc, ww = render.shared_window(set_id, earlier_uid, plane, index, True)
    # no orientation letters: the model would read them as image content
    older = render.side_png(set_id, earlier_uid, plane, index, True, True, wc, ww, _MAX_SIZE,
                            markers=False)
    newer = render.side_png(set_id, s["reference_series_uid"], plane, index, True, True, wc, ww,
                            _MAX_SIZE, earlier_uid=earlier_uid, markers=False)
    prompt = build_prompt(s["kind"], member.get("info") or {}, analysis.patient_context(s["profile_id"]))
    text = analysis.clean_repeats(ollama_client.chat(
        prompt, images=[older, newer], system=analysis.SYSTEM, max_tokens=600))
    return text, store.add_compare_finding(set_id, earlier_uid, plane, index, text)
