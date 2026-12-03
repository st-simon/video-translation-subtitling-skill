"""Download a source or export reviewed subtitles and two ready-to-play videos."""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import render

PROJECT = Path(__file__).resolve().parents[3]


def ffmpeg_path(explicit):
    bundled = PROJECT / "work" / "bin" / "ffmpeg"
    candidate = explicit or shutil.which("ffmpeg") or str(bundled)
    return str(Path(shutil.which(candidate) or candidate).resolve(strict=True))


def download(args, ffmpeg):
    if urlsplit(args.url).scheme not in {"http", "https"}:
        raise ValueError("Supply a public HTTP or HTTPS video URL.")
    node = shutil.which("node")
    runtime = ["--js-runtimes", f"node:{node}"] if node else []
    args.job.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-overwrites",
        *runtime, "--ffmpeg-location", ffmpeg,
        "-f", "bv[height<=1080]+ba[language^=en]/bv[height<=1080]+ba/b[height<=1080]",
        "--merge-output-format", "mkv", "--remux-video", "mkv",
        "--progress", "--print", "after_move:filepath",
        "-o", str(args.job / "%(id)s.%(ext)s"), "--", args.url,
    ], check=True)


def duration_seconds(video, ffmpeg):
    probe = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-i", str(video), "-t", "0", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", probe.stderr)
    if not match:
        raise ValueError("Cannot determine a finite duration for the input video.")
    hours, minutes, seconds = map(float, match.groups())
    return hours * 3600 + minutes * 60 + seconds


def finish(args, ffmpeg):
    video = args.video.resolve(strict=True)
    duration = duration_seconds(video, ffmpeg)
    fonts = args.fonts or PROJECT / "work" / "fonts"
    if args.fonts is None and not fonts.is_dir():
        fonts = Path("/System/Library/Fonts")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".video-", dir=args.output) as temporary:
        stage = Path(temporary)
        count = render.export_subtitles(args.tsv, stage, round(duration * 1000), args.title or video.stem, True)
        audio = stage / "audio.m4a"
        subprocess.run([
            ffmpeg, "-v", "error", "-nostdin", "-i", str(video), "-map", "0:a:0", "-vn",
            "-af", f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,atrim=duration={duration}",
            "-c:a", "aac", "-b:a", "192k", str(audio),
        ], check=True)
        try:
            render.render(video, ffmpeg, stage, 0, duration, ["zh", "zh-en"], fonts.resolve(), True, audio.resolve())
        except subprocess.CalledProcessError:
            for log in sorted(stage.glob("*.ffmpeg.log"), key=lambda item: item.stat().st_mtime):
                print(f"{log.name}:\n" + "\n".join(log.read_text(errors="replace").splitlines()[-5:]), file=sys.stderr)
            raise
        for name in ("zh.mp4", "zh-en.mp4"):
            subprocess.run([
                ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", str(stage / name),
                "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-",
            ], check=True)
        for name in ("zh.mp4", "zh-en.mp4", "zh.srt", "en.srt", "transcript.md"):
            (stage / name).replace(args.output / name)
    print(f"{count} bilingual cues, {duration:.2f}s. Outputs: {args.output.resolve()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="1.0.0")
    subparsers = parser.add_subparsers(required=True)
    get = subparsers.add_parser("download", help="Download up to 1080p and preserve the selected audio stream")
    get.add_argument("url")
    get.add_argument("job", type=Path)
    get.add_argument("--ffmpeg")
    get.set_defaults(action=download)
    export = subparsers.add_parser("finish", help="Normalize audio and export the reviewed subtitle deliverables")
    export.add_argument("video", type=Path)
    export.add_argument("tsv", type=Path)
    export.add_argument("output", type=Path)
    export.add_argument("--title")
    export.add_argument("--fonts", type=Path)
    export.add_argument("--ffmpeg")
    export.set_defaults(action=finish)
    args = parser.parse_args()
    try:
        args.action(args, ffmpeg_path(args.ffmpeg))
    except subprocess.CalledProcessError as exc:
        parser.exit(exc.returncode, f"{args.action.__name__} failed. See the diagnostic above.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
