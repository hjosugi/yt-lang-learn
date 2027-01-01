"""Reproduce the overlap study with AMI annotations or one recording. No playback."""

import argparse
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

from ytll.asr import RATE, from_s16, read_pcm
from ytll.db import Store, data_dir
from ytll.engine import Engine
from ytll.speakers import _load

if __package__:
    from .check_live_speech import RESPONSES, annotated, match_words, packets, replay
else:
    from check_live_speech import RESPONSES, annotated, match_words, packets, replay

DURATION = 240_000
NITE = "{http://nite.sourceforge.net/}"
BACKCHANNEL = "id(ami_da_1)"  # ontologies/da-types.xml in the AMI archive


def words(z, meeting):
    for who in "ABCD":
        name = f"{meeting}.{who}"
        root = ET.fromstring(z.read(f"words/{name}.words.xml"))
        positions = {w.attrib[NITE + "id"]: i for i, w in enumerate(root)}
        acts = ET.fromstring(z.read(f"dialogueActs/{name}.dialog-act.xml"))
        labels = {}
        for act in acts.iter("dact"):
            pointer = act.find(NITE + "pointer[@role='da-aspect']")
            if pointer is None:
                continue
            label = pointer.attrib["href"].split("#")[-1]
            for child in act.findall(NITE + "child"):
                ids = re.findall(r"id\(([^)]+)\)", child.attrib["href"])
                for i in range(positions[ids[0]], positions[ids[-1]] + 1):
                    if i in labels and labels[i] != label:
                        raise ValueError(f"Conflicting labels in {name} at {i}")
                    labels[i] = label
        for i, word in enumerate(root):
            if word.tag != "w" or word.get("punc") or not word.text:
                continue
            a, b = (round(1000 * float(word.get(k, "-1"))) for k in ("starttime", "endtime"))
            if 0 <= a < b:
                yield a, b, who, word.text.lower(), labels.get(i)


def intervals(ref):
    """Sweep half-open word intervals and count distinct speakers, even at shared endpoints."""
    active = set()
    previous = None
    for at, change, index in sorted(
        (t, d, i) for i, (a, b, *_) in enumerate(ref) for t, d in [(a, 1), (b, -1)]
    ):
        if active and at > previous and len({ref[i][2] for i in active}) >= 2:
            yield previous, at, active.copy()
        if change == 1:
            active.add(index)
        else:
            active.remove(index)
        previous = at


def bouts(parts, gap):
    first = last = None
    members = set()
    for start, end, indices in parts:
        if last is None or start - last > gap:
            if last is not None:
                yield first, last, members
            first, members = start, set()
        members.update(indices)
        last = end
    if last is not None:
        yield first, last, members


def examine(ref):
    parts = list(intervals(ref))
    counts = Counter(meetings=1, words=len(ref))
    touched = set()
    for a, b, members in parts:
        counts["ms"] += b - a
        if len({ref[i][2] for i in members}) >= 3:
            counts["three_ms"] += b - a
        touched.update(members)
    for i in touched:
        _, _, _, text, label = ref[i]
        if label is None:
            counts["unlabelled"] += 1
            continue
        counts["labelled"] += 1
        reply = text in RESPONSES
        back = label == BACKCHANNEL
        counts["reply"] += reply
        counts["back"] += back
        counts["both"] += reply and back
    for gap in (0, 100):
        for a, b, indices in bouts(parts, gap):
            label = f"{gap}_{'short' if b - a < 300 else 'long'}"
            counts[label] += 1
            counts[label + "_back"] += any(ref[i][-1] == BACKCHANNEL for i in indices)
            counts[label + "_ms"] += b - a
    return counts


def corpus(path):
    with ZipFile(path) as z:
        meetings = sorted(
            name.split("/")[1].split(".")[0] for name in z.namelist() if name.endswith(".A.dialog-act.xml")
        )
        total = Counter()
        for meeting in meetings:
            # AMI release notes flag the timing on one of its channels.
            if meeting == "TS3009c":
                continue
            total.update(examine(list(words(z, meeting))))
        return total


def time_mask(ref):
    active = np.zeros(DURATION, bool)
    for a, b, _ in intervals(ref):
        active[max(0, a) : max(0, b)] = True
    return active


