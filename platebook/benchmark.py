"""Benchmark summary shared by the debug screen and live event metrics."""
import math


def benchmark_summary(fps, frames_total, predictions, t_read, t_resize, t_predict, total,
                      resize_factor, frame_skip, resolution, source_resolution,
                      resized_frames=None, t_record_resize=0.0,
                      t_detector=0.0, t_ocr=0.0, detector_calls=0, ocr_calls=0):
    """Compare measured per-frame processing cost against the realtime budget."""
    budget_ms = round(1000.0 / fps, 1) if fps and fps > 0 else None
    read_ms = round(t_read / frames_total * 1000, 1) if frames_total else 0
    resize_count = resized_frames if resized_frames else frames_total
    resize_ms = round(t_resize / frames_total * 1000, 1) if frames_total else 0
    resize_ms_per_op = round(t_resize / resize_count * 1000, 1) if resize_count else 0
    predict_ms = round(t_predict / predictions * 1000, 1) if predictions else 0
    predict_amortized_ms = round(t_predict / frames_total * 1000, 1) if frames_total else 0
    detector_ms = round(t_detector / predictions * 1000, 1) if predictions else 0
    ocr_ms = round(t_ocr / predictions * 1000, 1) if predictions else 0
    ocr_ms_per_call = round(t_ocr / ocr_calls * 1000, 1) if ocr_calls else 0
    pipeline_time = t_read + t_resize + t_predict
    per_frame_ms = round(pipeline_time / frames_total * 1000, 1) if frames_total else 0
    headroom = round(budget_ms / per_frame_ms, 2) if budget_ms and per_frame_ms else None
    resize_pct_of_frame = round(resize_ms / per_frame_ms * 100, 1) if per_frame_ms else 0
    resize_pct_of_budget = round(resize_ms / budget_ms * 100, 1) if budget_ms else None

    timings = {
        "source_fps": round(fps, 2) if fps else None,
        "duration_s": round(frames_total / fps, 1) if fps and fps > 0 else None,
        "realtime_budget_ms": budget_ms,
        "frames_total": frames_total,
        "frames_processed": predictions,
        "processed_every": frame_skip,
        "per_frame_ms": per_frame_ms,
        "read_ms": read_ms,
        "resize_ms": resize_ms,
        "resize_ms_per_op": resize_ms_per_op,
        "resized_frames": resize_count,
        "resize_pct_of_frame": resize_pct_of_frame,
        "resize_pct_of_budget": resize_pct_of_budget,
        "record_resize_ms": round(t_record_resize / frames_total * 1000, 1) if frames_total else 0,
        "predict_ms_per_prediction": predict_ms,
        "predict_ms_per_frame": predict_amortized_ms,
        "detector_ms_per_prediction": detector_ms,
        "ocr_ms_per_prediction": ocr_ms,
        "ocr_ms_per_call": ocr_ms_per_call,
        "detector_calls": detector_calls,
        "ocr_calls": ocr_calls,
        "total_s": round(total, 1),
        "headroom": headroom,
        "processing_resolution": f"{resolution[0]}x{resolution[1]}",
        "source_resolution": f"{source_resolution[0]}x{source_resolution[1]}",
        "resize_factor": resize_factor,
    }

    assessment = {"status": None, "status_text": None, "rows": []}

    def add(label, value, level):
        assessment["rows"].append({"label": label, "value": value, "level": level})

    if budget_ms and per_frame_ms:
        fixed_ms = max(per_frame_ms - predict_amortized_ms, 0.0)

        def est_headroom(skip):
            est_per_frame = fixed_ms + (predict_ms / skip if skip > 0 else predict_ms)
            return round(budget_ms / est_per_frame, 2) if est_per_frame > 0 else None

        if headroom >= 1.5:
            assessment["status"] = "ok"
            assessment["status_text"] = f"Comfortably ahead of realtime ({headroom}x)"
            add("Realtime headroom", f"{headroom}x faster than the camera — plate reads are ready well before the vehicle reaches the gate", "ok")
            if frame_skip > 2:
                lower = max(1, frame_skip // 2)
                est = est_headroom(lower)
                if est and est >= 1.3:
                    add("Optional", f"lower Frame Skip from {frame_skip} to {lower} to read plates twice as often (still ~{est}x faster than realtime)", "ok")
        elif headroom >= 1.0:
            assessment["status"] = "warn"
            assessment["status_text"] = f"Keeping up, but tight ({headroom}x)"
            add("Realtime headroom", f"{headroom}x faster than the camera — a busy scene or a second camera could push processing behind", "warn")
            margin_ms = budget_ms * 0.8
            needed_skip = math.ceil(predict_ms / max(margin_ms - fixed_ms, 1.0))
            if needed_skip > frame_skip:
                est = est_headroom(needed_skip)
                add("Suggestion", f"set Frame Skip to {needed_skip} — estimated ~{est}x headroom", "warn")
        else:
            assessment["status"] = "bad"
            assessment["status_text"] = f"Falling behind the camera ({headroom}x)"
            add("Realtime headroom", f"{headroom}x — processing falls behind the live stream and identification arrives late (the vehicle may already be through the gate)", "bad")
            margin_ms = budget_ms * 0.7
            needed_skip = math.ceil(predict_ms / max(margin_ms - fixed_ms, 1.0))
            if needed_skip > frame_skip:
                est = est_headroom(needed_skip)
                add("Suggestion", f"set Frame Skip to {needed_skip} (currently {frame_skip}) — estimated ~{est}x headroom", "warn")
                if needed_skip > 50:
                    add("Warning", "even with heavy frame skipping this setup cannot keep up — use a lower-resolution camera substream", "bad")

    if resize_factor and resize_factor < 1.0 and resize_ms:
        share = resize_pct_of_budget
        level = "bad" if share is not None and share >= 20 else ("warn" if share is not None and share >= 10 else "ok")
        detail = f" — {share}% of the {budget_ms} ms frame budget" if share is not None else ""
        add("Downscaling", f"Resizing costs {resize_ms} ms/frame ({resize_ms_per_op} ms per resize){detail}", level)

    return timings, assessment
