"""Cut the video: the filmed shots (demo/film-live.mjs), the cards and terminal panels (demo/film-panels.mjs) and the
voiceover lines, by the edit list in edl.json, into one MP4 with captions and callouts burned in.

    docker run --rm -v "$WORK:/w" -v "$WORK/fonts:/fonts:ro" --entrypoint python3 \
      faultline-ffmpeg /demo/cut.py /w

<work>/edl.json: [{"src": "film" | "panel", "shot": "<shot or panel name>", "trim": [a, b]?, "line": i?, "over": bool?,
                   "pad": s?, "min": s?, "callouts": [{"text", "at", "dur"}]?}, ...]
<work>/voice/lines.json: [{"text", "file", "duration"}, ...]   (the voiceover, one file per line)

Each segment lasts as long as its line needs (plus `pad`), at least `min`: a shot longer than that is cut short; a
shot that runs out holds its last frame. Lines start 0.25 s into their segment.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

W = sys.argv[1]
# CAPTIONS=0, CALLOUTS=0, VOICE=0 leave each out (VOICE=0: a silent picture to narrate over); OUT names the file
CAPTIONS, CALLOUTS, VOICE = (os.environ.get(k, "1") != "0" for k in ("CAPTIONS", "CALLOUTS", "VOICE"))
OUT = os.environ.get("OUT", "hypocenter-demo.mp4")
OUT_W, OUT_H, FPS = 1920, 1080, 30
LEAD = 0.25


def run(args: list[str]) -> None:
    subprocess.run(args, check=True)


def probe(path: str) -> float:
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).decode())


edl = json.load(open(f"{W}/edl.json"))
voice = json.load(open(f"{W}/voice/lines.json"))
marks = json.load(open(f"{W}/film/marks.json"))       # {shot: {start, end}}, seconds into film/<shot>.webm
os.makedirs(f"{W}/seg", exist_ok=True)

segs, t_at = [], 0.0
for i, s in enumerate(edl):
    if s["src"] == "panel":
        src, a, b = f"{W}/panels/{s['shot']}.webm", 0.15, None
        b = probe(src) - 0.1
    else:
        src = f"{W}/film/{s['shot']}.webm"
        a, b = marks[s["shot"]]["start"] + 0.2, marks[s["shot"]]["end"] - 0.1
    if s.get("trim"):
        a, b = a + s["trim"][0], (a + s["trim"][1]) if s["trim"][1] is not None else b
    have = b - a
    line = voice[s["line"]] if s.get("line") is not None else None
    if s.get("over"):       # the line runs on over the next segments: this one lasts only `min` (or the shot)
        need = s.get("min") or have
    else:
        need = max(s.get("min", 0.0), (line["duration"] + LEAD + s.get("pad", 0.6)) if line else 0.0) or have
    use = min(have, need)
    hold = max(0.0, need - have)
    out = f"{W}/seg/{i:02d}.mp4"
    vf = f"fps={FPS},scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1"
    if hold > 0:
        vf += f",tpad=stop_mode=clone:stop_duration={hold:.3f}"
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{use:.3f}", "-i", src, "-vf", vf, "-an",
         "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", out])
    d = probe(out)
    segs.append({"file": out, "start": t_at, "dur": d, "line": s.get("line"), "callouts": s.get("callouts", []), "shot": s["shot"]})
    print(f"{i:02d} {s['shot']:<14} {t_at:6.2f}s +{d:5.2f}s  shot {have:5.2f}s  hold {hold:4.2f}s")
    t_at += d

with open(f"{W}/seg/list.txt", "w") as f:
    f.writelines(f"file '{s['file']}'\n" for s in segs)
run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", f"{W}/seg/list.txt", "-c", "copy", f"{W}/seg/video.mp4"])
total = probe(f"{W}/seg/video.mp4")
json.dump([{k: v for k, v in x.items() if k != "file"} | {"end": x["start"] + x["dur"]} for x in segs],
          open(f"{W}/seg/timeline.json", "w"), indent=1)       # when each shot starts and ends in the cut

# the voiceover: each line where its segment starts
inputs, parts = [], []
for k, s in enumerate(x for x in segs if x["line"] is not None):
    inputs += ["-i", f"{W}/voice/{voice[s['line']]['file']}"]
    ms = int((s["start"] + LEAD) * 1000)
    parts.append(f"[{k}:a]aresample=48000,adelay={ms}|{ms}[a{k}]")
if VOICE:
    mix = ";".join(parts) + ";" + "".join(f"[a{k}]" for k in range(len(parts))) + \
          f"amix=inputs={len(parts)}:normalize=0,apad,atrim=0:{total:.3f},loudnorm=I=-16:TP=-1.5[out]"
    run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", mix, "-map", "[out]", "-c:a", "pcm_s16le", f"{W}/seg/voice.wav"])


# captions (the line's words in chunks, timed by length) and callouts, as one ASS file
def ts(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def chunks(text: str, limit: int = 62) -> list[str]:
    """Caption blocks: a sentence end always breaks; a comma or colon breaks once the block is long enough; a block
    never runs past `limit` characters."""
    words, out, cur = re.sub(r"\[[^\]]*\]\s*", "", text).split(), [], ""
    for w in words:
        if cur and (len(cur) + 1 + len(w) > limit or cur.endswith((".", "?", "!", "..."))
                    or (cur.endswith((",", ":", ";")) and len(cur) >= 28)):
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return out + ([cur] if cur else [])


ass = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {OUT_W}", f"PlayResY: {OUT_H}", "WrapStyle: 0", "",
       "[V4+ Styles]",
       "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
       "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
       "MarginV, Encoding",
       "Style: Cap,Arial,40,&H00FFFFFF,&H00FFFFFF,&H00141414,&H64141414,1,0,0,0,100,100,0,0,3,14,0,2,200,200,54,1",
       "Style: Call,Arial,46,&H00FFFFFF,&H00FFFFFF,&H000C59E8,&H000C59E8,1,0,0,0,100,100,0,0,3,20,0,8,160,160,46,1",
       "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
for s in segs:
    if CAPTIONS and s["line"] is not None:
        line = voice[s["line"]]
        cs = chunks(line["text"])
        total_chars = sum(len(c) for c in cs) or 1
        t = s["start"] + LEAD
        for c in cs:
            d = line["duration"] * len(c) / total_chars
            ass.append(f"Dialogue: 0,{ts(t)},{ts(t + d)},Cap,,0,0,0,,{c}")
            t += d
    for c in (s["callouts"] if CALLOUTS else []):
        a = s["start"] + c.get("at", 0.4)
        ass.append(f"Dialogue: 1,{ts(a)},{ts(min(a + c.get('dur', s['dur']), s['start'] + s['dur'] - 0.1))},Call,,0,0,0,,"
                   r"{\fad(250,250)}" + c["text"])
open(f"{W}/seg/subs.ass", "w").write("\n".join(ass) + "\n")

fade = f"fade=t=in:st=0:d=0.6,fade=t=out:st={total - 0.8:.3f}:d=0.8"
vf = (f"subtitles={W}/seg/subs.ass:fontsdir=/w/fonts," if CAPTIONS or CALLOUTS else "") + fade
audio = (["-i", f"{W}/seg/voice.wav"], ["-af", f"afade=t=out:st={total - 0.8:.3f}:d=0.8", "-c:a", "aac", "-b:a", "192k"]) \
    if VOICE else ([], ["-an"])
run(["ffmpeg", "-v", "error", "-y", "-i", f"{W}/seg/video.mp4", *audio[0], "-vf", vf, *audio[1],
     "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", f"{W}/{OUT}"])
print(f"done: {W}/{OUT}  {probe(f'{W}/{OUT}'):.1f}s")