def raw_overlap(model, packet_list):
    # The three two-speaker classes in pyannote segmentation-3.0 are the last three.
    meta = model.get_modelmeta().custom_metadata_map
    width = int(meta["receptive_field_size"])
    shift = int(meta["receptive_field_shift"])
    result = np.zeros(DURATION, dtype=bool)
    for start, pcm in packet_list:
        samples = from_s16(np.frombuffer(pcm, "<i2"))
        output = model.run(None, {"x": samples[None, None, :]})[0][0]
        probs = np.exp(output)
        if output.shape[1] != 7 or not np.allclose(probs.sum(axis=1), 1, atol=0.001):
            raise ValueError("Expected the 7 log posteriors from segmentation-3.0")
        # Evaluate each millisecond at its midpoint, extending the outermost frames to the cut.
        times = np.arange(len(samples) // 16) * 16 + 8
        nearest = np.rint((times - (width - 1) / 2) / shift).astype(int).clip(0, len(output) - 1)
        mask = probs[:, 4:].sum(axis=1)[nearest] >= 0.5
        result[start : start + len(mask)] = mask
    return result


def speaker_overlap(diarizer, cuts):
    rows = []
    for start, samples in cuts:
        for row in diarizer.process(samples).sort_by_start_time():
            a = max(0, round(row.start * 1000))
            b = min(len(samples) // 16, round(row.end * 1000))
            if a < b:
                rows.append((start + a, start + b, int(row.speaker)))
    return time_mask(rows)


def measure(ref, words, pieces, masks):
    """Keep word matches, time overlap, and possible second-pass coverage separate."""
    truth = time_mask(ref)
    score = Counter(truth_ms=int(truth.sum()), total_packets=len(pieces))
    selected = {}
    for name, mask in {**masks, "oracle": truth}.items():
        score[name + "_ms"] = int(mask.sum())
        score[name + "_ok"] = int((truth & mask).sum())
        if name in ("live", "oracle"):
            selected[name] = np.zeros_like(truth)
            for start, pcm in pieces:
                stop = start + len(pcm) // (2 * RATE // 1000)
                if mask[start:stop].any():
                    selected[name][start:stop] = True
                    score[name + "_packets"] += 1

    overlap = {
        i
        for i, (a, b, who, _) in enumerate(ref)
        if any(who != s and min(b, y) - max(a, x) >= 50 for x, y, s, _ in ref)
    }
    for tol in (250, 1000):
        score[f"hit_{tol}"] = len(match_words(ref, words, tol) & overlap)
    matched = match_words(ref, words)
    for i, (a, b, _, word) in enumerate(ref):
        tags = ["overlap" if i in overlap else "other"]
        if i in overlap:
            tags.append("heavy" if 2 * truth[max(a, 0) : b].sum() >= b - a else "light")
            if i not in matched:
                for name, passes in selected.items():
                    score[name + "_covered"] += int(passes[(a + b) // 2])
        if word in RESPONSES:
            tags.append(tags[0] + "_reply")
        for name in tags:
            score[name] += 1
            score[name + "_hit"] += i in matched
    return score


def meeting_scores(folder, meeting):
    import onnxruntime as ort

    with ZipFile(folder / "ami.zip") as z:
        ref = annotated(z, meeting, 120_000, DURATION)
    samples = read_pcm(folder / (meeting + ".wav"), 120_000, DURATION)
    if len(samples) != DURATION * RATE // 1000:
        raise ValueError("Incomplete meeting")
    models = data_dir() / "models"
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"YTLL_HOME": tmp}):
        (Path(tmp) / "models").symlink_to(models, target_is_directory=True)
        with closing(Store()) as db:
            db.update_settings({"ai": "off", "speakers": "off", "asr_model": "auto"})
            with closing(Engine(db)) as engine:
                _, words, _ = replay(engine, samples, "en")

    pieces = list(packets(samples))
    diarizer, _ = _load(models / "speakers")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    model = ort.InferenceSession(str(models / "speakers" / "segmentation.onnx"), opts)
    live = ((at, from_s16(np.frombuffer(pcm, "<i2"))) for at, pcm in pieces)
    minutes = ((t * 1000, samples[t * RATE : (t + 60) * RATE]) for t in range(0, DURATION // 1000, 60))
    return measure(
        ref,
        words,
        pieces,
        {
            "live": speaker_overlap(diarizer, live),
            "minute": speaker_overlap(diarizer, minutes),
            "prob": raw_overlap(model, pieces),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("meetings", nargs="*")
    args = parser.parse_args()
    if not args.meetings:
        print(dict(corpus(args.folder / "ami.zip")))
    else:
        totals = Counter()
        for name in args.meetings:
            result = meeting_scores(args.folder, name)
            print(name, dict(result), flush=True)
            totals.update(result)
        print("total", dict(totals))
