"""Prepare overlapping audio, transcribe individual clips, and export word timings."""
import argparse
import csv
import json
import re
import subprocess
import time
import wave
from pathlib import Path

MODEL = "mlx-community/whisper-large-v3-turbo"
COLUMNS = ["file", "offset_ms", "keep_from_ms", "keep_to_ms", "clip_end_ms"]


def prepare(args):
    work = args.work
    clips = work / "clips"
    clips.mkdir(parents=True, exist_ok=False)
    audio = work / "audio-16k.wav"
    subprocess.run([args.ffmpeg, "-v", "error", "-nostdin", "-n", "-i", str(args.video),
                    "-map", "0:a:0", "-vn", "-af", "aresample=async=1:first_pts=0",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio)], check=True)
    scan = subprocess.run([args.ffmpeg, "-hide_banner", "-nostdin", "-i", str(audio),
                           "-af", "silencedetect=n=-36dB:d=0.22", "-f", "null", "-"],
                          capture_output=True, text=True, check=True)
    silence = [(float(end) - float(span) / 2, float(span)) for end, span in re.findall(
        r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", scan.stderr)]
    with wave.open(str(audio)) as source, (work / "manifest.tsv").open("w", newline="") as file:
        rate = source.getframerate()
        frames = source.getnframes()
        cuts = [0]
        for target in range(32, max(32, frames // rate - 8), 32):
            candidates = [(abs(mid - target) / 7 - min(span, 1.6), mid)
                          for mid, span in silence if abs(mid - target) <= 7]
            edge = min(candidates)[1] if candidates else target
            cuts.append(round(edge * rate))
        cuts.append(frames)

        writer = csv.writer(file, delimiter="\t")
        writer.writerow(COLUMNS)
        for index, (lo, hi) in enumerate(zip(cuts, cuts[1:]), start=1):
            begin = max(0, lo - 2 * rate)
            end = min(frames, hi + 2 * rate)
            name = f"part-{index:03}.wav"
            source.setpos(begin)
            with wave.open(str(clips / name), "wb") as output:
                output.setparams(source.getparams())
                output.writeframes(source.readframes(end - begin))
            writer.writerow([name, *(round(sample * 1000 / rate) for sample in (begin, lo, hi, end))])
    print(f"{len(cuts)-1} clips covering {frames/rate:.3f}s of audio")


def read_manifest(work):
    with (work / "manifest.tsv").open(newline="") as file:
        return list(csv.DictReader(file, delimiter="\t"))


def transcribe_clips(args):
    from mlx_whisper import transcribe

    work = args.work
    output = work / "raw"
    output.mkdir(exist_ok=True)
    started = time.monotonic()
    clips = read_manifest(work)
    for index, clip in enumerate(clips, start=1):
        audio = work / "clips" / clip["file"]
        destination = output / audio.with_suffix(".json").name
        if not destination.exists():
            result = transcribe(str(audio), path_or_hf_repo=args.model, language=args.language,
                                condition_on_previous_text=False, word_timestamps=True)
            if result["text"].strip() and not any(s.get("words") for s in result["segments"]):
                raise RuntimeError(f"No word timings in {audio.name}")
            pending = destination.with_suffix(".json.tmp")
            pending.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            pending.replace(destination)
        print(f"{index}/{len(clips)} {destination.name}", flush=True)
    print(f"{args.model}, {len(clips)} files present, {time.monotonic()-started:.1f}s")


def collect(args):
    work = args.work
    clips = read_manifest(work)
    inputs = [(clip, work / "raw" / Path(clip["file"]).with_suffix(".json").name) for clip in clips]
    missing = [path.name for _, path in inputs if not path.is_file()]
    if missing:
        raise ValueError("Missing clip results: " + ", ".join(missing))
    rows = []
    for clip, path in inputs:
        offset, lo, hi, clip_end = (int(clip[key]) for key in COLUMNS[1:])
        result = json.loads(path.read_text(encoding="utf-8"))
        for segment in result["segments"]:
            for word in segment.get("words", []):
                start = offset + round(word["start"] * 1000)
                end = min(clip_end, offset + round(word["end"] * 1000))
                text = word["word"].strip()
                if text and offset <= start <= end and lo <= (start + end) / 2 < hi:
                    rows.append((start, end, text))
    if not rows:
        raise ValueError("No speech words with usable timestamps")
    with (work / "words.tsv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t")
        writer.writerow(["start_ms", "end_ms", "word"])
        writer.writerows(rows)
    print(f"{len(rows)} words exported from {len(inputs)} clips")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    setup = commands.add_parser("prepare")
    setup.add_argument("video", type=Path)
    setup.add_argument("work", type=Path)
    setup.add_argument("--ffmpeg", default="ffmpeg")
    setup.set_defaults(action=prepare)
    engine = commands.add_parser("transcribe")
    engine.add_argument("work", type=Path)
    engine.add_argument("--model", default=MODEL)
    engine.add_argument("--language", default="en")
    engine.set_defaults(action=transcribe_clips)
    assemble = commands.add_parser("collect")
    assemble.add_argument("work", type=Path)
    assemble.set_defaults(action=collect)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
