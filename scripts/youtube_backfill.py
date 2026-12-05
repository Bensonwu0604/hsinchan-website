#!/usr/bin/env python3
"""補齊已發布集數：加入節目播放清單、換上自訂縮圖、從字幕軌補回官網逐字稿

新功能上線前發布的集數不會自動享有這些好處，這支工具一次補齊。
可重複執行：已在清單裡的不會重複加入，已有逐字稿的不會覆蓋。

逐字稿的來源是我們自己上傳的繁體中文字幕軌（captions.download 只能
下載自己頻道的字幕，需要 youtube.force-ssl 權限，現有 refresh token 已具備）。
字幕每一句就是一句台詞，但不帶講者，所以補回的逐字稿不標主持人。

用法（在 GitHub Actions 由 youtube-backfill.yml 執行，需要 YT_* secrets）：
  python youtube_backfill.py
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_video as gv  # noqa: E402
from generate_video import _youtube_client, add_to_show_playlist  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "videos.json"


def parse_srt(text):
    """回傳 [(起始秒, 台詞), ...]"""
    cues = []
    for block in re.split(r"\r?\n\r?\n", text.strip()):
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", lines[1])
        if not m:
            continue
        h, mi, s, ms = map(int, m.groups())
        cues.append((h * 3600 + mi * 60 + s + ms / 1000, " ".join(lines[2:]).strip()))
    return cues


def transcript_from_captions(youtube, video_id, chapters):
    tracks = youtube.captions().list(part="snippet", videoId=video_id).execute().get("items", [])
    zh = next((t for t in tracks if t["snippet"]["language"] == "zh-TW"
               and t["snippet"].get("trackKind") != "asr"), None)
    if not zh:
        print(f"   {video_id}：沒有繁體中文字幕軌，略過逐字稿")
        return None
    srt = youtube.captions().download(id=zh["id"], tfmt="srt").execute()
    cues = parse_srt(srt.decode("utf-8") if isinstance(srt, bytes) else srt)
    if not cues or not chapters:
        return None
    out = [{"chapter": label, "t": int(t), "lines": []} for label, t in chapters]
    for start, line in cues:
        # 歸到起點不晚於這句的最後一個章節；容許 1 秒誤差（字幕起點與章節起點相同）
        idx = max((i for i, (_, t) in enumerate(chapters) if t <= start + 1), default=0)
        out[idx]["lines"].append(["", line])
    return [c for c in out if c["lines"]]


def main():
    youtube = _youtube_client()
    if not youtube:
        raise SystemExit("缺少 YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN")
    db = json.loads(DATA.read_text(encoding="utf-8"))
    bold, _ = gv.load_fonts()
    gv.DISPLAY_FONT = gv.load_display_font(bold)
    changed = False
    for ep in sorted(db["episodes"], key=lambda x: x["published"]):
        print(f"── {ep['id']}　{ep['title'][:30]}")
        add_to_show_playlist(ep["id"], youtube)
        # 縮圖每次重設：設計調整後重跑一次，舊集數就一起更新
        thumb = Path(f"/tmp/thumb_{ep['id']}.jpg")
        gv.make_thumbnail(ep["title"], bold, thumb)
        gv.set_youtube_thumbnail(ep["id"], thumb, youtube)
        if not ep.get("transcript"):
            tr = transcript_from_captions(youtube, ep["id"], ep.get("chapters") or [])
            if tr:
                ep["transcript"] = tr
                changed = True
                print(f"   ✅ 逐字稿 {sum(len(c['lines']) for c in tr)} 句、{len(tr)} 章")
    if changed:
        DATA.write_bytes(json.dumps(db, ensure_ascii=False, indent=2).encode("utf-8"))
        print("videos.json 已更新")


if __name__ == "__main__":
    main()
