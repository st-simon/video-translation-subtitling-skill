import argparse
import csv
import re
import subprocess
import textwrap
import unicodedata
from pathlib import Path


ASS_STYLE = """[Script Info]
ScriptType: v4.00+
PlayResX: 960
PlayResY: 544
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Chinese,Hiragino Sans GB,29,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2.4,0,2,44,44,20,1
Style: Bilingual,Hiragino Sans GB,25,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,0,2,44,44,20,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""

BAND_HEIGHTS = {"zh": 88, "zh-en": 156}


def timestamp(ms, separator=","):
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if separator == ".":
        return f"{hours}:{minutes:02}:{seconds:02}.{fraction // 10:02}"
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"


def ass_text(text):
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")

def chinese_lines(text):
    lines = []
    for paragraph in text.splitlines():
        line, width = "", 0
        for token in re.findall(r"[!-~]+|[^\x00-\x7f]|\s+", paragraph):
            cells = sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in token)
            if width + cells > 58 and line.strip() and token not in "，。！？、；：）》」’”":
                lines.append(line.rstrip())
                line, width = "", 0
            if line or not token.isspace():
                line += token
                width += cells
        if line.strip():
            lines.append(line.rstrip())
    return lines


def band_events(ass_range, chinese, english=None):
    zh = chinese_lines(chinese)
    en = english.splitlines() if english else []
    occupied = 32 * len(zh) + (6 + 24 * len(en) if en else 0)
    height = BAND_HEIGHTS["zh-en" if english else "zh"]
    if occupied + 16 > height:
        raise ValueError(f"Split this cue to fit the subtitle band: {ass_range}")
    y = 544 + (height - occupied) // 2
    events = []
    for line in zh:
        position = rf"{{\an8\pos(480,{y})\fs27}}"
        events.append(f"Dialogue: 0,{ass_range},Chinese,,0,0,0,,{position}{ass_text(line)}")
        y += 32
    y += 6
    for line in en:
        position = rf"{{\an8\pos(480,{y})\fs21}}"
        events.append(f"Dialogue: 0,{ass_range},Bilingual,,0,0,0,,{position}{ass_text(line)}")
        y += 24
    return events


def export_subtitles(tsv, output, duration_ms, title, subtitle_band=False):
    with tsv.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source, delimiter="\t"))
    if not rows:
        raise ValueError("Subtitle table is empty")
    chinese_srt, english_srt, chinese_ass, bilingual_ass = [], [], [], []
    transcript = [f"# {title}｜中英对照文字稿", ""]
    previous_end = 0
    for index, row in enumerate(rows, start=1):
        start, end = int(row["start_ms"]), int(row["end_ms"])
        english, chinese = row["english"].strip(), row["chinese"].strip()
        if start < previous_end or not start < end <= duration_ms or not (english and chinese):
            raise ValueError(f"Invalid timing or blank text in cue {index}: {start}–{end} ms")
        previous_end = end
        english_wrapped = "\n".join(textwrap.wrap(english, width=66, break_long_words=False, break_on_hyphens=False))
        srt_range = f"{timestamp(start)} --> {timestamp(end)}"
        english_srt.append(f"{index}\n{srt_range}\n{english_wrapped}\n")
        chinese_srt.append(f"{index}\n{srt_range}\n{chinese}\n")
        ass_range = f"{timestamp(start, '.')},{timestamp(end, '.')}"
        if subtitle_band:
            chinese_ass.extend(band_events(ass_range, chinese))
            bilingual_ass.extend(band_events(ass_range, chinese, english_wrapped))
        else:
            chinese_ass.append(f"Dialogue: 0,{ass_range},Chinese,,0,0,0,,{ass_text(chinese)}")
            use_english = r"\N{\fs20}" + ass_text(english_wrapped)
            bilingual_ass.append(f"Dialogue: 0,{ass_range},Bilingual,,0,0,0,,{ass_text(chinese)}{use_english}")
        transcript.extend([f"**{timestamp(start)[:-4]}**  ", english + "  ", chinese.replace("\n", " "), ""])
    for name, cues in (("en", english_srt), ("zh", chinese_srt)):
        (output / f"{name}.srt").write_text("\n".join(cues), encoding="utf-8")
    for name, cues in (("zh", chinese_ass), ("zh-en", bilingual_ass)):
        style = ASS_STYLE
        if subtitle_band:
            style = style.replace("PlayResY: 544", f"PlayResY: {544 + BAND_HEIGHTS[name]}")
        (output / f"{name}.ass").write_text(style + "\n".join(cues) + "\n", encoding="utf-8")
    (output / "transcript.md").write_text("\n".join(transcript), encoding="utf-8")
    return len(rows)


def render(video, ffmpeg, output, start, duration, names, fonts, subtitle_band=False, audio_track=None):
    seek = ["-ss", str(start)] if start else []
    limit = ["-t", str(duration)] if start else []
    audio = ["-c:a", "aac", "-b:a", "128k"] if start else ["-c:a", "copy"]
    extra_input = [*seek, "-i", str(audio_track)] if audio_track else []
    audio_map = "1:a:0" if audio_track else "0:a:0"
    for name in names:
        video_filter = f"ass={name}.ass:fontsdir={fonts}"
        if subtitle_band:
            height = BAND_HEIGHTS[name]
            video_filter = f"pad=iw:ih+ceil(ih*{height}/1088)*2:0:0:black,{video_filter}"
        with (output / f"{name}.ffmpeg.log").open("wb") as log:
            subprocess.run(
                [ffmpeg, "-hide_banner", "-nostdin", "-y", *seek, "-i", str(video),
                 *extra_input, *limit, "-map", "0:v:0", "-map", audio_map,
                 "-vf", video_filter, "-c:v", "libx264",
                 "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
                 *audio, "-movflags", "+faststart", f"{name}.mp4"],
                cwd=output, stderr=log, check=True,
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("tsv", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--title", help="Title for the bilingual transcript")
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--fonts", type=Path, default=Path("/System/Library/Fonts"))
    parser.add_argument("--subtitle-band", action="store_true", help="Place subtitles below the source picture")
    parser.add_argument("--audio-track", type=Path, help="Use a synchronized replacement audio track")
    parser.add_argument("--names", nargs="+", choices=("zh", "zh-en"), default=["zh", "zh-en"])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    count = export_subtitles(args.tsv, args.output, round(args.duration * 1000),
                             args.title or args.video.stem, args.subtitle_band)
    audio_track = args.audio_track.resolve() if args.audio_track else None
    render(args.video.resolve(), args.ffmpeg, args.output, args.start, args.duration, args.names,
           args.fonts.resolve(), args.subtitle_band, audio_track)
    print(f"{count} cues, {args.duration:.3f} seconds")


if __name__ == "__main__":
    main()
